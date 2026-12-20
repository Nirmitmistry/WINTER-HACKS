"""Cloud application service tests using an atomic in-memory repository double."""

from __future__ import annotations

import hashlib
import json
import logging
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from threading import Barrier, Lock

import pytest

from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.cpsat import solve
from seating.io import load_problem, problem_to_dict, solution_to_dict
from service import (
    CloudApplicationService,
    EventNotFoundError,
    EventRecord,
    IdempotencyConflictError,
    InvalidOperationError,
    JobRecord,
    PlanRecord,
    RepairRecord,
    RepositoryConflict,
    RepositoryError,
    RepositoryFailureError,
    RepositoryNotFound,
    RepositoryRevisionConflict,
    RevisionConflictError,
    UnauthenticatedError,
    ValidationFailure,
    safe_service_log_fields,
    service_error_payload,
)
from workflow import (
    MAX_JOB_EXECUTION_DURATION_SECONDS,
    DispatchOutboxRecord,
    IdempotencyRecord,
    JobInputRecord,
    execution_deadline_for_job,
    new_dispatch_outbox,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
class _FakeVerifier:
    def __init__(self, subject: str):
        self._subject = subject

    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        if credential == f"valid:{self._subject}":
            return VerifiedClaims(self._subject, "test-issuer")
        return None


OWNER_A = TrustedIdentityBoundary(_FakeVerifier("owner-a")).authenticate("valid:owner-a")
OWNER_B = TrustedIdentityBoundary(_FakeVerifier("owner-b")).authenticate("valid:owner-b")


class MemoryRepositories:
    """Small test adapter with atomic revision writes and idempotency reservation."""

    def __init__(self) -> None:
        self.events: dict[str, EventRecord] = {}
        self.plans: dict[tuple[str, str], PlanRecord] = {}
        self.repairs: dict[tuple[str, str], RepairRecord] = {}
        self.jobs: dict[tuple[str, str, str, str], JobRecord] = {}
        self.job_requests: dict[tuple[str, str, str, str], dict[str, object]] = {}
        self.idempotency_records: dict[tuple[str, str, str, str], IdempotencyRecord] = {}
        self.dispatch_outbox: dict[tuple[str, int], DispatchOutboxRecord] = {}
        self.job_inputs: dict[tuple[str, str], JobInputRecord] = {}
        self.fail_job_creation_at: str | None = None
        self.lock = Lock()
        self.get_event_calls = 0
        self.update_calls = 0
        self.create_job_calls = 0
        self.fail_event_read = False
        self.force_update_conflict = False
        self.leak_event_read = False
        self.leak_event_list = False

    def get_owned_event(self, event_id: str, owner_sub: str) -> EventRecord | None:
        self.get_event_calls += 1
        if self.fail_event_read:
            raise RepositoryError("database detail must stay private")
        event = self.events.get(event_id)
        return (
            event
            if event is not None and (event.owner_sub == owner_sub or self.leak_event_read)
            else None
        )

    def list_owned_events(self, owner_sub: str) -> list[EventRecord]:
        if self.leak_event_list:
            return list(self.events.values())
        return [event for event in self.events.values() if event.owner_sub == owner_sub]

    def create_event(self, event: EventRecord) -> EventRecord:
        with self.lock:
            if event.event_id in self.events:
                raise RepositoryConflict()
            self.events[event.event_id] = event
            return event

    def update_event(
        self,
        event_id: str,
        owner_sub: str,
        expected_revision: int,
        name: str,
        event_date: str | None,
        problem: dict[str, object],
    ) -> EventRecord:
        self.update_calls += 1
        with self.lock:
            event = self.events.get(event_id)
            if event is None or event.owner_sub != owner_sub:
                raise RepositoryNotFound()
            if self.force_update_conflict or event.revision != expected_revision:
                raise RepositoryConflict()
            updated = replace(
                event,
                name=name,
                event_date=event_date,
                revision=event.revision + 1,
                problem=problem,
            )
            self.events[event_id] = updated
            for key, stored in list(self.plans.items()):
                if key[0] == event_id and stored.accepted:
                    self.plans[key] = replace(stored, accepted=False)
            return updated

    def get_plan(self, event_id: str, plan_id: str) -> PlanRecord | None:
        return self.plans.get((event_id, plan_id))

    def list_plans(self, event_id: str) -> list[PlanRecord]:
        return [plan for (stored_event, _), plan in self.plans.items() if stored_event == event_id]

    def get_accepted_plan(self, event_id: str) -> PlanRecord | None:
        return next(
            (
                plan
                for (stored_event, _), plan in self.plans.items()
                if stored_event == event_id and plan.accepted
            ),
            None,
        )

    def accept_plan(
        self, event_id: str, owner_sub: str, plan_id: str, expected_revision: int
    ) -> PlanRecord:
        with self.lock:
            event = self.events.get(event_id)
            plan = self.plans.get((event_id, plan_id))
            if event is None or event.owner_sub != owner_sub or plan is None:
                raise RepositoryNotFound()
            if event.revision != expected_revision or plan.source_revision != expected_revision:
                raise RepositoryConflict()
            current = self.get_accepted_plan(event_id)
            if (
                current is not None
                and current.plan_id != plan_id
                and plan.version < current.version
            ):
                raise RepositoryConflict()
            for key, stored in list(self.plans.items()):
                if key[0] == event_id and stored.accepted:
                    self.plans[key] = replace(stored, accepted=False)
            accepted = replace(plan, accepted=True)
            self.plans[(event_id, plan_id)] = accepted
            return accepted

    def get_repair(self, event_id: str, repair_id: str) -> RepairRecord | None:
        return self.repairs.get((event_id, repair_id))

    def list_repairs(self, event_id: str) -> list[RepairRecord]:
        return [
            repair for (stored_event, _), repair in self.repairs.items() if stored_event == event_id
        ]

    def accept_repair(
        self, event_id: str, owner_sub: str, repair_id: str, expected_revision: int
    ) -> RepairRecord:
        with self.lock:
            repair = self.repairs.get((event_id, repair_id))
            event = self.events.get(event_id)
            accepted = self.get_accepted_plan(event_id)
            candidate = (
                self.plans.get((event_id, repair.resulting_plan_id or "")) if repair else None
            )
            base = self.plans.get((event_id, repair.base_plan_id or "")) if repair else None
            if (
                repair is None
                or event is None
                or event.owner_sub != owner_sub
                or repair.source_revision != expected_revision
                or event.revision != expected_revision
                or accepted is None
                or accepted.plan_id != repair.base_plan_id
                or base is None
                or not base.accepted
                or base.problem != event.problem
                or base.source_revision != expected_revision
                or repair.decision != "PENDING"
                or candidate is None
                or candidate.source_revision != expected_revision
            ):
                raise RepositoryConflict()
            for key, stored in list(self.plans.items()):
                if key[0] == event_id and stored.accepted:
                    self.plans[key] = replace(stored, accepted=False)
            self.plans[(event_id, candidate.plan_id)] = replace(candidate, accepted=True)
            self.events[event_id] = replace(
                event, revision=event.revision + 1, problem=candidate.problem
            )
            updated = replace(repair, decision="ACCEPTED")
            self.repairs[(event_id, repair_id)] = updated
            return updated

    def reject_repair(self, event_id: str, owner_sub: str, repair_id: str) -> RepairRecord:
        with self.lock:
            repair = self.repairs.get((event_id, repair_id))
            event = self.events.get(event_id)
            if repair is None or event is None or event.owner_sub != owner_sub:
                raise RepositoryNotFound()
            if repair.decision != "PENDING":
                raise RepositoryConflict()
            updated = replace(repair, decision="REJECTED")
            self.repairs[(event_id, repair_id)] = updated
            return updated

    def create_or_get_job(
        self,
        *,
        owner_sub: str,
        event_id: str,
        operation: str,
        key: str,
        request_hash: str,
        expected_revision: int,
        source_revision: int,
        base_plan_id: str | None,
        canonical_request: str,
        request: dict[str, object],
    ) -> JobRecord:
        scoped_key = owner_sub, event_id, operation, key
        self.create_job_calls += 1
        with self.lock:
            existing = self.jobs.get(scoped_key)
            if existing is not None:
                if existing.request_hash != request_hash:
                    raise RepositoryConflict()
                return existing
            event = self.events.get(event_id)
            if event is None or event.owner_sub != owner_sub or event.revision != expected_revision:
                raise RepositoryRevisionConflict()
            if operation == "repair":
                base_plan = self.plans.get((event_id, str(request.get("basePlanId"))))
                accepted = self.get_accepted_plan(event_id)
                if (
                    base_plan is None
                    or not base_plan.accepted
                    or accepted is None
                    or accepted.plan_id != base_plan.plan_id
                    or base_plan.problem != event.problem
                ):
                    raise RepositoryRevisionConflict()
            job = JobRecord(
                job_id=f"job-{len(self.jobs) + 1}",
                event_id=event_id,
                owner_sub=owner_sub,
                operation=operation,
                status="QUEUED",
                source_revision=source_revision,
                request_hash=request_hash,
                created_at=100,
                input_id=f"input-{len(self.jobs) + 1}",
                execution_deadline_at=execution_deadline_for_job(100),
                base_plan_id=base_plan_id,
            )
            if self.fail_job_creation_at == "job":
                raise RepositoryError("injected failure after job")
            staged_idempotency = IdempotencyRecord(
                owner_sub=owner_sub,
                event_id=event_id,
                operation=operation,  # type: ignore[arg-type]
                key_digest=hashlib.sha256(key.encode("utf-8")).hexdigest(),
                request_digest=request_hash,
                job_id=job.job_id,
                expires_at=10_000,
            )
            if self.fail_job_creation_at == "idempotency":
                raise RepositoryError("injected failure after idempotency")
            staged_input = JobInputRecord(
                input_id=job.input_id,
                job_id=job.job_id,
                event_id=event_id,
                owner_sub=owner_sub,
                operation=operation,  # type: ignore[arg-type]
                source_revision=source_revision,
                base_plan_id=base_plan_id,
                canonical_request=canonical_request,
                request_digest=request_hash,
            )
            if self.fail_job_creation_at == "input":
                raise RepositoryError("injected failure after input")
            outbox = new_dispatch_outbox(job, now=0)
            if self.fail_job_creation_at == "outbox":
                raise RepositoryError("injected failure after outbox")

            # Publish the staged rows together only after all construction succeeds.
            self.jobs[scoped_key] = job
            self.job_requests[scoped_key] = request
            self.idempotency_records[scoped_key] = staged_idempotency
            self.job_inputs[(event_id, job.job_id)] = staged_input
            self.dispatch_outbox[(job.job_id, outbox.generation)] = outbox
            return job

    def get_job(self, event_id: str, job_id: str) -> JobRecord | None:
        return next(
            (
                job
                for job in self.jobs.values()
                if job.event_id == event_id and job.job_id == job_id
            ),
            None,
        )

    def get_job_input(self, owner_sub: str, event_id: str, job_id: str) -> JobInputRecord | None:
        with self.lock:
            job = self.get_job(event_id, job_id)
            record = self.job_inputs.get((event_id, job_id))
            if (
                job is None
                or record is None
                or job.owner_sub != owner_sub
                or record.owner_sub != owner_sub
            ):
                return None
            return record


def setup() -> tuple[CloudApplicationService, MemoryRepositories, dict[str, object]]:
    problem = load_problem(FIXTURES / "tiny_feasible.json")
    raw_problem = problem_to_dict(problem)
    repositories = MemoryRepositories()
    service = CloudApplicationService(repositories, repositories, repositories, repositories)
    event = EventRecord("event-1", OWNER_A.subject, "Wedding", None, 1, raw_problem)
    repositories.events[event.event_id] = event
    return service, repositories, raw_problem


def add_accepted_plan(
    repositories: MemoryRepositories,
    event_id: str,
    raw_problem: dict[str, object],
    plan_id: str = "plan-1",
    source_revision: int = 1,
) -> PlanRecord:
    problem = load_problem(FIXTURES / "tiny_feasible.json")
    solution = solve(problem)
    plan = PlanRecord(
        plan_id=plan_id,
        event_id=event_id,
        version=1,
        status=solution.status,
        accepted=True,
        problem=raw_problem,
        solution=solution_to_dict(solution),
        source_revision=source_revision,
    )
    repositories.plans[(event_id, plan_id)] = plan
    return plan


def test_missing_or_invalid_identity_is_rejected_before_repository_access() -> None:
    service, repositories, _ = setup()
    with pytest.raises(UnauthenticatedError):
        service.get_event(None, "event-1")
    with pytest.raises(UnauthenticatedError):
        service.get_event("owner-a", "event-1")  # type: ignore[arg-type]
    with pytest.raises(UnauthenticatedError):
        service.get_event(object(), "event-1")  # type: ignore[arg-type]
    assert repositories.get_event_calls == 0


def test_owner_can_read_own_event() -> None:
    service, _, _ = setup()
    assert service.get_event(OWNER_A, "event-1").owner_sub == OWNER_A.subject


def test_verified_identity_from_boundary_is_used_for_service_authorization() -> None:
    service, _, _ = setup()

    class Verifier:
        def verify_credential(self, credential: str) -> VerifiedClaims | None:
            if credential == "valid-for-owner-a":
                return VerifiedClaims("owner-a", "test-issuer")
            return None

    caller = TrustedIdentityBoundary(Verifier()).authenticate("valid-for-owner-a")

    assert service.get_event(caller, "event-1").owner_sub == OWNER_A.subject


def test_other_owner_and_missing_event_have_identical_not_found_result() -> None:
    service, _, _ = setup()
    failures = []
    for event_id in ("event-1", "does-not-exist"):
        with pytest.raises(EventNotFoundError) as caught:
            service.get_event(OWNER_B, event_id)
        failures.append((caught.value.code, str(caught.value)))
    assert failures[0] == failures[1]


def test_service_rechecks_owner_if_event_adapter_returns_foreign_records() -> None:
    service, repositories, raw_problem = setup()
    repositories.events["event-2"] = EventRecord(
        "event-2", OWNER_B.subject, "Private", None, 1, raw_problem
    )
    repositories.leak_event_read = True
    repositories.leak_event_list = True
    with pytest.raises(EventNotFoundError):
        service.get_event(OWNER_A, "event-2")
    assert [event.event_id for event in service.list_events(OWNER_A)] == ["event-1"]


def test_cross_owner_update_is_not_disclosed_or_written() -> None:
    service, repositories, raw_problem = setup()
    with pytest.raises(EventNotFoundError):
        service.update_event(OWNER_B, "event-1", 1, "Changed", None, raw_problem)
    assert repositories.update_calls == 0
    assert repositories.events["event-1"].name == "Wedding"


def test_correct_revision_update_validates_and_advances_event() -> None:
    service, repositories, raw_problem = setup()
    updated = service.update_event(OWNER_A, "event-1", 1, "Updated", "2027-02-14", raw_problem)
    assert updated.revision == 2
    assert updated.name == "Updated"
    assert repositories.events["event-1"] == updated


def test_stale_and_racing_revisions_conflict_without_overwrite() -> None:
    service, repositories, raw_problem = setup()
    with pytest.raises(RevisionConflictError):
        service.update_event(OWNER_A, "event-1", 2, "Stale", None, raw_problem)
    repositories.force_update_conflict = True
    with pytest.raises(RevisionConflictError):
        service.update_event(OWNER_A, "event-1", 1, "Raced", None, raw_problem)
    assert repositories.events["event-1"].name == "Wedding"


def test_invalid_problem_is_rejected_before_persistence() -> None:
    service, repositories, raw_problem = setup()
    malformed = dict(raw_problem)
    malformed["guests"] = "not-a-list"
    with pytest.raises(ValidationFailure):
        service.update_event(OWNER_A, "event-1", 1, "Invalid", None, malformed)
    assert repositories.update_calls == 0
    assert repositories.events["event-1"].revision == 1


def test_cross_owner_plan_and_repair_access_are_not_disclosed() -> None:
    service, repositories, raw_problem = setup()
    add_accepted_plan(repositories, "event-1", raw_problem)
    repositories.repairs[("event-1", "repair-1")] = RepairRecord(
        "repair-1", "event-1", "plan-1", "candidate-1", 1, "PENDING"
    )
    for operation in (
        lambda: service.get_plan(OWNER_B, "event-1", "plan-1"),
        lambda: service.list_plans(OWNER_B, "event-1"),
        lambda: service.get_repair(OWNER_B, "event-1", "repair-1"),
        lambda: service.list_repairs(OWNER_B, "event-1"),
        lambda: service.accept_plan(OWNER_B, "event-1", "plan-1", 1),
        lambda: service.accept_repair(OWNER_B, "event-1", "repair-1", 1),
        lambda: service.reject_repair(OWNER_B, "event-1", "repair-1"),
    ):
        with pytest.raises(EventNotFoundError):
            operation()
    assert repositories.plans[("event-1", "plan-1")].accepted
    assert repositories.repairs[("event-1", "repair-1")].decision == "PENDING"


def test_forged_owner_in_event_body_cannot_override_verified_principal() -> None:
    service, repositories, raw_problem = setup()
    forged_request_problem = dict(raw_problem)
    forged_request_problem["ownerSub"] = OWNER_B.subject

    created = service.create_event(
        OWNER_A, "event-created-by-owner-a", "Private wedding", None, forged_request_problem
    )

    assert created.owner_sub == OWNER_A.subject
    assert repositories.events[created.event_id].owner_sub == OWNER_A.subject


def test_resource_ids_are_scoped_to_the_owned_event() -> None:
    service, repositories, raw_problem = setup()
    repositories.events["event-2"] = EventRecord(
        "event-2", OWNER_B.subject, "Other wedding", None, 1, raw_problem
    )
    other_plan = add_accepted_plan(repositories, "event-2", raw_problem, "plan-other")
    repositories.repairs[("event-2", "repair-other")] = RepairRecord(
        "repair-other", "event-2", other_plan.plan_id, "candidate-other", 1, "PENDING"
    )

    operations = (
        lambda: service.get_plan(OWNER_A, "event-1", other_plan.plan_id),
        lambda: service.get_repair(OWNER_A, "event-1", "repair-other"),
        lambda: service.get_job(OWNER_A, "event-1", "job-other"),
    )
    for operation in operations:
        with pytest.raises(EventNotFoundError):
            operation()


def test_current_verified_plan_can_be_accepted() -> None:
    service, repositories, raw_problem = setup()
    plan = add_accepted_plan(repositories, "event-1", raw_problem)
    repositories.plans[("event-1", plan.plan_id)] = replace(plan, accepted=False)

    accepted = service.accept_plan(OWNER_A, "event-1", plan.plan_id, 1)

    assert accepted.accepted
    assert repositories.get_accepted_plan("event-1") == accepted


def test_metadata_revision_invalidates_old_plan_and_accepts_current_revision_plan() -> None:
    service, repositories, raw_problem = setup()
    old_plan = add_accepted_plan(repositories, "event-1", raw_problem)
    updated = service.update_event(OWNER_A, "event-1", 1, "Renamed", None, raw_problem)
    assert updated.revision == 2
    assert not repositories.plans[("event-1", old_plan.plan_id)].accepted

    with pytest.raises(RevisionConflictError):
        service.accept_plan(OWNER_A, "event-1", old_plan.plan_id, 2)
    assert repositories.get_accepted_plan("event-1") is None

    current_plan = add_accepted_plan(
        repositories, "event-1", raw_problem, "plan-rev-2", source_revision=2
    )
    repositories.plans[("event-1", current_plan.plan_id)] = replace(current_plan, accepted=False)
    accepted = service.accept_plan(OWNER_A, "event-1", current_plan.plan_id, 2)
    assert accepted.accepted
    assert service.accept_plan(OWNER_A, "event-1", current_plan.plan_id, 2) == accepted


def test_older_plan_cannot_replace_newer_plan_version() -> None:
    service, repositories, raw_problem = setup()
    first = add_accepted_plan(repositories, "event-1", raw_problem, "plan-v1")
    second = replace(first, plan_id="plan-v2", version=2, accepted=False)
    repositories.plans[("event-1", second.plan_id)] = second
    service.accept_plan(OWNER_A, "event-1", second.plan_id, 1)

    with pytest.raises(RevisionConflictError):
        service.accept_plan(OWNER_A, "event-1", first.plan_id, 1)
    assert repositories.get_accepted_plan("event-1").plan_id == "plan-v2"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "delta",
    [
        {"kind": "cancel", "payload": {}, "receivedAt": "now"},
        {"kind": "cancel", "payload": {"householdId": "missing"}, "receivedAt": "now"},
        {"kind": "resize", "payload": {"householdId": "H1", "newSize": -1}, "receivedAt": "now"},
        {"kind": "add_household", "payload": {"household": {"id": "new"}}, "receivedAt": "now"},
        {"kind": "unsupported", "payload": {}, "receivedAt": "now"},
    ],
)
def test_invalid_repair_delta_never_reserves_or_creates_job(
    delta: dict[str, object],
) -> None:
    service, repositories, raw_problem = setup()
    add_accepted_plan(repositories, "event-1", raw_problem)

    with pytest.raises(ValidationFailure):
        service.create_repair_job(OWNER_A, "event-1", 1, "never-reserved", "plan-1", delta)

    assert repositories.create_job_calls == 0
    assert repositories.jobs == {}


