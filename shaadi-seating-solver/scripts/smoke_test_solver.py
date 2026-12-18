#!/usr/bin/env python3
"""Exercise solver API workflows inside the Lambda-compatible image runtime."""

from __future__ import annotations

import argparse
import json
import platform
import resource
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, type=Path)
    parser.add_argument("--small-fixture", required=True, type=Path)
    parser.add_argument("--infeasible-fixture", required=True, type=Path)
    parser.add_argument("--repair-delta", required=True, type=Path)
    return parser.parse_args()


def _max_rss_bytes() -> int | None:
    try:
        peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (AttributeError, OSError):
        return None
    if platform.system() == "Darwin":
        return int(peak_rss)
    return int(peak_rss * 1024)


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def _api_event(body: str) -> dict[str, object]:
    return {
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
        "body": body,
        "isBase64Encoded": False,
    }


def _call_api(
    lambda_handler: Callable[[object, object], dict[str, object]],
    request: Mapping[str, object],
) -> tuple[int, dict[str, object]]:
    response = lambda_handler(_api_event(json.dumps(request)), None)
    response_mapping = cast(Mapping[str, object], response)
    status = cast(int, response_mapping["statusCode"])
    body = json.loads(cast(str, response_mapping["body"]))
    if not isinstance(body, Mapping):
        raise RuntimeError("Lambda handler response body is not a JSON object")
    return status, cast(dict[str, object], body)


