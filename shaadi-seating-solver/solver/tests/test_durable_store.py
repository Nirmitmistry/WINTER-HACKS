"""Durability, transaction and snapshot tests for the isolated cloud adapter."""

from __future__ import annotations

import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from durable_store import DurableStorageError, SQLiteDurableRepository
from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.cpsat import solve
from seating.io import load_problem, problem_to_dict, solution_to_dict
from service import (
    CloudApplicationService,
    EventRecord,
    IdempotencyConflictError,
    PlanRecord,
    RepairRecord,
    RepositoryConflict,
    RepositoryNotFound,
)
from snapshot_store import FilesystemSnapshotStore, SnapshotIntegrityError, SnapshotPointer
from workflow import LeaseClaimRequest, RetryPolicy, WorkflowConflict, digest_result

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
RETRY = RetryPolicy(max_attempts=3, base_delay_seconds=2, max_delay_seconds=20)


class _Clock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value


class _Verifier:
    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        return VerifiedClaims(credential.removeprefix("owner:"), "test-issuer")


def _owner(subject: str):
    return TrustedIdentityBoundary(_Verifier()).authenticate(f"owner:{subject}")


def _problem() -> dict[str, object]:
    return problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))


def _service(repo: SQLiteDurableRepository) -> CloudApplicationService:
    return CloudApplicationService(repo, repo, repo, repo)


def _create_event(repo: SQLiteDurableRepository, event_id: str = "event-a") -> EventRecord:
    return _service(repo).create_event(_owner("owner-a"), event_id, "Wedding", None, _problem())


def _plan(
    event: EventRecord,
    plan_id: str,
    *,
    version: int = 1,
    problem: dict[str, object] | None = None,
) -> PlanRecord:
    selected_problem = problem or event.problem
    parsed = load_problem(FIXTURES / "tiny_feasible.json")
    solution = solve(parsed)
    return PlanRecord(
        plan_id=plan_id,
        event_id=event.event_id,
        version=version,
        status=solution.status,
        accepted=False,
        problem=selected_problem,
        solution=solution_to_dict(solution),
        source_revision=event.revision,
    )


def _repo(tmp_path: Path, name: str = "cloud.sqlite3") -> SQLiteDurableRepository:
    return SQLiteDurableRepository(tmp_path / name, clock=_Clock())