def test_plan_and_repair_repository_ids_must_match_requested_ids() -> None:
    service, repositories, raw_problem = setup()
    plan = add_accepted_plan(repositories, "event-1", raw_problem)
    repositories.plans[("event-1", "requested-plan")] = replace(
        plan, plan_id="different-plan", accepted=False
    )
    with pytest.raises(RepositoryFailureError):
        service.get_plan(OWNER_A, "event-1", "requested-plan")

    repair = RepairRecord("different-repair", "event-1", "plan-1", "candidate", 1, "PENDING")
    repositories.repairs[("event-1", "requested-repair")] = repair
    with pytest.raises(RepositoryFailureError):
        service.get_repair(OWNER_A, "event-1", "requested-repair")


def test_public_error_and_supported_logging_hide_repository_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service, repositories, _ = setup()
    repositories.fail_event_read = True
    repositories.get_owned_event = lambda *_args: (_ for _ in ()).throw(
        RepositoryError("Guest Alice Example; SELECT * FROM guests")
    )

    with pytest.raises(RepositoryFailureError) as caught:
        service.get_event(OWNER_A, "event-1")

    serialized = str(service_error_payload(caught.value))
    serialized_direct = str(
        service_error_payload(RepositoryFailureError("Guest Alice Example; SELECT * FROM guests"))
    )
    log_fields = safe_service_log_fields(caught.value)
    logging.getLogger("service-test").error("service failure %s", log_fields)
    trace = "".join(traceback.format_exception(caught.value))
    assert "Guest Alice Example" not in serialized + serialized_direct + str(log_fields) + trace
    assert "SELECT * FROM guests" not in serialized + serialized_direct + str(log_fields) + trace
    assert caught.value.diagnostic_category == "RepositoryError"
    assert "Guest Alice Example" not in caplog.text
    assert "SELECT * FROM guests" not in caplog.text