def _problem_request(operation: str, problem: Mapping[str, object]) -> dict[str, object]:
    return {"operation": operation, "problem": problem}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _nonempty_text_list(value: object, field_name: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise RuntimeError(f"Diagnosis {field_name} must be a non-empty list")
    entries = cast(list[object], value)
    if any(not isinstance(entry, str) or not entry.strip() for entry in entries):
        raise RuntimeError(f"Diagnosis {field_name} must contain non-empty strings")
    return cast(list[str], entries)


def main() -> int:
    args = _parse_args()
    candidate_roots = [Path("/var/task"), Path(__file__).resolve().parents[1] / "solver"]
    for candidate in candidate_roots:
        if (candidate / "handlers").is_dir() and (candidate / "seating").is_dir():
            sys.path.insert(0, str(candidate))
            break

    process_started = time.perf_counter()
    from ortools.sat.python import cp_model

    import application
    from handlers.api import lambda_handler
    from seating.io import (
        load_problem,
        problem_from_dict,
        problem_to_dict,
        solution_from_dict,
        solution_to_dict,
    )
    from seating.model import Diagnostics, Problem, Solution, Variant
    from seating.verify import verify

    imports_finished = time.perf_counter()
    scenarios: dict[str, dict[str, object]] = {}

    # Full-size API solve and independent verification.
    full_problem = load_problem(args.fixture)
    full_started = time.perf_counter()
    full_status, full_result = _call_api(
        lambda_handler, _problem_request("solve", problem_to_dict(full_problem))
    )
    full_duration_ms = round((time.perf_counter() - full_started) * 1000, 1)
    _require(full_status == 200, f"400-guest solve returned HTTP {full_status}")
    full_solution = solution_from_dict(full_result)
    _require(
        full_solution.status in {"optimal", "feasible"},
        f"400-guest solve returned {full_solution.status}, not a feasible result",
    )
    full_violations = verify(full_problem, full_solution.assignments)
    _require(not full_violations, "Independent verifier rejected the 400-guest solution")
    scenarios["solve_400"] = {
        "result": "passed",
        "guests": len(full_problem.guests),
        "households": len(full_problem.households),
        "tables": len(full_problem.tables),
        "status": full_solution.status,
        "handler_duration_ms": full_duration_ms,
        "solver_reported_ms": full_solution.metrics.solveMs,
        "verifier_violations": len(full_violations),
    }

    # Small fixture solve used as the trusted baseline for a real repair request.
    small_problem = load_problem(args.small_fixture)
    small_status, small_result = _call_api(
        lambda_handler, _problem_request("solve", problem_to_dict(small_problem))
    )
    _require(small_status == 200, f"small fixture solve returned HTTP {small_status}")
    small_solution = solution_from_dict(small_result)
    _require(
        small_solution.status in {"optimal", "feasible"},
        f"small fixture solve returned {small_solution.status}",
    )
    _require(
        not verify(small_problem, small_solution.assignments),
        "Independent verifier rejected the small fixture solution",
    )
    scenarios["solve_small"] = {"result": "passed", "status": small_solution.status}

    # Apply the repository's valid late-RSVP delta through the Lambda adapter.
    delta_value = _read_json(args.repair_delta)
    _require(isinstance(delta_value, Mapping), "Repair delta fixture must be a JSON object")
    repair_started = time.perf_counter()
    repair_status, repair_result = _call_api(
        lambda_handler,
        {
            "operation": "repair",
            "problem": problem_to_dict(small_problem),
            "previousSolution": solution_to_dict(small_solution),
            "delta": cast(Mapping[str, object], delta_value),
        },
    )
    repair_duration_ms = round((time.perf_counter() - repair_started) * 1000, 1)
    _require(repair_status == 200, f"late-RSVP repair returned HTTP {repair_status}")
    _require(repair_result.get("status") == "PROPOSED", "late-RSVP repair was not proposed")
    repaired_problem_value = repair_result.get("problem")
    repaired_solution_value = repair_result.get("solution")
    _require(
        isinstance(repaired_problem_value, Mapping)
        and isinstance(repaired_solution_value, Mapping),
        "Repair response omitted problem or solution",
    )
    repaired_problem = problem_from_dict(cast(Mapping[str, object], repaired_problem_value))
    repaired_solution = solution_from_dict(cast(Mapping[str, object], repaired_solution_value))
    delta_payload = cast(Mapping[str, object], cast(Mapping[str, object], delta_value)["payload"])
    added_guest_values = delta_payload.get("guests")
    household_value = delta_payload.get("household")
    _require(isinstance(added_guest_values, list), "Repair delta has no added guest list")
    _require(isinstance(household_value, Mapping), "Repair delta has no household")
    added_guest_list = cast(list[object], added_guest_values)
    late_guest_ids = {
        cast(str, cast(Mapping[str, object], guest).get("id"))
        for guest in added_guest_list
        if isinstance(guest, Mapping) and isinstance(guest.get("id"), str)
    }
    late_household_id = cast(str, cast(Mapping[str, object], household_value)["id"])
    repaired_guest_ids = {guest.id for guest in repaired_problem.guests}
    _require(
        late_guest_ids.issubset(repaired_guest_ids),
        "Repair proposal omitted one or more late RSVP guests",
    )
    _require(
        late_household_id in repaired_solution.assignments,
        "Repair proposal did not assign the late RSVP household",
    )
    repair_violations = verify(repaired_problem, repaired_solution.assignments)
    _require(not repair_violations, "Independent verifier rejected the repair proposal")
    scenarios["repair_late_rsvp"] = {
        "result": "passed",
        "status": repair_result["status"],
        "handler_duration_ms": repair_duration_ms,
        "verifier_violations": len(repair_violations),
        "late_guests_added": len(late_guest_ids),
        "guests_affected": repair_result.get("guestsAffected"),
    }

    # Prove infeasible is distinct from a successful assignment, then exercise diagnosis.
    infeasible_problem = load_problem(args.infeasible_fixture)
    infeasible_status, infeasible_result = _call_api(
        lambda_handler, _problem_request("solve", problem_to_dict(infeasible_problem))
    )
    _require(infeasible_status == 200, f"infeasible solve returned HTTP {infeasible_status}")
    infeasible_solution = solution_from_dict(infeasible_result)
    _require(
        infeasible_solution.status == "infeasible",
        f"infeasible fixture returned {infeasible_solution.status}",
    )
    _require(not infeasible_solution.assignments, "Infeasible result contained assignments")
    if infeasible_solution.diagnostics is None:
        raise RuntimeError("Infeasible result omitted diagnostics")
    diagnosis_status, diagnosis_result = _call_api(
        lambda_handler, _problem_request("diagnose", problem_to_dict(infeasible_problem))
    )
    _require(diagnosis_status == 200, f"diagnosis returned HTTP {diagnosis_status}")
    diagnosis_value = diagnosis_result.get("diagnostics")
    _require(isinstance(diagnosis_value, Mapping), "Diagnosis was missing")
    diagnosis = cast(Mapping[str, object], diagnosis_value)
    diagnosis_reasons = _nonempty_text_list(diagnosis.get("reasons"), "reasons")
    diagnosis_suggestions = _nonempty_text_list(diagnosis.get("suggestions"), "suggestions")
    scenarios["infeasible_and_diagnosis"] = {
        "result": "passed",
        "solve_status": infeasible_solution.status,
        "assignments": len(infeasible_solution.assignments),
        "diagnosis_reasons": len(diagnosis_reasons),
        "diagnosis_suggestions": len(diagnosis_suggestions),
    }

    # API validation errors must stay structured and must not enter the solver.
    invalid_response = lambda_handler(_api_event("{"), None)
    invalid_status = cast(int, invalid_response["statusCode"])
    invalid_payload = json.loads(cast(str, invalid_response["body"]))
    _require(invalid_status == 400, f"malformed JSON returned HTTP {invalid_status}")
    _require(
        cast(Mapping[str, object], cast(Mapping[str, object], invalid_payload)["error"])["code"]
        == "malformed_json",
        "Malformed JSON returned the wrong error code",
    )
    schema_status, schema_result = _call_api(lambda_handler, {"operation": "solve"})
    _require(schema_status == 400, f"missing problem returned HTTP {schema_status}")
    _require("error" in schema_result, "Missing problem returned no structured error")
    schema_error = cast(Mapping[str, object], schema_result["error"])
    _require(schema_error.get("code") == "validation_error", "Missing problem was mislabeled")
    scenarios["invalid_input"] = {
        "result": "passed",
        "malformed_json_http": invalid_status,
        "missing_problem_http": schema_status,
        "missing_problem_error": schema_error["code"],
    }

    # Deterministically inject UNKNOWN at the solver boundary. This checks result
    # mapping, not a wall-clock timeout; real-time cutoff behavior is intentionally
    # not asserted because CP-SAT time limits are machine/load dependent.
    original_solve = application._solve

    def unknown_solver(problem: Problem, *, variant: Variant = "balanced") -> Solution:
        del variant
        return Solution(
            status="error",
            engine="cpsat",
            seed=problem.seed,
            diagnostics=Diagnostics(
                reasons=["CP-SAT did not complete the solve (status: UNKNOWN)."],
                suggestions=["Increase the time limit or retry the solve."],
            ),
        )

    try:
        application._solve = unknown_solver
        timeout_status, timeout_result = _call_api(
            lambda_handler, _problem_request("solve", problem_to_dict(small_problem))
        )
        _require(timeout_status == 200, f"simulated UNKNOWN returned HTTP {timeout_status}")
        timeout_solution = solution_from_dict(timeout_result)
        _require(timeout_solution.status == "error", "UNKNOWN was not returned as solver error")
        _require(timeout_solution.status != "infeasible", "UNKNOWN was mislabeled infeasible")

        diagnosis_status, diagnosis_error = _call_api(
            lambda_handler, _problem_request("diagnose", problem_to_dict(small_problem))
        )
        _require(diagnosis_status == 503, "UNKNOWN diagnosis did not return HTTP 503")
        diagnosis_error_body = cast(Mapping[str, object], diagnosis_error["error"])
        _require(
            diagnosis_error_body.get("code") == "solver_unknown",
            "UNKNOWN diagnosis was mislabeled",
        )
    finally:
        application._solve = original_solve
    scenarios["unknown_timeout_mapping"] = {
        "result": "passed",
        "solve_status": timeout_solution.status,
        "diagnose_http": diagnosis_status,
        "diagnose_error": "solver_unknown",
        "actual_wall_clock_timeout_forced": False,
    }

    # Unexpected runtime exceptions are sanitized errors, never infeasibility.
    def failed_solver(problem: Problem, *, variant: Variant = "balanced") -> Solution:
        del problem, variant
        raise RuntimeError("smoke-test-private-sentinel")

    try:
        application._solve = failed_solver
        error_status, error_result = _call_api(
            lambda_handler, _problem_request("solve", problem_to_dict(small_problem))
        )
    finally:
        application._solve = original_solve
    error_body = cast(Mapping[str, object], error_result["error"])
    serialized_error = json.dumps(error_result)
    _require(error_status == 500, f"solver exception returned HTTP {error_status}")
    _require(error_body.get("code") == "solver_runtime_error", "Unexpected error was mislabeled")
    _require(
        "smoke-test-private-sentinel" not in serialized_error,
        "Runtime detail leaked in error",
    )
    scenarios["runtime_error"] = {
        "result": "passed",
        "http": error_status,
        "code": error_body["code"],
    }

    total_duration_ms = round((time.perf_counter() - process_started) * 1000, 1)
    peak_rss_bytes = _max_rss_bytes()
    report = {
        "result": "passed",
        "python": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cp_sat_imported": cp_model is not None,
        "lambda_handler_imported": lambda_handler is not None,
        "import_duration_ms": round((imports_finished - process_started) * 1000, 1),
        "total_runtime_ms": total_duration_ms,
        "peak_process_rss_bytes": peak_rss_bytes,
        "peak_process_rss_mib": (
            round(peak_rss_bytes / (1024 * 1024), 1) if peak_rss_bytes is not None else None
        ),
        "scenarios": scenarios,
    }
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
