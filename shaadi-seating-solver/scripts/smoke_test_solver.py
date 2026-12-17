#!/usr/bin/env python3
"""Exercise the Lambda handler and verifier using a fixture inside the image runtime."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import cast


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    return parser.parse_args()


def _max_rss_bytes() -> int | None:
    try:
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (AttributeError, OSError):
        return None
    if platform.system() == "Darwin":
        return int(peak_rss)
    return int(peak_rss * 1024)


def main() -> int:
    args = _parse_args()
    candidate_roots = [Path("/var/task"), Path(__file__).resolve().parents[1] / "solver"]
    for candidate in candidate_roots:
        if (candidate / "handlers").is_dir() and (candidate / "seating").is_dir():
            sys.path.insert(0, str(candidate))
            break
    process_started = time.perf_counter()
    from ortools.sat.python import cp_model

    from handlers.api import lambda_handler
    from seating.io import load_problem, problem_to_dict, solution_from_dict
    from seating.verify import verify

    imports_finished = time.perf_counter()
    problem = load_problem(args.fixture)
    event: dict[str, object] = {
        "resource": "/solver",
        "path": "/solver",
        "httpMethod": "POST",
        "headers": {"content-type": "application/json"},
        "multiValueHeaders": {},
        "queryStringParameters": None,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "requestContext": {"resourcePath": "/solver", "httpMethod": "POST"},
        "body": json.dumps(
            {"operation": "solve", "problem": problem_to_dict(problem)},
            separators=(",", ":"),
        ),
        "isBase64Encoded": False,
    }

    solve_started = time.perf_counter()
    response = lambda_handler(event, None)
    solve_duration_sec = time.perf_counter() - solve_started
    if response.get("statusCode") != 200:
        raise RuntimeError(f"Lambda handler returned status {response.get('statusCode')}")

    response_body = json.loads(cast(str, response["body"]))
    if not isinstance(response_body, Mapping):
        raise RuntimeError("Lambda handler response body is not a JSON object")
    solution = solution_from_dict(cast(Mapping[str, object], response_body))
    if solution.status not in {"optimal", "feasible"}:
        raise RuntimeError(f"Solver returned status {solution.status}")
    violations = verify(problem, solution.assignments)
    if violations:
        violation_codes = sorted({violation.code for violation in violations})
        raise RuntimeError(f"Independent verifier rejected solution: {violation_codes}")

    peak_rss_bytes = _max_rss_bytes()
    result = {
        "result": "passed",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cp_sat_imported": cp_model is not None,
        "lambda_handler_imported": lambda_handler is not None,
        "guests": len(problem.guests),
        "households": len(problem.households),
        "tables": len(problem.tables),
        "solution_status": solution.status,
        "verifier_violations": len(violations),
        "import_duration_ms": round((imports_finished - process_started) * 1000, 1),
        "handler_solve_duration_ms": round(solve_duration_sec * 1000, 1),
        "solver_reported_ms": solution.metrics.solveMs,
        "peak_process_rss_bytes": peak_rss_bytes,
        "peak_process_rss_mib": (
            round(peak_rss_bytes / (1024 * 1024), 1) if peak_rss_bytes is not None else None
        ),
    }
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
