"""Provider-independent solver job and dispatch lifecycle contracts.

This module contains immutable records and deterministic transition functions.
It deliberately has no storage implementation, clock access, network calls, AWS
imports, or solver imports. Durable adapters must apply returned transitions with
the conditional transactions described in the cloud design documents.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, Protocol

JobState = Literal[
    "QUEUED",
    "DISPATCHING",
    "RUNNING",
    "SUCCEEDED",
    "INFEASIBLE",
    "FAILED",
    "CANCELLED",
    "STALE",
]
JobOperation = Literal["solve", "repair"]
JobOutcome = Literal["SUCCEEDED", "INFEASIBLE"]
OutboxState = Literal["PENDING", "CLAIMED", "CONFIRMED", "DEAD", "CANCELLED"]
RepairDecision = Literal["PENDING", "ACCEPTED", "REJECTED"]
VerificationOutcome = Literal["PASS", "FAIL"]
ExecutionState = Literal[
    "RUNNING", "SUCCEEDED", "FAILED", "TIMED_OUT", "ABORTED", "ABSENT", "UNKNOWN"
]
WorkflowExecutionFailure = Literal["FAILED", "TIMED_OUT", "ABORTED"]
ReconciliationState = Literal["STARTED", "RETRY", "UNRESOLVED", "FAILED", "DEFERRED"]
LeaseType = Literal["worker", "dispatcher"]

TERMINAL_JOB_STATES = frozenset({"SUCCEEDED", "INFEASIBLE", "FAILED", "CANCELLED", "STALE"})
_SAFE_ERROR_CODE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")

# Leases are short compare-and-set ownership windows. The immutable job deadline
# is the hard upper bound across all worker attempts and dispatch generations.
MAX_WORKER_LEASE_SECONDS = 60
MAX_DISPATCHER_LEASE_SECONDS = 30
MAX_JOB_EXECUTION_DURATION_SECONDS = 600


class WorkflowConflict(ValueError):
    """A requested transition does not match the current job/outbox state."""


@dataclass(frozen=True)
class LeaseClaimRequest:
    """Authenticated, unique identity for one worker or dispatcher claim attempt."""

    request_id: str
    owner_sub: str
    event_id: str
    job_id: str
    generation: int
    lease_type: LeaseType


@dataclass(frozen=True)
class LeaseClaimGrant:
    """Trusted repository-issued credential and fencing epoch for one request."""

    request: LeaseClaimRequest
    token: str
    epoch: int


@dataclass(frozen=True)
class EventRevisionRecord:
    """Immutable canonical event snapshot metadata for one revision."""

    event_id: str
    revision: int
    parent_revision: int | None
    created_by: str
    created_at: int
    problem: dict[str, object] | None
    snapshot_key: str | None
    sha256: str


@dataclass(frozen=True)
class EventHeadRecord:
    """Current owner-scoped event pointers; each event has one owner."""

    event_id: str
    owner_sub: str
    name: str
    event_date: str | None
    current_revision: int
    accepted_plan_id: str | None
    accepted_plan_version: int | None
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class PlanSnapshotRecord:
    """Immutable verified solver result metadata linked to one source revision."""

    plan_id: str
    event_id: str
    version: int
    operation: JobOperation
    source_revision: int
    status: str
    verified: bool
    result_digest: str
    result_reference: str
    created_at: int


@dataclass(frozen=True)
class RepairProposalRecord:
    """Pending/decided repair metadata; acceptance remains an explicit action."""

    repair_id: str
    event_id: str
    job_id: str
    source_revision: int
    base_plan_id: str
    candidate_plan_id: str | None
    candidate_snapshot_reference: str | None
    decision: RepairDecision
    created_at: int


@dataclass(frozen=True)
class PlanDecisionRecord:
    """Append-only accept/reject audit record for an event plan or proposal."""

    decision_id: str
    event_id: str
    plan_id: str
    actor_sub: str
    decision: Literal["ACCEPTED", "REJECTED"]
    source_revision: int
    created_at: int


@dataclass(frozen=True)
class RepairDecisionTransition:
    proposal: RepairProposalRecord
    event_head: EventHeadRecord
    next_revision: EventRevisionRecord | None


@dataclass(frozen=True)
class IdempotencyRecord:
    """Owner-scoped idempotency reservation for one durable solver job."""

    owner_sub: str
    event_id: str
    operation: JobOperation
    key_digest: str
    request_digest: str
    job_id: str
    expires_at: int


@dataclass(frozen=True)
class JobRecord:
    """Durable job lifecycle state linked to immutable input/result records."""

    job_id: str
    event_id: str
    owner_sub: str
    operation: JobOperation
    status: JobState
    source_revision: int
    request_hash: str
    created_at: int
    input_id: str
    execution_deadline_at: int
    base_plan_id: str | None = None
    attempt_count: int = 0
    dispatch_generation: int = 1
    # Monotonic fencing counters survive retries and dispatch generations.
    worker_epoch: int = 0
    dispatcher_epoch: int = 0
    worker_token: str | None = None
    worker_claim_request_id: str | None = None
    lease_expires_at: int | None = None
    retry_at: int | None = None
    result_id: str | None = None
    result_digest: str | None = None
    result_outcome: JobOutcome | None = None
    error_code: str | None = None
    execution_failure_state: WorkflowExecutionFailure | None = None
    execution_failure_name: str | None = None
    execution_failure_generation: int | None = None


@dataclass(frozen=True)
class DispatchOutboxRecord:
    """Durable request to start one deterministic workflow execution."""

    job_id: str
    event_id: str
    generation: int
    status: OutboxState
    attempt_count: int
    available_at: int
    execution_name: str
    lease_token: str | None = None
    lease_epoch: int = 0
    lease_request_id: str | None = None
    lease_expires_at: int | None = None
    confirmed_by_token: str | None = None
    confirmed_by_epoch: int | None = None
    confirmed_by_request_id: str | None = None
    reconciliation_required: bool = False
    last_error_code: str | None = None


@dataclass(frozen=True)
class JobInputRecord:
    """Immutable, owner-scoped canonical solve/repair request for a worker."""

    input_id: str
    job_id: str
    event_id: str
    owner_sub: str
    operation: JobOperation
    source_revision: int
    base_plan_id: str | None
    canonical_request: str
    request_digest: str


@dataclass(frozen=True)
class VerificationRecord:
    """Immutable independent-verifier result bound to one job and result digest."""

    verification_id: str
    job_id: str
    source_revision: int
    candidate_result_digest: str
    outcome: VerificationOutcome
    verifier_version: str


@dataclass(frozen=True)
class ExecutionObservation:
    """One reconciled observation of a deterministic workflow execution."""

    execution_name: str
    state: ExecutionState


@dataclass(frozen=True)
class DispatchReconciliation:
    job: JobRecord
    outbox: DispatchOutboxRecord
    state: ReconciliationState


@dataclass(frozen=True)
class DispatchClaim:
    job: JobRecord
    outbox: DispatchOutboxRecord
    should_start_execution: bool
    should_reconcile_execution: bool = False


@dataclass(frozen=True)
class DispatchFailure:
    job: JobRecord
    outbox: DispatchOutboxRecord
    retry_at: int | None


@dataclass(frozen=True)
class JobOutboxTransition:
    job: JobRecord
    outbox: DispatchOutboxRecord


@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int
    base_delay_seconds: int
    max_delay_seconds: int


class WorkflowRepository(Protocol):
    """Atomic provider contract for dispatch, worker leases, and result writes.

    Implementations must scope every lookup through the parent event owner and
    enforce each method's stated conditions in the same transaction as its writes.
    Claim transactions must authenticate and scope a unique claim request, compare
    the prior epoch, increment exactly once, generate a cryptographically secure
    opaque token independently of request-controlled values, and atomically
    persist token/epoch/request identity with the lease. Only an exact retry of
    the same authenticated request while that claim remains active may return
    its original token. Expired requests are tombstoned and cannot regain a
    lease. Lease-owned mutations compare
    both token and epoch. Epoch counters are never reset by retries or generation
    changes; an implementation must reject stale compare-and-set conditions.
    """

    def claim_dispatch(
        self, request: LeaseClaimRequest, now: int, lease_seconds: int
    ) -> DispatchClaim:
        """Claim due work or reconcile it under the bounded dispatcher lease.

        Atomically fail a nonterminal job whose immutable execution deadline has
        elapsed instead of starting or renewing dispatch. For a new request,
        atomically compare/increment dispatcher epoch and persist the independently
        generated token, epoch and request ID to the outbox. A request record and
        outbox lease update must be one conditional transaction. Matching active
        retries may retrieve the original grant; other request IDs may not.
        """
        ...

    def list_dispatch_candidates(
        self, now: int, limit: int
    ) -> list[tuple[JobRecord, DispatchOutboxRecord]]:
        """Return due pending or expired claimed outboxes for reconciliation."""
        ...

    def get_job_for_execution(self, job_id: str) -> JobRecord | None:
        """Load one job for a trusted worker, validating its event relationship."""
        ...

    def get_dispatch_outbox(
        self, job_id: str, generation: int
    ) -> DispatchOutboxRecord | None:
        """Load an outbox only when its job/event relationship is intact."""
        ...

    def list_expired_worker_jobs(self, now: int, limit: int) -> list[JobRecord]:
        """Return running jobs whose lease or immutable deadline needs recovery."""
        ...

    def list_expired_deadline_jobs(self, now: int, limit: int) -> list[JobRecord]:
        """Return nonterminal jobs at or beyond their immutable deadline."""
        ...

    def confirm_dispatch(
        self, job_id: str, generation: int, lease_token: str, lease_epoch: int, now: int
    ) -> DispatchOutboxRecord:
        """Require matching unexpired token and dispatcher epoch; mark CONFIRMED."""
        ...

    def record_verification(self, record: VerificationRecord) -> VerificationRecord:
        """Write a verifier-produced record once, bound to an immutable candidate."""
        ...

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
        """Require active lease and DISPATCHING job; retry/fail both atomically."""
        ...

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
        """Reconcile the deterministic execution while holding the current lease."""
        ...

    def record_workflow_execution_failure(
        self,
        job_id: str,
        generation: int,
        observation: ExecutionObservation,
        now: int,
        dispatcher_lease_token: str | None = None,
        dispatcher_lease_epoch: int | None = None,
    ) -> DispatchReconciliation:
        """Atomically record terminal execution failure and confirm its outbox.

        A CLAIMED outbox requires the current unexpired dispatcher token and
        epoch. A CONFIRMED outbox accepts a trusted workflow-finalizer
        observation only for its exact deterministic execution and confirmed
        epoch; the adapter's caller boundary must authenticate that finalizer.
        Preserve a live worker lease until it publishes a result or expires.
        """
        ...

    def claim_worker(
        self, request: LeaseClaimRequest, now: int, lease_seconds: int
    ) -> JobRecord:
        """Issue a scoped grant and atomically apply it to the job lease."""
        ...

    def heartbeat_worker(
        self, job_id: str, worker_token: str, worker_epoch: int, now: int, lease_until: int
    ) -> JobRecord:
        """Extend only a current lease within both bounds and with no pending failure.

        The repository condition must include matching token and worker epoch, RUNNING status,
        lease expiry greater than now, and absence of all pending execution
        failure identity fields. A rejected heartbeat performs no write.
        """
        ...

    def recover_job_deadline(self, job_id: str, now: int) -> JobOutboxTransition:
        """Atomically fail an overdue job, compare observed epochs, and fence leases.

        The recovery is idempotent for the same deadline failure. Pending or
        claimed outboxes become DEAD; confirmed outboxes remain confirmed as
        evidence that execution started. Its transaction condition must include
        the observed worker/dispatcher epochs and, when active, token/expiry pairs.
        Existing workflow-failure classification is preserved.
        """
        ...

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
        """Condition on persisted verification and publish result + terminal job once.

        The repository recomputes the canonical result digest, loads the immutable
        verifier record identified by verification_id, and checks its job, source
        revision, digest, PASS outcome and verifier version in the same transaction
        as the job/result writes. For INFEASIBLE, verification_id must be absent.
        The event revision and accepted repair base are also checked atomically.
        """
        ...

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
        """Record a safe failure and, on retry, create the next outbox generation atomically."""
        ...

    def cancel_job(self, job_id: str, owner_sub: str, now: int) -> JobOutboxTransition:
        """Conditionally cancel an owned QUEUED job and pending outbox together."""
        ...

    def recover_expired_worker(
        self, job_id: str, worker_token: str, worker_epoch: int, now: int, retry_policy: RetryPolicy
    ) -> JobRecord:
        """Recover an expired lease/deadline using expected worker token and epoch.

        At the absolute deadline, update the job and active outbox together,
        preserve any workflow-failure code, and do not create another generation.
        A matching repeated deadline recovery is idempotent. Before retrying,
        condition on the exact current worker token, epoch and expired lease.
        """
        ...

    def get_job_input(self, owner_sub: str, event_id: str, job_id: str) -> JobInputRecord | None:
        """Return immutable input only when owner, event and job all match."""
        ...


def execution_name_for_job(job_id: str, generation: int) -> str:
    """Return a deterministic, PII-free workflow execution name per generation."""
    _require_generation(generation)
    digest = hashlib.sha256(f"{job_id}:{generation}".encode()).hexdigest()[:40]
    return f"seat-{digest}"


def _validate_claim_request(
    request: LeaseClaimRequest,
    *,
    lease_type: LeaseType,
    job_id: str,
    event_id: str,
    owner_sub: str,
    generation: int,
) -> None:
    """Validate grant scope; token issuance belongs to the repository boundary."""
    if (
        not isinstance(request.request_id, str)
        or not request.request_id
        or not isinstance(request.owner_sub, str)
        or not request.owner_sub
        or not isinstance(request.event_id, str)
        or not request.event_id
        or not isinstance(request.job_id, str)
        or not request.job_id
        or isinstance(request.generation, bool)
        or not isinstance(request.generation, int)
        or request.generation < 1
        or request.lease_type != lease_type
        or request.job_id != job_id
        or request.event_id != event_id
        or request.owner_sub != owner_sub
        or request.generation != generation
    ):
        raise WorkflowConflict("The lease claim grant does not match this claim.")


def _validate_claim_grant(grant: LeaseClaimGrant, *, expected_epoch: int) -> None:
    if (
        not grant.token
        or isinstance(grant.epoch, bool)
        or not isinstance(grant.epoch, int)
        or grant.epoch != expected_epoch
    ):
        raise WorkflowConflict("The lease claim grant is invalid or stale.")


def execution_deadline_for_job(created_at: int) -> int:
    """Return the immutable absolute deadline assigned during job creation."""
    if isinstance(created_at, bool) or not isinstance(created_at, int):
        raise WorkflowConflict("A valid job creation timestamp is required.")
    return created_at + MAX_JOB_EXECUTION_DURATION_SECONDS


def classify_solver_status(status: str) -> JobOutcome | None:
    """Map only proven solver outcomes; UNKNOWN/error/timeout stay failures."""
    if status in {"optimal", "feasible"}:
        return "SUCCEEDED"
    if status == "infeasible":
        return "INFEASIBLE"
    return None


def canonical_result_bytes(result: Mapping[str, object]) -> bytes:
    """Serialize a JSON result deterministically for integrity hashing."""
    try:
        return json.dumps(
            result,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise WorkflowConflict("The solver result is not valid canonical JSON.") from error


def digest_result(result: Mapping[str, object]) -> str:
    """Compute the SHA-256 digest of canonical solver result bytes."""
    return hashlib.sha256(canonical_result_bytes(result)).hexdigest()


def accept_repair_proposal(
    proposal: RepairProposalRecord,
    event_head: EventHeadRecord,
    *,
    expected_revision: int,
    candidate_plan_id: str,
    candidate_plan_version: int,
    next_revision: EventRevisionRecord,
) -> RepairDecisionTransition:
    """Atomically model acceptance of a current pending repair proposal."""
    if (
        proposal.decision != "PENDING"
        or proposal.event_id != event_head.event_id
        or proposal.source_revision != expected_revision
        or event_head.current_revision != expected_revision
        or event_head.accepted_plan_id != proposal.base_plan_id
        or (
            event_head.accepted_plan_version is not None
            and candidate_plan_version < event_head.accepted_plan_version
        )
        or proposal.candidate_plan_id != candidate_plan_id
        or candidate_plan_version < 1
        or next_revision.event_id != event_head.event_id
        or next_revision.revision != expected_revision + 1
        or next_revision.parent_revision != expected_revision
        or next_revision.created_by != event_head.owner_sub
    ):
        raise WorkflowConflict("The repair proposal is stale or no longer pending.")
    return RepairDecisionTransition(
        proposal=replace(proposal, decision="ACCEPTED"),
        event_head=replace(
            event_head,
            current_revision=next_revision.revision,
            accepted_plan_id=candidate_plan_id,
            accepted_plan_version=candidate_plan_version,
            updated_at=next_revision.created_at,
        ),
        next_revision=next_revision,
    )


def reject_repair_proposal(
    proposal: RepairProposalRecord, event_head: EventHeadRecord
) -> RepairDecisionTransition:
    """Reject a pending proposal without changing event or accepted-plan state."""
    if proposal.decision != "PENDING" or proposal.event_id != event_head.event_id:
        raise WorkflowConflict("The repair proposal is stale or no longer pending.")
    return RepairDecisionTransition(
        proposal=replace(proposal, decision="REJECTED"),
        event_head=event_head,
        next_revision=None,
    )


def new_dispatch_outbox(job: JobRecord, *, now: int) -> DispatchOutboxRecord:
    """Build the first pending outbox record for an already queued job."""
    if job.status != "QUEUED":
        raise WorkflowConflict("Only a queued job can receive a dispatch record.")
    return DispatchOutboxRecord(
        job_id=job.job_id,
        event_id=job.event_id,
        generation=job.dispatch_generation,
        status="PENDING",
        attempt_count=0,
        available_at=max(now, job.retry_at if job.retry_at is not None else now),
        execution_name=execution_name_for_job(job.job_id, job.dispatch_generation),
    )


def claim_dispatch(
    job: JobRecord,
    outbox: DispatchOutboxRecord,
    *,
    grant: LeaseClaimGrant,
    now: int,
    lease_seconds: int,
) -> DispatchClaim:
    """Apply a repository-issued dispatcher grant to an immutable state snapshot."""
    _validate_pair(job, outbox)
    request = grant.request
    _validate_claim_request(
        request,
        lease_type="dispatcher",
        job_id=job.job_id,
        event_id=job.event_id,
        owner_sub=job.owner_sub,
        generation=outbox.generation,
    )
    _validate_lease(request.request_id, now, lease_seconds, maximum=MAX_DISPATCHER_LEASE_SECONDS)
    _validate_job_deadline(job)
    if now >= job.execution_deadline_at and job.status not in TERMINAL_JOB_STATES:
        failed_job, failed_outbox = _fail_for_deadline(job, outbox)
        return DispatchClaim(failed_job, failed_outbox, should_start_execution=False)
    if outbox.status == "CONFIRMED":
        return DispatchClaim(job, outbox, should_start_execution=False)
    if outbox.status in {"DEAD", "CANCELLED"}:
        raise WorkflowConflict("The dispatch record is terminal.")
    expired_claim = (
        outbox.status == "CLAIMED"
        and outbox.lease_expires_at is not None
        and outbox.lease_expires_at <= now
    )
    # An expired claim may have started an execution before its dispatcher died.
    # Always inspect that deterministic execution before permitting another start.
    reconciliation_claim = outbox.reconciliation_required or expired_claim
    if job.status in TERMINAL_JOB_STATES and not reconciliation_claim:
        raise WorkflowConflict("The job is terminal.")
    if job.status not in {"QUEUED", "DISPATCHING"} and not reconciliation_claim:
        raise WorkflowConflict("The job is not ready for dispatch.")
    if outbox.status == "PENDING" and now < outbox.available_at:
        raise WorkflowConflict("The dispatch retry is not due yet.")
    if outbox.status == "CLAIMED" and outbox.lease_expires_at is None:
        raise WorkflowConflict("A claimed dispatch record must have a lease expiry.")
    if (
        outbox.status == "CLAIMED"
        and outbox.lease_expires_at is not None
        and outbox.lease_expires_at > now
    ):
        if (
            outbox.lease_request_id == request.request_id
            and outbox.lease_token == grant.token
            and outbox.lease_epoch == grant.epoch
        ):
            return DispatchClaim(
                job,
                outbox,
                should_start_execution=not outbox.reconciliation_required,
                should_reconcile_execution=outbox.reconciliation_required,
            )
        raise WorkflowConflict("Another dispatcher holds the active lease.")

    next_epoch = job.dispatcher_epoch + 1
    _validate_claim_grant(grant, expected_epoch=next_epoch)
    if grant.token in {outbox.lease_token, outbox.confirmed_by_token}:
        raise WorkflowConflict("A lease token cannot be reused.")
    claimed_outbox = replace(
        outbox,
        status="CLAIMED",
        attempt_count=outbox.attempt_count + 1,
        lease_token=grant.token,
        lease_epoch=next_epoch,
        lease_request_id=request.request_id,
        lease_expires_at=now + lease_seconds,
        confirmed_by_token=None,
        confirmed_by_epoch=None,
        confirmed_by_request_id=None,
        reconciliation_required=reconciliation_claim,
    )
    dispatching_job = (
        replace(job, dispatcher_epoch=next_epoch)
        if reconciliation_claim
        else replace(job, status="DISPATCHING", retry_at=None, dispatcher_epoch=next_epoch)
    )
    return DispatchClaim(
        dispatching_job,
        claimed_outbox,
        should_start_execution=not reconciliation_claim,
        should_reconcile_execution=reconciliation_claim,
    )


def confirm_dispatch(
    outbox: DispatchOutboxRecord, *, lease_token: str, lease_epoch: int, now: int
) -> DispatchOutboxRecord:
    """Record a confirmed start; repeated confirmations are idempotent."""
    if outbox.status == "CONFIRMED":
        if (
            isinstance(lease_epoch, int)
            and not isinstance(lease_epoch, bool)
            and lease_epoch > 0
            and outbox.confirmed_by_token == lease_token
            and outbox.confirmed_by_epoch == lease_epoch
        ):
            return outbox
        raise WorkflowConflict("The dispatcher did not confirm this execution.")
    _require_dispatch_lease(outbox, lease_token, lease_epoch, now)
    return replace(
        outbox,
        status="CONFIRMED",
        lease_token=None,
        lease_expires_at=None,
        confirmed_by_token=lease_token,
        confirmed_by_epoch=lease_epoch,
        confirmed_by_request_id=outbox.lease_request_id,
        reconciliation_required=False,
    )


def reconcile_dispatch(
    job: JobRecord,
    outbox: DispatchOutboxRecord,
    *,
    lease_token: str,
    lease_epoch: int,
    now: int,
    observation: ExecutionObservation,
    retry_policy: RetryPolicy | None = None,
) -> DispatchReconciliation:
    """Resolve uncertain start outcomes without changing execution identity."""
    _validate_pair(job, outbox)
    _require_dispatch_lease(outbox, lease_token, lease_epoch, now)
    if observation.execution_name != outbox.execution_name:
        raise WorkflowConflict("The observed execution does not match this outbox record.")
    if observation.state in {"FAILED", "TIMED_OUT", "ABORTED"}:
        return record_workflow_execution_failure(
            job,
            outbox,
            observation=observation,
            now=now,
            dispatcher_lease_token=lease_token,
            dispatcher_lease_epoch=lease_epoch,
        )
    _validate_job_deadline(job)
    if now >= job.execution_deadline_at and job.status not in TERMINAL_JOB_STATES:
        failed_job, failed_outbox = _fail_for_deadline(job, outbox)
        return DispatchReconciliation(failed_job, failed_outbox, "FAILED")
    if observation.state == "UNKNOWN":
        return DispatchReconciliation(
            job, replace(outbox, reconciliation_required=True), "UNRESOLVED"
        )
    if observation.state == "ABSENT":
        if job.status != "DISPATCHING":
            raise WorkflowConflict("An absent execution cannot replace a newer job state.")
        if retry_policy is None:
            retry_job = replace(job, status="QUEUED", retry_at=now)
            retry_outbox = replace(
                outbox,
                status="PENDING",
                available_at=now,
                lease_token=None,
                lease_expires_at=None,
                reconciliation_required=False,
                last_error_code=None,
            )
        else:
            _require_retry_policy(
                retry_policy.max_attempts,
                retry_policy.base_delay_seconds,
                retry_policy.max_delay_seconds,
            )
            can_retry = outbox.attempt_count < retry_policy.max_attempts
            retry_at = (
                now + _backoff(
                    outbox.attempt_count,
                    retry_policy.base_delay_seconds,
                    retry_policy.max_delay_seconds,
                )
                if can_retry
                else None
            )
            retry_job = replace(
                job,
                status="QUEUED" if can_retry else "FAILED",
                retry_at=retry_at,
                error_code="DISPATCH_UNAVAILABLE",
            )
            retry_outbox = replace(
                outbox,
                status="PENDING" if can_retry else "DEAD",
                available_at=retry_at if retry_at is not None else outbox.available_at,
                lease_token=None,
                lease_expires_at=None,
                reconciliation_required=False,
                last_error_code="DISPATCH_UNAVAILABLE",
            )
        return DispatchReconciliation(
            retry_job, retry_outbox, "RETRY" if retry_job.status == "QUEUED" else "FAILED"
        )
    confirmed = replace(
        outbox,
        status="CONFIRMED",
        lease_token=None,
        lease_expires_at=None,
        confirmed_by_token=lease_token,
        confirmed_by_epoch=lease_epoch,
        confirmed_by_request_id=outbox.lease_request_id,
        reconciliation_required=False,
    )
    return DispatchReconciliation(job, confirmed, "STARTED")


def record_workflow_execution_failure(
    job: JobRecord,
    outbox: DispatchOutboxRecord,
    *,
    observation: ExecutionObservation,
    now: int,
    dispatcher_lease_token: str | None = None,
    dispatcher_lease_epoch: int | None = None,
) -> DispatchReconciliation:
    """Record terminal workflow failure without racing a live worker result.

    Step Functions failure is an execution error, never solver infeasibility. If
    a worker still has a live lease, persist the failure identity and defer final
    failure until that worker publishes or its lease expires.
    """
    _validate_pair(job, outbox)
    if observation.state not in {"FAILED", "TIMED_OUT", "ABORTED"}:
        raise WorkflowConflict("A terminal workflow failure observation is required.")
    expected_name = execution_name_for_job(job.job_id, job.dispatch_generation)
    if observation.execution_name != expected_name or outbox.execution_name != expected_name:
        raise WorkflowConflict("The observed execution does not match this job generation.")
    if isinstance(now, bool) or not isinstance(now, int):
        raise WorkflowConflict("A valid observation timestamp is required.")
    _validate_job_deadline(job)

    if outbox.status == "CLAIMED":
        if dispatcher_lease_token is None or dispatcher_lease_epoch is None:
            raise WorkflowConflict("The dispatcher lease is required to reconcile this execution.")
        _require_dispatch_lease(outbox, dispatcher_lease_token, dispatcher_lease_epoch, now)
        confirmed = replace(
            outbox,
            status="CONFIRMED",
            lease_token=None,
            lease_expires_at=None,
            confirmed_by_token=dispatcher_lease_token,
            confirmed_by_epoch=dispatcher_lease_epoch,
            reconciliation_required=False,
        )
    elif outbox.status == "CONFIRMED":
        if (
            dispatcher_lease_token is not None
            or outbox.lease_token is not None
            or outbox.lease_expires_at is not None
            or not outbox.confirmed_by_token
            or (
                dispatcher_lease_epoch is not None
                and (
                    isinstance(dispatcher_lease_epoch, bool)
                    or not isinstance(dispatcher_lease_epoch, int)
                )
            )
            or dispatcher_lease_epoch != outbox.confirmed_by_epoch
        ):
            raise WorkflowConflict("The confirmed execution identity is invalid.")
        confirmed = outbox
    else:
        raise WorkflowConflict("The dispatch record cannot report a terminal execution failure.")

    error_code = _workflow_failure_code(observation.state)
    same_failure = (
        job.execution_failure_state == observation.state
        and job.execution_failure_name == expected_name
        and job.execution_failure_generation == job.dispatch_generation
        and job.error_code == error_code
    )
    if job.execution_failure_state is not None and not same_failure:
        raise WorkflowConflict("A different terminal workflow failure is already recorded.")
    if job.status in TERMINAL_JOB_STATES:
        if job.status == "FAILED" and same_failure and confirmed == outbox:
            return DispatchReconciliation(job, outbox, "FAILED")
        if outbox.status == "CLAIMED":
            # A worker may already have committed a terminal result before the
            # dispatcher reconciles. Confirm the observed start without replacing
            # that terminal job outcome.
            return DispatchReconciliation(job, confirmed, "STARTED")
        raise WorkflowConflict("A terminal job cannot be replaced by workflow failure.")

    if job.status == "DISPATCHING":
        if job.worker_token is not None or job.lease_expires_at is not None:
            raise WorkflowConflict("A dispatching job cannot hold a worker lease.")
        failed = replace(
            job,
            status="FAILED",
            worker_token=None,
            lease_expires_at=None,
            execution_failure_state=observation.state,
            execution_failure_name=expected_name,
            execution_failure_generation=job.dispatch_generation,
            error_code=error_code,
            retry_at=None,
        )
        return DispatchReconciliation(failed, confirmed, "FAILED")

    if job.status != "RUNNING" or job.lease_expires_at is None or not job.worker_token:
        raise WorkflowConflict("The running job has no valid worker lease to reconcile.")
    if job.lease_expires_at > now and now < job.execution_deadline_at:
        if same_failure:
            return DispatchReconciliation(job, confirmed, "DEFERRED")
        pending = replace(
            job,
            execution_failure_state=observation.state,
            execution_failure_name=expected_name,
            execution_failure_generation=job.dispatch_generation,
            error_code=error_code,
            retry_at=None,
        )
        return DispatchReconciliation(pending, confirmed, "DEFERRED")

    failed = replace(
        job,
        status="FAILED",
        worker_token=None,
        lease_expires_at=None,
        execution_failure_state=observation.state,
        execution_failure_name=expected_name,
        execution_failure_generation=job.dispatch_generation,
        error_code=error_code,
        retry_at=None,
    )
    return DispatchReconciliation(failed, confirmed, "FAILED")


def record_dispatch_failure(
    job: JobRecord,
    outbox: DispatchOutboxRecord,
    *,
    lease_token: str,
    lease_epoch: int,
    now: int,
    error_code: str,
    retryable: bool,
    max_attempts: int,
    base_delay_seconds: int,
    max_delay_seconds: int,
) -> DispatchFailure:
    """Retry dispatch with capped exponential backoff or terminally fail the job."""
    _validate_pair(job, outbox)
    _require_error_code(error_code)
    _require_retry_policy(max_attempts, base_delay_seconds, max_delay_seconds)
    _require_dispatch_lease(outbox, lease_token, lease_epoch, now)
    _validate_job_deadline(job)
    if now >= job.execution_deadline_at:
        failed_job, failed_outbox = _fail_for_deadline(job, outbox)
        return DispatchFailure(failed_job, failed_outbox, None)
    if job.status != "DISPATCHING" or outbox.reconciliation_required:
        raise WorkflowConflict("The job is no longer awaiting workflow dispatch.")
    can_retry = retryable and outbox.attempt_count < max_attempts
    if can_retry:
        retry_at = now + _backoff(outbox.attempt_count, base_delay_seconds, max_delay_seconds)
        return DispatchFailure(
            job=replace(job, status="QUEUED", retry_at=retry_at, error_code=error_code),
            outbox=replace(
                outbox,
                status="PENDING",
                available_at=retry_at,
                lease_token=None,
                lease_expires_at=None,
                last_error_code=error_code,
            ),
            retry_at=retry_at,
        )
    return DispatchFailure(
        job=replace(
            job,
            status="FAILED",
            retry_at=None,
            error_code=error_code,
            worker_token=None,
            lease_expires_at=None,
        ),
        outbox=replace(
            outbox,
            status="DEAD",
            lease_token=None,
            lease_expires_at=None,
            last_error_code=error_code,
        ),
        retry_at=None,
    )


def claim_worker(
    job: JobRecord, *, grant: LeaseClaimGrant, now: int, lease_seconds: int
) -> JobRecord:
    """Apply a repository-issued worker grant to an immutable job snapshot."""
    request = grant.request
    _validate_claim_request(
        request,
        lease_type="worker",
        job_id=job.job_id,
        event_id=job.event_id,
        owner_sub=job.owner_sub,
        generation=job.dispatch_generation,
    )
    _validate_lease(request.request_id, now, lease_seconds, maximum=MAX_WORKER_LEASE_SECONDS)
    _validate_fencing_epochs(job)
    _validate_job_deadline(job)
    if now >= job.execution_deadline_at:
        raise WorkflowConflict("The job execution deadline has expired.")
    if job.status == "RUNNING":
        if job.worker_epoch < 1 or not job.worker_token:
            raise WorkflowConflict("A running job must have a valid worker fencing lease.")
        if job.lease_expires_at is None:
            raise WorkflowConflict("A running job must have a worker lease expiry.")
        if job.lease_expires_at > now:
            if (
                job.worker_claim_request_id == request.request_id
                and job.worker_token == grant.token
                and job.worker_epoch == grant.epoch
            ):
                return job
            raise WorkflowConflict("Another worker holds the active lease.")
        if job.execution_failure_state is not None:
            raise WorkflowConflict("A terminal workflow failure is awaiting lease recovery.")
    elif job.status != "DISPATCHING":
        raise WorkflowConflict("Only a dispatched job can be claimed by a worker.")
    next_epoch = job.worker_epoch + 1
    _validate_claim_grant(grant, expected_epoch=next_epoch)
    if grant.token == job.worker_token:
        raise WorkflowConflict("A lease token cannot be reused.")
    return replace(
        job,
        status="RUNNING",
        attempt_count=job.attempt_count + 1,
        worker_epoch=next_epoch,
        worker_token=grant.token,
        worker_claim_request_id=request.request_id,
        lease_expires_at=min(now + lease_seconds, job.execution_deadline_at),
        retry_at=None,
    )


def heartbeat_worker(
    job: JobRecord, *, worker_token: str, worker_epoch: int, now: int, lease_until: int
) -> JobRecord:
    """Extend an unexpired worker lease unless workflow failure is pending.

    After a terminal workflow failure is recorded, the existing expiry is the
    bounded result-publication grace period. Reject heartbeats without changing
    any job field; a verified result may still publish before that expiry.
    """
    if (
        job.execution_failure_state is not None
        or job.execution_failure_name is not None
        or job.execution_failure_generation is not None
    ):
        raise WorkflowConflict(
            "A workflow failure is pending; the worker lease cannot be extended."
        )
    if isinstance(worker_epoch, bool) or not isinstance(worker_epoch, int) or worker_epoch < 1:
        raise WorkflowConflict("A valid worker fencing epoch is required.")
    _validate_job_deadline(job)
    if isinstance(now, bool) or not isinstance(now, int):
        raise WorkflowConflict("A valid heartbeat timestamp is required.")
    if isinstance(lease_until, bool) or not isinstance(lease_until, int):
        raise WorkflowConflict("A valid worker lease expiry is required.")
    if now >= job.execution_deadline_at:
        raise WorkflowConflict("The job execution deadline has expired.")
    if lease_until - now > MAX_WORKER_LEASE_SECONDS:
        raise WorkflowConflict("The requested worker lease exceeds its maximum duration.")
    if (
        job.status != "RUNNING"
        or job.worker_token != worker_token
        or job.worker_epoch != worker_epoch
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
        or lease_until <= now
    ):
        raise WorkflowConflict("The worker lease is no longer valid.")
    bounded_expiry = min(
        max(job.lease_expires_at, lease_until),
        now + MAX_WORKER_LEASE_SECONDS,
        job.execution_deadline_at,
    )
    return replace(job, lease_expires_at=bounded_expiry)


def publish_result(
    job: JobRecord,
    *,
    worker_token: str,
    worker_epoch: int,
    outcome: JobOutcome,
    result_id: str,
    result: Mapping[str, object],
    result_digest: str,
    now: int,
    current_revision: int,
    current_accepted_plan_id: str | None,
    verification_record: VerificationRecord | None = None,
) -> JobRecord:
    """Finish once, keeping stale results out of current plan/event state.

    The durable repository must repeat the revision/base-plan conditions in the
    same transaction that stores the immutable result and job terminal state.
    """
    if not result_id or not re.fullmatch(r"[a-fA-F0-9]{64}", result_digest):
        raise WorkflowConflict("A terminal solver result requires an ID and SHA-256 digest.")
    if digest_result(result) != result_digest.lower():
        raise WorkflowConflict("The supplied result digest does not match canonical result data.")
    if outcome not in {"SUCCEEDED", "INFEASIBLE"}:
        raise WorkflowConflict("A supported terminal solver outcome is required.")
    if job.status in {"SUCCEEDED", "INFEASIBLE", "STALE"}:
        if job.result_digest == result_digest.lower() and job.result_outcome == outcome:
            return job
        raise WorkflowConflict("A different result is already published for this job.")
    _require_worker(job, worker_token, worker_epoch, now)
    if outcome == "SUCCEEDED" and not _verification_matches(
        job, result_digest, verification_record
    ):
        raise WorkflowConflict("A matching persisted PASS verification is required.")
    if outcome == "INFEASIBLE" and verification_record is not None:
        raise WorkflowConflict("An infeasible result does not accept a seating-plan verification.")
    stale_revision = job.source_revision != current_revision
    stale_base = job.operation == "repair" and job.base_plan_id != current_accepted_plan_id
    if stale_revision or stale_base:
        code = "STALE_REVISION" if stale_revision else "STALE_BASE_PLAN"
        return _clear_worker(
            replace(
                job,
                status="STALE",
                error_code=code,
                result_digest=result_digest.lower(),
                result_outcome=outcome,
                execution_failure_state=None,
                execution_failure_name=None,
                execution_failure_generation=None,
            ),
            result_id=None,
        )
    return _clear_worker(
        replace(
            job,
            status=outcome,
            result_id=result_id,
            result_digest=result_digest.lower(),
            result_outcome=outcome,
            error_code=None,
            execution_failure_state=None,
            execution_failure_name=None,
            execution_failure_generation=None,
        ),
        result_id=result_id,
    )


def fail_worker(
    job: JobRecord,
    *,
    worker_token: str,
    worker_epoch: int,
    now: int,
    error_code: str,
    retryable: bool,
    max_attempts: int,
    base_delay_seconds: int,
    max_delay_seconds: int,
) -> JobRecord:
    """Retry a transient worker failure or finish FAILED, never INFEASIBLE."""
    _require_error_code(error_code)
    _require_retry_policy(max_attempts, base_delay_seconds, max_delay_seconds)
    _require_worker(job, worker_token, worker_epoch, now)
    if job.execution_failure_state is not None:
        return _clear_worker(
            replace(job, status="FAILED", retry_at=None),
            result_id=None,
        )
    if retryable and job.attempt_count < max_attempts:
        retry_at = now + _backoff(job.attempt_count, base_delay_seconds, max_delay_seconds)
        return _clear_worker(
            replace(job, status="QUEUED", retry_at=retry_at, error_code=error_code),
            result_id=None,
            increment_generation=True,
        )
    return _clear_worker(
        replace(job, status="FAILED", retry_at=None, error_code=error_code),
        result_id=None,
    )


def recover_expired_worker(
    job: JobRecord,
    *,
    worker_token: str,
    worker_epoch: int,
    now: int,
    max_attempts: int,
    base_delay_seconds: int,
    max_delay_seconds: int,
) -> JobRecord:
    """Recover an expired worker lease or absolute job deadline.

    The absolute deadline can finalize a job before its last individual lease
    expires. A pending workflow execution failure retains precedence so its safe
    classification is not replaced by a generic deadline code.
    """
    _validate_job_deadline(job)
    if isinstance(now, bool) or not isinstance(now, int):
        raise WorkflowConflict("A valid recovery timestamp is required.")
    if (
        job.status == "FAILED"
        and job.error_code == "JOB_DEADLINE_EXCEEDED"
        and job.worker_token is None
        and job.lease_expires_at is None
    ):
        return job
    if job.status != "RUNNING" or job.lease_expires_at is None:
        raise WorkflowConflict("The running job has no expired worker lease.")
    if (
        not worker_token
        or isinstance(worker_epoch, bool)
        or not isinstance(worker_epoch, int)
        or job.worker_token != worker_token
        or job.worker_epoch != worker_epoch
    ):
        raise WorkflowConflict("The worker fencing token or epoch is stale.")
    deadline_expired = now >= job.execution_deadline_at
    lease_expired = job.lease_expires_at <= now
    if not deadline_expired and not lease_expired:
        raise WorkflowConflict("The running job has no expired worker lease or job deadline.")
    _require_retry_policy(max_attempts, base_delay_seconds, max_delay_seconds)
    if job.execution_failure_state is not None:
        return _clear_worker(
            replace(job, status="FAILED", retry_at=None),
            result_id=None,
        )
    if deadline_expired:
        return _clear_worker(
            replace(
                job,
                status="FAILED",
                retry_at=None,
                error_code="JOB_DEADLINE_EXCEEDED",
            ),
            result_id=None,
        )
    if job.attempt_count < max_attempts:
        retry_at = now + _backoff(job.attempt_count, base_delay_seconds, max_delay_seconds)
        return _clear_worker(
            replace(
                job,
                status="QUEUED",
                retry_at=retry_at,
                error_code="WORKER_LEASE_EXPIRED",
            ),
            result_id=None,
            increment_generation=True,
        )
    return _clear_worker(
        replace(
            job,
            status="FAILED",
            retry_at=None,
            error_code="WORKER_LEASE_EXPIRED",
        ),
        result_id=None,
    )


def recover_job_deadline(
    job: JobRecord, outbox: DispatchOutboxRecord, *, now: int
) -> JobOutboxTransition:
    """Fail an overdue job and fence any dispatcher or worker in one transition."""
    _validate_pair(job, outbox)
    _validate_job_deadline(job)
    if isinstance(now, bool) or not isinstance(now, int):
        raise WorkflowConflict("A valid recovery timestamp is required.")
    if now < job.execution_deadline_at:
        raise WorkflowConflict("The job execution deadline has not expired.")
    if job.status in TERMINAL_JOB_STATES:
        if job.status == "FAILED" and job.error_code in {
            "JOB_DEADLINE_EXCEEDED",
            "WORKFLOW_EXECUTION_FAILED",
            "WORKFLOW_EXECUTION_TIMED_OUT",
            "WORKFLOW_EXECUTION_ABORTED",
        }:
            return JobOutboxTransition(job, outbox)
        raise WorkflowConflict("A different terminal job outcome is already recorded.")
    failed_job, failed_outbox = _fail_for_deadline(job, outbox)
    return JobOutboxTransition(failed_job, failed_outbox)


def cancel_job(job: JobRecord, outbox: DispatchOutboxRecord) -> JobOutboxTransition:
    """Cancel a queued job and its pending dispatch record as one transition."""
    _validate_pair(job, outbox)
    if job.status != "QUEUED" or outbox.status != "PENDING":
        raise WorkflowConflict("Only a queued job can be cancelled.")
    return JobOutboxTransition(
        replace(job, status="CANCELLED", retry_at=None, error_code=None),
        replace(outbox, status="CANCELLED"),
    )


def _clear_worker(
    job: JobRecord,
    *,
    result_id: str | None = None,
    increment_generation: bool = False,
) -> JobRecord:
    return replace(
        job,
        worker_token=None,
        lease_expires_at=None,
        result_id=result_id,
        dispatch_generation=(
            job.dispatch_generation + 1 if increment_generation else job.dispatch_generation
        ),
    )


def _require_worker(job: JobRecord, worker_token: str, worker_epoch: int, now: int) -> None:
    _validate_job_deadline(job)
    if (
        job.status != "RUNNING"
        or not worker_token
        or job.worker_token != worker_token
        or isinstance(worker_epoch, bool)
        or not isinstance(worker_epoch, int)
        or job.worker_epoch != worker_epoch
        or job.lease_expires_at is None
        or job.lease_expires_at <= now
        or now >= job.execution_deadline_at
    ):
        raise WorkflowConflict("The worker lease is no longer valid.")


def _validate_job_deadline(job: JobRecord) -> None:
    if (
        isinstance(job.execution_deadline_at, bool)
        or not isinstance(job.execution_deadline_at, int)
        or isinstance(job.created_at, bool)
        or not isinstance(job.created_at, int)
        or job.execution_deadline_at != execution_deadline_for_job(job.created_at)
    ):
        raise WorkflowConflict("The immutable job execution deadline is invalid.")


def _fail_for_deadline(
    job: JobRecord, outbox: DispatchOutboxRecord
) -> tuple[JobRecord, DispatchOutboxRecord]:
    error_code = (
        job.error_code
        if job.execution_failure_state is not None and job.error_code is not None
        else "JOB_DEADLINE_EXCEEDED"
    )
    failed_job = _clear_worker(
        replace(job, status="FAILED", retry_at=None, error_code=error_code),
        result_id=None,
    )
    if outbox.status in {"PENDING", "CLAIMED"}:
        failed_outbox = replace(
            outbox,
            status="DEAD",
            lease_token=None,
            lease_expires_at=None,
            reconciliation_required=False,
            last_error_code=error_code,
        )
    else:
        failed_outbox = outbox
    return failed_job, failed_outbox


def _validate_pair(job: JobRecord, outbox: DispatchOutboxRecord) -> None:
    _validate_fencing_epochs(job)
    if (
        job.job_id != outbox.job_id
        or job.event_id != outbox.event_id
        or job.dispatch_generation != outbox.generation
        or isinstance(job.dispatcher_epoch, bool)
        or not isinstance(job.dispatcher_epoch, int)
        or isinstance(outbox.lease_epoch, bool)
        or not isinstance(outbox.lease_epoch, int)
        or job.dispatcher_epoch < outbox.lease_epoch
        or outbox.lease_epoch < 0
        or (outbox.status == "CLAIMED" and outbox.lease_epoch < 1)
        or (
            outbox.status == "CONFIRMED"
            and (
                not outbox.confirmed_by_token
                or outbox.confirmed_by_epoch is None
                or isinstance(outbox.confirmed_by_epoch, bool)
                or not isinstance(outbox.confirmed_by_epoch, int)
                or outbox.confirmed_by_epoch < 1
                or outbox.confirmed_by_epoch != outbox.lease_epoch
                or outbox.lease_token is not None
                or outbox.lease_expires_at is not None
            )
        )
    ):
        raise WorkflowConflict("The job and dispatch record do not match.")


def _validate_fencing_epochs(job: JobRecord) -> None:
    for epoch in (job.worker_epoch, job.dispatcher_epoch):
        if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0:
            raise WorkflowConflict("A valid nonnegative fencing epoch is required.")


def _require_dispatch_lease(
    outbox: DispatchOutboxRecord, lease_token: str, lease_epoch: int, now: int
) -> None:
    if (
        outbox.status != "CLAIMED"
        or not isinstance(lease_token, str)
        or not lease_token
        or outbox.lease_token != lease_token
        or isinstance(lease_epoch, bool)
        or not isinstance(lease_epoch, int)
        or outbox.lease_epoch != lease_epoch
        or lease_epoch < 1
        or isinstance(now, bool)
        or not isinstance(now, int)
        or outbox.lease_expires_at is None
        or outbox.lease_expires_at <= now
    ):
        raise WorkflowConflict("The dispatcher lease is no longer valid.")


def _verification_matches(
    job: JobRecord,
    result_digest: str,
    verification_record: VerificationRecord | None,
) -> bool:
    return (
        verification_record is not None
        and bool(verification_record.verification_id)
        and verification_record.job_id == job.job_id
        and verification_record.source_revision == job.source_revision
        and verification_record.candidate_result_digest == result_digest.lower()
        and verification_record.outcome == "PASS"
        and bool(verification_record.verifier_version)
    )


def _validate_lease(request_id: str, now: int, lease_seconds: int, *, maximum: int) -> None:
    if (
        not isinstance(request_id, str)
        or not request_id
        or isinstance(now, bool)
        or not isinstance(now, int)
    ):
        raise WorkflowConflict("A valid claim request ID and timestamp are required.")
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or lease_seconds < 1:
        raise WorkflowConflict("Lease duration must be a positive integer.")
    if lease_seconds > maximum:
        raise WorkflowConflict("Lease duration exceeds its configured maximum.")


def _require_generation(generation: int) -> None:
    if isinstance(generation, bool) or not isinstance(generation, int) or generation < 1:
        raise WorkflowConflict("Dispatch generation must be a positive integer.")


def _require_error_code(error_code: str) -> None:
    if not isinstance(error_code, str) or not _SAFE_ERROR_CODE.fullmatch(error_code):
        raise WorkflowConflict("A sanitized stable error code is required.")


def _workflow_failure_code(state: WorkflowExecutionFailure) -> str:
    if state == "FAILED":
        return "WORKFLOW_EXECUTION_FAILED"
    if state == "TIMED_OUT":
        return "WORKFLOW_EXECUTION_TIMED_OUT"
    if state == "ABORTED":
        return "WORKFLOW_EXECUTION_ABORTED"
    raise WorkflowConflict("A terminal workflow failure observation is required.")


def _require_retry_policy(max_attempts: int, base_delay: int, max_delay: int) -> None:
    values = (max_attempts, base_delay, max_delay)
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in values):
        raise WorkflowConflict("Retry limits and delays must be positive integers.")
    if base_delay > max_delay:
        raise WorkflowConflict("Base retry delay cannot exceed the maximum delay.")


def _backoff(attempt: int, base_delay: int, max_delay: int) -> int:
    _require_generation(attempt)
    return min(base_delay * (2 ** (attempt - 1)), max_delay)
