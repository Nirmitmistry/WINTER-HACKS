"""Separate SQLite-backed durable adapter for cloud service/workflow contracts.

This local implementation is a correctness test bed, not a DynamoDB adapter.
It stores small transactional metadata in a separate SQLite database and large
immutable event/plan/result snapshots in a private filesystem object store.
Every metadata mutation uses ``BEGIN IMMEDIATE`` and publishes one complete
state document, giving independent SQLite connections a serialized commit point.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, cast

import workflow as wf
from seating.io import ValidationError, problem_from_dict, solution_from_dict
from seating.verify import verify
from service import (
    EventRecord,
    EventRepository,
    JobRepository,
    PlanRecord,
    PlanRepository,
    RepairRecord,
    RepairRepository,
    RepositoryConflict,
    RepositoryError,
    RepositoryNotFound,
    RepositoryRevisionConflict,
)
from snapshot_store import (
    FilesystemSnapshotStore,
    SnapshotIntegrityError,
    SnapshotObjectStore,
    SnapshotPointer,
)
from workflow import (
    DispatchClaim,
    DispatchFailure,
    DispatchOutboxRecord,
    DispatchReconciliation,
    EventHeadRecord,
    EventRevisionRecord,
    ExecutionObservation,
    IdempotencyRecord,
    JobInputRecord,
    JobOutboxTransition,
    JobOutcome,
    JobRecord,
    LeaseClaimGrant,
    LeaseClaimRequest,
    PlanSnapshotRecord,
    RetryPolicy,
    VerificationRecord,
    WorkflowConflict,
    WorkflowRepository,
    digest_result,
    execution_deadline_for_job,
    new_dispatch_outbox,
)
from workflow import cancel_job as transition_cancel_job
from workflow import claim_dispatch as transition_claim_dispatch
from workflow import claim_worker as transition_claim_worker
from workflow import confirm_dispatch as transition_confirm_dispatch
from workflow import fail_worker as transition_fail_worker
from workflow import heartbeat_worker as transition_heartbeat_worker
from workflow import publish_result as transition_publish_result
from workflow import reconcile_dispatch as transition_reconcile_dispatch
from workflow import record_dispatch_failure as transition_record_dispatch_failure
from workflow import record_workflow_execution_failure as transition_record_workflow_failure
from workflow import recover_expired_worker as transition_recover_expired_worker
from workflow import recover_job_deadline as transition_recover_job_deadline

_SCHEMA_VERSION = 1


class DurableStorageError(RepositoryError):
    """Sanitized local metadata or snapshot persistence failure."""


def _canonical_json(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise DurableStorageError("The record could not be serialized.") from error


def _json_value(value: object) -> object:
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise DurableStorageError("The stored record is malformed.")
    return cast(dict[str, object], value)


def _map(state: dict[str, object], name: str) -> dict[str, object]:
    value = state.get(name)
    if not isinstance(value, dict):
        raise DurableStorageError("The durable state is malformed.")
    return cast(dict[str, object], value)


def _dataclass_from_json[T](record_type: type[T], value: object) -> T:
    # JSON keys are checked by the dataclass constructor; values originate from
    # our own canonical serializer and are restored only at this storage edge.
    payload = _object(value)
    return record_type(**cast(Any, payload))


def _pointer_json(pointer: SnapshotPointer) -> dict[str, object]:
    return asdict(pointer)


def _pointer_from_json(value: object) -> SnapshotPointer:
    return _dataclass_from_json(SnapshotPointer, value)


def _record_json(record: object) -> dict[str, object]:
    # The function is called only with dataclass repository records.
    return cast(dict[str, object], asdict(cast(Any, record)))


def _snapshot_is_verified(snapshot: dict[str, object], status: str) -> bool:
    if status not in {"optimal", "feasible"}:
        return False
    try:
        problem = problem_from_dict(_object(snapshot["problem"]))
        solution = solution_from_dict(_object(snapshot["solution"]))
    except (KeyError, ValidationError):
        return False
    return solution.status in {"optimal", "feasible"} and not verify(problem, solution.assignments)


def _key(*parts: str) -> str:
    return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


class SQLiteDurableRepository(
    EventRepository, PlanRepository, RepairRepository, JobRepository, WorkflowRepository
):
    """Implement service and workflow contracts in an isolated local database.

    The constructor never opens or migrates the existing application SQLite
    database. Callers must provide a distinct path. ``snapshot_store`` can be
    injected for deterministic failures; by default it uses a sibling object
    directory. The coarse one-row state representation favors auditable atomicity
    over scale and is not intended as a production cloud schema.
    """

    def __init__(
        self,
        database_path: str | Path,
        snapshot_store: SnapshotObjectStore | None = None,
        *,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.database_path = Path(database_path).resolve()
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.snapshot_store = snapshot_store or FilesystemSnapshotStore(
            self.database_path.with_suffix(self.database_path.suffix + ".objects")
        )
        self._clock = clock or (lambda: int(time.time()))
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _initialize(self) -> None:
        try:
            connection = self._connect()
            try:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS durable_cloud_state "
                    "(singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                    "schema_version INTEGER NOT NULL, payload TEXT NOT NULL)"
                )
                connection.execute(
                    "INSERT OR IGNORE INTO durable_cloud_state "
                    "(singleton, schema_version, payload) VALUES (1, ?, ?)",
                    (_SCHEMA_VERSION, json.dumps(self._empty_state(), separators=(",", ":"))),
                )
            finally:
                connection.close()
            self.database_path.chmod(0o600)
        except sqlite3.Error as error:
            raise DurableStorageError("The durable repository could not be initialized.") from error

    @staticmethod
    def _empty_state() -> dict[str, object]:
        return {
            "schemaVersion": _SCHEMA_VERSION,
            "events": {},
            "eventIdempotency": {},
            "revisions": {},
            "plans": {},
            "repairs": {},
            "decisions": {},
            "jobs": {},
            "jobInputs": {},
            "resultSnapshots": {},
            "idempotency": {},
            "outboxes": {},
            "verifications": {},
            "claimRequests": {},
            "workflowPlans": {},
        }

    @contextmanager
    def _transaction(self) -> Iterator[dict[str, object]]:
        connection: sqlite3.Connection | None = None
        try:
            connection = self._connect()
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT schema_version, payload FROM durable_cloud_state WHERE singleton=1"
            ).fetchone()
            if row is None or row["schema_version"] != _SCHEMA_VERSION:
                raise DurableStorageError("The durable repository schema is unsupported.")
            decoded = json.loads(row["payload"])
            state = _object(decoded)
            state.setdefault("eventIdempotency", {})
            state.setdefault("resultSnapshots", {})
            try:
                yield state
                encoded = json.dumps(
                    state, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                )
                connection.execute(
                    "UPDATE durable_cloud_state SET payload=? WHERE singleton=1", (encoded,)
                )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
                connection = None
        except DurableStorageError:
            raise
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise DurableStorageError("The durable repository operation failed.") from error
        finally:
            if connection is not None:
                connection.close()

    def _read_state(self) -> dict[str, object]:
        try:
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT schema_version, payload FROM durable_cloud_state WHERE singleton=1"
                ).fetchone()
            finally:
                connection.close()
            if row is None or row["schema_version"] != _SCHEMA_VERSION:
                raise DurableStorageError("The durable repository schema is unsupported.")
            state = cast(dict[str, object], json.loads(row["payload"]))
            state.setdefault("eventIdempotency", {})
            state.setdefault("resultSnapshots", {})
            return state
        except DurableStorageError:
            raise
        except (sqlite3.Error, json.JSONDecodeError) as error:
            raise DurableStorageError("The durable repository could not be read.") from error

    def _snapshot(self, scope_id: str, value: object) -> SnapshotPointer:
        try:
            content = _canonical_json(value)
            pointer = self.snapshot_store.put_immutable(scope_id, content)
            # The object-store protocol is a trust boundary: verify persisted
            # bytes before a metadata transaction can publish their pointer.
            uploaded = self.snapshot_store.get_verified(pointer)
            if (
                uploaded != content
                or hashlib.sha256(uploaded).hexdigest() != pointer.sha256
                or len(uploaded) != pointer.byte_length
            ):
                raise SnapshotIntegrityError("uploaded snapshot failed verification")
            return pointer
        except SnapshotIntegrityError as error:
            raise DurableStorageError("The uploaded snapshot failed integrity checks.") from error
        except RepositoryError:
            raise
        except Exception as error:
            raise DurableStorageError("The snapshot could not be stored.") from error

    def _read_snapshot(self, pointer_value: object) -> dict[str, object]:
        try:
            pointer = _pointer_from_json(pointer_value)
            content = self.snapshot_store.get_verified(pointer)
            value = json.loads(content)
        except (SnapshotIntegrityError, ValueError, TypeError, json.JSONDecodeError) as error:
            raise DurableStorageError("A referenced snapshot failed integrity checks.") from error
        return _object(value)

    @staticmethod
    def _event_row(state: dict[str, object], event_id: str) -> dict[str, object] | None:
        value = _map(state, "events").get(event_id)
        return None if value is None else _object(value)

    def _load_event(self, state: dict[str, object], event_id: str) -> EventRecord | None:
        row = self._event_row(state, event_id)
        if row is None:
            return None
        problem = self._read_snapshot(row["snapshot"])
        return EventRecord(
            event_id=event_id,
            owner_sub=cast(str, row["ownerSub"]),
            name=cast(str, row["name"]),
            event_date=cast(str | None, row["eventDate"]),
            revision=cast(int, row["revision"]),
            problem=problem,
            created_at=cast(int, row["createdAt"]),
            updated_at=cast(int, row["updatedAt"]),
        )

    def _save_event_snapshot(
        self,
        state: dict[str, object],
        event_id: str,
        revision: int,
        owner_sub: str,
        pointer: SnapshotPointer,
        created_at: int,
    ) -> None:
        revisions = _map(state, "revisions")
        rev_key = _key(event_id, str(revision))
        if rev_key in revisions:
            raise RepositoryConflict("revision already exists")
        revisions[rev_key] = {
            "eventId": event_id,
            "revision": revision,
            "parentRevision": revision - 1 if revision > 1 else None,
            "createdBy": owner_sub,
            "createdAt": created_at,
            "snapshot": _pointer_json(pointer),
        }

    def get_owned_event(self, event_id: str, owner_sub: str) -> EventRecord | None:
        state = self._read_state()
        row = self._event_row(state, event_id)
        if row is None or row["ownerSub"] != owner_sub:
            return None
        return self._load_event(state, event_id)

    def list_owned_events(self, owner_sub: str) -> list[EventRecord]:
        state = self._read_state()
        events = _map(state, "events")
        result: list[EventRecord] = []
        for event_id in sorted(events):
            row = _object(events[event_id])
            if row["ownerSub"] == owner_sub:
                event = self._load_event(state, event_id)
                if event is not None:
                    result.append(event)
        return result

    def create_event(self, event: EventRecord) -> EventRecord:
        pointer = self._snapshot(event.event_id, event.problem)
        try:
            with self._transaction() as state:
                events = _map(state, "events")
                if event.event_id in events:
                    raise RepositoryConflict("event identifier is unavailable")
                created_at = self._clock()
                self._save_event_snapshot(
                    state, event.event_id, 1, event.owner_sub, pointer, created_at
                )
                events[event.event_id] = {
                    "ownerSub": event.owner_sub,
                    "name": event.name,
                    "eventDate": event.event_date,
                    "revision": 1,
                    "acceptedPlanId": None,
                    "acceptedPlanVersion": None,
                    "createdAt": created_at,
                    "updatedAt": created_at,
                    "snapshot": _pointer_json(pointer),
                }
                return self._load_event(state, event.event_id) or event
        except RepositoryError:
            raise
        except OSError as error:
            raise DurableStorageError("The event could not be persisted.") from error

    def create_or_get_event(
        self, event: EventRecord, *, key: str, request_hash: str
    ) -> tuple[EventRecord, bool]:
        scope = _key(event.owner_sub, key)
        prior_state = self._read_state()
        prior = _map(prior_state, "eventIdempotency").get(scope)
        if prior is not None:
            row = _object(prior)
            if row["requestHash"] != request_hash:
                raise RepositoryConflict("event idempotency payload differs")
            existing = self._event_row(prior_state, cast(str, row["eventId"]))
            if existing is None or existing["ownerSub"] != event.owner_sub:
                raise DurableStorageError("event idempotency reference is incomplete")
            loaded = self._load_event(prior_state, cast(str, row["eventId"]))
            if loaded is None:
                raise DurableStorageError("event idempotency reference is incomplete")
            return loaded, False

        # Upload first. If another concurrent request wins the same key, this
        # unused content-addressed object is an orphan, never a visible revision.
        pointer = self._snapshot(event.event_id, event.problem)
        with self._transaction() as state:
            records = _map(state, "eventIdempotency")
            prior = records.get(scope)
            if prior is not None:
                row = _object(prior)
                if row["requestHash"] != request_hash:
                    raise RepositoryConflict("event idempotency payload differs")
                existing = self._event_row(state, cast(str, row["eventId"]))
                if existing is None or existing["ownerSub"] != event.owner_sub:
                    raise DurableStorageError("event idempotency reference is incomplete")
                loaded = self._load_event(state, cast(str, row["eventId"]))
                if loaded is None:
                    raise DurableStorageError("event idempotency reference is incomplete")
                return loaded, False

            events = _map(state, "events")
            if event.event_id in events:
                raise RepositoryConflict("event identifier is unavailable")
            created_at = self._clock()
            self._save_event_snapshot(
                state, event.event_id, 1, event.owner_sub, pointer, created_at
            )
            events[event.event_id] = {
                "ownerSub": event.owner_sub,
                "name": event.name,
                "eventDate": event.event_date,
                "revision": 1,
                "acceptedPlanId": None,
                "acceptedPlanVersion": None,
                "createdAt": created_at,
                "updatedAt": created_at,
                "snapshot": _pointer_json(pointer),
            }
            records[scope] = {"eventId": event.event_id, "requestHash": request_hash}
            loaded = self._load_event(state, event.event_id)
            if loaded is None:
                raise DurableStorageError("the created event could not be loaded")
            return loaded, True

    def update_event(
        self,
        event_id: str,
        owner_sub: str,
        expected_revision: int,
        name: str,
        event_date: str | None,
        problem: dict[str, object],
    ) -> EventRecord:
        pointer = self._snapshot(event_id, problem)
        with self._transaction() as state:
            row = self._event_row(state, event_id)
            if row is None or row["ownerSub"] != owner_sub:
                raise RepositoryNotFound("event unavailable")
            if row["revision"] != expected_revision:
                raise RepositoryConflict("revision changed")
            created_at = self._clock()
            revision = expected_revision + 1
            self._save_event_snapshot(state, event_id, revision, owner_sub, pointer, created_at)
            row.update(
                {
                    "name": name,
                    "eventDate": event_date,
                    "revision": revision,
                    "updatedAt": created_at,
                    "snapshot": _pointer_json(pointer),
                    "acceptedPlanId": None,
                    "acceptedPlanVersion": None,
                }
            )
            for raw in _map(state, "plans").values():
                plan_row = _object(raw)
                if plan_row["eventId"] == event_id:
                    plan_row["accepted"] = False
            return EventRecord(
                event_id,
                owner_sub,
                name,
                event_date,
                revision,
                problem,
                cast(int, row["createdAt"]),
                created_at,
            )

    def save_plan(self, plan: PlanRecord) -> PlanRecord:
        pointer = self._snapshot(
            plan.event_id, {"problem": plan.problem, "solution": plan.solution}
        )
        with self._transaction() as state:
            event = self._event_row(state, plan.event_id)
            if event is None:
                raise RepositoryNotFound("event unavailable")
            if plan.source_revision != event["revision"]:
                raise RepositoryConflict("plan source revision is stale")
            plans = _map(state, "plans")
            plan_key = _key(plan.event_id, plan.plan_id)
            prior = plans.get(plan_key)
            encoded = {
                "eventId": plan.event_id,
                "planId": plan.plan_id,
                "version": plan.version,
                "status": plan.status,
                "accepted": False,
                "sourceRevision": plan.source_revision,
                "snapshot": _pointer_json(pointer),
                "createdAt": self._clock(),
            }
            if prior is not None:
                prior_row = _object(prior)
                if all(
                    prior_row.get(key) == value
                    for key, value in encoded.items()
                    if key not in {"createdAt", "accepted"}
                ):
                    return replace(
                        plan,
                        accepted=cast(bool, prior_row["accepted"]),
                        created_at=cast(int, prior_row["createdAt"]),
                    )
                raise RepositoryConflict("plan identity already exists")
            plans[plan_key] = encoded
            return PlanRecord(
                plan.plan_id,
                plan.event_id,
                plan.version,
                plan.status,
                False,
                plan.problem,
                plan.solution,
                plan.source_revision,
                cast(int, encoded["createdAt"]),
            )

    def get_plan(self, event_id: str, plan_id: str) -> PlanRecord | None:
        state = self._read_state()
        raw = _map(state, "plans").get(_key(event_id, plan_id))
        if raw is None:
            workflow_raw = _map(state, "workflowPlans").get(_key(event_id, plan_id))
            if workflow_raw is None:
                return None
            workflow_plan = _dataclass_from_json(PlanSnapshotRecord, workflow_raw)
            matching_result: dict[str, object] | None = None
            for _job_id, raw_pointer in _map(state, "resultSnapshots").items():
                pointer = _pointer_from_json(raw_pointer)
                if pointer.key == workflow_plan.result_reference:
                    result_record = self._read_snapshot(raw_pointer)
                    matching_result = _object(result_record.get("result"))
                    break
            if matching_result is None:
                raise DurableStorageError("The plan result snapshot is unavailable.")
            revision_raw = _map(state, "revisions").get(
                _key(event_id, str(workflow_plan.source_revision))
            )
            if revision_raw is None:
                raise DurableStorageError("The plan source revision is unavailable.")
            source_problem = self._read_snapshot(_object(revision_raw)["snapshot"])
            problem_value = matching_result.get("problem", source_problem)
            solution_value = matching_result.get("solution", matching_result)
            if not isinstance(problem_value, dict) or not isinstance(solution_value, dict):
                raise DurableStorageError("The plan result snapshot is malformed.")
            event = self._event_row(state, event_id)
            return PlanRecord(
                plan_id=plan_id,
                event_id=event_id,
                version=workflow_plan.version,
                status=workflow_plan.status,
                accepted=(event is not None and event["acceptedPlanId"] == plan_id),
                problem=cast(dict[str, object], problem_value),
                solution=cast(dict[str, object], solution_value),
                source_revision=workflow_plan.source_revision,
                created_at=workflow_plan.created_at,
            )
        row = _object(raw)
        snapshot = self._read_snapshot(row["snapshot"])
        return PlanRecord(
            plan_id=cast(str, row["planId"]),
            event_id=cast(str, row["eventId"]),
            version=cast(int, row["version"]),
            status=cast(str, row["status"]),
            accepted=cast(bool, row["accepted"]),
            problem=_object(snapshot["problem"]),
            solution=_object(snapshot["solution"]),
            source_revision=cast(int, row["sourceRevision"]),
            created_at=cast(int, row["createdAt"]),
        )

    def list_plans(self, event_id: str) -> list[PlanRecord]:
        state = self._read_state()
        plans = _map(state, "plans")
        ids = {
            cast(str, _object(raw)["planId"])
            for raw in plans.values()
            if _object(raw)["eventId"] == event_id
        }
        ids.update(
            workflow_record.plan_id
            for raw in _map(state, "workflowPlans").values()
            if (workflow_record := _dataclass_from_json(PlanSnapshotRecord, raw)).event_id
            == event_id
        )
        return [plan for plan_id in sorted(ids) if (plan := self.get_plan(event_id, plan_id))]

    def get_accepted_plan(self, event_id: str) -> PlanRecord | None:
        state = self._read_state()
        row = self._event_row(state, event_id)
        if row is None or row["acceptedPlanId"] is None:
            return None
        return self.get_plan(event_id, cast(str, row["acceptedPlanId"]))

    def accept_plan(
        self, event_id: str, owner_sub: str, plan_id: str, expected_revision: int
    ) -> PlanRecord:
        with self._transaction() as state:
            event = self._event_row(state, event_id)
            raw_plan = _map(state, "plans").get(_key(event_id, plan_id))
            if event is None or event["ownerSub"] != owner_sub or raw_plan is None:
                raise RepositoryNotFound("plan unavailable")
            plan_row = _object(raw_plan)
            if (
                event["revision"] != expected_revision
                or plan_row["sourceRevision"] != expected_revision
            ):
                raise RepositoryConflict("plan revision is stale")
            snapshot = self._read_snapshot(plan_row["snapshot"])
            if not _snapshot_is_verified(snapshot, cast(str, plan_row["status"])):
                raise RepositoryConflict("plan is not independently verified")
            current_problem = self._read_snapshot(event["snapshot"])
            if snapshot.get("problem") != current_problem:
                raise RepositoryConflict("plan problem does not match the current revision")
            current_version = event["acceptedPlanVersion"]
            if current_version is not None and cast(int, plan_row["version"]) < cast(
                int, current_version
            ):
                raise RepositoryConflict("plan version is stale")
            if event["acceptedPlanId"] == plan_id and plan_row["accepted"] is True:
                snapshot = self._read_snapshot(plan_row["snapshot"])
                return self._plan_from_row(plan_row, snapshot)
            for raw in _map(state, "plans").values():
                candidate = _object(raw)
                if candidate["eventId"] == event_id:
                    candidate["accepted"] = candidate["planId"] == plan_id
            event["acceptedPlanId"] = plan_id
            event["acceptedPlanVersion"] = plan_row["version"]
            decision_id = uuid.uuid4().hex
            _map(state, "decisions")[decision_id] = {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": plan_id,
                "actorSub": owner_sub,
                "decision": "ACCEPTED",
                "sourceRevision": expected_revision,
                "createdAt": self._clock(),
            }
            snapshot = self._read_snapshot(plan_row["snapshot"])
            return self._plan_from_row(plan_row, snapshot)

    @staticmethod
    def _plan_from_row(row: dict[str, object], snapshot: dict[str, object]) -> PlanRecord:
        return PlanRecord(
            cast(str, row["planId"]),
            cast(str, row["eventId"]),
            cast(int, row["version"]),
            cast(str, row["status"]),
            cast(bool, row["accepted"]),
            _object(snapshot["problem"]),
            _object(snapshot["solution"]),
            cast(int, row["sourceRevision"]),
            cast(int, row["createdAt"]),
        )

    def save_repair(self, repair: RepairRecord) -> RepairRecord:
        with self._transaction() as state:
            if self._event_row(state, repair.event_id) is None:
                raise RepositoryNotFound("event unavailable")
            repairs = _map(state, "repairs")
            repair_key = _key(repair.event_id, repair.repair_id)
            prior = repairs.get(repair_key)
            data = _record_json(repair)
            if prior is not None:
                if _object(prior) == data:
                    return repair
                raise RepositoryConflict("repair identity already exists")
            repairs[repair_key] = data
            return repair

    def get_repair(self, event_id: str, repair_id: str) -> RepairRecord | None:
        state = self._read_state()
        raw = _map(state, "repairs").get(_key(event_id, repair_id))
        return None if raw is None else _dataclass_from_json(RepairRecord, raw)

    def list_repairs(self, event_id: str) -> list[RepairRecord]:
        state = self._read_state()
        repairs = _map(state, "repairs")
        records = [
            _dataclass_from_json(RepairRecord, raw)
            for raw in repairs.values()
            if _object(raw)["event_id"] == event_id
        ]
        return sorted(records, key=lambda repair: repair.repair_id)

    def accept_repair(
        self, event_id: str, owner_sub: str, repair_id: str, expected_revision: int
    ) -> RepairRecord:
        with self._transaction() as state:
            event = self._event_row(state, event_id)
            raw_repair = _map(state, "repairs").get(_key(event_id, repair_id))
            if event is None or event["ownerSub"] != owner_sub or raw_repair is None:
                raise RepositoryNotFound("repair unavailable")
            repair = _dataclass_from_json(RepairRecord, raw_repair)
            if (
                event["revision"] != expected_revision
                or repair.source_revision != expected_revision
            ):
                raise RepositoryConflict("repair revision is stale")
            if (
                repair.decision != "PENDING"
                or repair.base_plan_id is None
                or repair.resulting_plan_id is None
            ):
                raise RepositoryConflict("repair is not pending")
            base_raw = _map(state, "plans").get(_key(event_id, repair.base_plan_id))
            candidate_raw = _map(state, "plans").get(_key(event_id, repair.resulting_plan_id))
            if base_raw is None or candidate_raw is None:
                raise RepositoryNotFound("repair plan unavailable")
            base_row, candidate_row = _object(base_raw), _object(candidate_raw)
            if (
                event["acceptedPlanId"] != repair.base_plan_id
                or event["acceptedPlanVersion"] != base_row["version"]
                or base_row["accepted"] is not True
                or base_row["sourceRevision"] != expected_revision
                or candidate_row["sourceRevision"] != expected_revision
                or cast(int, candidate_row["version"]) < cast(int, base_row["version"])
            ):
                raise RepositoryConflict("repair base plan is no longer current")
            base_snapshot = self._read_snapshot(base_row["snapshot"])
            current_problem = self._read_snapshot(event["snapshot"])
            if base_snapshot.get("problem") != current_problem:
                raise RepositoryConflict("repair base plan does not match the event revision")
            candidate_snapshot = self._read_snapshot(candidate_row["snapshot"])
            if not _snapshot_is_verified(candidate_snapshot, cast(str, candidate_row["status"])):
                raise RepositoryConflict("repair candidate is not independently verified")
            candidate_problem = _object(candidate_snapshot["problem"])
            next_revision = expected_revision + 1
            pointer = self._snapshot(event_id, candidate_problem)
            created_at = self._clock()
            self._save_event_snapshot(
                state, event_id, next_revision, owner_sub, pointer, created_at
            )
            event.update(
                {
                    "revision": next_revision,
                    "updatedAt": created_at,
                    "snapshot": _pointer_json(pointer),
                    "acceptedPlanId": repair.resulting_plan_id,
                    "acceptedPlanVersion": candidate_row["version"],
                }
            )
            for raw_plan in _map(state, "plans").values():
                plan_row = _object(raw_plan)
                if plan_row["eventId"] == event_id:
                    plan_row["accepted"] = plan_row["planId"] == repair.resulting_plan_id
            accepted_repair = RepairRecord(
                repair.repair_id,
                repair.event_id,
                repair.base_plan_id,
                repair.resulting_plan_id,
                repair.source_revision,
                "ACCEPTED",
                repair.job_id,
                repair.created_at,
                created_at,
                repair.result,
            )
            _map(state, "repairs")[_key(event_id, repair_id)] = _record_json(accepted_repair)
            decision_id = uuid.uuid4().hex
            _map(state, "decisions")[decision_id] = {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": repair.resulting_plan_id,
                "actorSub": owner_sub,
                "decision": "ACCEPTED",
                "sourceRevision": expected_revision,
                "createdAt": created_at,
            }
            return accepted_repair

    def reject_repair(self, event_id: str, owner_sub: str, repair_id: str) -> RepairRecord:
        with self._transaction() as state:
            event = self._event_row(state, event_id)
            raw = _map(state, "repairs").get(_key(event_id, repair_id))
            if event is None or event["ownerSub"] != owner_sub or raw is None:
                raise RepositoryNotFound("repair unavailable")
            repair = _dataclass_from_json(RepairRecord, raw)
            if repair.decision != "PENDING":
                raise RepositoryConflict("repair is no longer pending")
            rejected = RepairRecord(
                repair.repair_id,
                repair.event_id,
                repair.base_plan_id,
                repair.resulting_plan_id,
                repair.source_revision,
                "REJECTED",
                repair.job_id,
                repair.created_at,
                self._clock(),
                repair.result,
            )
            _map(state, "repairs")[_key(event_id, repair_id)] = _record_json(rejected)
            decision_id = uuid.uuid4().hex
            _map(state, "decisions")[decision_id] = {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": repair.resulting_plan_id or repair.repair_id,
                "actorSub": owner_sub,
                "decision": "REJECTED",
                "sourceRevision": repair.source_revision,
                "createdAt": self._clock(),
            }
            return rejected

    def get_job(self, event_id: str, job_id: str) -> JobRecord | None:
        state = self._read_state()
        raw = _map(state, "jobs").get(job_id)
        if raw is None:
            return None
        job = _dataclass_from_json(JobRecord, raw)
        return job if job.event_id == event_id else None

    def get_job_result(self, event_id: str, job_id: str) -> dict[str, object] | None:
        state = self._read_state()
        job_raw = _map(state, "jobs").get(job_id)
        if job_raw is None:
            return None
        job = _dataclass_from_json(JobRecord, job_raw)
        if job.event_id != event_id or job.result_id is None:
            return None
        pointer = _map(state, "resultSnapshots").get(job_id)
        if pointer is None:
            return None
        return self._read_snapshot(pointer)

    def get_job_input(self, owner_sub: str, event_id: str, job_id: str) -> JobInputRecord | None:
        state = self._read_state()
        raw = _map(state, "jobInputs").get(job_id)
        if raw is None:
            return None
        row = _object(raw)
        if row["owner_sub"] != owner_sub or row["event_id"] != event_id:
            return None
        snapshot = self._read_snapshot(row["snapshot"])
        canonical_request = snapshot.get("canonicalRequest")
        if not isinstance(canonical_request, str):
            raise DurableStorageError("The immutable job input is malformed.")
        return JobInputRecord(
            input_id=cast(str, row["input_id"]),
            job_id=cast(str, row["job_id"]),
            event_id=row["event_id"],
            owner_sub=row["owner_sub"],
            operation=cast(wf.JobOperation, row["operation"]),
            source_revision=cast(int, row["source_revision"]),
            base_plan_id=cast(str | None, row["base_plan_id"]),
            canonical_request=canonical_request,
            request_digest=cast(str, row["request_digest"]),
        )

    def create_or_get_job(
        self,
        *,
        owner_sub: str,
        event_id: str,
        operation: wf.JobOperation,
        key: str,
        request_hash: str,
        expected_revision: int,
        source_revision: int,
        base_plan_id: str | None,
        canonical_request: str,
        request: dict[str, object],
    ) -> JobRecord:
        input_snapshot = self._snapshot(event_id, {"canonicalRequest": canonical_request})
        key_digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        scope = _key(owner_sub, event_id, operation, key_digest)
        with self._transaction() as state:
            idempotency = _map(state, "idempotency")
            prior = idempotency.get(scope)
            if prior is not None:
                stored = _dataclass_from_json(IdempotencyRecord, prior)
                if stored.request_digest != request_hash:
                    raise RepositoryConflict("idempotency key payload differs")
                job_raw = _map(state, "jobs").get(stored.job_id)
                input_raw = _map(state, "jobInputs").get(stored.job_id)
                if job_raw is None or input_raw is None:
                    raise DurableStorageError("idempotency references incomplete job records")
                return _dataclass_from_json(JobRecord, job_raw)

            event = self._event_row(state, event_id)
            if event is None or event["ownerSub"] != owner_sub:
                raise RepositoryNotFound("event unavailable")
            if event["revision"] != expected_revision or source_revision != expected_revision:
                raise RepositoryRevisionConflict("event revision changed")
            if operation == "repair":
                if base_plan_id is None or event["acceptedPlanId"] != base_plan_id:
                    raise RepositoryRevisionConflict("accepted repair base changed")
                base = _map(state, "plans").get(_key(event_id, base_plan_id))
                if (
                    base is None
                    or _object(base)["accepted"] is not True
                    or _object(base)["sourceRevision"] != expected_revision
                ):
                    raise RepositoryRevisionConflict("accepted repair base changed")

            created_at = self._clock()
            job_id = uuid.uuid4().hex
            input_id = uuid.uuid4().hex
            job = JobRecord(
                job_id=job_id,
                event_id=event_id,
                owner_sub=owner_sub,
                operation=operation,
                status="QUEUED",
                source_revision=source_revision,
                request_hash=request_hash,
                created_at=created_at,
                input_id=input_id,
                execution_deadline_at=execution_deadline_for_job(created_at),
                base_plan_id=base_plan_id,
            )
            input_metadata = {
                "input_id": input_id,
                "job_id": job_id,
                "event_id": event_id,
                "owner_sub": owner_sub,
                "operation": operation,
                "source_revision": source_revision,
                "base_plan_id": base_plan_id,
                "request_digest": request_hash,
                "snapshot": _pointer_json(input_snapshot),
            }
            outbox = new_dispatch_outbox(job, now=created_at)
            idempotency_record = IdempotencyRecord(
                owner_sub,
                event_id,
                operation,
                key_digest,
                request_hash,
                job_id,
                2**63 - 1,
            )
            self._store_job(state, job)
            _map(state, "jobInputs")[job_id] = input_metadata
            self._store_outbox(state, outbox)
            idempotency[scope] = _record_json(idempotency_record)
            return job

    def get_job_for_owner(self, owner_sub: str, event_id: str, job_id: str) -> JobRecord | None:
        job = self.get_job(event_id, job_id)
        return job if job is not None and job.owner_sub == owner_sub else None

    def get_job_by_owner(self, owner_sub: str, job_id: str) -> JobRecord | None:
        state = self._read_state()
        raw = _map(state, "jobs").get(job_id)
        if raw is None:
            return None
        job = _dataclass_from_json(JobRecord, raw)
        if job.owner_sub != owner_sub:
            return None
        event = self._event_row(state, job.event_id)
        return job if event is not None and event["ownerSub"] == owner_sub else None

    def _owned_pair(
        self, state: dict[str, object], job_id: str, generation: int | None = None
    ) -> tuple[JobRecord, DispatchOutboxRecord]:
        raw_job = _map(state, "jobs").get(job_id)
        if raw_job is None:
            raise WorkflowConflict("The job is unavailable.")
        job = _dataclass_from_json(JobRecord, raw_job)
        event = self._event_row(state, job.event_id)
        if event is None or event["ownerSub"] != job.owner_sub:
            raise WorkflowConflict("The job is unavailable.")
        chosen_generation = job.dispatch_generation if generation is None else generation
        raw_outbox = _map(state, "outboxes").get(_key(job_id, str(chosen_generation)))
        if raw_outbox is None:
            raise WorkflowConflict("The dispatch record is unavailable.")
        outbox = _dataclass_from_json(DispatchOutboxRecord, raw_outbox)
        return job, outbox

    @staticmethod
    def _store_job(state: dict[str, object], job: JobRecord) -> None:
        _map(state, "jobs")[job.job_id] = _record_json(job)

    @staticmethod
    def _store_outbox(state: dict[str, object], outbox: DispatchOutboxRecord) -> None:
        _map(state, "outboxes")[_key(outbox.job_id, str(outbox.generation))] = _record_json(outbox)

    def _claim_grant(
        self,
        state: dict[str, object],
        request: LeaseClaimRequest,
        now: int,
        current_token: str | None,
        current_epoch: int,
        current_expiry: int | None,
    ) -> LeaseClaimGrant:
        request_key = _key(request.owner_sub, request.request_id)
        claims = _map(state, "claimRequests")
        stored = claims.get(request_key)
        if stored is not None:
            data = _object(stored)
            if data["request"] != _record_json(request):
                raise WorkflowConflict("The lease request identity was reused.")
            if (
                cast(str, data["token"]) != current_token
                or data["epoch"] != current_epoch
                or data["expiresAt"] is None
                or cast(int, data["expiresAt"]) <= now
                or current_expiry is None
                or current_expiry <= now
            ):
                raise WorkflowConflict("The original lease claim is no longer active.")
            return LeaseClaimGrant(request, cast(str, data["token"]), data["epoch"])
        token = secrets.token_urlsafe(32)
        grant = LeaseClaimGrant(request, token, current_epoch + 1)
        claims[request_key] = {
            "request": _record_json(request),
            "token": token,
            "epoch": grant.epoch,
            "expiresAt": None,
        }
        return grant

    def claim_dispatch(
        self, request: LeaseClaimRequest, now: int, lease_seconds: int
    ) -> DispatchClaim:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, request.job_id, request.generation)
            claim_key = _key(request.owner_sub, request.request_id)
            existed = _map(state, "claimRequests").get(claim_key) is not None
            grant = self._claim_grant(
                state,
                request,
                now,
                outbox.lease_token,
                job.dispatcher_epoch,
                outbox.lease_expires_at,
            )
            result = transition_claim_dispatch(
                job, outbox, grant=grant, now=now, lease_seconds=lease_seconds
            )
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            if not existed and result.outbox.status == "CLAIMED":
                raw_claim = _map(state, "claimRequests")[claim_key]
                _object(raw_claim)["expiresAt"] = result.outbox.lease_expires_at
            return result

    def list_dispatch_candidates(
        self, now: int, limit: int
    ) -> list[tuple[JobRecord, DispatchOutboxRecord]]:
        if isinstance(now, bool) or not isinstance(now, int) or limit < 1:
            raise ValueError("dispatch scan bounds are invalid")
        state = self._read_state()
        candidates: list[tuple[JobRecord, DispatchOutboxRecord]] = []
        for raw_job in _map(state, "jobs").values():
            job = _dataclass_from_json(JobRecord, raw_job)
            raw_outbox = _map(state, "outboxes").get(
                _key(job.job_id, str(job.dispatch_generation))
            )
            if raw_outbox is None:
                continue
            outbox = _dataclass_from_json(DispatchOutboxRecord, raw_outbox)
            due = outbox.status == "PENDING" and outbox.available_at <= now
            reclaimed = (
                outbox.status == "CLAIMED"
                and outbox.lease_expires_at is not None
                and outbox.lease_expires_at <= now
            )
            if due or reclaimed:
                candidates.append((job, outbox))
        candidates.sort(key=lambda pair: (pair[1].available_at, pair[0].created_at, pair[0].job_id))
        return candidates[:limit]

    def get_job_for_execution(self, job_id: str) -> JobRecord | None:
        state = self._read_state()
        raw = _map(state, "jobs").get(job_id)
        if raw is None:
            return None
        job = _dataclass_from_json(JobRecord, raw)
        event = self._event_row(state, job.event_id)
        if event is None or event["ownerSub"] != job.owner_sub:
            return None
        return job

    def get_dispatch_outbox(
        self, job_id: str, generation: int
    ) -> DispatchOutboxRecord | None:
        state = self._read_state()
        raw_job = _map(state, "jobs").get(job_id)
        raw_outbox = _map(state, "outboxes").get(_key(job_id, str(generation)))
        if raw_job is None or raw_outbox is None:
            return None
        job = _dataclass_from_json(JobRecord, raw_job)
        event = self._event_row(state, job.event_id)
        if event is None or event["ownerSub"] != job.owner_sub:
            return None
        outbox = _dataclass_from_json(DispatchOutboxRecord, raw_outbox)
        if outbox.job_id != job_id or outbox.event_id != job.event_id:
            return None
        return outbox

    def list_expired_worker_jobs(self, now: int, limit: int) -> list[JobRecord]:
        if isinstance(now, bool) or not isinstance(now, int) or limit < 1:
            raise ValueError("worker recovery scan bounds are invalid")
        state = self._read_state()
        jobs = [
            job
            for raw in _map(state, "jobs").values()
            if (job := _dataclass_from_json(JobRecord, raw)).status == "RUNNING"
            and (
                job.execution_deadline_at <= now
                or (job.lease_expires_at is not None and job.lease_expires_at <= now)
            )
        ]
        jobs.sort(key=lambda job: (job.execution_deadline_at, job.job_id))
        return jobs[:limit]

    def list_expired_deadline_jobs(self, now: int, limit: int) -> list[JobRecord]:
        if isinstance(now, bool) or not isinstance(now, int) or limit < 1:
            raise ValueError("deadline recovery scan bounds are invalid")
        state = self._read_state()
        jobs = [
            job
            for raw in _map(state, "jobs").values()
            if (job := _dataclass_from_json(JobRecord, raw)).status
            not in wf.TERMINAL_JOB_STATES
            and job.execution_deadline_at <= now
        ]
        jobs.sort(key=lambda job: (job.execution_deadline_at, job.job_id))
        return jobs[:limit]

    def confirm_dispatch(
        self, job_id: str, generation: int, lease_token: str, lease_epoch: int, now: int
    ) -> DispatchOutboxRecord:
        with self._transaction() as state:
            _, outbox = self._owned_pair(state, job_id, generation)
            confirmed = transition_confirm_dispatch(
                outbox, lease_token=lease_token, lease_epoch=lease_epoch, now=now
            )
            self._store_outbox(state, confirmed)
            return confirmed

    def record_verification(self, record: VerificationRecord) -> VerificationRecord:
        with self._transaction() as state:
            raw_job = _map(state, "jobs").get(record.job_id)
            if raw_job is None:
                raise WorkflowConflict("The verification job is unavailable.")
            job = _dataclass_from_json(JobRecord, raw_job)
            if job.source_revision != record.source_revision:
                raise WorkflowConflict("The verification revision does not match the job.")
            verifications = _map(state, "verifications")
            existing = verifications.get(record.verification_id)
            encoded = _record_json(record)
            if existing is not None and _object(existing) != encoded:
                raise WorkflowConflict("Verification identity already has a different result.")
            verifications[record.verification_id] = encoded
            return record

    def record_dispatch_failure(
        self,
        job_id: str,
        generation: int,
        lease_token: str,
        lease_epoch: int,
        now: int,
        error_code: str,
        retryable: bool,
        retry_policy: RetryPolicy,
    ) -> DispatchFailure:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, job_id, generation)
            result = transition_record_dispatch_failure(
                job,
                outbox,
                lease_token=lease_token,
                lease_epoch=lease_epoch,
                now=now,
                error_code=error_code,
                retryable=retryable,
                max_attempts=retry_policy.max_attempts,
                base_delay_seconds=retry_policy.base_delay_seconds,
                max_delay_seconds=retry_policy.max_delay_seconds,
            )
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            return result

    def reconcile_dispatch(
        self,
        job_id: str,
        generation: int,
        lease_token: str,
        lease_epoch: int,
        now: int,
        observation: ExecutionObservation,
        retry_policy: RetryPolicy | None = None,
    ) -> DispatchReconciliation:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, job_id, generation)
            result = transition_reconcile_dispatch(
                job,
                outbox,
                lease_token=lease_token,
                lease_epoch=lease_epoch,
                now=now,
                observation=observation,
                retry_policy=retry_policy,
            )
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            return result

    def record_workflow_execution_failure(
        self,
        job_id: str,
        generation: int,
        observation: ExecutionObservation,
        now: int,
        dispatcher_lease_token: str | None = None,
        dispatcher_lease_epoch: int | None = None,
    ) -> DispatchReconciliation:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, job_id, generation)
            result = transition_record_workflow_failure(
                job,
                outbox,
                observation=observation,
                now=now,
                dispatcher_lease_token=dispatcher_lease_token,
                dispatcher_lease_epoch=dispatcher_lease_epoch,
            )
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            return result

    def claim_worker(self, request: LeaseClaimRequest, now: int, lease_seconds: int) -> JobRecord:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, request.job_id, request.generation)
            if outbox.status != "CONFIRMED":
                raise WorkflowConflict("The workflow dispatch has not been confirmed.")
            claim_key = _key(request.owner_sub, request.request_id)
            existed = _map(state, "claimRequests").get(claim_key) is not None
            grant = self._claim_grant(
                state, request, now, job.worker_token, job.worker_epoch, job.lease_expires_at
            )
            claimed = transition_claim_worker(
                job, grant=grant, now=now, lease_seconds=lease_seconds
            )
            self._store_job(state, claimed)
            if not existed:
                raw_claim = _map(state, "claimRequests")[claim_key]
                _object(raw_claim)["expiresAt"] = claimed.lease_expires_at
            return claimed

    def heartbeat_worker(
        self, job_id: str, worker_token: str, worker_epoch: int, now: int, lease_until: int
    ) -> JobRecord:
        with self._transaction() as state:
            raw = _map(state, "jobs").get(job_id)
            if raw is None:
                raise WorkflowConflict("The job is unavailable.")
            job = _dataclass_from_json(JobRecord, raw)
            updated = transition_heartbeat_worker(
                job,
                worker_token=worker_token,
                worker_epoch=worker_epoch,
                now=now,
                lease_until=lease_until,
            )
            self._store_job(state, updated)
            if updated.worker_claim_request_id is not None:
                claim_key = _key(updated.owner_sub, updated.worker_claim_request_id)
                claim = _map(state, "claimRequests").get(claim_key)
                if claim is not None:
                    claim_row = _object(claim)
                    if (
                        claim_row["token"] == updated.worker_token
                        and claim_row["epoch"] == updated.worker_epoch
                    ):
                        claim_row["expiresAt"] = updated.lease_expires_at
            return updated

    def recover_job_deadline(self, job_id: str, now: int) -> JobOutboxTransition:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, job_id)
            result = transition_recover_job_deadline(job, outbox, now=now)
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            return result

    def publish_result(
        self,
        job_id: str,
        worker_token: str,
        worker_epoch: int,
        outcome: JobOutcome,
        result_id: str,
        result: dict[str, object],
        result_digest: str,
        verification_id: str | None,
        now: int,
    ) -> JobRecord:
        # The immutable object is written and checked before the metadata
        # transaction. A failed conditional publish leaves an unreferenced object.
        pre_state = self._read_state()
        raw_job = _map(pre_state, "jobs").get(job_id)
        if raw_job is None:
            raise WorkflowConflict("The job is unavailable.")
        pre_job = _dataclass_from_json(JobRecord, raw_job)
        pointer = self._snapshot(pre_job.event_id, {"outcome": outcome, "result": result})
        with self._transaction() as state:
            job, _outbox = self._owned_pair(state, job_id)
            event = self._event_row(state, job.event_id)
            if event is None:
                raise WorkflowConflict("The event is unavailable.")
            verification: VerificationRecord | None = None
            if verification_id is not None:
                raw_verification = _map(state, "verifications").get(verification_id)
                if raw_verification is None:
                    raise WorkflowConflict("A persisted result verification is required.")
                verification = _dataclass_from_json(VerificationRecord, raw_verification)
            if digest_result(result) != result_digest.lower():
                raise WorkflowConflict("The canonical result digest does not match.")
            updated = transition_publish_result(
                job,
                worker_token=worker_token,
                worker_epoch=worker_epoch,
                outcome=outcome,
                result_id=result_id,
                result=result,
                result_digest=result_digest,
                now=now,
                current_revision=cast(int, event["revision"]),
                current_accepted_plan_id=cast(str | None, event["acceptedPlanId"]),
                verification_record=verification,
            )
            self._store_job(state, updated)
            if updated.result_id == result_id and updated.status in {"SUCCEEDED", "INFEASIBLE"}:
                _map(state, "resultSnapshots")[job_id] = _pointer_json(pointer)
            if updated.status == "SUCCEEDED" and updated.result_id == result_id:
                raw_solution = result.get("solution") if job.operation == "repair" else result
                if not isinstance(raw_solution, dict):
                    raise WorkflowConflict("A successful result must contain a solver solution.")
                solver_status = raw_solution.get("status")
                if solver_status not in {"optimal", "feasible"}:
                    raise WorkflowConflict("A successful result must be feasible and verified.")
                if job.operation == "repair":
                    candidate_problem = result.get("problem")
                    if not isinstance(candidate_problem, dict):
                        raise WorkflowConflict(
                            "A repair result must contain its candidate problem."
                        )
                else:
                    revision_row = _map(state, "revisions").get(
                        _key(job.event_id, str(job.source_revision))
                    )
                    if revision_row is None:
                        raise WorkflowConflict("The job source revision is unavailable.")
                    candidate_problem = self._read_snapshot(_object(revision_row)["snapshot"])
                candidate_plan_pointer = self._snapshot(
                    job.event_id,
                    {"problem": candidate_problem, "solution": raw_solution},
                )
                plan_key = _key(job.event_id, result_id)
                existing_plan = _map(state, "workflowPlans").get(plan_key)
                if existing_plan is not None:
                    prior_plan = _dataclass_from_json(PlanSnapshotRecord, existing_plan)
                    if prior_plan.result_digest != result_digest.lower():
                        raise WorkflowConflict("A different result already uses this plan ID.")
                    version = prior_plan.version
                    plan_created_at = prior_plan.created_at
                else:
                    version = (
                        max((plan.version for plan in self.list_plans(job.event_id)), default=0) + 1
                    )
                    plan_created_at = now
                plan_result_digest = result_digest.lower()
                row = PlanSnapshotRecord(
                    plan_id=result_id,
                    event_id=job.event_id,
                    version=version,
                    operation=job.operation,
                    source_revision=job.source_revision,
                    status=cast(str, solver_status),
                    verified=True,
                    result_digest=plan_result_digest,
                    result_reference=pointer.key,
                    created_at=plan_created_at,
                )
                _map(state, "workflowPlans")[plan_key] = _record_json(row)
                plan_records = _map(state, "plans")
                existing_plan_record = plan_records.get(plan_key)
                plan_metadata = {
                    "eventId": job.event_id,
                    "planId": result_id,
                    "version": version,
                    "status": cast(str, solver_status),
                    "accepted": False,
                    "sourceRevision": job.source_revision,
                    "snapshot": _pointer_json(candidate_plan_pointer),
                    "createdAt": plan_created_at,
                }
                if existing_plan_record is not None:
                    existing_metadata = _object(existing_plan_record)
                    if any(
                        existing_metadata.get(key) != value
                        for key, value in plan_metadata.items()
                        if key != "accepted"
                    ):
                        raise WorkflowConflict("A different plan already uses this result ID.")
                else:
                    plan_records[plan_key] = plan_metadata
                if job.operation == "repair":
                    repairs = _map(state, "repairs")
                    existing_repair = next(
                        (
                            _dataclass_from_json(RepairRecord, raw)
                            for raw in repairs.values()
                            if _object(raw).get("job_id") == job.job_id
                        ),
                        None,
                    )
                    if existing_repair is None:
                        repair_id = uuid.uuid4().hex
                        repairs[_key(job.event_id, repair_id)] = _record_json(
                            RepairRecord(
                                repair_id=repair_id,
                                event_id=job.event_id,
                                base_plan_id=job.base_plan_id,
                                resulting_plan_id=result_id,
                                source_revision=job.source_revision,
                                decision="PENDING",
                                job_id=job.job_id,
                                created_at=now,
                                result=result,
                            )
                        )
                    elif existing_repair.resulting_plan_id != result_id:
                        raise WorkflowConflict("The job already has a different repair proposal.")
            return updated

    def fail_worker(
        self,
        job_id: str,
        worker_token: str,
        worker_epoch: int,
        now: int,
        error_code: str,
        retryable: bool,
        retry_policy: RetryPolicy,
    ) -> JobRecord:
        with self._transaction() as state:
            job, old_outbox = self._owned_pair(state, job_id)
            updated = transition_fail_worker(
                job,
                worker_token=worker_token,
                worker_epoch=worker_epoch,
                now=now,
                error_code=error_code,
                retryable=retryable,
                max_attempts=retry_policy.max_attempts,
                base_delay_seconds=retry_policy.base_delay_seconds,
                max_delay_seconds=retry_policy.max_delay_seconds,
            )
            self._store_job(state, updated)
            if updated.dispatch_generation != job.dispatch_generation:
                closed = replace(
                    old_outbox,
                    status="DEAD",
                    lease_token=None,
                    lease_expires_at=None,
                    last_error_code=error_code,
                )
                self._store_outbox(state, closed)
                self._store_outbox(state, new_dispatch_outbox(updated, now=now))
            elif updated.status == "FAILED" and old_outbox.status != "CONFIRMED":
                self._store_outbox(
                    state,
                    replace(
                        old_outbox,
                        status="DEAD",
                        lease_token=None,
                        lease_expires_at=None,
                        last_error_code=error_code,
                    ),
                )
            return updated

    def cancel_job(self, job_id: str, owner_sub: str, now: int) -> JobOutboxTransition:
        with self._transaction() as state:
            job, outbox = self._owned_pair(state, job_id)
            if job.owner_sub != owner_sub:
                raise WorkflowConflict("The job is unavailable.")
            if now >= job.execution_deadline_at:
                result = transition_recover_job_deadline(job, outbox, now=now)
            else:
                result = transition_cancel_job(job, outbox)
            self._store_job(state, result.job)
            self._store_outbox(state, result.outbox)
            return result

    def recover_expired_worker(
        self,
        job_id: str,
        worker_token: str,
        worker_epoch: int,
        now: int,
        retry_policy: RetryPolicy,
    ) -> JobRecord:
        with self._transaction() as state:
            job, old_outbox = self._owned_pair(state, job_id)
            updated = transition_recover_expired_worker(
                job,
                worker_token=worker_token,
                worker_epoch=worker_epoch,
                now=now,
                max_attempts=retry_policy.max_attempts,
                base_delay_seconds=retry_policy.base_delay_seconds,
                max_delay_seconds=retry_policy.max_delay_seconds,
            )
            self._store_job(state, updated)
            if updated.dispatch_generation != job.dispatch_generation:
                closed = replace(
                    old_outbox,
                    status="DEAD",
                    lease_token=None,
                    lease_expires_at=None,
                    last_error_code=updated.error_code,
                )
                self._store_outbox(state, closed)
                self._store_outbox(state, new_dispatch_outbox(updated, now=now))
            elif updated.status == "FAILED":
                closed = replace(
                    old_outbox,
                    status="DEAD",
                    lease_token=None,
                    lease_expires_at=None,
                    last_error_code=updated.error_code,
                )
                if old_outbox.status != "CONFIRMED":
                    self._store_outbox(state, closed)
            return updated

    def workflow_plan(self, event_id: str, plan_id: str) -> PlanSnapshotRecord | None:
        state = self._read_state()
        raw = _map(state, "workflowPlans").get(_key(event_id, plan_id))
        return None if raw is None else _dataclass_from_json(PlanSnapshotRecord, raw)

    def orphan_snapshot_keys(self, *, older_than_epoch_seconds: float) -> list[str]:
        state = self._read_state()
        referenced: set[str] = set()
        for collection_name in ("events", "revisions", "plans", "jobInputs"):
            for raw in _map(state, collection_name).values():
                record = _object(raw)
                pointer_value = record.get("snapshot")
                if isinstance(pointer_value, dict):
                    pointer = _pointer_from_json(pointer_value)
                    referenced.add(pointer.key)
        for raw in _map(state, "workflowPlans").values():
            record = _object(raw)
            reference = record.get("result_reference")
            if isinstance(reference, str):
                referenced.add(reference)
        return self.snapshot_store.orphan_candidates(
            referenced, older_than_epoch_seconds=older_than_epoch_seconds
        )

    def event_head(self, event_id: str) -> EventHeadRecord | None:
        state = self._read_state()
        row = self._event_row(state, event_id)
        if row is None:
            return None
        return EventHeadRecord(
            event_id=event_id,
            owner_sub=cast(str, row["ownerSub"]),
            name=cast(str, row["name"]),
            event_date=cast(str | None, row["eventDate"]),
            current_revision=cast(int, row["revision"]),
            accepted_plan_id=cast(str | None, row["acceptedPlanId"]),
            accepted_plan_version=cast(int | None, row["acceptedPlanVersion"]),
            created_at=cast(int, row["createdAt"]),
            updated_at=cast(int, row["updatedAt"]),
        )

    def event_revision(self, event_id: str, revision: int) -> EventRevisionRecord | None:
        state = self._read_state()
        raw = _map(state, "revisions").get(_key(event_id, str(revision)))
        if raw is None:
            return None
        row = _object(raw)
        pointer = _pointer_from_json(row["snapshot"])
        return EventRevisionRecord(
            event_id=event_id,
            revision=revision,
            parent_revision=cast(int | None, row["parentRevision"]),
            created_by=cast(str, row["createdBy"]),
            created_at=cast(int, row["createdAt"]),
            problem=self._read_snapshot(_pointer_json(pointer)),
            snapshot_key=pointer.key,
            sha256=pointer.sha256,
        )

    def get_owned_revision(
        self, event_id: str, owner_sub: str, revision: int
    ) -> EventRevisionRecord | None:
        event = self.get_owned_event(event_id, owner_sub)
        if event is None:
            return None
        return self.event_revision(event_id, revision)