def test_repair_acceptance_is_atomic_under_accept_reject_race() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    candidate = replace(base, plan_id="candidate", accepted=False, version=2)
    repositories.plans[("event-1", candidate.plan_id)] = candidate
    repositories.repairs[("event-1", "repair-race")] = RepairRecord(
        "repair-race", "event-1", base.plan_id, candidate.plan_id, 1, "PENDING"
    )
    start = Barrier(2)

    def accept() -> str:
        start.wait()
        try:
            return service.accept_repair(OWNER_A, "event-1", "repair-race", 1).decision
        except (RevisionConflictError, InvalidOperationError):
            return "CONFLICT"

    def reject() -> str:
        start.wait()
        try:
            return service.reject_repair(OWNER_A, "event-1", "repair-race").decision
        except InvalidOperationError:
            return "CONFLICT"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda fn: fn(), (accept, reject)))
    assert sorted(results) == ["ACCEPTED", "CONFLICT"] or sorted(results) == [
        "CONFLICT",
        "REJECTED",
    ]
    repair = repositories.repairs[("event-1", "repair-race")]
    assert repair.decision in {"ACCEPTED", "REJECTED"}
    if repair.decision == "REJECTED":
        assert repositories.events["event-1"].revision == 1
        assert repositories.get_accepted_plan("event-1").plan_id == base.plan_id  # type: ignore[union-attr]


