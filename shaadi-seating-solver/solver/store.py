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


class CommittedResponseError(StoreError):
    """A write committed, but the committed result could not be reloaded."""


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
          source_revision INTEGER, decision TEXT NOT NULL DEFAULT 'LEGACY',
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
                if "source_revision" not in repair_columns:
                    connection.execute("ALTER TABLE repair_history ADD COLUMN source_revision INTEGER")
                if "decision" not in repair_columns:
                    connection.execute(
                        "ALTER TABLE repair_history ADD COLUMN decision TEXT NOT NULL DEFAULT 'LEGACY'"
                    )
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
                connection.execute("BEGIN IMMEDIATE")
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
                self._replace_problem_rows(connection, event_id, problem)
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
        expected_revision: int | None = None,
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
                connection.execute("BEGIN IMMEDIATE")
                event = connection.execute(
                    "SELECT revision,problem_json FROM events WHERE event_id=?", (event_id,)
                ).fetchone()
                if event is None:
                    return None
                if accepted:
                    self._require_current_problem(
                        connection, event_id, event, expected_revision, problem
                    )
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
            try:
                plan = self.get_plan(plan_id)
                if accepted and plan is None:
                    raise StoreError("The accepted plan response is incomplete.")
            except StoreError as error:
                if accepted:
                    raise CommittedResponseError(
                        "The plan was accepted, but the committed result could not be loaded."
                    ) from error
                raise
            return plan
        except sqlite3.Error as error:
            raise StoreError("The seating plan could not be saved.") from error

    def accept_plan(
        self, event_id: str, plan_id: str, expected_revision: int
    ) -> dict[str, object] | None:
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                event = connection.execute(
                    "SELECT revision,problem_json FROM events WHERE event_id=?", (event_id,)
                ).fetchone()
                if event is None:
                    return None
                row = connection.execute(
                    "SELECT * FROM plans WHERE plan_id=? AND event_id=?", (plan_id, event_id)
                ).fetchone()
                if row is None:
                    return None
                problem = problem_from_dict(json.loads(row["problem_json"]))
                solution = solution_from_dict(json.loads(row["solution_json"]))
                self._ensure_solution_verified(problem, solution)
                if solution.status not in {"optimal", "feasible"}:
                    raise StoreError("Only a verified feasible plan can be accepted.")
                self._require_current_problem(
                    connection, event_id, event, expected_revision, problem
                )
                accepted_row = connection.execute(
                    "SELECT plan_id,version FROM plans WHERE event_id=? AND accepted=1",
                    (event_id,),
                ).fetchone()
                already_accepted = accepted_row is not None and accepted_row["plan_id"] == plan_id
                if not already_accepted:
                    if accepted_row is not None and int(row["version"]) < int(accepted_row["version"]):
                        raise StoreConflictError(
                            "An older plan cannot replace the currently accepted plan."
                        )
                    connection.execute("UPDATE plans SET accepted=0 WHERE event_id=?", (event_id,))
                    cursor = connection.execute(
                        "UPDATE plans SET accepted=1 WHERE plan_id=? AND event_id=?",
                        (plan_id, event_id),
                    )
                    if cursor.rowcount != 1:
                        raise StoreConflictError("The seating plan is no longer available for acceptance.")
            try:
                plan = self.get_plan(plan_id)
                if plan is None:
                    raise StoreError("The accepted plan response is incomplete.")
            except StoreError as error:
                raise CommittedResponseError(
                    "The plan was accepted, but the committed result could not be loaded."
                ) from error
            return plan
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
        source_revision: int | None = None,
    ) -> dict[str, object] | None:
        proposal_problem: Problem | None = None
        proposal_solution: Solution | None = None
        if result.get("status") == "PROPOSED":
            raw_problem = result.get("problem")
            raw_solution = result.get("solution")
            if not isinstance(raw_problem, dict) or not isinstance(raw_solution, dict):
                raise StoreError("The proposed repair has an invalid result shape.")
            if source_revision is None:
                raise ValidationError(
                    [ValidationIssue(code="missing_field", message="source revision is required")]
                )
            proposal_problem = problem_from_dict(raw_problem)
            proposal_solution = solution_from_dict(raw_solution)
            if proposal_solution.status not in {"optimal", "feasible"}:
                raise ValidationError(
                    [ValidationIssue(code="invalid_status", message="proposed repair must be feasible")]
                )
            self._ensure_solution_verified(proposal_problem, proposal_solution)
        repair_id = str(uuid.uuid4())
        timestamp = _now()
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                event = connection.execute(
                    "SELECT revision,problem_json FROM events WHERE event_id=?", (event_id,)
                ).fetchone()
                if event is None:
                    return None
                decision = "NOT_APPLICABLE"
                if proposal_problem is not None and proposal_solution is not None:
                    if int(event["revision"]) != source_revision:
                        raise StoreConflictError("The event changed while repair was running.")
                    if plan_id is None:
                        raise StoreConflictError(
                            "A repair proposal requires the event's accepted base plan."
                        )
                    self._require_accepted_base_plan(
                        connection, event_id, plan_id, event["problem_json"]
                    )
                    resulting_plan_id = str(uuid.uuid4())
                    version = int(connection.execute(
                        "SELECT COALESCE(MAX(version),0)+1 FROM plans WHERE event_id=?", (event_id,)
                    ).fetchone()[0])
                    connection.execute(
                        "INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
                        (resulting_plan_id, event_id, version, proposal_solution.status,
                         _json(problem_to_dict(proposal_problem)),
                         _json(solution_to_dict(proposal_solution)), 0, timestamp),
                    )
                    decision = "PENDING"
                connection.execute(
                    "INSERT INTO repair_history "
                    "(repair_id,event_id,plan_id,resulting_plan_id,delta_json,result_json,created_at,source_revision,decision) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (repair_id, event_id, plan_id, resulting_plan_id, _json(delta), _json(result),
                     timestamp, source_revision if source_revision is not None else int(event["revision"]), decision),
                )
                row = connection.execute(
                    "SELECT * FROM repair_history WHERE repair_id=?", (repair_id,)
                ).fetchone()
            return self._repair_dict(row) if row else None
        except sqlite3.Error as error:
            raise StoreError("Repair history could not be saved.") from error

    def accept_repair(
        self, event_id: str, repair_id: str, expected_revision: int
    ) -> dict[str, object] | None:
        """Atomically publish a verified pending repair against its source revision."""
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                event = connection.execute(
                    "SELECT * FROM events WHERE event_id=?", (event_id,)
                ).fetchone()
                repair_row = connection.execute(
                    "SELECT * FROM repair_history WHERE repair_id=? AND event_id=?",
                    (repair_id, event_id),
                ).fetchone()
                if event is None or repair_row is None:
                    return None
                if repair_row["decision"] != "PENDING":
                    raise StoreConflictError("This repair proposal is no longer pending.")
                if (
                    int(event["revision"]) != expected_revision
                    or repair_row["source_revision"] is None
                    or int(repair_row["source_revision"]) != expected_revision
                ):
                    raise StoreConflictError("The event changed after this repair was proposed.")
                accepted_base = connection.execute(
                    "SELECT plan_id,problem_json FROM plans WHERE event_id=? AND accepted=1",
                    (event_id,),
                ).fetchone()
                if (
                    accepted_base is None
                    or accepted_base["plan_id"] != repair_row["plan_id"]
                    or json.loads(accepted_base["problem_json"])
                    != json.loads(event["problem_json"])
                ):
                    raise StoreConflictError(
                        "The repair's accepted base plan changed; create a new repair proposal."
                    )

                repair_value = json.loads(repair_row["result_json"])
                if not isinstance(repair_value, dict) or repair_value.get("status") != "PROPOSED":
                    raise ValidationError(
                        [ValidationIssue(code="invalid_proposal", message="Repair proposal is invalid.")]
                    )
                raw_problem = repair_value.get("problem")
                raw_solution = repair_value.get("solution")
                if not isinstance(raw_problem, dict) or not isinstance(raw_solution, dict):
                    raise ValidationError(
                        [ValidationIssue(code="invalid_proposal", message="Repair proposal is incomplete.")]
                    )
                problem = problem_from_dict(raw_problem)
                solution = solution_from_dict(raw_solution)
                if solution.status not in {"optimal", "feasible"}:
                    raise ValidationError(
                        [ValidationIssue(code="invalid_status", message="Repair proposal is not feasible.")]
                    )
                if verify(problem, solution.assignments):
                    raise ValidationError(
                        [ValidationIssue(
                            code="verification_failed",
                            message="Repair proposal failed independent verification.",
                        )]
                    )

                plan_id = repair_row["resulting_plan_id"]
                plan = connection.execute(
                    "SELECT * FROM plans WHERE plan_id=? AND event_id=?", (plan_id, event_id)
                ).fetchone()
                if plan is None or bool(plan["accepted"]):
                    raise ValidationError(
                        [ValidationIssue(code="invalid_proposal", message="Repair candidate plan is unavailable.")]
                    )
                if (
                    json.loads(plan["problem_json"]) != problem_to_dict(problem)
                    or json.loads(plan["solution_json"]) != solution_to_dict(solution)
                ):
                    raise ValidationError(
                        [ValidationIssue(code="invalid_proposal", message="Repair candidate data does not match its plan.")]
                    )

                new_revision = expected_revision + 1
                timestamp = _now()
                cursor = connection.execute(
                    "UPDATE events SET problem_json=?,updated_at=?,revision=? "
                    "WHERE event_id=? AND revision=?",
                    (_json(problem_to_dict(problem)), timestamp, new_revision, event_id, expected_revision),
                )
                if cursor.rowcount != 1:
                    raise StoreConflictError("The event changed after this repair was proposed.")
                self._replace_problem_rows(connection, event_id, problem)
                connection.execute("UPDATE plans SET accepted=0 WHERE event_id=?", (event_id,))
                accepted_cursor = connection.execute(
                    "UPDATE plans SET accepted=1 WHERE plan_id=? AND event_id=? AND accepted=0",
                    (plan_id, event_id),
                )
                if accepted_cursor.rowcount != 1:
                    raise StoreConflictError("The repair candidate plan is no longer available.")
                decision_cursor = connection.execute(
                    "UPDATE repair_history SET decision='ACCEPTED' "
                    "WHERE repair_id=? AND event_id=? AND decision='PENDING'",
                    (repair_id, event_id),
                )
                if decision_cursor.rowcount != 1:
                    raise StoreConflictError("The repair proposal is no longer pending.")
                updated_repair_row = connection.execute(
                    "SELECT * FROM repair_history WHERE repair_id=?", (repair_id,)
                ).fetchone()
                if updated_repair_row is None:
                    raise StoreError("The accepted repair response is incomplete.")

            try:
                updated_event = self.get_event(event_id)
                updated_plan = self.get_plan(str(plan_id))
                if updated_event is None or updated_plan is None or updated_repair_row is None:
                    raise StoreError("The accepted repair response is incomplete.")
                repair_response = self._repair_dict(updated_repair_row)
                return {
                    "event": updated_event,
                    "plan": updated_plan,
                    "repair": repair_response,
                }
            except Exception as error:
                raise CommittedResponseError(
                    "The repair was accepted, but the committed result could not be loaded."
                ) from error
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("The repair could not be accepted.") from error

    def reject_repair(self, event_id: str, repair_id: str) -> dict[str, object] | None:
        """Mark a pending proposal rejected without changing event or plan state."""
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                cursor = connection.execute(
                    "UPDATE repair_history SET decision='REJECTED' "
                    "WHERE repair_id=? AND event_id=? AND decision='PENDING'",
                    (repair_id, event_id),
                )
                if cursor.rowcount != 1:
                    exists = connection.execute(
                        "SELECT 1 FROM repair_history WHERE repair_id=? AND event_id=?",
                        (repair_id, event_id),
                    ).fetchone()
                    if exists is None:
                        return None
                    raise StoreConflictError("This repair proposal is no longer pending.")
                row = connection.execute(
                    "SELECT * FROM repair_history WHERE repair_id=?", (repair_id,)
                ).fetchone()
            return self._repair_dict(row) if row else None
        except sqlite3.Error as error:
            raise StoreError("The repair could not be rejected.") from error

    def list_repairs(self, event_id: str) -> list[dict[str, object]]:
        try:
            with self._connect() as connection:
                rows = connection.execute(
                    "SELECT * FROM repair_history WHERE event_id=? ORDER BY created_at DESC", (event_id,)
                ).fetchall()
            return [self._repair_dict(row) for row in rows]
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise StoreError("Repair history could not be loaded.") from error

    @staticmethod
    def _ensure_solution_verified(problem: Problem, solution: Solution) -> None:
        if solution.status in {"optimal", "feasible"} and verify(problem, solution.assignments):
            raise StoreError("Only independently verified seating assignments can be persisted.")

    @staticmethod
    def _require_current_problem(
        connection: sqlite3.Connection,
        event_id: str,
        event: sqlite3.Row,
        expected_revision: int | None,
        problem: Problem,
    ) -> None:
        if isinstance(expected_revision, bool) or expected_revision is None:
            raise StoreConflictError("The current event revision is required for plan acceptance.")
        if int(event["revision"]) != expected_revision:
            raise StoreConflictError("The event changed before the plan could be accepted.")
        stored_problem = problem_from_dict(json.loads(event["problem_json"]))
        if problem_to_dict(stored_problem) != problem_to_dict(problem):
            raise StoreConflictError("The plan was created for a different event problem.")
        cursor = connection.execute(
            "UPDATE events SET revision=revision WHERE event_id=? AND revision=? AND problem_json=?",
            (event_id, expected_revision, event["problem_json"]),
        )
        if cursor.rowcount != 1:
            raise StoreConflictError("The event changed before the plan could be accepted.")

    @staticmethod
    def _require_accepted_base_plan(
        connection: sqlite3.Connection,
        event_id: str,
        plan_id: str,
        current_problem_json: str,
    ) -> None:
        plan = connection.execute(
            "SELECT accepted,problem_json FROM plans WHERE plan_id=? AND event_id=?",
            (plan_id, event_id),
        ).fetchone()
        if plan is None:
            raise StoreConflictError("The repair base plan does not belong to this event.")
        if not bool(plan["accepted"]):
            raise StoreConflictError("The repair base plan is not the event's accepted plan.")
        if json.loads(plan["problem_json"]) != json.loads(current_problem_json):
            raise StoreConflictError("The repair base plan is stale for the current event problem.")

    @staticmethod
    def _replace_problem_rows(
        connection: sqlite3.Connection, event_id: str, problem: Problem
    ) -> None:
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
                (event_id, table.id, _json(SQLiteRepository._table_dict(table))),
            )
        for rule in problem.rules:
            rule_data = SQLiteRepository._rule_dict(rule)
            connection.execute(
                "INSERT INTO rules VALUES(?,?,?,?)",
                (event_id, rule.id, rule.kind, _json(rule_data)),
            )

    @staticmethod
    def _repair_dict(row: sqlite3.Row) -> dict[str, object]:
        return {
            "repairId": row["repair_id"],
            "eventId": row["event_id"],
            "planId": row["plan_id"],
            "resultPlanId": row["resulting_plan_id"],
            "sourceRevision": row["source_revision"],
            "decision": row["decision"],
            "delta": json.loads(row["delta_json"]),
            "result": json.loads(row["result_json"]),
            "createdAt": row["created_at"],
        }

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
