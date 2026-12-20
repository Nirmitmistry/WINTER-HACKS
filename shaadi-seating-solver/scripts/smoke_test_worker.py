#!/usr/bin/env python3
"""Run an IDs-only 400-guest worker invocation inside the solver image."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import signal
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path

from durable_store import SQLiteDurableRepository
from handlers.worker import worker_handler
from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.io import load_problem, problem_to_dict, solution_from_dict
from seating.verify import verify
from service import CloudApplicationService
from workflow import ExecutionObservation, LeaseClaimRequest
from workflow_engine import DurableWorkflowEngine


class _Verifier:
    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        if credential == "local-smoke-credential":
            return VerifiedClaims("local-smoke-owner", "local-smoke-issuer")
        return None


class _Starter:
    def start(self, execution_name: str, payload: Mapping[str, object]) -> None:
        del execution_name, payload

    def observe(self, execution_name: str) -> ExecutionObservation:
        return ExecutionObservation(execution_name, "ABSENT")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", required=True)
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, _handle_termination)
    problem = load_problem(Path(args.fixture))
    if len(problem.guests) != 400:
        raise RuntimeError("The worker smoke fixture must contain 400 guests.")

    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="seating-worker-") as temporary:
        repo = SQLiteDurableRepository(Path(temporary) / "worker.sqlite3")
        service = CloudApplicationService(repo, repo, repo, repo)
        owner = TrustedIdentityBoundary(_Verifier()).authenticate("local-smoke-credential")
        event = service.create_event(
            owner, "worker-smoke-event", "Synthetic smoke event", None, problem_to_dict(problem)
        )
        job = service.create_solve_job(owner, event.event_id, 1, "smoke-job-key", "balanced")
        dispatch = repo.claim_dispatch(
            LeaseClaimRequest(
                "smoke-dispatch-request",
                owner.subject,
                event.event_id,
                job.job_id,
                1,
                "dispatcher",
            ),
            job.created_at,
            20,
        )
        if dispatch.outbox.lease_token is None:
            raise RuntimeError("The smoke dispatch lease was not acquired.")
        repo.confirm_dispatch(
            job.job_id,
            1,
            dispatch.outbox.lease_token,
            dispatch.outbox.lease_epoch,
            job.created_at + 1,
        )
        engine = DurableWorkflowEngine(repo, _Starter())
        worker_started = time.perf_counter()
        response = worker_handler({"jobId": job.job_id, "generation": 1}, None, engine)
        worker_duration_ms = (time.perf_counter() - worker_started) * 1000
        body = response.get("body")
        if response.get("statusCode") != 200 or not isinstance(body, dict):
            raise RuntimeError("The worker invocation did not complete successfully.")
        if body.get("status") != "SUCCEEDED":
            raise RuntimeError("The 400-guest worker did not publish a successful result.")
        stored = repo.get_job_result(event.event_id, job.job_id)
        raw_result = None if stored is None else stored.get("result")
        if not isinstance(raw_result, dict):
            raise RuntimeError("The worker result snapshot was not persisted.")
        solution = solution_from_dict(raw_result)
        violations = verify(problem, solution.assignments)
        if violations:
            raise RuntimeError("The independently verified worker result has violations.")
        elapsed_ms = (time.perf_counter() - started) * 1000
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        peak_rss_bytes = peak_rss if sys.platform == "darwin" else peak_rss * 1024
        print(
            json.dumps(
                {
                    "runtimePlatform": f"{platform.system().lower()}/{platform.machine()}",
                    "python": platform.python_version(),
                    "guests": len(problem.guests),
                    "households": len(problem.households),
                    "tables": len(problem.tables),
                    "workerStatus": body["status"],
                    "violations": len(violations),
                    "workerDurationMs": round(worker_duration_ms, 1),
                    "processDurationMs": round(elapsed_ms, 1),
                    "peakProcessRssBytes": peak_rss_bytes,
                },
                sort_keys=True,
            )
        )
    return 0


def _handle_termination(_signal_number: int, _frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print(json.dumps({"workerStatus": "INTERRUPTED", "recovery": "lease-expiry"}))
        raise SystemExit(130) from None