def test_competing_repair_acceptances_publish_only_one_revision() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    for index in (1, 2):
        candidate_id = f"candidate-{index}"
        repositories.plans[("event-1", candidate_id)] = replace(
            base, plan_id=candidate_id, version=index + 1, accepted=False
        )
        repositories.repairs[("event-1", f"repair-{index}")] = RepairRecord(
            f"repair-{index}", "event-1", base.plan_id, candidate_id, 1, "PENDING"
        )
    start = Barrier(2)

    def accept(repair_id: str) -> str:
        start.wait()
        try:
            return service.accept_repair(OWNER_A, "event-1", repair_id, 1).decision
        except RevisionConflictError:
            return "CONFLICT"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(accept, ("repair-1", "repair-2")))
    assert sorted(results) == ["ACCEPTED", "CONFLICT"]
    assert repositories.events["event-1"].revision == 2
    assert (
        sum(p.accepted for (event_id, _), p in repositories.plans.items() if event_id == "event-1")
        == 1
    )


def test_failed_repair_transaction_leaves_event_plan_and_decision_unchanged() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    repositories.repairs[("event-1", "repair-bad")] = RepairRecord(
        "repair-bad", "event-1", base.plan_id, "missing-candidate", 1, "PENDING"
    )
    before_event = repositories.events["event-1"]
    before_plans = repositories.plans.copy()
    before_repair = repositories.repairs[("event-1", "repair-bad")]
    with pytest.raises(EventNotFoundError):
        service.accept_repair(OWNER_A, "event-1", "repair-bad", 1)
    assert repositories.events["event-1"] == before_event
    assert repositories.plans == before_plans
    assert repositories.repairs[("event-1", "repair-bad")] == before_repair


