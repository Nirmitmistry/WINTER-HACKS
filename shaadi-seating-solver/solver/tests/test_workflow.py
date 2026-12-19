"""Deterministic provider-independent job and outbox lifecycle tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from threading import Barrier, Lock

import pytest

from workflow import (
    MAX_DISPATCHER_LEASE_SECONDS,
    MAX_JOB_EXECUTION_DURATION_SECONDS,
    MAX_WORKER_LEASE_SECONDS,
    DispatchOutboxRecord,
    EventHeadRecord,
    EventRevisionRecord,
    ExecutionObservation,
    JobRecord,
    LeaseClaimGrant,
    LeaseClaimRequest,
    RepairProposalRecord,
    VerificationRecord,
    WorkflowConflict,
    accept_repair_proposal,
    cancel_job,
    canonical_result_bytes,
    classify_solver_status,
    confirm_dispatch,
    digest_result,
    execution_deadline_for_job,
    execution_name_for_job,
    fail_worker,
    heartbeat_worker,
    new_dispatch_outbox,
    publish_result,
    reconcile_dispatch,
    record_dispatch_failure,
    record_workflow_execution_failure,
    recover_expired_worker,
    recover_job_deadline,
    reject_repair_proposal,
)
from workflow import claim_dispatch as apply_dispatch_claim
from workflow import claim_worker as apply_worker_claim

# This deterministic issuer is only a transition-test double. Production token
# generation is a requirement of the trusted repository boundary, not this module.
_test_claim_grants: dict[tuple[str, str], LeaseClaimGrant] = {}
_test_token_sequence = 0


@pytest.fixture(autouse=True)
def reset_test_claim_issuer() -> None:
    global _test_token_sequence
    _test_claim_grants.clear()
    _test_token_sequence = 0


def _test_grant(
    request: LeaseClaimRequest,
    *,
    epoch: int,
) -> LeaseClaimGrant:
    global _test_token_sequence
    key = (request.owner_sub, request.request_id)
    previous = _test_claim_grants.get(key)
    if previous is not None:
        if previous.request != request or previous.epoch != epoch:
            raise WorkflowConflict("A completed test claim request cannot be reused.")
        return previous
    _test_token_sequence += 1
    grant = LeaseClaimGrant(request, f"test-only-token-{_test_token_sequence}", epoch)
    _test_claim_grants[key] = grant
    return grant


def claim_worker(
    job_record: JobRecord, *, claim_nonce: str, now: int, lease_seconds: int
) -> JobRecord:
    if (
        job_record.status == "RUNNING"
        and job_record.lease_expires_at is not None
        and job_record.lease_expires_at > now
        and job_record.worker_claim_request_id != claim_nonce
    ):
        raise WorkflowConflict("Another worker holds the active lease.")
    active_retry = (
        job_record.status == "RUNNING"
        and job_record.lease_expires_at is not None
        and job_record.lease_expires_at > now
        and job_record.worker_claim_request_id == claim_nonce
    )
    request = LeaseClaimRequest(
        claim_nonce,
        job_record.owner_sub,
        job_record.event_id,
        job_record.job_id,
        job_record.dispatch_generation,
        "worker",
    )
    grant = _test_grant(
        request,
        epoch=job_record.worker_epoch if active_retry else job_record.worker_epoch + 1,
    )
    return apply_worker_claim(job_record, grant=grant, now=now, lease_seconds=lease_seconds)


def claim_dispatch(
    job_record: JobRecord,
    outbox_record: DispatchOutboxRecord,
    *,
    claim_nonce: str,
    now: int,
    lease_seconds: int,
):
    if (
        outbox_record.status == "CLAIMED"
        and outbox_record.lease_expires_at is not None
        and outbox_record.lease_expires_at > now
        and outbox_record.lease_request_id != claim_nonce
    ):
        raise WorkflowConflict("Another dispatcher holds the active lease.")
    active_retry = (
        outbox_record.status == "CLAIMED"
        and outbox_record.lease_expires_at is not None
        and outbox_record.lease_expires_at > now
        and outbox_record.lease_request_id == claim_nonce
    )
    request = LeaseClaimRequest(
        claim_nonce,
        job_record.owner_sub,
        job_record.event_id,
        job_record.job_id,
        outbox_record.generation,
        "dispatcher",
    )
    grant = _test_grant(
        request,
        epoch=job_record.dispatcher_epoch if active_retry else job_record.dispatcher_epoch + 1,
    )
    return apply_dispatch_claim(
        job_record,
        outbox_record,
        grant=grant,
        now=now,
        lease_seconds=lease_seconds,
    )


def job(**changes: object) -> JobRecord:
    base = JobRecord(
        job_id="job-1",
        event_id="event-1",
        owner_sub="owner-1",
        operation="solve",
        status="QUEUED",
        source_revision=4,
        request_hash="request-digest",
        created_at=100,
        input_id="input-job-1",
        execution_deadline_at=execution_deadline_for_job(100),
    )
    return replace(base, **changes)


def outbox(
    *,
    status: str = "PENDING",
    attempt_count: int = 0,
    available_at: int = 100,
    lease_token: str | None = None,
    lease_expires_at: int | None = None,
) -> DispatchOutboxRecord:
    return DispatchOutboxRecord(
        job_id="job-1",
        event_id="event-1",
        generation=1,
        status=status,  # type: ignore[arg-type]
        attempt_count=attempt_count,
        available_at=available_at,
        execution_name=execution_name_for_job("job-1", 1),
        lease_token=lease_token,
        lease_expires_at=lease_expires_at,
    )


def dispatched_job() -> JobRecord:
    pending = job()
    claimed = claim_dispatch(
        pending, outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    return claimed.job


def short_deadline_job() -> JobRecord:
    return replace(job(), created_at=-450, execution_deadline_at=150)


def running_job(*, token: str = "worker-A", now: int = 110) -> JobRecord:
    return claim_worker(dispatched_job(), claim_nonce=token, now=now, lease_seconds=30)


def verified_result(
    job_record: JobRecord, result: dict[str, object], *, verification_id: str = "verify-1"
) -> VerificationRecord:
    return VerificationRecord(
        verification_id=verification_id,
        job_id=job_record.job_id,
        source_revision=job_record.source_revision,
        candidate_result_digest=digest_result(result),
        outcome="PASS",
        verifier_version="independent-verifier-1",
    )


def head() -> EventHeadRecord:
    return EventHeadRecord(
        event_id="event-1",
        owner_sub="owner-1",
        name="Wedding",
        event_date=None,
        current_revision=4,
        accepted_plan_id="base-plan",
        accepted_plan_version=1,
        created_at=10,
        updated_at=100,
    )


def proposal() -> RepairProposalRecord:
    return RepairProposalRecord(
        repair_id="repair-1",
        event_id="event-1",
        job_id="repair-job-1",
        source_revision=4,
        base_plan_id="base-plan",
        candidate_plan_id="candidate-plan",
        candidate_snapshot_reference="candidate-1",
        decision="PENDING",
        created_at=110,
    )


def next_revision() -> EventRevisionRecord:
    return EventRevisionRecord(
        event_id="event-1",
        revision=5,
        parent_revision=4,
        created_by="owner-1",
        created_at=120,
        problem=None,
        snapshot_key="candidate-1",
        sha256="a" * 64,
    )


def run_serialized_race(first: object, second: object) -> tuple[bool, bool]:
    start = Barrier(2)
    lock = Lock()

    def run(operation: object) -> bool:
        start.wait()
        with lock:
            try:
                operation()  # type: ignore[operator]
                return True
            except WorkflowConflict:
                return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        one = executor.submit(run, first)
        two = executor.submit(run, second)
        return one.result(), two.result()


def test_new_outbox_has_deterministic_execution_identity() -> None:
    record = new_dispatch_outbox(job(), now=100)
    assert record.status == "PENDING"
    assert record.available_at == 100
    assert record.execution_name == execution_name_for_job("job-1", 1)
    assert execution_name_for_job("job-1", 1) == execution_name_for_job("job-1", 1)
    assert execution_name_for_job("job-1", 1) != execution_name_for_job("job-1", 2)
    assert len(record.execution_name) <= 80


@pytest.mark.parametrize(
    ("solver_status", "expected"),
    [
        ("optimal", "SUCCEEDED"),
        ("feasible", "SUCCEEDED"),
        ("infeasible", "INFEASIBLE"),
        ("unknown", None),
        ("timeout", None),
        ("error", None),
    ],
)
def test_solver_status_classification_does_not_infer_infeasibility(
    solver_status: str, expected: str | None
) -> None:
    assert classify_solver_status(solver_status) == expected


def test_dispatch_claim_and_confirmation_are_idempotent() -> None:
    queued, pending = job(), outbox()
    first = claim_dispatch(queued, pending, claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    duplicate = claim_dispatch(
        first.job, first.outbox, claim_nonce="dispatcher-A", now=105, lease_seconds=30
    )
    assert first.should_start_execution
    assert duplicate == first
    assert duplicate.outbox.attempt_count == 1

    confirmed = confirm_dispatch(
        first.outbox,
        lease_token=(first.outbox.lease_token or first.outbox.confirmed_by_token or ""),
        now=110,
        lease_epoch=(
            first.outbox.confirmed_by_epoch
            if first.outbox.confirmed_by_epoch is not None
            else first.outbox.lease_epoch
        ),
    )
    repeated = confirm_dispatch(
        confirmed,
        lease_token=(confirmed.lease_token or confirmed.confirmed_by_token or ""),
        now=111,
        lease_epoch=(
            confirmed.confirmed_by_epoch
            if confirmed.confirmed_by_epoch is not None
            else confirmed.lease_epoch
        ),
    )
    with pytest.raises(WorkflowConflict):
        confirm_dispatch(
            confirmed, lease_token="another-token", now=111, lease_epoch=confirmed.lease_epoch
        )
    already_started = claim_dispatch(
        first.job, confirmed, claim_nonce="dispatcher-B", now=110, lease_seconds=30
    )
    assert repeated == confirmed
    assert not already_started.should_start_execution


def test_dispatch_claim_rejects_a_second_active_dispatcher() -> None:
    claimed = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    with pytest.raises(WorkflowConflict):
        claim_dispatch(
            claimed.job,
            claimed.outbox,
            claim_nonce="dispatcher-B",
            now=110,
            lease_seconds=30,
        )


def test_expired_dispatch_lease_can_be_reclaimed() -> None:
    claimed = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10)
    reclaimed = claim_dispatch(
        claimed.job,
        claimed.outbox,
        claim_nonce="dispatcher-B",
        now=110,
        lease_seconds=10,
    )
    assert reclaimed.outbox.lease_token != claimed.outbox.lease_token
    assert reclaimed.outbox.lease_epoch == 2
    assert reclaimed.outbox.attempt_count == 2
    assert not reclaimed.should_start_execution
    assert reclaimed.should_reconcile_execution


@pytest.mark.parametrize("completed", [False, True])
def test_expired_dispatch_after_worker_start_reconciles_existing_execution(
    completed: bool,
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10
    )
    # Step Functions accepted StartExecution, then the dispatcher died before
    # recording either confirmation or an uncertain response.
    worker_running = claim_worker(dispatch.job, claim_nonce="worker-A", now=101, lease_seconds=30)
    worker_job = worker_running
    observation_state = "RUNNING"
    if completed:
        result = {"assignments": []}
        worker_job = publish_result(
            worker_running,
            worker_token=worker_running.worker_token,
            outcome="SUCCEEDED",
            result_id="recovered-result",
            result=result,
            result_digest=digest_result(result),
            now=102,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(worker_running, result),
            worker_epoch=worker_running.worker_epoch,
        )
        observation_state = "SUCCEEDED"

    recovery = claim_dispatch(
        worker_job,
        dispatch.outbox,
        claim_nonce="dispatcher-B",
        now=110,
        lease_seconds=10,
    )
    assert recovery.should_reconcile_execution
    assert not recovery.should_start_execution
    assert recovery.outbox.execution_name == dispatch.outbox.execution_name
    assert recovery.outbox.generation == dispatch.outbox.generation

    reconciled = reconcile_dispatch(
        recovery.job,
        recovery.outbox,
        lease_token=recovery.outbox.lease_token,
        now=111,
        observation=ExecutionObservation(
            recovery.outbox.execution_name,
            observation_state,  # type: ignore[arg-type]
        ),
        lease_epoch=recovery.outbox.lease_epoch,
    )
    assert reconciled.state == "STARTED"
    assert reconciled.outbox.status == "CONFIRMED"
    assert reconciled.job == recovery.job


def test_expired_dispatch_retries_same_identity_only_after_confirmed_absence() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10
    )
    recovery = claim_dispatch(
        dispatch.job,
        dispatch.outbox,
        claim_nonce="dispatcher-B",
        now=110,
        lease_seconds=10,
    )
    absent = reconcile_dispatch(
        recovery.job,
        recovery.outbox,
        lease_token=recovery.outbox.lease_token,
        now=111,
        observation=ExecutionObservation(recovery.outbox.execution_name, "ABSENT"),
        lease_epoch=recovery.outbox.lease_epoch,
    )
    assert absent.state == "RETRY"
    retry = claim_dispatch(
        absent.job,
        absent.outbox,
        claim_nonce="dispatcher-C",
        now=111,
        lease_seconds=10,
    )
    assert retry.should_start_execution
    assert not retry.should_reconcile_execution
    assert retry.outbox.execution_name == dispatch.outbox.execution_name
    assert retry.outbox.generation == dispatch.outbox.generation


def test_expired_dispatch_unresolved_observation_remains_recoverable() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10
    )
    recovery = claim_dispatch(
        dispatch.job,
        dispatch.outbox,
        claim_nonce="dispatcher-B",
        now=110,
        lease_seconds=10,
    )
    unresolved = reconcile_dispatch(
        recovery.job,
        recovery.outbox,
        lease_token=recovery.outbox.lease_token,
        now=111,
        observation=ExecutionObservation(recovery.outbox.execution_name, "UNKNOWN"),
        lease_epoch=recovery.outbox.lease_epoch,
    )
    assert unresolved.state == "UNRESOLVED"
    assert unresolved.outbox.status == "CLAIMED"
    assert unresolved.outbox.reconciliation_required
    assert unresolved.outbox.execution_name == dispatch.outbox.execution_name


def test_dispatch_retry_uses_bounded_exponential_backoff_and_recovers() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    retry = record_dispatch_failure(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=101,
        error_code="DISPATCH_UNAVAILABLE",
        retryable=True,
        max_attempts=4,
        base_delay_seconds=5,
        max_delay_seconds=12,
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert retry.job.status == "QUEUED"
    assert retry.retry_at == 106
    assert retry.outbox.status == "PENDING"
    assert retry.outbox.available_at == 106

    with pytest.raises(WorkflowConflict):
        claim_dispatch(
            retry.job,
            retry.outbox,
            claim_nonce="dispatcher-B",
            now=105,
            lease_seconds=30,
        )
    recovered = claim_dispatch(
        retry.job,
        retry.outbox,
        claim_nonce="dispatcher-B",
        now=106,
        lease_seconds=30,
    )
    assert recovered.outbox.attempt_count == 2
    assert recovered.outbox.execution_name == claim.outbox.execution_name


def test_dispatch_retry_exhaustion_is_failed_not_infeasible() -> None:
    claim = claim_dispatch(
        job(), outbox(attempt_count=3), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    failed = record_dispatch_failure(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=101,
        error_code="DISPATCH_UNAVAILABLE",
        retryable=True,
        max_attempts=4,
        base_delay_seconds=5,
        max_delay_seconds=30,
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert failed.job.status == "FAILED"
    assert failed.job.error_code == "DISPATCH_UNAVAILABLE"
    assert failed.outbox.status == "DEAD"
    assert failed.retry_at is None


def test_late_dispatch_failure_cannot_overwrite_running_job() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    running = claim_worker(claim.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            running,
            claim.outbox,
            lease_token=claim.outbox.lease_token,
            now=106,
            error_code="DISPATCH_TIMEOUT",
            retryable=True,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=claim.outbox.lease_epoch,
        )
    assert running.status == "RUNNING"
    assert claim.outbox.status == "CLAIMED"


def test_late_dispatch_failure_cannot_reopen_completed_job() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    running = claim_worker(claim.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    result = {"assignments": []}
    completed = publish_result(
        running,
        worker_token=running.worker_token,
        outcome="SUCCEEDED",
        result_id="result-1",
        result=result,
        result_digest=digest_result(result),
        now=106,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(running, result),
        worker_epoch=running.worker_epoch,
    )
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            completed,
            claim.outbox,
            lease_token=claim.outbox.lease_token,
            now=107,
            error_code="DISPATCH_TIMEOUT",
            retryable=True,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=claim.outbox.lease_epoch,
        )
    assert completed.status == "SUCCEEDED"
    assert completed.result_id == "result-1"


def test_expired_dispatcher_cannot_confirm_or_fail() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10)
    with pytest.raises(WorkflowConflict):
        confirm_dispatch(
            claim.outbox,
            lease_token=(claim.outbox.lease_token or claim.outbox.confirmed_by_token or ""),
            now=110,
            lease_epoch=(
                claim.outbox.confirmed_by_epoch
                if claim.outbox.confirmed_by_epoch is not None
                else claim.outbox.lease_epoch
            ),
        )
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            claim.job,
            claim.outbox,
            lease_token=claim.outbox.lease_token,
            now=110,
            error_code="DISPATCH_TIMEOUT",
            retryable=True,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=claim.outbox.lease_epoch,
        )
    assert claim.job.status == "DISPATCHING"
    assert claim.outbox.status == "CLAIMED"


def test_old_dispatcher_cannot_mutate_reclaimed_outbox() -> None:
    first = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10)
    second = claim_dispatch(
        first.job, first.outbox, claim_nonce="dispatcher-B", now=110, lease_seconds=10
    )
    with pytest.raises(WorkflowConflict):
        confirm_dispatch(
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            now=111,
            lease_epoch=first.outbox.lease_epoch,
        )
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            second.job,
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            now=111,
            error_code="DISPATCH_TIMEOUT",
            retryable=False,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=first.outbox.lease_epoch,
        )
    assert second.job.status == "DISPATCHING"
    assert second.outbox.lease_token != first.outbox.lease_token
    assert second.outbox.lease_epoch == 2


def test_reconcile_running_or_completed_execution_confirms_without_restarting() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    running = reconcile_dispatch(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(claim.outbox.execution_name, "RUNNING"),
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert running.state == "STARTED"
    assert running.outbox.status == "CONFIRMED"

    completed_claim = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    completed = reconcile_dispatch(
        completed_claim.job,
        completed_claim.outbox,
        lease_token=completed_claim.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(completed_claim.outbox.execution_name, "SUCCEEDED"),
        lease_epoch=completed_claim.outbox.lease_epoch,
    )
    assert completed.state == "STARTED"
    assert completed.outbox.status == "CONFIRMED"
    assert completed.job.status == "DISPATCHING"


def test_reconcile_absent_execution_retries_same_generation_and_identity() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    reconciled = reconcile_dispatch(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=105,
        observation=ExecutionObservation(claim.outbox.execution_name, "ABSENT"),
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert reconciled.state == "RETRY"
    assert reconciled.job.status == "QUEUED"
    assert reconciled.outbox.status == "PENDING"
    retry_claim = claim_dispatch(
        reconciled.job,
        reconciled.outbox,
        claim_nonce="dispatcher-B",
        now=105,
        lease_seconds=30,
    )
    assert retry_claim.outbox.execution_name == claim.outbox.execution_name
    assert retry_claim.outbox.generation == claim.outbox.generation


def test_reconcile_unknown_execution_remains_unresolved_without_mutation() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    unresolved = reconcile_dispatch(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(claim.outbox.execution_name, "UNKNOWN"),
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert unresolved.state == "UNRESOLVED"
    assert unresolved.job == claim.job
    assert unresolved.outbox.status == "CLAIMED"
    assert unresolved.outbox.reconciliation_required

    after_lease = claim_dispatch(
        unresolved.job,
        unresolved.outbox,
        claim_nonce="dispatcher-B",
        now=130,
        lease_seconds=30,
    )
    assert not after_lease.should_start_execution
    assert after_lease.should_reconcile_execution
    assert after_lease.outbox.execution_name == claim.outbox.execution_name


@pytest.mark.parametrize(
    ("execution_state", "error_code"),
    [
        ("FAILED", "WORKFLOW_EXECUTION_FAILED"),
        ("TIMED_OUT", "WORKFLOW_EXECUTION_TIMED_OUT"),
        ("ABORTED", "WORKFLOW_EXECUTION_ABORTED"),
    ],
)
def test_terminal_execution_failure_fails_dispatching_job_safely(
    execution_state: str, error_code: str
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    failed = reconcile_dispatch(
        dispatch.job,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(dispatch.outbox.execution_name, execution_state),  # type: ignore[arg-type],
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    assert failed.state == "FAILED"
    assert failed.job.status == "FAILED"
    assert failed.job.error_code == error_code
    assert failed.job.execution_failure_state == execution_state
    assert failed.outbox.status == "CONFIRMED"
    assert failed.outbox.lease_token is None
    assert failed.outbox.lease_expires_at is None
    assert failed.job.status != "INFEASIBLE"

    repeated = record_workflow_execution_failure(
        failed.job,
        failed.outbox,
        observation=ExecutionObservation(failed.outbox.execution_name, execution_state),  # type: ignore[arg-type]
        now=102,
        dispatcher_lease_epoch=failed.outbox.lease_epoch,
    )
    assert repeated == failed


@pytest.mark.parametrize(
    ("execution_state", "error_code"),
    [
        ("FAILED", "WORKFLOW_EXECUTION_FAILED"),
        ("TIMED_OUT", "WORKFLOW_EXECUTION_TIMED_OUT"),
        ("ABORTED", "WORKFLOW_EXECUTION_ABORTED"),
    ],
)
def test_confirmed_execution_failure_before_worker_claim_is_terminal_and_idempotent(
    execution_state: str, error_code: str
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    confirmed = reconcile_dispatch(
        dispatch.job,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "RUNNING"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    assert confirmed.job.status == "DISPATCHING"
    assert confirmed.job.worker_token is None
    assert confirmed.outbox.status == "CONFIRMED"

    observation = ExecutionObservation(confirmed.outbox.execution_name, execution_state)  # type: ignore[arg-type]
    failed = record_workflow_execution_failure(
        confirmed.job,
        confirmed.outbox,
        observation=observation,
        now=102,
        dispatcher_lease_epoch=confirmed.outbox.lease_epoch,
    )
    assert failed.state == "FAILED"
    assert failed.job.status == "FAILED"
    assert failed.job.error_code == error_code
    assert failed.job.status != "INFEASIBLE"
    assert failed.outbox == confirmed.outbox
    assert failed.outbox.status == "CONFIRMED"
    assert (
        record_workflow_execution_failure(
            failed.job,
            failed.outbox,
            observation=observation,
            now=103,
            dispatcher_lease_epoch=failed.outbox.lease_epoch,
        )
        == failed
    )

    conflicting_state = "TIMED_OUT" if execution_state != "TIMED_OUT" else "ABORTED"
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            failed.job,
            failed.outbox,
            observation=ExecutionObservation(
                failed.outbox.execution_name,
                conflicting_state,  # type: ignore[arg-type]
            ),
            now=104,
            dispatcher_lease_epoch=failed.outbox.lease_epoch,
        )
    assert failed.job.status == "FAILED"
    assert failed.job.error_code == error_code
    assert failed.outbox.status == "CONFIRMED"


@pytest.mark.parametrize("execution_state", ["FAILED", "TIMED_OUT", "ABORTED"])
def test_terminal_execution_failure_defers_while_worker_lease_is_live(
    execution_state: str,
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    deferred = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(dispatch.outbox.execution_name, execution_state),  # type: ignore[arg-type],
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    assert deferred.state == "DEFERRED"
    assert deferred.job.status == "RUNNING"
    assert deferred.job.worker_token == active_worker.worker_token
    assert deferred.job.lease_expires_at == active_worker.lease_expires_at
    assert deferred.job.error_code == f"WORKFLOW_EXECUTION_{execution_state}"
    assert deferred.outbox.status == "CONFIRMED"

    repeated = record_workflow_execution_failure(
        deferred.job,
        deferred.outbox,
        observation=ExecutionObservation(deferred.outbox.execution_name, execution_state),  # type: ignore[arg-type]
        now=111,
        dispatcher_lease_epoch=deferred.outbox.lease_epoch,
    )
    assert repeated.state == "DEFERRED"
    assert repeated.job == deferred.job
    assert repeated.outbox == deferred.outbox

    result = {"assignments": []}
    published = publish_result(
        deferred.job,
        worker_token=deferred.job.worker_token,
        outcome="SUCCEEDED",
        result_id="worker-result",
        result=result,
        result_digest=digest_result(result),
        now=120,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(deferred.job, result),
        worker_epoch=deferred.job.worker_epoch,
    )
    assert published.status == "SUCCEEDED"
    assert published.error_code is None
    assert published.execution_failure_state is None
    assert published.execution_failure_name is None
    assert published.execution_failure_generation is None


@pytest.mark.parametrize("execution_state", ["FAILED", "TIMED_OUT", "ABORTED"])
def test_pending_workflow_failure_freezes_heartbeat_but_allows_result_until_original_expiry(
    execution_state: str,
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    pending = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(
            dispatch.outbox.execution_name,
            execution_state,  # type: ignore[arg-type]
        ),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    original_expiry = active_worker.lease_expires_at
    original_token = active_worker.worker_token
    assert pending.job.lease_expires_at == original_expiry
    assert pending.job.worker_token == original_token
    before_rejected_heartbeat = pending.job

    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            pending.job,
            worker_token=pending.job.worker_token,
            now=111,
            lease_until=original_expiry + 60,  # type: ignore[operator],
            worker_epoch=pending.job.worker_epoch,
        )
    assert pending.job.lease_expires_at == original_expiry
    assert pending.job.worker_token == original_token
    assert pending.job == before_rejected_heartbeat

    repeated = record_workflow_execution_failure(
        pending.job,
        pending.outbox,
        observation=ExecutionObservation(pending.outbox.execution_name, execution_state),  # type: ignore[arg-type]
        now=112,
        dispatcher_lease_epoch=pending.outbox.lease_epoch,
    )
    before_repeated_rejected_heartbeat = repeated.job
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            repeated.job,
            worker_token=repeated.job.worker_token,
            now=113,
            lease_until=original_expiry + 120,  # type: ignore[operator],
            worker_epoch=repeated.job.worker_epoch,
        )
    assert repeated.job.lease_expires_at == original_expiry
    assert repeated.job.worker_token == original_token
    assert repeated.job == before_repeated_rejected_heartbeat

    result = {"assignments": []}
    published = publish_result(
        repeated.job,
        worker_token=repeated.job.worker_token,
        outcome="SUCCEEDED",
        result_id="bounded-grace-result",
        result=result,
        result_digest=digest_result(result),
        now=original_expiry - 1,  # type: ignore[operator]
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(repeated.job, result),
        worker_epoch=repeated.job.worker_epoch,
    )
    assert published.status == "SUCCEEDED"
    assert published.execution_failure_state is None


def test_publication_at_original_lease_expiry_is_rejected_before_recovery() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=10)
    pending = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "TIMED_OUT"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    result = {"assignments": []}
    with pytest.raises(WorkflowConflict):
        publish_result(
            pending.job,
            worker_token=pending.job.worker_token,
            outcome="SUCCEEDED",
            result_id="expired-result",
            result=result,
            result_digest=digest_result(result),
            now=active_worker.lease_expires_at,  # type: ignore[arg-type]
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(pending.job, result),
            worker_epoch=pending.job.worker_epoch,
        )


def test_pending_failure_rejects_other_execution_identity_without_mutation() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    pending = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "FAILED"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            pending.job,
            pending.outbox,
            observation=ExecutionObservation("seat-another-execution", "FAILED"),
            now=111,
            dispatcher_lease_epoch=pending.outbox.lease_epoch,
        )
    other_generation = replace(pending.job, dispatch_generation=pending.job.dispatch_generation + 1)
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            other_generation,
            pending.outbox,
            observation=ExecutionObservation(pending.outbox.execution_name, "FAILED"),
            now=111,
            dispatcher_lease_epoch=pending.outbox.lease_epoch,
        )
    assert pending.job.execution_failure_name == pending.outbox.execution_name
    assert pending.job.execution_failure_generation == pending.outbox.generation
    assert pending.job.worker_token == active_worker.worker_token
    assert pending.outbox.status == "CONFIRMED"


@pytest.mark.parametrize(
    ("execution_state", "error_code"),
    [
        ("FAILED", "WORKFLOW_EXECUTION_FAILED"),
        ("TIMED_OUT", "WORKFLOW_EXECUTION_TIMED_OUT"),
        ("ABORTED", "WORKFLOW_EXECUTION_ABORTED"),
    ],
)
def test_expired_worker_is_fenced_after_deferred_execution_failure(
    execution_state: str, error_code: str
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=10)
    deferred = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(dispatch.outbox.execution_name, execution_state),  # type: ignore[arg-type],
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    assert deferred.state == "DEFERRED"
    failed = recover_expired_worker(
        deferred.job,
        now=115,
        max_attempts=4,
        base_delay_seconds=5,
        max_delay_seconds=30,
        worker_epoch=deferred.job.worker_epoch,
        worker_token=deferred.job.worker_token,
    )
    assert failed.status == "FAILED"
    assert failed.error_code == error_code
    assert failed.worker_token is None
    assert failed.lease_expires_at is None
    assert failed.dispatch_generation == active_worker.dispatch_generation
    with pytest.raises(WorkflowConflict):
        publish_result(
            failed,
            worker_token=failed.worker_token,
            outcome="INFEASIBLE",
            result_id="late-result",
            result={"diagnosis": []},
            result_digest=digest_result({"diagnosis": []}),
            now=116,
            current_revision=4,
            current_accepted_plan_id=None,
            worker_epoch=failed.worker_epoch,
        )


def test_pending_workflow_failure_worker_error_does_not_enqueue_retry() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active_worker = claim_worker(dispatch.job, claim_nonce="worker-A", now=105, lease_seconds=30)
    deferred = reconcile_dispatch(
        active_worker,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=110,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "ABORTED"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    failed = fail_worker(
        deferred.job,
        worker_token=deferred.job.worker_token,
        now=111,
        error_code="WORKER_INTERRUPTED",
        retryable=True,
        max_attempts=4,
        base_delay_seconds=5,
        max_delay_seconds=30,
        worker_epoch=deferred.job.worker_epoch,
    )
    assert failed.status == "FAILED"
    assert failed.error_code == "WORKFLOW_EXECUTION_ABORTED"
    assert failed.dispatch_generation == active_worker.dispatch_generation
    assert failed.worker_token is None


@pytest.mark.parametrize("execution_state", ["RUNNING", "SUCCEEDED", "ABSENT", "UNKNOWN"])
def test_nonfailure_observations_cannot_be_recorded_as_execution_failure(
    execution_state: str,
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            dispatch.job,
            dispatch.outbox,
            observation=ExecutionObservation(dispatch.outbox.execution_name, execution_state),  # type: ignore[arg-type]
            now=101,
            dispatcher_lease_token=dispatch.outbox.lease_token,
            dispatcher_lease_epoch=dispatch.outbox.lease_epoch,
        )


def test_execution_failure_rejects_stale_identity_dispatcher_and_terminal_success() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=10
    )
    reclaimed = claim_dispatch(
        dispatch.job, dispatch.outbox, claim_nonce="dispatcher-B", now=110, lease_seconds=10
    )
    with pytest.raises(WorkflowConflict):
        reconcile_dispatch(
            reclaimed.job,
            reclaimed.outbox,
            lease_token=dispatch.outbox.lease_token or "",
            now=111,
            observation=ExecutionObservation(reclaimed.outbox.execution_name, "FAILED"),
            lease_epoch=dispatch.outbox.lease_epoch,
        )
    with pytest.raises(WorkflowConflict):
        reconcile_dispatch(
            reclaimed.job,
            reclaimed.outbox,
            lease_token=reclaimed.outbox.lease_token,
            now=111,
            observation=ExecutionObservation("seat-wrong-generation", "FAILED"),
            lease_epoch=reclaimed.outbox.lease_epoch,
        )

    confirmed = reconcile_dispatch(
        reclaimed.job,
        reclaimed.outbox,
        lease_token=reclaimed.outbox.lease_token,
        now=111,
        observation=ExecutionObservation(reclaimed.outbox.execution_name, "RUNNING"),
        lease_epoch=reclaimed.outbox.lease_epoch,
    )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            confirmed.job,
            confirmed.outbox,
            observation=ExecutionObservation(confirmed.outbox.execution_name, "FAILED"),
            now=112,
            dispatcher_lease_token="dispatcher-B",
            dispatcher_lease_epoch=confirmed.outbox.lease_epoch,
        )

    live_dispatch = claim_dispatch(
        job(job_id="job-2"),
        replace(outbox(), job_id="job-2", execution_name=execution_name_for_job("job-2", 1)),
        claim_nonce="dispatcher-C",
        now=100,
        lease_seconds=30,
    )
    worker = claim_worker(live_dispatch.job, claim_nonce="worker-C", now=101, lease_seconds=30)
    successful = publish_result(
        worker,
        worker_token=worker.worker_token,
        outcome="SUCCEEDED",
        result_id="result-2",
        result={"assignments": []},
        result_digest=digest_result({"assignments": []}),
        now=102,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(worker, {"assignments": []}),
        worker_epoch=worker.worker_epoch,
    )
    confirmed_success = replace(
        live_dispatch.outbox,
        status="CONFIRMED",
        confirmed_by_token="dispatcher-C",
        confirmed_by_epoch=live_dispatch.outbox.lease_epoch,
        lease_token=None,
        lease_expires_at=None,
    )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            successful,
            confirmed_success,
            observation=ExecutionObservation(confirmed_success.execution_name, "ABORTED"),
            now=103,
            dispatcher_lease_epoch=confirmed_success.lease_epoch,
        )


def test_execution_failure_rejects_missing_worker_lease_and_conflicting_observation() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    no_lease = replace(dispatch.job, status="RUNNING", worker_token=None, lease_expires_at=None)
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            no_lease,
            dispatch.outbox,
            observation=ExecutionObservation(dispatch.outbox.execution_name, "FAILED"),
            now=101,
            dispatcher_lease_token=dispatch.outbox.lease_token,
            dispatcher_lease_epoch=dispatch.outbox.lease_epoch,
        )

    first = reconcile_dispatch(
        dispatch.job,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=101,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "FAILED"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            first.job,
            first.outbox,
            observation=ExecutionObservation(first.outbox.execution_name, "TIMED_OUT"),
            now=102,
            dispatcher_lease_epoch=first.outbox.lease_epoch,
        )


def test_claimed_outbox_is_confirmed_without_replacing_terminal_job() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    running = claim_worker(dispatch.job, claim_nonce="worker-A", now=101, lease_seconds=30)
    result = {"assignments": []}
    completed = publish_result(
        running,
        worker_token=running.worker_token,
        outcome="SUCCEEDED",
        result_id="result-1",
        result=result,
        result_digest=digest_result(result),
        now=102,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(running, result),
        worker_epoch=running.worker_epoch,
    )
    reconciled = reconcile_dispatch(
        completed,
        dispatch.outbox,
        lease_token=dispatch.outbox.lease_token,
        now=103,
        observation=ExecutionObservation(dispatch.outbox.execution_name, "FAILED"),
        lease_epoch=dispatch.outbox.lease_epoch,
    )
    assert reconciled.state == "STARTED"
    assert reconciled.job == completed
    assert reconciled.outbox.status == "CONFIRMED"
    assert reconciled.outbox.lease_token is None


def test_canonical_result_digest_is_stable_and_verification_is_bound() -> None:
    active = running_job()
    result = {"z": 1, "assignments": [{"householdId": "H1", "tableId": "T1"}]}
    same_data_different_key_order = {
        "assignments": [{"tableId": "T1", "householdId": "H1"}],
        "z": 1,
    }
    digest = digest_result(result)
    assert canonical_result_bytes(result) == canonical_result_bytes(same_data_different_key_order)
    assert digest_result(result) == digest_result(same_data_different_key_order)

    accepted = publish_result(
        active,
        worker_token=active.worker_token,
        outcome="SUCCEEDED",
        result_id="result-verified",
        result=result,
        result_digest=digest,
        now=120,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(active, result),
        worker_epoch=active.worker_epoch,
    )
    assert accepted.status == "SUCCEEDED"
    assert accepted.result_digest == digest


@pytest.mark.parametrize(
    "record_changes",
    [
        {"job_id": "another-job"},
        {"candidate_result_digest": "0" * 64},
        {"outcome": "FAIL"},
    ],
)
def test_success_rejects_nonmatching_verification_record(
    record_changes: dict[str, object],
) -> None:
    active = running_job()
    result = {"assignments": []}
    record = replace(verified_result(active, result), **record_changes)
    with pytest.raises(WorkflowConflict):
        publish_result(
            active,
            worker_token=active.worker_token,
            outcome="SUCCEEDED",
            result_id="result-1",
            result=result,
            result_digest=digest_result(result),
            now=120,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=record,
            worker_epoch=active.worker_epoch,
        )


def test_repair_acceptance_and_rejection_are_exclusive_state_transitions() -> None:
    accepted = accept_repair_proposal(
        proposal(),
        head(),
        expected_revision=4,
        candidate_plan_id="candidate-plan",
        candidate_plan_version=2,
        next_revision=next_revision(),
    )
    assert accepted.proposal.decision == "ACCEPTED"
    assert accepted.event_head.current_revision == 5
    assert accepted.event_head.accepted_plan_id == "candidate-plan"
    with pytest.raises(WorkflowConflict):
        reject_repair_proposal(accepted.proposal, accepted.event_head)

    rejected = reject_repair_proposal(proposal(), head())
    assert rejected.proposal.decision == "REJECTED"
    assert rejected.event_head == head()
    assert rejected.next_revision is None
    with pytest.raises(WorkflowConflict):
        accept_repair_proposal(
            rejected.proposal,
            rejected.event_head,
            expected_revision=4,
            candidate_plan_id="candidate-plan",
            candidate_plan_version=2,
            next_revision=next_revision(),
        )


def test_competing_repair_accept_and_reject_have_exactly_one_winner() -> None:
    state: dict[str, object] = {"proposal": proposal(), "head": head()}

    def accept() -> None:
        transition = accept_repair_proposal(
            state["proposal"],  # type: ignore[arg-type]
            state["head"],  # type: ignore[arg-type]
            expected_revision=4,
            candidate_plan_id="candidate-plan",
            candidate_plan_version=2,
            next_revision=next_revision(),
        )
        state["proposal"], state["head"] = transition.proposal, transition.event_head

    def reject() -> None:
        transition = reject_repair_proposal(
            state["proposal"],  # type: ignore[arg-type]
            state["head"],  # type: ignore[arg-type]
        )
        state["proposal"], state["head"] = transition.proposal, transition.event_head

    results = run_serialized_race(accept, reject)
    assert sum(results) == 1
    current_proposal = state["proposal"]
    current_head = state["head"]
    if current_proposal.decision == "ACCEPTED":  # type: ignore[union-attr]
        assert current_head.current_revision == 5  # type: ignore[union-attr]
        assert current_head.accepted_plan_id == "candidate-plan"  # type: ignore[union-attr]
    else:
        assert current_proposal.decision == "REJECTED"  # type: ignore[union-attr]
        assert current_head == head()


def test_cancellation_races_dispatch_claim_without_partial_state() -> None:
    current: dict[str, object] = {"job": job(), "outbox": outbox()}

    def dispatch() -> None:
        transition = claim_dispatch(
            current["job"],  # type: ignore[arg-type]
            current["outbox"],  # type: ignore[arg-type]
            claim_nonce="dispatcher-A",
            now=100,
            lease_seconds=30,
        )
        current["job"], current["outbox"] = transition.job, transition.outbox

    def cancel() -> None:
        transition = cancel_job(
            current["job"],  # type: ignore[arg-type]
            current["outbox"],  # type: ignore[arg-type]
        )
        current["job"], current["outbox"] = transition.job, transition.outbox

    results = run_serialized_race(dispatch, cancel)
    assert sum(results) == 1
    current_job, current_outbox = current["job"], current["outbox"]
    if current_job.status == "CANCELLED":  # type: ignore[union-attr]
        assert current_outbox.status == "CANCELLED"  # type: ignore[union-attr]
    else:
        assert current_job.status == "DISPATCHING"  # type: ignore[union-attr]
        assert current_outbox.status == "CLAIMED"  # type: ignore[union-attr]


@pytest.mark.parametrize("expired", [False, True])
def test_only_one_worker_claim_wins_concurrently(expired: bool) -> None:
    if expired:
        current_job = replace(running_job(now=100), lease_expires_at=110)
        now = 110
    else:
        current_job = dispatched_job()
        now = 100
    current: dict[str, object] = {"job": current_job}

    def claim(token: str) -> None:
        current["job"] = claim_worker(
            current["job"],  # type: ignore[arg-type]
            claim_nonce=token,
            now=now,
            lease_seconds=30,
        )

    results = run_serialized_race(lambda: claim("worker-A"), lambda: claim("worker-B"))
    assert sum(results) == 1
    assert current["job"].status == "RUNNING"  # type: ignore[union-attr]
    assert current["job"].worker_token not in {None, "worker-A", "worker-B"}  # type: ignore[union-attr]


def test_old_worker_cannot_fail_or_publish_after_lease_reclamation() -> None:
    first = running_job(now=100)
    replacement = claim_worker(first, claim_nonce="worker-B", now=130, lease_seconds=30)
    result = {"assignments": []}

    with pytest.raises(WorkflowConflict):
        fail_worker(
            replacement,
            worker_token=first.worker_token or "",
            now=131,
            error_code="WORKER_INTERRUPTED",
            retryable=False,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            worker_epoch=first.worker_epoch,
        )
    with pytest.raises(WorkflowConflict):
        publish_result(
            replacement,
            worker_token=first.worker_token or "",
            outcome="SUCCEEDED",
            result_id="stale-worker-result",
            result=result,
            result_digest=digest_result(result),
            now=131,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(replacement, result),
            worker_epoch=first.worker_epoch,
        )

    assert replacement.status == "RUNNING"
    assert replacement.worker_token != first.worker_token
    assert replacement.result_id is None


def test_cancellation_cannot_overwrite_a_worker_claim() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    current: dict[str, object] = {"job": dispatch.job, "outbox": dispatch.outbox}

    def worker_claim() -> None:
        current["job"] = claim_worker(
            current["job"],  # type: ignore[arg-type]
            claim_nonce="worker-A",
            now=101,
            lease_seconds=30,
        )

    def cancel() -> None:
        transition = cancel_job(
            current["job"],  # type: ignore[arg-type]
            current["outbox"],  # type: ignore[arg-type]
        )
        current["job"], current["outbox"] = transition.job, transition.outbox

    results = run_serialized_race(worker_claim, cancel)
    assert results == (True, False) or results == (False, True)
    assert current["job"].status == "RUNNING"  # type: ignore[union-attr]
    assert current["outbox"].status == "CLAIMED"  # type: ignore[union-attr]


def test_cancellation_races_worker_completion_without_changing_completed_state() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    confirmed_outbox = confirm_dispatch(
        dispatch.outbox,
        lease_token=(dispatch.outbox.lease_token or dispatch.outbox.confirmed_by_token or ""),
        now=101,
        lease_epoch=(
            dispatch.outbox.confirmed_by_epoch
            if dispatch.outbox.confirmed_by_epoch is not None
            else dispatch.outbox.lease_epoch
        ),
    )
    running = claim_worker(dispatch.job, claim_nonce="worker-A", now=102, lease_seconds=30)
    current: dict[str, object] = {"job": running, "outbox": confirmed_outbox}

    def complete() -> None:
        active = current["job"]
        result = {"assignments": []}
        current["job"] = publish_result(
            active,  # type: ignore[arg-type],
            worker_token=active.worker_token,
            outcome="SUCCEEDED",
            result_id="completion-race-result",
            result=result,
            result_digest=digest_result(result),
            now=103,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(running, result),
            worker_epoch=active.worker_epoch,
        )

    def cancel() -> None:
        transition = cancel_job(
            current["job"],  # type: ignore[arg-type]
            current["outbox"],  # type: ignore[arg-type]
        )
        current["job"], current["outbox"] = transition.job, transition.outbox

    outcomes = run_serialized_race(complete, cancel)
    assert sum(outcomes) == 1
    assert current["job"].status == "SUCCEEDED"  # type: ignore[union-attr]
    assert current["job"].result_id == "completion-race-result"  # type: ignore[union-attr]
    assert current["outbox"].status == "CONFIRMED"  # type: ignore[union-attr]


def test_late_dispatch_failure_races_worker_completion_without_corrupting_state() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    current: dict[str, object] = {"job": claim.job, "outbox": claim.outbox}

    def worker_complete() -> None:
        active = claim_worker(
            current["job"],  # type: ignore[arg-type]
            claim_nonce="worker-A",
            now=101,
            lease_seconds=30,
        )
        result = {"assignments": []}
        current["job"] = publish_result(
            active,
            worker_token=active.worker_token,
            outcome="SUCCEEDED",
            result_id="race-result",
            result=result,
            result_digest=digest_result(result),
            now=102,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, result),
            worker_epoch=active.worker_epoch,
        )

    def dispatch_failure() -> None:
        transition = record_dispatch_failure(
            current["job"],  # type: ignore[arg-type]
            current["outbox"],  # type: ignore[arg-type]
            lease_token=current["outbox"].lease_token,
            now=102,
            error_code="DISPATCH_TIMEOUT",
            retryable=True,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=current["outbox"].lease_epoch,
        )
        current["job"], current["outbox"] = transition.job, transition.outbox

    results = run_serialized_race(worker_complete, dispatch_failure)
    assert sum(results) == 1
    current_job, current_outbox = current["job"], current["outbox"]
    if current_job.status == "SUCCEEDED":  # type: ignore[union-attr]
        assert current_job.result_id == "race-result"  # type: ignore[union-attr]
        assert current_outbox.status == "CLAIMED"  # type: ignore[union-attr]
    else:
        assert current_job.status == "QUEUED"  # type: ignore[union-attr]
        assert current_outbox.status == "PENDING"  # type: ignore[union-attr]


def test_non_retryable_dispatch_failure_is_terminal_immediately() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    failed = record_dispatch_failure(
        claim.job,
        claim.outbox,
        lease_token=claim.outbox.lease_token,
        now=101,
        error_code="INVALID_WORKFLOW_INPUT",
        retryable=False,
        max_attempts=5,
        base_delay_seconds=1,
        max_delay_seconds=10,
        lease_epoch=claim.outbox.lease_epoch,
    )
    assert failed.job.status == "FAILED"
    assert failed.outbox.status == "DEAD"


def test_worker_claim_duplicate_execution_and_heartbeat() -> None:
    active = running_job()
    assert claim_worker(active, claim_nonce="worker-A", now=120, lease_seconds=30) == active
    with pytest.raises(WorkflowConflict):
        claim_worker(active, claim_nonce="worker-B", now=120, lease_seconds=30)
    extended = heartbeat_worker(
        active,
        worker_token=active.worker_token,
        now=120,
        lease_until=180,
        worker_epoch=active.worker_epoch,
    )
    assert extended.lease_expires_at == 180


def test_expired_worker_lease_recovers_to_new_generation() -> None:
    active = running_job(now=110)
    retry = recover_expired_worker(
        active,
        now=140,
        max_attempts=3,
        base_delay_seconds=4,
        max_delay_seconds=20,
        worker_epoch=active.worker_epoch,
        worker_token=active.worker_token,
    )
    assert retry.status == "QUEUED"
    assert retry.retry_at == 144
    assert retry.dispatch_generation == 2
    assert retry.worker_token is None
    next_outbox = new_dispatch_outbox(retry, now=140)
    assert next_outbox.generation == 2
    assert next_outbox.available_at == 144


def test_expired_worker_lease_exhaustion_becomes_failed() -> None:
    active = replace(running_job(now=110), attempt_count=3)
    failed = recover_expired_worker(
        active,
        now=140,
        max_attempts=3,
        base_delay_seconds=4,
        max_delay_seconds=20,
        worker_epoch=active.worker_epoch,
        worker_token=active.worker_token,
    )
    assert failed.status == "FAILED"
    assert failed.error_code == "WORKER_LEASE_EXPIRED"
    assert failed.retry_at is None


def test_retryable_worker_failure_requeues_with_capped_backoff() -> None:
    active = replace(running_job(now=110), attempt_count=3)
    retry = fail_worker(
        active,
        worker_token=active.worker_token,
        now=120,
        error_code="WORKER_INTERRUPTED",
        retryable=True,
        max_attempts=5,
        base_delay_seconds=3,
        max_delay_seconds=10,
        worker_epoch=active.worker_epoch,
    )
    assert retry.status == "QUEUED"
    assert retry.retry_at == 130
    assert retry.dispatch_generation == 2


def test_duplicate_worker_result_is_idempotent_but_conflicting_result_is_rejected() -> None:
    active = running_job()
    result = {"assignments": [{"householdId": "H1", "tableId": "T1"}]}
    digest = digest_result(result)
    verification = verified_result(active, result)
    finished = publish_result(
        active,
        worker_token=active.worker_token,
        outcome="SUCCEEDED",
        result_id="result-1",
        result=result,
        result_digest=digest,
        now=120,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verification,
        worker_epoch=active.worker_epoch,
    )
    assert finished.status == "SUCCEEDED"
    assert (
        publish_result(
            finished,
            worker_token=finished.worker_token,
            outcome="SUCCEEDED",
            result_id="result-1",
            result=result,
            result_digest=digest,
            now=121,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verification,
            worker_epoch=finished.worker_epoch,
        )
        == finished
    )
    with pytest.raises(WorkflowConflict):
        publish_result(
            finished,
            worker_token=finished.worker_token,
            outcome="SUCCEEDED",
            result_id="result-2",
            result=result,
            result_digest=digest_result({"assignments": []}),
            now=121,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verification,
            worker_epoch=finished.worker_epoch,
        )


def test_same_result_digest_with_different_terminal_outcome_conflicts() -> None:
    active = running_job()
    result = {"diagnostics": ["no_feasible_assignment"]}
    digest = digest_result(result)
    infeasible = publish_result(
        active,
        worker_token=active.worker_token,
        outcome="INFEASIBLE",
        result_id="diagnosis-1",
        result=result,
        result_digest=digest,
        now=120,
        current_revision=4,
        current_accepted_plan_id=None,
        worker_epoch=active.worker_epoch,
    )

    with pytest.raises(WorkflowConflict):
        publish_result(
            infeasible,
            worker_token=infeasible.worker_token,
            outcome="SUCCEEDED",
            result_id="diagnosis-1",
            result=result,
            result_digest=digest,
            now=121,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, result),
            worker_epoch=infeasible.worker_epoch,
        )


def test_result_publication_requires_matching_digest() -> None:
    result = {"assignments": []}
    with pytest.raises(WorkflowConflict):
        publish_result(
            running_job(),
            worker_token=running_job().worker_token,
            outcome="SUCCEEDED",
            result_id="result-1",
            result=result,
            result_digest="not-a-digest",
            now=120,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(running_job(), result),
            worker_epoch=running_job().worker_epoch,
        )


def test_changed_result_contents_do_not_match_previous_digest() -> None:
    first_result = {"assignments": [{"householdId": "H1", "tableId": "T1"}]}
    changed_result = {"assignments": [{"householdId": "H1", "tableId": "T2"}]}
    active = running_job()
    with pytest.raises(WorkflowConflict):
        publish_result(
            active,
            worker_token=active.worker_token,
            outcome="SUCCEEDED",
            result_id="result-1",
            result=changed_result,
            result_digest=digest_result(first_result),
            now=120,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, first_result),
            worker_epoch=active.worker_epoch,
        )


def test_stale_revision_and_stale_accepted_plan_reject_result_publication() -> None:
    solve = running_job()
    revision_result = {"assignments": ["stale-revision"]}
    stale_revision = publish_result(
        solve,
        worker_token=solve.worker_token,
        outcome="SUCCEEDED",
        result_id="result-stale-revision",
        result=revision_result,
        result_digest=digest_result(revision_result),
        now=120,
        current_revision=5,
        current_accepted_plan_id=None,
        verification_record=verified_result(solve, revision_result),
        worker_epoch=solve.worker_epoch,
    )
    assert stale_revision.status == "STALE"
    assert stale_revision.result_id is None
    assert stale_revision.error_code == "STALE_REVISION"

    repair_job = replace(solve, operation="repair", base_plan_id="base-plan")
    base_result = {"assignments": ["stale-base"]}
    stale_base = publish_result(
        repair_job,
        worker_token=repair_job.worker_token,
        outcome="SUCCEEDED",
        result_id="result-stale-base",
        result=base_result,
        result_digest=digest_result(base_result),
        now=120,
        current_revision=4,
        current_accepted_plan_id="newer-plan",
        verification_record=verified_result(repair_job, base_result),
        worker_epoch=repair_job.worker_epoch,
    )
    assert stale_base.status == "STALE"
    assert stale_base.result_id is None
    assert stale_base.error_code == "STALE_BASE_PLAN"


def test_infeasible_is_a_business_outcome_distinct_from_failure() -> None:
    active = running_job()
    diagnosis = {"reasons": ["hard_conflict"]}
    infeasible = publish_result(
        active,
        worker_token=active.worker_token,
        outcome="INFEASIBLE",
        result_id="diagnosis-1",
        result=diagnosis,
        result_digest=digest_result(diagnosis),
        now=120,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=None,
        worker_epoch=active.worker_epoch,
    )
    assert infeasible.status == "INFEASIBLE"

    with pytest.raises(WorkflowConflict):
        publish_result(
            running_job(),
            worker_token=running_job().worker_token,
            outcome="SUCCEEDED",
            result_id="unverified",
            result={"assignments": []},
            result_digest=digest_result({"assignments": []}),
            now=120,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=None,
            worker_epoch=running_job().worker_epoch,
        )

    failed = fail_worker(
        running_job(),
        worker_token=running_job().worker_token,
        now=120,
        error_code="SOLVER_TIMEOUT",
        retryable=False,
        max_attempts=3,
        base_delay_seconds=1,
        max_delay_seconds=5,
        worker_epoch=running_job().worker_epoch,
    )
    assert failed.status == "FAILED"
    assert failed.status != infeasible.status


def test_duplicate_expired_dispatch_failure_cannot_mutate_terminal_records() -> None:
    claim = claim_dispatch(job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30)
    confirmed = confirm_dispatch(
        claim.outbox,
        lease_token=(claim.outbox.lease_token or claim.outbox.confirmed_by_token or ""),
        now=101,
        lease_epoch=(
            claim.outbox.confirmed_by_epoch
            if claim.outbox.confirmed_by_epoch is not None
            else claim.outbox.lease_epoch
        ),
    )
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            claim.job,
            confirmed,
            lease_token=confirmed.lease_token,
            now=101,
            error_code="DISPATCH_UNAVAILABLE",
            retryable=True,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
            lease_epoch=confirmed.lease_epoch,
        )


def test_cancel_is_only_allowed_before_dispatch_and_terminal_states_are_immutable() -> None:
    cancelled = cancel_job(job(), outbox())
    assert cancelled.job.status == "CANCELLED"
    assert cancelled.outbox.status == "CANCELLED"
    with pytest.raises(WorkflowConflict):
        cancel_job(dispatched_job(), outbox(status="CLAIMED", lease_token="dispatcher-A"))
    with pytest.raises(WorkflowConflict):
        claim_worker(cancelled.job, claim_nonce="worker-A", now=120, lease_seconds=30)


def test_job_deadline_is_created_once_and_is_immutable() -> None:
    created = job()
    assert MAX_JOB_EXECUTION_DURATION_SECONDS == 600
    assert created.execution_deadline_at == created.created_at + MAX_JOB_EXECUTION_DURATION_SECONDS
    with pytest.raises(FrozenInstanceError):
        created.execution_deadline_at = 999  # type: ignore[misc]


def test_worker_claim_duration_is_bounded_and_capped_by_deadline() -> None:
    active = claim_worker(
        dispatched_job(),
        claim_nonce="worker-max",
        now=100,
        lease_seconds=MAX_WORKER_LEASE_SECONDS,
    )
    assert active.lease_expires_at == 100 + MAX_WORKER_LEASE_SECONDS

    short_deadline = short_deadline_job()
    short_dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-short",
        now=100,
        lease_seconds=30,
    )
    capped = claim_worker(short_dispatch.job, claim_nonce="worker-short", now=100, lease_seconds=60)
    assert capped.lease_expires_at == 150


@pytest.mark.parametrize("lease_seconds", [0, -1, True, 1.5, "30", 61])
def test_worker_claim_rejects_invalid_or_excessive_lease_durations(lease_seconds: object) -> None:
    with pytest.raises(WorkflowConflict):
        claim_worker(
            dispatched_job(),
            claim_nonce="worker-invalid",
            now=100,
            lease_seconds=lease_seconds,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("lease_until", [True, 110.5, "120"])
def test_worker_heartbeat_rejects_invalid_absolute_expiry_without_mutation(
    lease_until: object,
) -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active = claim_worker(dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=30)
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            active,
            worker_token=active.worker_token,
            now=105,
            lease_until=lease_until,  # type: ignore[arg-type],
            worker_epoch=active.worker_epoch,
        )
    assert active.lease_expires_at == 130


def test_worker_claim_rejects_at_absolute_deadline() -> None:
    expired = replace(job(), created_at=-500, execution_deadline_at=100)
    with pytest.raises(WorkflowConflict):
        claim_worker(expired, claim_nonce="worker-late", now=100, lease_seconds=1)


def test_dispatcher_claim_duration_is_bounded() -> None:
    maximum = claim_dispatch(
        job(),
        outbox(),
        claim_nonce="dispatcher-max",
        now=100,
        lease_seconds=MAX_DISPATCHER_LEASE_SECONDS,
    )
    assert maximum.outbox.lease_expires_at == 100 + MAX_DISPATCHER_LEASE_SECONDS


@pytest.mark.parametrize("lease_seconds", [0, -1, True, 1.5, "30", 31])
def test_dispatcher_claim_rejects_invalid_or_excessive_lease_durations(
    lease_seconds: object,
) -> None:
    with pytest.raises(WorkflowConflict):
        claim_dispatch(
            job(),
            outbox(),
            claim_nonce="dispatcher-invalid",
            now=100,
            lease_seconds=lease_seconds,  # type: ignore[arg-type]
        )


def test_dispatch_claim_at_deadline_fails_job_without_starting_execution() -> None:
    short_deadline = short_deadline_job()
    claim = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-late",
        now=150,
        lease_seconds=30,
    )
    assert claim.job.status == "FAILED"
    assert claim.job.error_code == "JOB_DEADLINE_EXCEEDED"
    assert not claim.should_start_execution
    assert claim.outbox.status == "DEAD"
    assert claim.outbox.lease_token is None


def test_worker_heartbeat_is_bounded_to_one_maximum_lease_window() -> None:
    dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatcher-A", now=100, lease_seconds=30
    )
    active = claim_worker(dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=30)
    extended = heartbeat_worker(
        active,
        worker_token=active.worker_token,
        now=110,
        lease_until=110 + MAX_WORKER_LEASE_SECONDS,
        worker_epoch=active.worker_epoch,
    )
    assert extended.lease_expires_at == 110 + MAX_WORKER_LEASE_SECONDS

    before = extended
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            extended,
            worker_token=extended.worker_token,
            now=111,
            lease_until=111 + MAX_WORKER_LEASE_SECONDS + 1,
            worker_epoch=extended.worker_epoch,
        )
    assert extended == before


def test_worker_heartbeat_caps_repeated_extensions_at_job_deadline() -> None:
    short_deadline = short_deadline_job()
    dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-A",
        now=100,
        lease_seconds=30,
    )
    active = claim_worker(dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=20)
    first = heartbeat_worker(
        active,
        worker_token=active.worker_token,
        now=110,
        lease_until=170,
        worker_epoch=active.worker_epoch,
    )
    second = heartbeat_worker(
        first,
        worker_token=first.worker_token,
        now=130,
        lease_until=190,
        worker_epoch=first.worker_epoch,
    )
    assert first.lease_expires_at == 150
    assert second.lease_expires_at == 150

    before = second
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            second,
            worker_token=second.worker_token,
            now=150,
            lease_until=150,
            worker_epoch=second.worker_epoch,
        )
    assert second == before


def test_deadline_fences_legacy_lease_and_rejects_heartbeat_and_publication() -> None:
    short_deadline = short_deadline_job()
    dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-A",
        now=100,
        lease_seconds=30,
    )
    # Model a pre-policy persisted lease that exceeds the immutable deadline.
    active = replace(
        claim_worker(dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=30),
        lease_expires_at=180,
    )
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            active,
            worker_token=active.worker_token,
            now=150,
            lease_until=180,
            worker_epoch=active.worker_epoch,
        )
    result = {"assignments": []}
    with pytest.raises(WorkflowConflict):
        publish_result(
            active,
            worker_token=active.worker_token,
            outcome="SUCCEEDED",
            result_id="deadline-result",
            result=result,
            result_digest=digest_result(result),
            now=150,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, result),
            worker_epoch=active.worker_epoch,
        )


def test_job_deadline_recovery_fences_worker_at_exact_boundary_and_is_idempotent() -> None:
    short_deadline = short_deadline_job()
    short_dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-result",
        now=100,
        lease_seconds=30,
    )
    active = claim_worker(short_dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=60)
    heartbeated = heartbeat_worker(
        active,
        worker_token=active.worker_token,
        now=110,
        lease_until=170,
        worker_epoch=active.worker_epoch,
    )
    assert heartbeated.lease_expires_at == 150

    with pytest.raises(WorkflowConflict):
        recover_expired_worker(
            heartbeated,
            now=149,
            max_attempts=4,
            base_delay_seconds=5,
            max_delay_seconds=30,
            worker_epoch=heartbeated.worker_epoch,
            worker_token=heartbeated.worker_token,
        )
    failed = recover_expired_worker(
        heartbeated,
        now=150,
        max_attempts=4,
        base_delay_seconds=5,
        max_delay_seconds=30,
        worker_epoch=heartbeated.worker_epoch,
        worker_token=heartbeated.worker_token,
    )
    assert failed.status == "FAILED"
    assert failed.error_code == "JOB_DEADLINE_EXCEEDED"
    assert failed.worker_token is None
    assert failed.lease_expires_at is None
    assert (
        recover_expired_worker(
            failed,
            now=151,
            max_attempts=4,
            base_delay_seconds=5,
            max_delay_seconds=30,
            worker_epoch=failed.worker_epoch,
            worker_token=failed.worker_token,
        )
        == failed
    )
    with pytest.raises(WorkflowConflict):
        publish_result(
            failed,
            worker_token=failed.worker_token,
            outcome="SUCCEEDED",
            result_id="late-deadline-result",
            result={"assignments": []},
            result_digest=digest_result({"assignments": []}),
            now=151,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(failed, {"assignments": []}),
            worker_epoch=failed.worker_epoch,
        )


def test_deadline_recovery_fails_pending_or_claimed_dispatch() -> None:
    pending = outbox()
    recovered = recover_job_deadline(short_deadline_job(), pending, now=150)
    assert recovered.job.status == "FAILED"
    assert recovered.job.error_code == "JOB_DEADLINE_EXCEEDED"
    assert recovered.outbox.status == "DEAD"
    assert recovered.outbox.lease_token is None
    assert recover_job_deadline(recovered.job, recovered.outbox, now=151) == recovered

    short_dispatch_job = claim_dispatch(
        short_deadline_job(),
        outbox(),
        claim_nonce="dispatcher-deadline",
        now=100,
        lease_seconds=20,
    )
    overdue = short_dispatch_job.job
    overdue_outbox = replace(short_dispatch_job.outbox, lease_expires_at=180)
    claimed_recovery = recover_job_deadline(overdue, overdue_outbox, now=150)
    assert claimed_recovery.job.status == "FAILED"
    assert claimed_recovery.outbox.status == "DEAD"
    assert claimed_recovery.outbox.lease_token is None

    confirmed = replace(
        short_dispatch_job.outbox,
        status="CONFIRMED",
        confirmed_by_token="dispatcher-deadline",
        confirmed_by_epoch=short_dispatch_job.outbox.lease_epoch,
        lease_token=None,
        lease_expires_at=None,
    )
    confirmed_recovery = recover_job_deadline(overdue, confirmed, now=150)
    assert confirmed_recovery.job.status == "FAILED"
    assert confirmed_recovery.outbox == confirmed


def test_worker_retry_preserves_original_absolute_deadline() -> None:
    initial = job()
    running = claim_worker(dispatched_job(), claim_nonce="worker-A", now=100, lease_seconds=10)
    retried = recover_expired_worker(
        running,
        now=110,
        max_attempts=4,
        base_delay_seconds=1,
        max_delay_seconds=5,
        worker_epoch=running.worker_epoch,
        worker_token=running.worker_token,
    )
    assert retried.status == "QUEUED"
    assert retried.dispatch_generation == 2
    assert retried.execution_deadline_at == initial.execution_deadline_at

    next_outbox = new_dispatch_outbox(retried, now=retried.retry_at or 0)
    redispatched = claim_dispatch(
        retried, next_outbox, claim_nonce="dispatcher-B", now=111, lease_seconds=10
    )
    next_worker = claim_worker(redispatched.job, claim_nonce="worker-B", now=112, lease_seconds=10)
    assert next_worker.execution_deadline_at == initial.execution_deadline_at


def test_workflow_failure_at_job_deadline_skips_publication_grace_period() -> None:
    short_deadline = short_deadline_job()
    dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-A",
        now=100,
        lease_seconds=30,
    )
    confirmed = confirm_dispatch(
        dispatch.outbox,
        lease_token=(dispatch.outbox.lease_token or dispatch.outbox.confirmed_by_token or ""),
        now=110,
        lease_epoch=(
            dispatch.outbox.confirmed_by_epoch
            if dispatch.outbox.confirmed_by_epoch is not None
            else dispatch.outbox.lease_epoch
        ),
    )
    active = claim_worker(dispatch.job, claim_nonce="worker-A", now=110, lease_seconds=30)
    failed = record_workflow_execution_failure(
        active,
        confirmed,
        observation=ExecutionObservation(confirmed.execution_name, "TIMED_OUT"),
        now=150,
        dispatcher_lease_epoch=confirmed.lease_epoch,
    )
    assert failed.job.status == "FAILED"
    assert failed.job.error_code == "WORKFLOW_EXECUTION_TIMED_OUT"
    assert failed.job.worker_token is None
    assert failed.outbox == confirmed


def test_verified_result_published_before_deadline_remains_terminal() -> None:
    short_deadline = short_deadline_job()
    dispatch = claim_dispatch(
        short_deadline,
        outbox(),
        claim_nonce="dispatcher-result",
        now=100,
        lease_seconds=30,
    )
    active = claim_worker(dispatch.job, claim_nonce="worker-A", now=100, lease_seconds=60)
    result = {"assignments": []}
    published = publish_result(
        active,
        worker_token=active.worker_token,
        outcome="SUCCEEDED",
        result_id="before-deadline",
        result=result,
        result_digest=digest_result(result),
        now=149,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(active, result),
        worker_epoch=active.worker_epoch,
    )
    assert published.status == "SUCCEEDED"
    assert (
        publish_result(
            published,
            worker_token=published.worker_token,
            outcome="SUCCEEDED",
            result_id="before-deadline",
            result=result,
            result_digest=digest_result(result),
            now=150,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, result),
            worker_epoch=published.worker_epoch,
        )
        == published
    )


def test_worker_fencing_token_and_epoch_survive_reuse_and_retry() -> None:
    initial_dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="reused-dispatch-nonce", now=100, lease_seconds=30
    )
    first = claim_worker(
        initial_dispatch.job, claim_nonce="reused-worker-nonce", now=101, lease_seconds=10
    )
    assert first.worker_epoch == 1

    second = claim_worker(
        replace(first, lease_expires_at=111),
        claim_nonce="worker-claim-2",
        now=111,
        lease_seconds=10,
    )
    assert second.worker_epoch == 2
    assert second.worker_token != first.worker_token

    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            second,
            worker_token=first.worker_token or "",
            worker_epoch=first.worker_epoch,
            now=112,
            lease_until=120,
        )
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            second,
            worker_token=first.worker_token or "",
            worker_epoch=second.worker_epoch,
            now=112,
            lease_until=120,
        )
    with pytest.raises(WorkflowConflict):
        fail_worker(
            second,
            worker_token=first.worker_token or "",
            worker_epoch=first.worker_epoch,
            now=112,
            error_code="WORKER_INTERRUPTED",
            retryable=False,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
        )
    result = {"assignments": []}
    with pytest.raises(WorkflowConflict):
        publish_result(
            second,
            worker_token=first.worker_token or "",
            worker_epoch=first.worker_epoch,
            outcome="SUCCEEDED",
            result_id="stale-epoch-result",
            result=result,
            result_digest=digest_result(result),
            now=112,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(second, result),
        )
    with pytest.raises(WorkflowConflict):
        recover_expired_worker(
            second,
            worker_token=first.worker_token or "",
            worker_epoch=first.worker_epoch,
            now=112,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
        )

    current = heartbeat_worker(
        second,
        worker_token=second.worker_token or "",
        worker_epoch=second.worker_epoch,
        now=112,
        lease_until=120,
    )
    assert current.worker_epoch == 2
    assert current.lease_expires_at == 121


def test_repository_grants_are_independent_of_reused_caller_nonce() -> None:
    first_request = LeaseClaimRequest(
        "worker-request-1", "owner-1", "event-1", "job-1", 1, "worker"
    )
    second_request = LeaseClaimRequest(
        "worker-request-2", "owner-1", "event-1", "job-1", 1, "worker"
    )
    first = _test_grant(first_request, epoch=1)
    second = _test_grant(second_request, epoch=1)

    # The same out-of-band caller nonce is not a field in either request and
    # cannot derive or reproduce the repository-issued credential.
    reused_caller_nonce = "caller-controlled-value"
    assert reused_caller_nonce not in first.token
    assert reused_caller_nonce not in second.token
    assert first.token != second.token


def test_same_active_claim_request_replays_only_its_original_grant() -> None:
    active = running_job(now=100)
    replay = claim_worker(active, claim_nonce="worker-A", now=101, lease_seconds=30)

    assert replay == active
    assert replay.worker_token == active.worker_token
    assert replay.worker_epoch == active.worker_epoch

    with pytest.raises(WorkflowConflict):
        claim_worker(active, claim_nonce="different-request", now=101, lease_seconds=30)


def test_dispatcher_claim_replay_and_reclamation_require_new_request_id() -> None:
    first = claim_dispatch(
        job(), outbox(), claim_nonce="dispatch-request-1", now=100, lease_seconds=10
    )
    replay = claim_dispatch(
        first.job,
        first.outbox,
        claim_nonce="dispatch-request-1",
        now=101,
        lease_seconds=10,
    )
    assert replay.outbox.lease_token == first.outbox.lease_token
    assert replay.outbox.lease_epoch == first.outbox.lease_epoch

    with pytest.raises(WorkflowConflict):
        claim_dispatch(
            first.job,
            first.outbox,
            claim_nonce="dispatch-request-2",
            now=101,
            lease_seconds=10,
        )
    with pytest.raises(WorkflowConflict):
        claim_dispatch(
            first.job,
            first.outbox,
            claim_nonce="dispatch-request-1",
            now=110,
            lease_seconds=10,
        )

    replacement = claim_dispatch(
        first.job,
        first.outbox,
        claim_nonce="dispatch-request-3",
        now=110,
        lease_seconds=10,
    )
    assert replacement.outbox.lease_epoch == first.outbox.lease_epoch + 1
    assert replacement.outbox.lease_token != first.outbox.lease_token


def test_expired_claim_request_cannot_restore_old_token() -> None:
    active = running_job(now=100)
    with pytest.raises(WorkflowConflict):
        claim_worker(active, claim_nonce="worker-A", now=130, lease_seconds=30)

    replacement = claim_worker(active, claim_nonce="worker-B", now=130, lease_seconds=30)
    assert replacement.worker_epoch == active.worker_epoch + 1
    assert replacement.worker_token != active.worker_token


def test_worker_and_dispatcher_grants_cannot_be_exchanged() -> None:
    current = job()
    dispatch_request = LeaseClaimRequest(
        "dispatch-request", "owner-1", "event-1", "job-1", 1, "dispatcher"
    )
    worker_request = LeaseClaimRequest(
        "worker-request", "owner-1", "event-1", "job-1", 1, "worker"
    )
    dispatch_grant = _test_grant(dispatch_request, epoch=1)
    worker_grant = _test_grant(worker_request, epoch=1)

    with pytest.raises(WorkflowConflict):
        apply_worker_claim(current, grant=dispatch_grant, now=100, lease_seconds=30)
    with pytest.raises(WorkflowConflict):
        apply_dispatch_claim(
            current, outbox(), grant=worker_grant, now=100, lease_seconds=30
        )


def test_claim_grant_is_bound_to_authenticated_owner_and_job_scope() -> None:
    current = job()
    request = LeaseClaimRequest(
        "scoped-request", "owner-1", "event-1", "job-1", 1, "worker"
    )
    valid = _test_grant(request, epoch=1)
    invalid = LeaseClaimGrant(
        replace(request, owner_sub="owner-2"), valid.token, valid.epoch
    )

    with pytest.raises(WorkflowConflict):
        apply_worker_claim(current, grant=invalid, now=100, lease_seconds=30)
    assert current.status == "QUEUED"
    assert current.worker_epoch == 0


@pytest.mark.parametrize("invalid_epoch", [True, False, "1", 1.0, 0, -1])
def test_heartbeat_rejects_invalid_worker_epoch_without_mutation(invalid_epoch: object) -> None:
    active = running_job(now=100)
    before = active
    with pytest.raises(WorkflowConflict):
        heartbeat_worker(
            active,
            worker_token=active.worker_token or "",
            worker_epoch=invalid_epoch,  # type: ignore[arg-type]
            now=101,
            lease_until=120,
        )
    assert active == before


def test_worker_epoch_is_not_reset_across_retry_generation() -> None:
    first_dispatch = claim_dispatch(
        job(), outbox(), claim_nonce="dispatch-nonce", now=100, lease_seconds=30
    )
    first_worker = claim_worker(
        first_dispatch.job, claim_nonce="worker-nonce", now=101, lease_seconds=5
    )
    retry_job = fail_worker(
        first_worker,
        worker_token=first_worker.worker_token or "",
        worker_epoch=first_worker.worker_epoch,
        now=102,
        error_code="WORKER_INTERRUPTED",
        retryable=True,
        max_attempts=3,
        base_delay_seconds=1,
        max_delay_seconds=5,
    )
    next_outbox = new_dispatch_outbox(retry_job, now=retry_job.retry_at or 0)
    next_dispatch = claim_dispatch(
        retry_job, next_outbox, claim_nonce="dispatch-claim-2", now=103, lease_seconds=30
    )
    second_worker = claim_worker(
        next_dispatch.job, claim_nonce="worker-claim-2", now=104, lease_seconds=5
    )
    assert retry_job.dispatch_generation == 2
    assert next_dispatch.job.dispatcher_epoch == 2
    assert second_worker.worker_epoch == 2
    assert second_worker.worker_token != first_worker.worker_token


def test_dispatch_fencing_token_and_epoch_reject_stale_mutations() -> None:
    first = claim_dispatch(
        job(), outbox(), claim_nonce="reused-dispatch-nonce", now=100, lease_seconds=10
    )
    second = claim_dispatch(
        first.job,
        first.outbox,
        claim_nonce="dispatcher-claim-2",
        now=110,
        lease_seconds=10,
    )
    assert first.outbox.lease_epoch == 1
    assert second.outbox.lease_epoch == 2
    assert second.outbox.lease_token != first.outbox.lease_token

    with pytest.raises(WorkflowConflict):
        confirm_dispatch(
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            lease_epoch=first.outbox.lease_epoch,
            now=111,
        )
    with pytest.raises(WorkflowConflict):
        confirm_dispatch(
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            lease_epoch=second.outbox.lease_epoch,
            now=111,
        )
    with pytest.raises(WorkflowConflict):
        reconcile_dispatch(
            second.job,
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            lease_epoch=first.outbox.lease_epoch,
            now=111,
            observation=ExecutionObservation(second.outbox.execution_name, "RUNNING"),
        )
    with pytest.raises(WorkflowConflict):
        record_dispatch_failure(
            second.job,
            second.outbox,
            lease_token=first.outbox.lease_token or "",
            lease_epoch=first.outbox.lease_epoch,
            now=111,
            error_code="DISPATCH_TIMEOUT",
            retryable=False,
            max_attempts=3,
            base_delay_seconds=1,
            max_delay_seconds=5,
        )
    with pytest.raises(WorkflowConflict):
        record_workflow_execution_failure(
            second.job,
            second.outbox,
            observation=ExecutionObservation(second.outbox.execution_name, "FAILED"),
            now=111,
            dispatcher_lease_token=first.outbox.lease_token,
            dispatcher_lease_epoch=first.outbox.lease_epoch,
        )

    confirmed = confirm_dispatch(
        second.outbox,
        lease_token=second.outbox.lease_token or "",
        lease_epoch=second.outbox.lease_epoch,
        now=111,
    )
    assert confirmed.status == "CONFIRMED"
    assert confirmed.confirmed_by_epoch == 2


def test_deadline_recovery_fences_worker_even_if_lease_would_expire_later() -> None:
    short = short_deadline_job()
    dispatched = claim_dispatch(
        short, outbox(), claim_nonce="deadline-dispatch", now=100, lease_seconds=10
    )
    active = claim_worker(dispatched.job, claim_nonce="deadline-worker", now=110, lease_seconds=60)
    overdue_lease = replace(active, lease_expires_at=active.execution_deadline_at + 45)
    failed = recover_expired_worker(
        overdue_lease,
        worker_token=active.worker_token or "",
        worker_epoch=active.worker_epoch,
        now=active.execution_deadline_at,
        max_attempts=4,
        base_delay_seconds=1,
        max_delay_seconds=5,
    )
    assert failed.status == "FAILED"
    assert failed.error_code == "JOB_DEADLINE_EXCEEDED"
    assert failed.worker_token is None
    assert failed.lease_expires_at is None
    assert (
        recover_expired_worker(
            failed,
            worker_token=active.worker_token or "",
            worker_epoch=active.worker_epoch,
            now=active.execution_deadline_at + 1,
            max_attempts=4,
            base_delay_seconds=1,
            max_delay_seconds=5,
        )
        == failed
    )

    result = {"assignments": []}
    with pytest.raises(WorkflowConflict):
        publish_result(
            failed,
            worker_token=active.worker_token or "",
            worker_epoch=active.worker_epoch,
            outcome="SUCCEEDED",
            result_id="after-deadline-recovery",
            result=result,
            result_digest=digest_result(result),
            now=active.execution_deadline_at,
            current_revision=4,
            current_accepted_plan_id=None,
            verification_record=verified_result(active, result),
        )


def test_deadline_recovery_does_not_replace_published_success() -> None:
    short = short_deadline_job()
    dispatched = claim_dispatch(
        short, outbox(), claim_nonce="deadline-dispatch", now=100, lease_seconds=10
    )
    active = claim_worker(dispatched.job, claim_nonce="deadline-worker", now=110, lease_seconds=60)
    result = {"assignments": []}
    published = publish_result(
        active,
        worker_token=active.worker_token or "",
        worker_epoch=active.worker_epoch,
        outcome="SUCCEEDED",
        result_id="before-deadline-recovery",
        result=result,
        result_digest=digest_result(result),
        now=149,
        current_revision=4,
        current_accepted_plan_id=None,
        verification_record=verified_result(active, result),
    )
    with pytest.raises(WorkflowConflict):
        recover_job_deadline(published, dispatched.outbox, now=150)
    assert published.status == "SUCCEEDED"
    assert published.result_id == "before-deadline-recovery"