def test_event_snapshot_survives_restart_and_is_content_addressed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    created = _create_event(repo)
    assert created.problem == _problem()
    key_count = len(repo.snapshot_store.list_keys())
    assert key_count == 1

    reopened = _repo(tmp_path)
    loaded = reopened.get_owned_event("event-a", "owner-a")
    assert loaded == created
    pointer_key = reopened.event_revision("event-a", 1)
    assert pointer_key is not None
    assert pointer_key.sha256 == hashlib.sha256(
        json.dumps(
            created.problem, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    ).hexdigest()


def test_snapshot_store_rejects_mutation_and_corruption(tmp_path: Path) -> None:
    store = FilesystemSnapshotStore(tmp_path / "objects")
    pointer = store.put_immutable("event-a", b'{"snapshot":1}')
    assert store.put_immutable("event-a", b'{"snapshot":1}') == pointer
    assert store.get_verified(pointer) == b'{"snapshot":1}'
    path = store.root / pointer.key
    path.write_bytes(b'{"snapshot":2}')
    with pytest.raises(SnapshotIntegrityError):
        store.get_verified(pointer)


def test_owner_scoped_event_reads_and_cross_owner_update(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    created = _create_event(repo)
    assert repo.get_owned_event(created.event_id, "owner-a") == created
    assert repo.get_owned_event(created.event_id, "owner-b") is None
    with pytest.raises(RepositoryNotFound):
        repo.update_event(created.event_id, "owner-b", 1, "Changed", None, created.problem)
    assert repo.get_owned_event(created.event_id, "owner-a") == created


def test_revision_reads_are_scoped_through_the_event_owner(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _create_event(repo)
    assert repo.get_owned_revision("event-a", "owner-a", 1) is not None
    assert repo.get_owned_revision("event-a", "owner-b", 1) is None


def test_concurrent_revision_updates_publish_exactly_one_next_revision(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    created = _create_event(repo)
    barrier = Barrier(2)

    def update(name: str) -> object:
        barrier.wait()
        try:
            return repo.update_event(created.event_id, "owner-a", 1, name, None, created.problem)
        except RepositoryConflict as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(update, ("One", "Two")))
    assert sum(isinstance(result, EventRecord) for result in results) == 1
    assert sum(isinstance(result, RepositoryConflict) for result in results) == 1
    current = repo.get_owned_event(created.event_id, "owner-a")
    assert current is not None and current.revision == 2
    assert repo.event_revision(created.event_id, 2) is not None


def test_failed_metadata_publication_leaves_event_unchanged_and_snapshot_orphaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    created = _create_event(repo)
    changed = dict(created.problem)
    changed["noteForTest"] = "different bytes"
    original = repo._save_event_snapshot

    def fail_publication(*args: object, **kwargs: object) -> None:
        raise RepositoryConflict("simulated transactional condition failure")

    monkeypatch.setattr(repo, "_save_event_snapshot", fail_publication)
    with pytest.raises(RepositoryConflict):
        repo.update_event(created.event_id, "owner-a", 1, "Changed", None, changed)
    monkeypatch.setattr(repo, "_save_event_snapshot", original)

    assert repo.get_owned_event(created.event_id, "owner-a") == created
    orphans = repo.orphan_snapshot_keys(older_than_epoch_seconds=time.time() + 10)
    assert len(orphans) == 1
    assert orphans[0] != repo.event_revision(created.event_id, 1).snapshot_key


def test_snapshot_upload_failure_publishes_no_metadata(tmp_path: Path) -> None:
    class FailingStore(FilesystemSnapshotStore):
        def put_immutable(self, scope_id: str, content: bytes):
            raise OSError("private filesystem detail")

    repo = SQLiteDurableRepository(tmp_path / "failure.sqlite3", FailingStore(tmp_path / "obj"))
    with pytest.raises(DurableStorageError):
        repo.create_event(EventRecord("event-a", "owner-a", "Wedding", None, 1, _problem()))
    assert repo.get_owned_event("event-a", "owner-a") is None


def test_snapshot_is_verified_before_metadata_pointer_publication(tmp_path: Path) -> None:
    class CorruptingStore(FilesystemSnapshotStore):
        def get_verified(self, pointer: SnapshotPointer) -> bytes:
            raise SnapshotIntegrityError("simulated checksum mismatch")

    repo = SQLiteDurableRepository(
        tmp_path / "corrupt.sqlite3", CorruptingStore(tmp_path / "corrupt-objects")
    )
    with pytest.raises(DurableStorageError):
        repo.create_event(EventRecord("event-a", "owner-a", "Wedding", None, 1, _problem()))
    assert repo.get_owned_event("event-a", "owner-a") is None


def test_plan_acceptance_is_atomic_and_survives_restart(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    event = _create_event(repo)
    plan = repo.save_plan(_plan(event, "plan-v1"))
    accepted = repo.accept_plan(event.event_id, "owner-a", plan.plan_id, 1)
    assert accepted.accepted
    assert repo.event_head(event.event_id).accepted_plan_id == plan.plan_id
    reopened = _repo(tmp_path)
    assert reopened.get_accepted_plan(event.event_id) == accepted


def test_plan_for_different_problem_cannot_be_accepted_for_current_revision(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    event = _create_event(repo)
    mismatched = dict(event.problem)
    mismatched["seed"] = int(mismatched["seed"]) + 1
    plan = repo.save_plan(_plan(event, "wrong-problem", problem=mismatched))

    with pytest.raises(RepositoryConflict):
        repo.accept_plan(event.event_id, "owner-a", plan.plan_id, 1)

    assert repo.event_head(event.event_id).accepted_plan_id is None


def test_job_input_idempotency_and_outbox_are_atomic_and_durable(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _create_event(repo)
    service = _service(repo)
    first = service.create_solve_job(_owner("owner-a"), "event-a", 1, "solve-key", "balanced")
    first_input = service.get_job_input(_owner("owner-a"), "event-a", first.job_id)
    state = repo._read_state()
    assert len(state["jobs"]) == 1
    assert len(state["jobInputs"]) == 1
    assert len(state["idempotency"]) == 1
    assert len(state["outboxes"]) == 1

    restarted = _repo(tmp_path)
    retry = _service(restarted).create_solve_job(
        _owner("owner-a"), "event-a", 1, "solve-key", "balanced"
    )
    assert retry == first
    assert (
        _service(restarted).get_job_input(_owner("owner-a"), "event-a", first.job_id)
        == first_input
    )
    with pytest.raises(IdempotencyConflictError):
        _service(restarted).create_solve_job(
            _owner("owner-a"), "event-a", 1, "solve-key", "warmth_first"
        )
    assert len(restarted._read_state()["jobs"]) == 1
    assert len(restarted._read_state()["outboxes"]) == 1


def test_job_creation_rolls_back_all_records_when_outbox_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    _create_event(repo)
    original = repo._store_outbox

    def fail_outbox(state: dict[str, object], outbox: object) -> None:
        raise RepositoryConflict("simulated outbox transaction failure")

    monkeypatch.setattr(repo, "_store_outbox", fail_outbox)
    canonical = json.dumps(
        {
            "eventId": "event-a",
            "sourceRevision": 1,
            "operation": "solve",
            "request": {"variant": "balanced"},
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    with pytest.raises(RepositoryConflict):
        repo.create_or_get_job(
            owner_sub="owner-a",
            event_id="event-a",
            operation="solve",
            key="rollback-key",
            request_hash=hashlib.sha256(canonical.encode()).hexdigest(),
            expected_revision=1,
            source_revision=1,
            base_plan_id=None,
            canonical_request=canonical,
            request={"variant": "balanced"},
        )
    monkeypatch.setattr(repo, "_store_outbox", original)
    reopened = _repo(tmp_path)
    state = reopened._read_state()
    assert not state["jobs"]
    assert not state["jobInputs"]
    assert not state["idempotency"]
    assert not state["outboxes"]


def test_repair_accept_reject_race_has_one_atomic_winner(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    event = _create_event(repo)
    base = repo.save_plan(_plan(event, "base"))
    repo.accept_plan(event.event_id, "owner-a", base.plan_id, 1)
    candidate = repo.save_plan(_plan(event, "candidate", version=2))
    repo.save_repair(
        RepairRecord("repair-a", event.event_id, base.plan_id, candidate.plan_id, 1, "PENDING")
    )
    barrier = Barrier(2)
    service = _service(repo)

    def accept() -> object:
        barrier.wait()
        try:
            return service.accept_repair(_owner("owner-a"), event.event_id, "repair-a", 1)
        except Exception as error:
            return error

    def reject() -> object:
        barrier.wait()
        try:
            return service.reject_repair(_owner("owner-a"), event.event_id, "repair-a")
        except Exception as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(accept), pool.submit(reject)]
        outcomes = [future.result() for future in results]
    assert sum(not isinstance(value, Exception) for value in outcomes) == 1
    stored = repo.get_repair(event.event_id, "repair-a")
    assert stored is not None and stored.decision in {"ACCEPTED", "REJECTED"}
    head = repo.event_head(event.event_id)
    assert head is not None
    assert head.current_revision == (2 if stored.decision == "ACCEPTED" else 1)


def test_stale_repair_acceptance_is_rejected_without_event_or_decision_mutation(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    event = _create_event(repo)
    base = repo.save_plan(_plan(event, "base"))
    repo.accept_plan(event.event_id, "owner-a", base.plan_id, 1)
    candidate = repo.save_plan(_plan(event, "candidate", version=2))
    repo.save_repair(
        RepairRecord("repair-a", event.event_id, base.plan_id, candidate.plan_id, 1, "PENDING")
    )
    repo.update_event(event.event_id, "owner-a", 1, "Changed", None, event.problem)
    with pytest.raises(RepositoryConflict):
        repo.accept_repair(event.event_id, "owner-a", "repair-a", 1)
    assert repo.event_head(event.event_id).current_revision == 2
    assert repo.get_repair(event.event_id, "repair-a").decision == "PENDING"


def test_worker_claim_heartbeat_and_reclaim_fence_stale_worker(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _create_event(repo)
    job = _service(repo).create_solve_job(_owner("owner-a"), "event-a", 1, "key", "balanced")
    dispatch_request = LeaseClaimRequest(
        "dispatch-request", "owner-a", "event-a", job.job_id, 1, "dispatcher"
    )
    claimed_dispatch = repo.claim_dispatch(dispatch_request, 1_000, 30)
    assert claimed_dispatch.should_start_execution
    repo.confirm_dispatch(
        job.job_id,
        1,
        claimed_dispatch.outbox.lease_token or "",
        claimed_dispatch.outbox.lease_epoch,
        1_001,
    )
    old_request = LeaseClaimRequest("worker-1", "owner-a", "event-a", job.job_id, 1, "worker")
    old_worker = repo.claim_worker(old_request, 1_002, 10)
    extended = repo.heartbeat_worker(job.job_id, old_worker.worker_token or "", 1, 1_005, 1_015)
    assert extended.lease_expires_at == 1_015

    new_request = LeaseClaimRequest("worker-2", "owner-a", "event-a", job.job_id, 1, "worker")
    new_worker = repo.claim_worker(new_request, 1_015, 10)
    assert new_worker.worker_epoch == old_worker.worker_epoch + 1
    with pytest.raises(WorkflowConflict):
        repo.heartbeat_worker(
            job.job_id,
            old_worker.worker_token or "",
            old_worker.worker_epoch,
            1_016,
            1_020,
        )
    result = {"status": "infeasible"}
    with pytest.raises(WorkflowConflict):
        repo.publish_result(
            job.job_id,
            old_worker.worker_token or "",
            old_worker.worker_epoch,
            "INFEASIBLE",
            "result-old",
            result,
            digest_result(result),
            None,
            1_016,
        )


def test_dispatcher_lease_reclamation_fences_stale_confirmation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _create_event(repo)
    job = _service(repo).create_solve_job(_owner("owner-a"), "event-a", 1, "key", "balanced")
    first_request = LeaseClaimRequest(
        "dispatch-1", "owner-a", "event-a", job.job_id, 1, "dispatcher"
    )
    first = repo.claim_dispatch(first_request, 1_000, 5)
    second_request = LeaseClaimRequest(
        "dispatch-2", "owner-a", "event-a", job.job_id, 1, "dispatcher"
    )
    second = repo.claim_dispatch(second_request, 1_005, 5)
    assert second.outbox.lease_epoch == first.outbox.lease_epoch + 1
    assert second.should_reconcile_execution
    with pytest.raises(WorkflowConflict):
        repo.confirm_dispatch(
            job.job_id,
            1,
            first.outbox.lease_token or "",
            first.outbox.lease_epoch,
            1_006,
        )


def test_database_reopens_after_transaction_interruption(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    event = _create_event(repo)
    with pytest.raises(RuntimeError), repo._transaction() as state:
        state["uncommitted"] = True
        raise RuntimeError("simulated interruption")
    reopened = _repo(tmp_path)
    assert reopened.get_owned_event(event.event_id, "owner-a") == event
    assert "uncommitted" not in reopened._read_state()


def test_local_store_is_independent_from_existing_application_sqlite(tmp_path: Path) -> None:
    local_database = tmp_path / "existing-local.sqlite3"
    local_database.write_bytes(b"local db sentinel")
    _repo(tmp_path, "separate-cloud.sqlite3")
    assert local_database.read_bytes() == b"local db sentinel"
