"""Provider-independent durable job dispatch and worker execution.

The engine uses repository transitions for all ownership and fencing changes.
It contains no cloud SDKs. A future launcher may map ``ExecutionStarter`` to a
workflow service; the local implementation can use the protocol in tests.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from application import handle_request
from seating.io import ValidationError, problem_from_dict, solution_from_dict
from seating.verify import verify
from service import EventRepository, JobRepository, PlanRepository
from workflow import (
    MAX_DISPATCHER_LEASE_SECONDS,
    MAX_WORKER_LEASE_SECONDS,
    ExecutionObservation,
    JobRecord,
    LeaseClaimRequest,
    RetryPolicy,
    VerificationRecord,
    WorkflowConflict,
    WorkflowRepository,
    digest_result,
)

_LOG = logging.getLogger("shaadi.workflow")


class WorkflowEngineRepository(
    EventRepository, JobRepository, PlanRepository, WorkflowRepository, Protocol
):
    """Combined service and workflow repository surface needed by a worker."""


@dataclass(frozen=True, slots=True)
class WorkflowEvent:
    """Allowlisted structured operational event. It never carries solver data."""

    name: str
    job_id: str
    generation: int
    status: str
    attempt: int
    epoch: int | None = None
    error_code: str | None = None


class ExecutionStarter(Protocol):
    """Adapter for starting and observing an execution under a stable name."""

    def start(self, execution_name: str, payload: Mapping[str, object]) -> None: ...

    def observe(self, execution_name: str) -> ExecutionObservation: ...


@dataclass(frozen=True, slots=True)
class DispatchSummary:
    claimed: int
    started: int
    reconciled: int
    failed: int


class DurableWorkflowEngine:
    """Dispatch durable outbox records and execute claimed jobs locally.

    The repository is an injected provider-independent contract. The checked-in
    implementation is SQLite; no cloud adapter is implemented here.
    """

    def __init__(
        self,
        repository: WorkflowEngineRepository,
        starter: ExecutionStarter,
        *,
        clock: Callable[[], int] | None = None,
        retry_policy: RetryPolicy | None = None,
        dispatcher_lease_seconds: int = 20,
        worker_lease_seconds: int = 50,
        heartbeat_interval_seconds: float = 15.0,
        batch_size: int = 50,
        event_sink: Callable[[WorkflowEvent], None] | None = None,
    ) -> None:
        self.repository = repository
        self.starter = starter
        self.clock = clock or (lambda: int(time.time()))
        self.retry_policy = retry_policy or RetryPolicy(3, 2, 30)
        self.dispatcher_lease_seconds = dispatcher_lease_seconds
        self.worker_lease_seconds = worker_lease_seconds
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.batch_size = batch_size
        self.event_sink = event_sink
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size < 1
            or isinstance(dispatcher_lease_seconds, bool)
            or not isinstance(dispatcher_lease_seconds, int)
            or not 1 <= dispatcher_lease_seconds <= MAX_DISPATCHER_LEASE_SECONDS
            or isinstance(worker_lease_seconds, bool)
            or not isinstance(worker_lease_seconds, int)
            or not 1 <= worker_lease_seconds <= MAX_WORKER_LEASE_SECONDS
            or heartbeat_interval_seconds <= 0
            or heartbeat_interval_seconds >= worker_lease_seconds
        ):
            raise ValueError("workflow batch, leases, and heartbeat interval are invalid")

    def dispatch_due(self) -> DispatchSummary:
        """Claim due work, start/reconcile by deterministic identity, and persist."""
        candidates = self.repository.list_dispatch_candidates(self.clock(), self.batch_size)
        claimed = started = reconciled = failed = 0
        for job, outbox in candidates:
            now = self.clock()
            request = LeaseClaimRequest(
                uuid.uuid4().hex,
                job.owner_sub,
                job.event_id,
                job.job_id,
                outbox.generation,
                "dispatcher",
            )
            try:
                claim = self.repository.claim_dispatch(
                    request, now, self.dispatcher_lease_seconds
                )
            except WorkflowConflict:
                continue
            if not claim.should_start_execution and not claim.should_reconcile_execution:
                continue
            claimed += 1
            self._emit(
                WorkflowEvent(
                    "dispatch_claimed",
                    job.job_id,
                    outbox.generation,
                    claim.outbox.status,
                    claim.outbox.attempt_count,
                    claim.outbox.lease_epoch,
                )
            )
            token = claim.outbox.lease_token
            epoch = claim.outbox.lease_epoch
            if token is None:
                continue
            if claim.should_reconcile_execution:
                observation = self._observe_or_unknown(claim.outbox.execution_name)
                try:
                    result = self.repository.reconcile_dispatch(
                        job.job_id,
                        outbox.generation,
                        token,
                        epoch,
                        self.clock(),
                        observation,
                        self.retry_policy,
                    )
                    reconciled += 1
                    if result.state == "FAILED":
                        failed += 1
                    failure_code = {
                        "FAILED": "WORKFLOW_EXECUTION_FAILED",
                        "TIMED_OUT": "WORKFLOW_EXECUTION_TIMED_OUT",
                        "ABORTED": "WORKFLOW_EXECUTION_ABORTED",
                    }.get(observation.state)
                    self._emit(
                        WorkflowEvent(
                            "dispatch_reconciled",
                            job.job_id,
                            outbox.generation,
                            result.state,
                            claim.outbox.attempt_count,
                            epoch,
                            failure_code,
                        )
                    )
                except WorkflowConflict:
                    continue
                continue
            payload: dict[str, object] = {
                "jobId": job.job_id,
                "eventId": job.event_id,
                "sourceRevision": job.source_revision,
                "kind": job.operation,
                "inputId": job.input_id,
                "generation": outbox.generation,
            }
            try:
                self.starter.start(claim.outbox.execution_name, payload)
            except Exception:
                observation = self._observe_or_unknown(claim.outbox.execution_name)
                try:
                    result = self.repository.reconcile_dispatch(
                        job.job_id,
                        outbox.generation,
                        token,
                        epoch,
                        self.clock(),
                        observation,
                        self.retry_policy,
                    )
                    reconciled += 1
                    if result.state == "FAILED":
                        failed += 1
                    self._emit(
                        WorkflowEvent(
                            "dispatch_reconciled",
                            job.job_id,
                            outbox.generation,
                            result.state,
                            claim.outbox.attempt_count,
                            epoch,
                            "DISPATCH_UNAVAILABLE" if observation.state == "ABSENT" else None,
                        )
                    )
                except WorkflowConflict:
                    pass
                continue
            try:
                self.repository.confirm_dispatch(
                    job.job_id, outbox.generation, token, epoch, self.clock()
                )
                started += 1
                self._emit(
                    WorkflowEvent(
                        "dispatch_started",
                        job.job_id,
                        outbox.generation,
                        "CONFIRMED",
                        claim.outbox.attempt_count,
                        epoch,
                    )
                )
            except WorkflowConflict:
                # Start may have succeeded while the lease expired. A later pass
                # inspects the same deterministic execution name before retrying.
                continue
        return DispatchSummary(claimed, started, reconciled, failed)

    def run_worker(self, job_id: str, generation: int) -> JobRecord:
        """Claim and execute one confirmed job; stale completion is repository-fenced."""
        if (
            not isinstance(job_id, str)
            or not job_id.strip()
            or isinstance(generation, bool)
            or not isinstance(generation, int)
            or generation < 1
        ):
            raise WorkflowConflict("A valid job identity and generation are required.")
        job = self.repository.get_job_for_execution(job_id)
        if job is None:
            raise WorkflowConflict("The job is unavailable.")
        if job.dispatch_generation != generation:
            raise WorkflowConflict("The requested job generation is stale.")
        request = LeaseClaimRequest(
            uuid.uuid4().hex,
            job.owner_sub,
            job.event_id,
            job.job_id,
            generation,
            "worker",
        )
        claimed = self.repository.claim_worker(request, self.clock(), self.worker_lease_seconds)
        token = claimed.worker_token
        if token is None:
            raise WorkflowConflict("The worker lease was not acquired.")
        self._emit(
            WorkflowEvent(
                "worker_started",
                job.job_id,
                job.dispatch_generation,
                claimed.status,
                claimed.attempt_count,
                claimed.worker_epoch,
            )
        )
        try:
            result = self._execute_with_heartbeat(claimed, token)
        except _InvalidInput:
            failed = self.repository.fail_worker(
                job.job_id,
                token,
                claimed.worker_epoch,
                self.clock(),
                "INVALID_WORKFLOW_INPUT",
                False,
                self.retry_policy,
            )
            self._emit_worker_finish(failed, "INVALID_WORKFLOW_INPUT")
            return failed
        except _SolverFailure as error:
            failed = self.repository.fail_worker(
                job.job_id,
                token,
                claimed.worker_epoch,
                self.clock(),
                error.code,
                error.retryable,
                self.retry_policy,
            )
            self._emit_worker_finish(failed, error.code)
            return failed
        # Storage/publish errors intentionally escape; expiry recovery owns the
        # lease afterward and no infrastructure error becomes INFEASIBLE.
        if result.outcome == "INFEASIBLE":
            completed = self.repository.publish_result(
                job.job_id,
                token,
                claimed.worker_epoch,
                "INFEASIBLE",
                uuid.uuid4().hex,
                result.result,
                result.digest,
                None,
                self.clock(),
            )
        else:
            verification_id = uuid.uuid4().hex
            self.repository.record_verification(
                VerificationRecord(
                    verification_id,
                    job.job_id,
                    job.source_revision,
                    result.digest,
                    "PASS",
                    "independent-python-verifier-v1",
                )
            )
            completed = self.repository.publish_result(
                job.job_id,
                token,
                claimed.worker_epoch,
                "SUCCEEDED",
                uuid.uuid4().hex,
                result.result,
                result.digest,
                verification_id,
                self.clock(),
            )
        self._emit_worker_finish(completed, None)
        return completed

    def record_execution_failure(
        self,
        job_id: str,
        generation: int,
        observation: ExecutionObservation,
        *,
        dispatcher_token: str | None = None,
        dispatcher_epoch: int | None = None,
    ) -> str:
        """Record an exact terminal workflow observation without solver relabeling."""
        if observation.state not in {"FAILED", "TIMED_OUT", "ABORTED"}:
            raise WorkflowConflict("A terminal execution failure is required.")
        job = self.repository.get_job_for_execution(job_id)
        outbox = self.repository.get_dispatch_outbox(job_id, generation)
        if job is None or outbox is None:
            raise WorkflowConflict("The workflow execution is unavailable.")
        confirmed_epoch = dispatcher_epoch
        if (
            outbox.status == "CONFIRMED"
            and dispatcher_token is None
            and confirmed_epoch is None
        ):
            confirmed_epoch = outbox.confirmed_by_epoch
        result = self.repository.record_workflow_execution_failure(
            job_id,
            generation,
            observation,
            self.clock(),
            dispatcher_token,
            confirmed_epoch,
        )
        error_code = {
            "FAILED": "WORKFLOW_EXECUTION_FAILED",
            "TIMED_OUT": "WORKFLOW_EXECUTION_TIMED_OUT",
            "ABORTED": "WORKFLOW_EXECUTION_ABORTED",
        }[observation.state]
        self._emit(
            WorkflowEvent(
                "workflow_execution_failed",
                job_id,
                generation,
                result.job.status,
                result.job.attempt_count,
                result.outbox.confirmed_by_epoch,
                error_code,
            )
        )
        return result.state

    def _execute_with_heartbeat(self, job: JobRecord, token: str) -> _WorkerResult:
        """Renew a bounded lease while compute runs; repository fences failures."""
        stopped = threading.Event()

        def renew() -> None:
            while not stopped.wait(self.heartbeat_interval_seconds):
                now = self.clock()
                try:
                    updated = self.repository.heartbeat_worker(
                        job.job_id,
                        token,
                        job.worker_epoch,
                        now,
                        now + self.worker_lease_seconds,
                    )
                except WorkflowConflict:
                    return
                except Exception:
                    self._emit(
                        WorkflowEvent(
                            "worker_lease_renewal_failed",
                            job.job_id,
                            job.dispatch_generation,
                            "RUNNING",
                            job.attempt_count,
                            job.worker_epoch,
                            "WORKER_LEASE_RENEWAL_FAILED",
                        )
                    )
                    return
                self._emit(
                    WorkflowEvent(
                        "worker_lease_renewed",
                        job.job_id,
                        job.dispatch_generation,
                        updated.status,
                        updated.attempt_count,
                        updated.worker_epoch,
                    )
                )

        heartbeat = threading.Thread(target=renew, name="seating-worker-lease", daemon=True)
        heartbeat.start()
        try:
            return self._execute(job)
        finally:
            stopped.set()
            heartbeat.join(timeout=self.heartbeat_interval_seconds + 1.0)

    def recover(self) -> tuple[int, int]:
        """Recover expired worker leases and absolute deadlines after restart."""
        now = self.clock()
        deadline_count = 0
        for job in self.repository.list_expired_deadline_jobs(now, self.batch_size):
            try:
                self.repository.recover_job_deadline(job.job_id, now)
                deadline_count += 1
                self._emit(
                    WorkflowEvent(
                        "job_deadline_recovered",
                        job.job_id,
                        job.dispatch_generation,
                        "FAILED",
                        job.attempt_count,
                        job.worker_epoch,
                        "JOB_DEADLINE_EXCEEDED",
                    )
                )
            except WorkflowConflict:
                continue
        worker_count = 0
        for job in self.repository.list_expired_worker_jobs(now, self.batch_size):
            if job.worker_token is None:
                continue
            try:
                updated = self.repository.recover_expired_worker(
                    job.job_id,
                    job.worker_token,
                    job.worker_epoch,
                    now,
                    self.retry_policy,
                )
                worker_count += 1
                self._emit_worker_finish(updated, updated.error_code)
            except WorkflowConflict:
                continue
        return deadline_count, worker_count

    def _observe_or_unknown(self, execution_name: str) -> ExecutionObservation:
        try:
            result = self.starter.observe(execution_name)
            if result.execution_name != execution_name:
                return ExecutionObservation(execution_name, "UNKNOWN")
            return result
        except Exception:
            return ExecutionObservation(execution_name, "UNKNOWN")

    def _execute(self, job: JobRecord) -> _WorkerResult:
        job_input = self.repository.get_job_input(job.owner_sub, job.event_id, job.job_id)
        revision = self.repository.get_owned_revision(
            job.event_id, job.owner_sub, job.source_revision
        )
        if job_input is None or revision is None or revision.problem is None:
            raise _InvalidInput
        try:
            envelope = json.loads(job_input.canonical_request)
            if not isinstance(envelope, dict) or envelope.get("operation") != job.operation:
                raise _InvalidInput
            request = envelope.get("request")
            if not isinstance(request, dict):
                raise _InvalidInput
            payload: dict[str, object] = {"operation": job.operation, "problem": revision.problem}
            if job.operation == "solve":
                payload["variant"] = request.get("variant", "balanced")
            else:
                base_plan_id = request.get("basePlanId")
                if not isinstance(base_plan_id, str) or base_plan_id != job.base_plan_id:
                    raise _InvalidInput
                base_plan = self.repository.get_plan(job.event_id, base_plan_id)
                if base_plan is None or base_plan.source_revision != job.source_revision:
                    raise _InvalidInput
                payload["problem"] = base_plan.problem
                payload["previousSolution"] = base_plan.solution
                payload["delta"] = request.get("delta")
        except (ValueError, TypeError, KeyError):
            raise _InvalidInput from None
        status, response = handle_request(payload)
        if status != 200:
            if status == 400:
                raise _InvalidInput
            raise _SolverFailure("SOLVER_FAILURE", True)
        if job.operation == "solve":
            raw_status = response.get("status")
            if raw_status == "infeasible":
                return _WorkerResult(
                    "INFEASIBLE", response, digest_result(response)
                )
            if raw_status == "unknown":
                raise _SolverFailure("SOLVER_UNKNOWN", True)
            if raw_status == "error":
                raise _SolverFailure("SOLVER_FAILURE", True)
            if raw_status not in {"optimal", "feasible"}:
                raise _InvalidInput
            candidate_problem = revision.problem
            if candidate_problem is None:
                raise _InvalidInput
            return self._verify_candidate(candidate_problem, response)
        repair_status = response.get("status")
        if repair_status == "INFEASIBLE":
            return _WorkerResult(
                "INFEASIBLE", response, digest_result(response)
            )
        if repair_status == "ERROR":
            raise _SolverFailure("SOLVER_FAILURE", True)
        if repair_status != "PROPOSED":
            raise _SolverFailure("SOLVER_FAILURE", True)
        repair_problem_value = response.get("problem")
        repair_solution_value = response.get("solution")
        if not isinstance(repair_problem_value, dict) or not isinstance(
            repair_solution_value, dict
        ):
            raise _InvalidInput
        return self._verify_candidate(repair_problem_value, response)

    def _verify_candidate(
        self, problem_value: Mapping[str, object], result: dict[str, object]
    ) -> _WorkerResult:
        try:
            if "solution" in result:
                problem = problem_from_dict(problem_value)
                solution_value = result.get("solution")
                if not isinstance(solution_value, dict):
                    raise ValidationError([])
                solution = solution_from_dict(solution_value)
            else:
                problem = problem_from_dict(problem_value)
                solution = solution_from_dict(result)
        except ValidationError:
            raise _SolverFailure("VERIFICATION_FAILED", False) from None
        if solution.status not in {"optimal", "feasible"} or verify(problem, solution.assignments):
            raise _SolverFailure("VERIFICATION_FAILED", False)
        return _WorkerResult("SUCCEEDED", result, digest_result(result))

    def _emit_worker_finish(self, job: JobRecord, error_code: str | None) -> None:
        name = "worker_finished" if job.status in {"SUCCEEDED", "INFEASIBLE"} else "worker_failed"
        self._emit(
            WorkflowEvent(
                name,
                job.job_id,
                job.dispatch_generation,
                job.status,
                job.attempt_count,
                job.worker_epoch,
                error_code,
            )
        )

    def _emit(self, event: WorkflowEvent) -> None:
        payload = {
            "event": event.name,
            "jobId": event.job_id,
            "generation": event.generation,
            "status": event.status,
            "attempt": event.attempt,
            "epoch": event.epoch,
            "errorCode": event.error_code,
        }
        _LOG.info(json.dumps(payload, separators=(",", ":"), sort_keys=True))
        if self.event_sink is not None:
            self.event_sink(event)


@dataclass(frozen=True, slots=True)
class _WorkerResult:
    outcome: Literal["SUCCEEDED", "INFEASIBLE"]
    result: dict[str, object]
    digest: str


class _InvalidInput(Exception):
    pass


class _SolverFailure(Exception):
    def __init__(self, code: str, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