def test_repair_proposal_is_stale_after_another_plan_becomes_current() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    candidate = replace(base, plan_id="repair-candidate", version=2, accepted=False)
    repositories.plans[("event-1", candidate.plan_id)] = candidate
    repositories.repairs[("event-1", "repair-stale-base")] = RepairRecord(
        "repair-stale-base", "event-1", base.plan_id, candidate.plan_id, 1, "PENDING"
    )
    newer_plan = replace(base, plan_id="newer-plan", version=2, accepted=False)
    repositories.plans[("event-1", newer_plan.plan_id)] = newer_plan
    service.accept_plan(OWNER_A, "event-1", newer_plan.plan_id, 1)
    before_event = repositories.events["event-1"]

    with pytest.raises(RevisionConflictError):
        service.accept_repair(OWNER_A, "event-1", "repair-stale-base", 1)

    assert repositories.events["event-1"] == before_event
    assert repositories.get_accepted_plan("event-1").plan_id == "newer-plan"  # type: ignore[union-attr]
    assert repositories.repairs[("event-1", "repair-stale-base")].decision == "PENDING"


def test_current_repair_base_is_queued_and_explicitly_accepted() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    result_plan = PlanRecord(
        "plan-result", "event-1", 2, base.status, False, raw_problem, base.solution, 1
    )
    repositories.plans[("event-1", result_plan.plan_id)] = result_plan
    repositories.repairs[("event-1", "repair-1")] = RepairRecord(
        "repair-1", "event-1", base.plan_id, result_plan.plan_id, 1, "PENDING"
    )

    queued = service.create_repair_job(
        OWNER_A,
        "event-1",
        1,
        "repair-key",
        base.plan_id,
        {"kind": "cancel", "payload": {"householdId": "H1"}, "receivedAt": "now"},
    )
    accepted = service.accept_repair(OWNER_A, "event-1", "repair-1", 1)

    assert queued.operation == "repair"
    assert accepted.decision == "ACCEPTED"
    assert repositories.events["event-1"].revision == 2
    assert repositories.events["event-1"].problem == raw_problem
    assert repositories.get_accepted_plan("event-1").plan_id == result_plan.plan_id  # type: ignore[union-attr]


