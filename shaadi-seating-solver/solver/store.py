"""SQLite repository for local wedding events, accepted plans, and repair history."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from seating.io import ValidationError, ValidationIssue, problem_from_dict, problem_to_dict, solution_from_dict, solution_to_dict
from seating.model import Problem, Rule, Solution, Table
from seating.verify import verify


class StoreError(Exception):
    """A persistence failure safe to report without exposing input data."""


class StoreConflictError(StoreError):
    """A write was based on an event revision that is no longer current."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class SQLiteRepository:
    """Persist validated wedding state using short-lived SQLite connections."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        schema = """
        CREATE TABLE IF NOT EXISTS events (
          event_id TEXT PRIMARY KEY, name TEXT NOT NULL, event_date TEXT,
          problem_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          revision INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS households (
          event_id TEXT NOT NULL, household_id TEXT NOT NULL, name TEXT NOT NULL,
          side TEXT NOT NULL, tier TEXT NOT NULL, pinned_table_id TEXT,
          guest_ids_json TEXT NOT NULL, PRIMARY KEY(event_id, household_id),
          FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS guests (
          event_id TEXT NOT NULL, guest_id TEXT NOT NULL, household_id TEXT NOT NULL,
          name TEXT NOT NULL, age INTEGER, needs_json TEXT NOT NULL,
          PRIMARY KEY(event_id, guest_id),
          FOREIGN KEY(event_id, household_id) REFERENCES households(event_id, household_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS hall_tables (
          event_id TEXT NOT NULL, table_id TEXT NOT NULL, data_json TEXT NOT NULL,
          PRIMARY KEY(event_id, table_id),
          FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS rules (
          event_id TEXT NOT NULL, rule_id TEXT NOT NULL, kind TEXT NOT NULL, data_json TEXT NOT NULL,
          PRIMARY KEY(event_id, rule_id),
          FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS plans (
          plan_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, version INTEGER NOT NULL,
          status TEXT NOT NULL, problem_json TEXT NOT NULL, solution_json TEXT NOT NULL,
          accepted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
          FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS plans_by_event ON plans(event_id, version DESC);
        CREATE TABLE IF NOT EXISTS repair_history (
          repair_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, plan_id TEXT,
          resulting_plan_id TEXT,
          delta_json TEXT NOT NULL, result_json TEXT NOT NULL, created_at TEXT NOT NULL,
          FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE,
          FOREIGN KEY(plan_id) REFERENCES plans(plan_id) ON DELETE SET NULL,
          FOREIGN KEY(resulting_plan_id) REFERENCES plans(plan_id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS repairs_by_event ON repair_history(event_id, created_at DESC);
        """
        try:
            with self._connect() as connection:
                connection.executescript(schema)
                columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(events)").fetchall()
                }
                if "revision" not in columns:
                    connection.execute(
                        "ALTER TABLE events ADD COLUMN revision INTEGER NOT NULL DEFAULT 1"
                    )
                repair_columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(repair_history)").fetchall()
                }
                if "resulting_plan_id" not in repair_columns:
                    connection.execute("ALTER TABLE repair_history ADD COLUMN resulting_plan_id TEXT")
        except sqlite3.Error as error:
            raise StoreError("The local database could not be initialized.") from error

    def list_events(self) -> list[dict[str, object]]:
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT event_id, name, event_date, created_at, updated_at, revision FROM events ORDER BY updated_at DESC"
                ).fetchall()
            return [self._event_summary(row) for row in rows]
        except sqlite3.Error as error:
            raise StoreError("Wedding events could not be loaded.") from error

    def get_event(self, event_id: str) -> dict[str, object] | None:
        try:
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone()
            if row is None:
                return None
            return {
                **self._event_summary(row),
                "problem": json.loads(row["problem_json"]),
                "latestAcceptedPlan": self.latest_accepted_plan(event_id),
            }
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("The wedding event could not be loaded.") from error

    def save_event(
        self,
        event_id: str,
        name: str,
        event_date: str | None,
        raw_problem: dict[str, object],
        expected_revision: int | None = None,
    ) -> dict[str, object] | None:
        if not event_id.strip() or not name.strip():
            raise ValidationError([ValidationIssue(code="missing_field", message="event id and name are required")])
        problem = problem_from_dict(raw_problem)
        normalized = problem_to_dict(problem)
        timestamp = _now()
        try:
            with self._connect() as connection:
                existing = connection.execute(
                    "SELECT revision FROM events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if existing is None:
                    if expected_revision is not None:
                        raise StoreConflictError("The event changed before it could be saved.")
                    connection.execute(
                        "INSERT INTO events(event_id,name,event_date,problem_json,created_at,updated_at,revision) "
                        "VALUES(?,?,?,?,?,?,1)",
                        (event_id, name.strip(), event_date, _json(normalized), timestamp, timestamp),
                    )
                else:
                    current_revision = int(existing["revision"])
                    if expected_revision is not None and expected_revision != current_revision:
                        raise StoreConflictError("The event changed in another save.")
                    cursor = connection.execute(
                        "UPDATE events SET name=?,event_date=?,problem_json=?,updated_at=?,revision=? "
                        "WHERE event_id=? AND revision=?",
                        (name.strip(), event_date, _json(normalized), timestamp,
                         current_revision + 1, event_id, current_revision),
                    )
                    if cursor.rowcount != 1:
                        raise StoreConflictError("The event changed in another save.")
                for table_name in ("guests", "households", "hall_tables", "rules"):
                    connection.execute(f"DELETE FROM {table_name} WHERE event_id = ?", (event_id,))
                for household in problem.households:
                    connection.execute(
                        "INSERT INTO households VALUES(?,?,?,?,?,?,?)",
                        (event_id, household.id, household.name, household.side, household.tier,
                         household.pinnedTableId, _json(household.guestIds)),
                    )
                for guest in problem.guests:
                    connection.execute(
                        "INSERT INTO guests VALUES(?,?,?,?,?,?)",
                        (event_id, guest.id, guest.householdId, guest.name, guest.age, _json(guest.needs)),
                    )
                for table in problem.tables:
                    connection.execute(
                        "INSERT INTO hall_tables VALUES(?,?,?)",
                        (event_id, table.id, _json(self._table_dict(table))),
                    )
                for rule in problem.rules:
                    rule_data = self._rule_dict(rule)
                    connection.execute(
                        "INSERT INTO rules VALUES(?,?,?,?)",
                        (event_id, rule.id, rule.kind, _json(rule_data)),
                    )
            result = self.get_event(event_id)
            if result is None:
                raise StoreError("Wedding event could not be reloaded after saving.")
            return result
        except sqlite3.Error as error:
            raise StoreError("Wedding changes could not be saved.") from error

    def save_plan(
        self,
        event_id: str,
        raw_problem: dict[str, object],
        raw_solution: dict[str, object],
        *,
        accepted: bool = False,
    ) -> dict[str, object] | None:
        problem = problem_from_dict(raw_problem)
        solution = solution_from_dict(raw_solution)
        self._ensure_solution_verified(problem, solution)
        if accepted and solution.status not in {"optimal", "feasible"}:
            raise StoreError("Only a verified feasible plan can be accepted.")
        timestamp = _now()
        plan_id = str(uuid.uuid4())
        try:
            with self._connect() as connection:
                if connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is None:
                    return None
                version = int(connection.execute(
                    "SELECT COALESCE(MAX(version),0)+1 FROM plans WHERE event_id=?", (event_id,)
                ).fetchone()[0])
                if accepted:
                    connection.execute("UPDATE plans SET accepted=0 WHERE event_id=?", (event_id,))
                connection.execute(
                    "INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
                    (plan_id, event_id, version, solution.status, _json(problem_to_dict(problem)),
                     _json(solution_to_dict(solution)), int(accepted), timestamp),
                )
            return self.get_plan(plan_id)
        except sqlite3.Error as error:
            raise StoreError("The seating plan could not be saved.") from error

    def accept_plan(self, plan_id: str) -> dict[str, object] | None:
        try:
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
                if row is None:
                    return None
                problem = problem_from_dict(json.loads(row["problem_json"]))
                solution = solution_from_dict(json.loads(row["solution_json"]))
                self._ensure_solution_verified(problem, solution)
                if solution.status not in {"optimal", "feasible"}:
                    raise StoreError("Only a verified feasible plan can be accepted.")
                connection.execute("UPDATE plans SET accepted=0 WHERE event_id=?", (row["event_id"],))
                connection.execute("UPDATE plans SET accepted=1 WHERE plan_id=?", (plan_id,))
            return self.get_plan(plan_id)
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("The seating plan could not be accepted.") from error

    def get_plan(self, plan_id: str) -> dict[str, object] | None:
        try:
            with self._connect() as connection:
                row = connection.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
            return self._plan_dict(row) if row else None
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("The seating plan could not be loaded.") from error

    def list_plans(self, event_id: str) -> list[dict[str, object]]:
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM plans WHERE event_id=? ORDER BY version DESC", (event_id,)
                ).fetchall()
            return [self._plan_dict(row) for row in rows]
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("Seating plan history could not be loaded.") from error

    def latest_accepted_plan(self, event_id: str) -> dict[str, object] | None:
        try:
            with self._connect() as connection:
                row = connection.execute(
                    "SELECT * FROM plans WHERE event_id=? AND accepted=1 ORDER BY version DESC LIMIT 1",
                    (event_id,),
                ).fetchone()
            return self._plan_dict(row) if row else None
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("The accepted seating plan could not be loaded.") from error

    def save_repair(
        self,
        event_id: str,
        delta: dict[str, object],
        result: dict[str, object],
        plan_id: str | None = None,
        resulting_plan_id: str | None = None,
    ) -> dict[str, object] | None:
        if result.get("status") == "PROPOSED":
            raw_problem = result.get("problem")
            raw_solution = result.get("solution")
            if not isinstance(raw_problem, dict) or not isinstance(raw_solution, dict):
                raise StoreError("The proposed repair has an invalid result shape.")
            problem = problem_from_dict(raw_problem)
            solution = solution_from_dict(raw_solution)
            self._ensure_solution_verified(problem, solution)
        repair_id = str(uuid.uuid4())
        timestamp = _now()
        try:
            with self._connect() as connection:
                if connection.execute("SELECT 1 FROM events WHERE event_id=?", (event_id,)).fetchone() is None:
                    return None
                connection.execute(
                    "INSERT INTO repair_history "
                    "(repair_id,event_id,plan_id,resulting_plan_id,delta_json,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (repair_id, event_id, plan_id, resulting_plan_id, _json(delta), _json(result), timestamp),
                )
            return {"repairId": repair_id, "eventId": event_id, "planId": plan_id,
                    "resultPlanId": resulting_plan_id,
                    "delta": delta, "result": result, "createdAt": timestamp}
        except sqlite3.Error as error:
            raise StoreError("Repair history could not be saved.") from error

    def list_repairs(self, event_id: str) -> list[dict[str, object]]:
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM repair_history WHERE event_id=? ORDER BY created_at DESC", (event_id,)
                ).fetchall()
            return [{"repairId": row["repair_id"], "eventId": row["event_id"],
                     "planId": row["plan_id"], "resultPlanId": row["resulting_plan_id"],
                     "delta": json.loads(row["delta_json"]),
                     "result": json.loads(row["result_json"]), "createdAt": row["created_at"]}
                    for row in rows]
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("Repair history could not be loaded.") from error

    @staticmethod
    def _ensure_solution_verified(problem: Problem, solution: Solution) -> None:
        if solution.status in {"optimal", "feasible"} and verify(problem, solution.assignments):
            raise StoreError("Only independently verified seating assignments can be persisted.")

    @staticmethod
    def _event_summary(row: sqlite3.Row) -> dict[str, object]:
        return {"id": row["event_id"], "name": row["name"], "date": row["event_date"],
                "createdAt": row["created_at"], "updatedAt": row["updated_at"],
                "revision": row["revision"]}

    @staticmethod
    def _plan_dict(row: sqlite3.Row) -> dict[str, object]:
        return {"id": row["plan_id"], "eventId": row["event_id"], "version": row["version"],
                "status": row["status"], "accepted": bool(row["accepted"]),
                "problem": json.loads(row["problem_json"]),
                "solution": json.loads(row["solution_json"]), "createdAt": row["created_at"]}

    @staticmethod
    def _table_dict(table: Table) -> dict[str, object]:
        return asdict(table)

    @staticmethod
    def _rule_dict(rule: Rule) -> dict[str, object]:
        return asdict(rule)
