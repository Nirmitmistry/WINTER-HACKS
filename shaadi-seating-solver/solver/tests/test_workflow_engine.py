"""Durable dispatcher and worker integration tests using real SQLite state."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from durable_store import DurableStorageError, SQLiteDurableRepository
from handlers.worker import lambda_handler, worker_handler
from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.cpsat import solve
from seating.io import load_problem, problem_to_dict, solution_to_dict
from service import CloudApplicationService, PlanRecord
from workflow import ExecutionObservation, LeaseClaimRequest, WorkflowConflict, digest_result
from workflow_engine import DurableWorkflowEngine

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


class _Clock:
    def __init__(self) -> None:
        self.value = 1_700_000_000

    def __call__(self) -> int:
        return self.value


class _Verifier:
    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        return VerifiedClaims(credential.removeprefix("owner:"), "test-issuer")


class _Starter:
    def __init__(self) -> None:
        self.executions: dict[str, str] = {}
        self.starts: list[tuple[str, dict[str, object]]] = []
        self.start_error = False
        self.observation = "ABSENT"

    def start(self, execution_name: str, payload: Mapping[str, object]) -> None:
        copied = dict(payload)
        self.starts.append((execution_name, copied))
        if self.start_error:
            raise RuntimeError("provider details must not be surfaced")
        self.executions[execution_name] = "RUNNING"

    def observe(self, execution_name: str) -> ExecutionObservation:
        return ExecutionObservation(
            execution_name, self.executions.get(execution_name, self.observation)  # type: ignore[arg-type]
        )


@pytest.fixture
def context(tmp_path: Path):
    clock = _Clock()
    repo = SQLiteDurableRepository(tmp_path / "workflow.sqlite3", clock=clock)
    service = CloudApplicationService(repo, repo, repo, repo)
    owner = TrustedIdentityBoundary(_Verifier()).authenticate("owner:owner-a")
    problem = problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))
    event = service.create_event(owner, "event-a", "Wedding", None, problem)
    starter = _Starter()
    engine = DurableWorkflowEngine(repo, starter, clock=clock)
    return clock, repo, service, owner, event, starter, engine


def _solve_job(service: CloudApplicationService, owner: object, event_id: str):
    return service.create_solve_job(owner, event_id, 1, "solve-key", "balanced")  # type: ignore[arg-type]


def test_standard_worker_handler_fails_closed_without_runtime_configuration() -> None:
    response = lambda_handler({"jobId": "job-a", "generation": 1}, None)
    assert response == {
        "statusCode": 503,
        "body": {
            "error": {
                "code": "worker_runtime_unconfigured",
                "message": "The worker runtime is not configured.",
            }
        },
    }


def test_dispatch_start_confirm_and_worker_publish_verified_result(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    summary = engine.dispatch_due()
    assert summary.claimed == summary.started == 1
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None and current.status == "DISPATCHING"
    assert starter.starts[0][1] == {
        "jobId": job.job_id,
        "eventId": event.event_id,
        "sourceRevision": 1,
        "kind": "solve",
        "inputId": job.input_id,
        "generation": 1,
    }
    response = worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
    assert response["statusCode"] == 200
    body = response["body"]
    assert isinstance(body, dict) and body["status"] == "SUCCEEDED"
    result = repo.get_job_for_execution(job.job_id)
    assert result is not None
    assert result.result_digest is not None
    assert repo.get_plan(event.event_id, result.result_id or "") is not None
    assert engine.dispatch_due().claimed == 0


def test_worker_entry_rejects_untrusted_problem_data_missing_jobs_and_stale_generation(
    context: tuple,
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    missing = worker_handler({"jobId": "missing", "generation": 1}, None, engine)
    forged_data = worker_handler(
        {"jobId": "missing", "generation": 1, "problem": {"guests": []}}, None, engine
    )
    assert missing["statusCode"] == 409
    assert forged_data["statusCode"] == 400
    job = _solve_job(service, owner, event.event_id)
    with pytest.raises(WorkflowConflict, match="generation"):
        engine.run_worker(job.job_id, 2)


def test_worker_entry_rejects_unconfirmed_job_and_duplicate_invocation(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    rejected = worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
    assert rejected["statusCode"] == 409
    engine.dispatch_due()
    accepted = worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
    duplicate = worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
    assert accepted["statusCode"] == 200
    assert duplicate["statusCode"] == 409


def test_worker_marks_result_stale_when_source_revision_advances(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    service.update_event(owner, event.event_id, 1, "Wedding updated", None, event.problem)
    engine.dispatch_due()
    result = engine.run_worker(job.job_id, 1)
    assert result.status == "STALE"
    assert result.error_code == "STALE_REVISION"
    assert result.result_id is None


def test_independent_verifier_rejection_is_terminal_failure(context: tuple, monkeypatch) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()

    def reject(_problem: object, _assignments: object):
        return ["simulated violation"]

    import workflow_engine

    monkeypatch.setattr(workflow_engine, "verify", reject)
    result = engine.run_worker(job.job_id, 1)
    assert result.status == "FAILED"
    assert result.error_code == "VERIFICATION_FAILED"
    assert result.result_id is None


def test_interrupted_worker_leaves_lease_for_durable_recovery(
    context: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()

    def interrupt(_request: object):
        raise KeyboardInterrupt

    import workflow_engine

    monkeypatch.setattr(workflow_engine, "handle_request", interrupt)
    with pytest.raises(KeyboardInterrupt):
        worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
    running = repo.get_job_for_execution(job.job_id)
    assert running is not None and running.status == "RUNNING"
    clock.value += 51
    assert engine.recover() == (0, 1)
    recovered = repo.get_job_for_execution(job.job_id)
    assert recovered is not None and recovered.status == "QUEUED"


def test_repair_job_uses_immutable_delta_and_publishes_separate_proposal(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    parsed = load_problem(FIXTURES / "tiny_feasible.json")
    solution = solve(parsed)
    base = repo.save_plan(
        PlanRecord(
            "base-plan",
            event.event_id,
            1,
            solution.status,
            False,
            event.problem,
            solution_to_dict(solution),
            1,
        )
    )
    repo.accept_plan(event.event_id, owner.subject, base.plan_id, 1)
    delta = {
        "kind": "resize",
        "payload": {
            "householdId": "H1",
            "removeGuestIds": ["G2"],
        },
        "receivedAt": "2026-03-01T10:00:00Z",
    }
    job = service.create_repair_job(
        owner, event.event_id, 1, "repair-key", base.plan_id, delta
    )
    engine.dispatch_due()
    completed = engine.run_worker(job.job_id, 1)
    assert completed.status == "SUCCEEDED"
    repairs = repo.list_repairs(event.event_id)
    assert len(repairs) == 1
    assert repairs[0].decision == "PENDING"
    assert repairs[0].repair_id != repairs[0].resulting_plan_id
    accepted = repo.get_accepted_plan(event.event_id)
    assert accepted is not None and accepted.plan_id == base.plan_id


def test_dispatcher_restart_reconciles_started_execution_without_duplicate_start(
    context: tuple,
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    outbox = repo.list_dispatch_candidates(clock(), 1)[0][1]
    repo.claim_dispatch(
        LeaseClaimRequest(
            "dispatcher-crashed", owner.subject, event.event_id, job.job_id, 1, "dispatcher"
        ),
        clock(),
        20,
    )
    starter.executions[outbox.execution_name] = "RUNNING"
    clock.value += 20
    recovered_engine = DurableWorkflowEngine(repo, starter, clock=clock)
    summary = recovered_engine.dispatch_due()
    assert summary.reconciled == 1
    assert starter.starts == []
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None and current.status == "DISPATCHING"
    assert repo.list_dispatch_candidates(clock(), 1) == []


def test_expired_dispatch_claim_absence_uses_backoff_and_bounded_attempts(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    outbox = repo.list_dispatch_candidates(clock(), 1)[0][1]
    repo.claim_dispatch(
        LeaseClaimRequest(
            "dispatcher-lost-response", owner.subject, event.event_id, job.job_id, 1, "dispatcher"
        ),
        clock(),
        20,
    )
    clock.value += 20
    reconciled = engine.dispatch_due()
    assert reconciled.reconciled == 1
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None and current.status == "QUEUED"
    pending = repo.list_dispatch_candidates(clock(), 1)
    assert pending == []  # Backoff prevents an immediate retry.
    clock.value = current.retry_at or clock.value
    starter.start_error = True
    engine.dispatch_due()
    final = repo.get_job_for_execution(job.job_id)
    assert final is not None and final.status == "FAILED"
    assert final.error_code == "DISPATCH_UNAVAILABLE"
    assert {name for name, _payload in starter.starts} == {outbox.execution_name}


def test_uncertain_start_uses_same_identity_and_bounded_absent_retries(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    starter.start_error = True
    first = engine.dispatch_due()
    assert first.failed == 0
    assert repo.get_job_for_execution(job.job_id).status == "QUEUED"  # type: ignore[union-attr]
    first_name = starter.starts[0][0]
    clock.value += 2
    engine.dispatch_due()
    clock.value += 4
    third = engine.dispatch_due()
    assert third.failed == 1
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None and current.status == "FAILED"
    assert {name for name, _payload in starter.starts} == {first_name}


def test_worker_crash_recovery_requeues_with_new_generation_and_fences_old_token(
    context: tuple,
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    claimed = repo.claim_worker(
        LeaseClaimRequest("worker-crashed", owner.subject, event.event_id, job.job_id, 1, "worker"),
        clock(),
        50,
    )
    old_token = claimed.worker_token
    repo = SQLiteDurableRepository(repo.database_path, clock=clock)
    engine = DurableWorkflowEngine(repo, starter, clock=clock)
    clock.value += 51
    assert engine.recover() == (0, 1)
    recovered = repo.get_job_for_execution(job.job_id)
    assert recovered is not None and recovered.status == "QUEUED"
    assert recovered.dispatch_generation == 2
    with pytest.raises(WorkflowConflict):
        repo.publish_result(
            job.job_id,
            old_token or "",
            claimed.worker_epoch,
            "INFEASIBLE",
            "late-result",
            {"status": "infeasible"},
            digest_result({"status": "infeasible"}),
            None,
            clock(),
        )


def test_duplicate_worker_claim_is_rejected(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None
    first = repo.claim_worker(
        LeaseClaimRequest("worker-one", owner.subject, event.event_id, job.job_id, 1, "worker"),
        clock(),
        50,
    )
    with pytest.raises(WorkflowConflict):
        repo.claim_worker(
            LeaseClaimRequest("worker-two", owner.subject, event.event_id, job.job_id, 1, "worker"),
            clock(),
            50,
        )
    assert first.worker_token is not None


def test_storage_failure_does_not_become_infeasible_and_is_recoverable(
    context: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    original = repo.publish_result

    def fail_publish(*args: object, **kwargs: object):
        raise DurableStorageError("private storage failure")

    monkeypatch.setattr(repo, "publish_result", fail_publish)
    with pytest.raises(DurableStorageError):
        engine.run_worker(job.job_id, 1)
    current = repo.get_job_for_execution(job.job_id)
    assert current is not None and current.status == "RUNNING"
    assert current.result_outcome is None
    monkeypatch.setattr(repo, "publish_result", original)
    clock.value += 51
    assert engine.recover() == (0, 1)
    recovered = repo.get_job_for_execution(job.job_id)
    assert recovered is not None and recovered.status == "QUEUED"


def test_unexpected_worker_error_is_not_reported_as_infeasible(context: tuple, monkeypatch):
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()

    def runtime_error(_request: object):
        return 500, {"error": {"code": "solver_runtime_error"}}

    import workflow_engine

    monkeypatch.setattr(workflow_engine, "handle_request", runtime_error)
    result = engine.run_worker(job.job_id, 1)
    assert result.status == "QUEUED"
    assert result.error_code == "SOLVER_FAILURE"
    assert result.result_outcome is None


def test_solver_unknown_is_retryable_and_never_infeasible(context: tuple, monkeypatch):
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()

    def unknown(_request: object):
        return 200, {"status": "unknown"}

    import workflow_engine

    monkeypatch.setattr(workflow_engine, "handle_request", unknown)
    result = engine.run_worker(job.job_id, 1)
    assert result.status == "QUEUED"
    assert result.error_code == "SOLVER_UNKNOWN"
    assert result.result_outcome is None


def test_deadline_recovery_fences_active_worker(context: tuple) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    claimed = repo.claim_worker(
        LeaseClaimRequest(
            "worker-before-deadline", owner.subject, event.event_id, job.job_id, 1, "worker"
        ),
        clock(),
        50,
    )
    clock.value = job.execution_deadline_at
    assert engine.recover() == (1, 0)
    failed = repo.get_job_for_execution(job.job_id)
    assert failed is not None and failed.status == "FAILED"
    assert failed.error_code == "JOB_DEADLINE_EXCEEDED"
    assert failed.worker_token is None
    with pytest.raises(WorkflowConflict):
        repo.heartbeat_worker(
            job.job_id,
            claimed.worker_token or "",
            claimed.worker_epoch,
            clock(),
            clock() + 30,
        )


def test_solver_infeasibility_is_a_business_result_not_worker_failure(
    context: tuple, monkeypatch
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()

    def infeasible(_request: object):
        return 200, {"status": "infeasible", "diagnostics": {"reasons": ["capacity"]}}

    import workflow_engine

    monkeypatch.setattr(workflow_engine, "handle_request", infeasible)
    result = engine.run_worker(job.job_id, 1)
    assert result.status == "INFEASIBLE"
    assert result.result_outcome == "INFEASIBLE"
    assert result.error_code is None


@pytest.mark.parametrize(
    ("execution_state", "error_code"),
    [
        ("FAILED", "WORKFLOW_EXECUTION_FAILED"),
        ("TIMED_OUT", "WORKFLOW_EXECUTION_TIMED_OUT"),
        ("ABORTED", "WORKFLOW_EXECUTION_ABORTED"),
    ],
)
def test_terminal_execution_failures_are_distinct_and_idempotent(
    context: tuple, execution_state: str, error_code: str
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    outbox = repo.get_dispatch_outbox(job.job_id, 1)
    assert outbox is not None
    observation = ExecutionObservation(outbox.execution_name, execution_state)  # type: ignore[arg-type]
    assert engine.record_execution_failure(job.job_id, 1, observation) == "FAILED"
    failed = repo.get_job_for_execution(job.job_id)
    assert failed is not None and failed.status == "FAILED"
    assert failed.error_code == error_code
    assert engine.record_execution_failure(job.job_id, 1, observation) == "FAILED"


def test_workflow_failure_preserves_worker_publication_grace_and_rejects_heartbeat(
    context: tuple,
) -> None:
    clock, repo, service, owner, event, starter, engine = context
    job = _solve_job(service, owner, event.event_id)
    engine.dispatch_due()
    claimed = repo.claim_worker(
        LeaseClaimRequest("worker-live", owner.subject, event.event_id, job.job_id, 1, "worker"),
        clock(),
        40,
    )
    outbox = repo.get_dispatch_outbox(job.job_id, 1)
    assert outbox is not None
    observation = ExecutionObservation(outbox.execution_name, "TIMED_OUT")
    assert engine.record_execution_failure(job.job_id, 1, observation) == "DEFERRED"
    pending = repo.get_job_for_execution(job.job_id)
    assert pending is not None and pending.status == "RUNNING"
    assert pending.worker_token == claimed.worker_token
    assert pending.lease_expires_at == claimed.lease_expires_at
    with pytest.raises(WorkflowConflict):
        repo.heartbeat_worker(
            job.job_id,
            claimed.worker_token or "",
            claimed.worker_epoch,
            clock(),
            clock() + 30,
        )


def test_observability_events_contain_only_allowlisted_metadata(context: tuple) -> None:
    clock, repo, service, owner, event, starter, _engine = context
    events = []
    engine = DurableWorkflowEngine(repo, starter, clock=clock, event_sink=events.append)
    service.create_solve_job(owner, event.event_id, 1, "private-key", "balanced")
    engine.dispatch_due()
    assert events
    assert all(event.job_id and event.status for event in events)
    assert "Wedding" not in repr(events)
    assert "private-key" not in repr(events)