def test_job_idempotency_returns_existing_job_for_same_key_and_payload() -> None:
    service, repositories, _ = setup()
    first = service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    retry = service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    assert retry == first
    assert len(repositories.jobs) == 1
    assert len(repositories.idempotency_records) == 1
    assert len(repositories.dispatch_outbox) == 1
    assert len(repositories.job_inputs) == 1
    assert first.input_id == "input-1"


def test_idempotent_retry_returns_existing_job_after_event_revision_advances() -> None:
    service, _, raw_problem = setup()
    first = service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    assert first.execution_deadline_at == first.created_at + MAX_JOB_EXECUTION_DURATION_SECONDS
    service.update_event(OWNER_A, "event-1", 1, "New name", None, raw_problem)
    retry = service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    assert retry == first
    assert retry.execution_deadline_at == first.execution_deadline_at


def test_stale_revision_cannot_create_a_new_job() -> None:
    service, repositories, _ = setup()
    repositories.events["event-1"] = replace(repositories.events["event-1"], revision=2)
    with pytest.raises(RevisionConflictError):
        service.create_solve_job(OWNER_A, "event-1", 1, "new-key", "balanced")
    assert repositories.jobs == {}


def test_idempotency_key_with_different_payload_conflicts() -> None:
    service, repositories, _ = setup()
    service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    with pytest.raises(IdempotencyConflictError):
        service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "warmth_first")
    assert len(repositories.jobs) == 1


