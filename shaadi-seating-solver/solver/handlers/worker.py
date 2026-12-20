"""Provider-independent Lambda-shaped worker entry point.

The repository/engine is injected by a trusted runtime factory. Invocation
payloads carry only job ID and dispatch generation; durable input is loaded by
the engine after it acquires a worker lease.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from workflow import JobRecord, WorkflowConflict


class WorkerRunner(Protocol):
    def run_worker(self, job_id: str, generation: int) -> JobRecord: ...


_worker_runner: WorkerRunner | None = None


def configure_worker_runner(runner: WorkerRunner) -> None:
    """Install the process runtime's durable repository-backed runner."""
    global _worker_runner
    _worker_runner = runner


def lambda_handler(event: object, context: object) -> dict[str, object]:
    """Standard two-argument Lambda shape; fail closed until a runtime is wired."""
    if _worker_runner is None:
        return _error(
            503,
            "worker_runtime_unconfigured",
            "The worker runtime is not configured.",
        )
    return worker_handler(event, context, _worker_runner)


def worker_handler(
    event: object, context: object, runner: WorkerRunner
) -> dict[str, object]:
    """Validate an IDs-only invocation and execute through the fenced engine."""
    del context
    if not isinstance(event, Mapping) or set(event) != {"jobId", "generation"}:
        return _error(
            400,
            "invalid_worker_input",
            "Worker input must contain jobId and generation.",
        )
    job_id = event.get("jobId")
    generation = event.get("generation")
    if (
        not isinstance(job_id, str)
        or not job_id.strip()
        or isinstance(generation, bool)
        or not isinstance(generation, int)
        or generation < 1
    ):
        return _error(400, "invalid_worker_input", "Worker job identity is invalid.")
    try:
        result = runner.run_worker(job_id, generation)
    except WorkflowConflict:
        return _error(409, "worker_claim_conflict", "The job is no longer eligible to run.")
    except Exception:
        return _error(500, "worker_runtime_failure", "The worker could not complete the job.")
    return {
        "statusCode": 200,
        "body": {
            "jobId": result.job_id,
            "generation": generation,
            "status": result.status,
            "errorCode": result.error_code,
        },
    }


def _error(status: int, code: str, message: str) -> dict[str, object]:
    return {
        "statusCode": status,
        "body": {"error": {"code": code, "message": message}},
    }