@pytest.mark.parametrize("failure_stage", ["job", "idempotency", "input", "outbox"])
def test_job_creation_failure_leaves_no_partial_records(failure_stage: str) -> None:
    service, repositories, _ = setup()
    repositories.fail_job_creation_at = failure_stage
    with pytest.raises(RepositoryFailureError):
        service.create_solve_job(OWNER_A, "event-1", 1, "atomic-key", "balanced")
    assert repositories.jobs == {}
    assert repositories.job_requests == {}
    assert repositories.idempotency_records == {}
    assert repositories.job_inputs == {}
    assert repositories.dispatch_outbox == {}


def test_repair_job_input_is_immutable_owner_scoped_and_idempotent() -> None:
    service, repositories, raw_problem = setup()
    base = add_accepted_plan(repositories, "event-1", raw_problem)
    late_guest = {
        "id": "G-LATE",
        "name": "Late RSVP Guest",
        "householdId": "H1",
        "needs": [],
    }
    delta = {
        "kind": "resize",
        "payload": {"householdId": "H1", "addGuests": [late_guest]},
        "receivedAt": "2026-02-01T10:00:00Z",
    }

    first = service.create_repair_job(OWNER_A, "event-1", 1, "late-key", base.plan_id, delta)
    stored_input = service.get_job_input(OWNER_A, "event-1", first.job_id)
    decoded = json.loads(stored_input.canonical_request)
    assert decoded["sourceRevision"] == 1
    assert decoded["request"]["basePlanId"] == base.plan_id
    assert decoded["request"]["delta"]["payload"]["addGuests"][0]["name"] == "Late RSVP Guest"
    assert stored_input.input_id == first.input_id
    with pytest.raises(FrozenInstanceError):
        stored_input.canonical_request = "{}"  # type: ignore[misc]

    retry = service.create_repair_job(OWNER_A, "event-1", 1, "late-key", base.plan_id, delta)
    assert retry == first
    assert service.get_job_input(OWNER_A, "event-1", retry.job_id) == stored_input
    assert len(repositories.job_inputs) == 1
    with pytest.raises(EventNotFoundError):
        service.get_job_input(OWNER_B, "event-1", first.job_id)

    changed_delta = {
        **delta,
        "payload": {"householdId": "H1", "addGuests": [{**late_guest, "name": "Changed Name"}]},
    }
    with pytest.raises(IdempotencyConflictError):
        service.create_repair_job(OWNER_A, "event-1", 1, "late-key", base.plan_id, changed_delta)
    assert len(repositories.job_inputs) == 1


def test_repair_idempotency_returns_original_input_after_revision_and_plan_advance() -> None:
    service, repositories, raw_problem = setup()
    base_plan = add_accepted_plan(repositories, "event-1", raw_problem)
    delta = {
        "kind": "cancel",
        "payload": {"householdId": "H1"},
        "receivedAt": "2026-02-01T10:00:00Z",
    }

    original_job = service.create_repair_job(
        OWNER_A, "event-1", 1, "stable-repair-key", base_plan.plan_id, delta
    )
    original_input = service.get_job_input(OWNER_A, "event-1", original_job.job_id)

    revised_problem = dict(raw_problem)
    guest_rows = raw_problem["guests"]
    assert isinstance(guest_rows, list)
    revised_problem["guests"] = [
        {**guest, "name": "Updated Guest"} if isinstance(guest, dict) else guest
        for guest in guest_rows
    ]
    service.update_event(OWNER_A, "event-1", 1, "Updated wedding", None, revised_problem)
    current_plan = add_accepted_plan(
        repositories,
        "event-1",
        revised_problem,
        plan_id="plan-revision-2",
        source_revision=2,
    )
    service.accept_plan(OWNER_A, "event-1", current_plan.plan_id, 2)

    counts_before_retry = (
        len(repositories.jobs),
        len(repositories.job_inputs),
        len(repositories.dispatch_outbox),
    )
    retried_job = service.create_repair_job(
        OWNER_A, "event-1", 1, "stable-repair-key", base_plan.plan_id, delta
    )
    retried_input = service.get_job_input(OWNER_A, "event-1", retried_job.job_id)

    assert retried_job == original_job
    assert retried_input == original_input
    assert (
        len(repositories.jobs),
        len(repositories.job_inputs),
        len(repositories.dispatch_outbox),
    ) == counts_before_retry

    with pytest.raises(IdempotencyConflictError):
        service.create_repair_job(
            OWNER_A,
            "event-1",
            1,
            "stable-repair-key",
            base_plan.plan_id,
            {**delta, "receivedAt": "2026-02-02T10:00:00Z"},
        )
    with pytest.raises(EventNotFoundError):
        service.get_job(OWNER_B, "event-1", original_job.job_id)
    with pytest.raises(EventNotFoundError):
        service.get_job_input(OWNER_B, "event-1", original_job.job_id)
    assert len(repositories.job_inputs) == counts_before_retry[1]


def test_job_status_access_is_owner_scoped() -> None:
    service, _, _ = setup()
    job = service.create_solve_job(OWNER_A, "event-1", 1, "key-1", "balanced")
    assert service.get_job(OWNER_A, "event-1", job.job_id) == job
    with pytest.raises(EventNotFoundError):
        service.get_job(OWNER_B, "event-1", job.job_id)


def test_idempotency_key_is_scoped_to_owner_event_and_operation() -> None:
    service, repositories, raw_problem = setup()
    repositories.events["event-2"] = EventRecord(
        "event-2", OWNER_B.subject, "Other wedding", None, 1, raw_problem
    )
    first = service.create_solve_job(OWNER_A, "event-1", 1, "shared-key", "balanced")
    second = service.create_solve_job(OWNER_B, "event-2", 1, "shared-key", "balanced")
    assert first.job_id != second.job_id
    assert len(repositories.jobs) == 2


def test_concurrent_duplicate_requests_create_exactly_one_job() -> None:
    service, repositories, _ = setup()

    def create() -> JobRecord:
        return service.create_solve_job(OWNER_A, "event-1", 1, "concurrent-key", "balanced")

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: create(), range(16)))
    assert len({job.job_id for job in results}) == 1
    assert len(repositories.jobs) == 1


def test_cross_owner_repair_job_and_stale_base_plan_are_rejected() -> None:
    service, repositories, raw_problem = setup()
    add_accepted_plan(repositories, "event-1", raw_problem)
    with pytest.raises(EventNotFoundError):
        service.create_repair_job(
            OWNER_B,
            "event-1",
            1,
            "key",
            "plan-1",
            {
                "kind": "cancel",
                "payload": {"householdId": "H1"},
                "receivedAt": "now",
            },
        )
    repositories.plans[("event-1", "plan-1")] = replace(
        repositories.plans[("event-1", "plan-1")], accepted=False
    )
    with pytest.raises(RevisionConflictError):
        service.create_repair_job(
            OWNER_A,
            "event-1",
            1,
            "key",
            "plan-1",
            {
                "kind": "cancel",
                "payload": {"householdId": "H1"},
                "receivedAt": "now",
            },
        )


def test_repository_failure_is_sanitized() -> None:
    service, repositories, _ = setup()
    repositories.fail_event_read = True
    with pytest.raises(RepositoryFailureError) as caught:
        service.get_event(OWNER_A, "event-1")
    assert caught.value.code == "repository_failure"
    assert "database detail" not in str(caught.value)


def test_invalid_operation_variant_is_validation_failure() -> None:
    service, _, _ = setup()
    with pytest.raises(ValidationFailure) as caught:
        service.create_solve_job(OWNER_A, "event-1", 1, "key", "unknown")
    assert caught.value.issue_codes == ("invalid_variant",)


def test_infeasible_plan_cannot_be_accepted() -> None:
    service, repositories, raw_problem = setup()
    plan = add_accepted_plan(repositories, "event-1", raw_problem)
    repositories.plans[("event-1", plan.plan_id)] = replace(
        plan, status="infeasible", accepted=False
    )
    with pytest.raises(InvalidOperationError):
        service.accept_plan(OWNER_A, "event-1", plan.plan_id, 1)
    assert repositories.get_accepted_plan("event-1") is None
