"""Application boundary contract tests."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import cast

from application import (
    handle_json_request,
    handle_request,
    repair_result_from_dict,
    repair_result_to_dict,
)
from handlers.api import lambda_handler
from seating.cpsat import solve
from seating.io import (
    load_problem,
    problem_from_dict,
    problem_to_dict,
    solution_from_dict,
    solution_to_dict,
)
from seating.model import Diagnostics, Diff, Solution
from seating.repair import RepairResult

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def _problem_dict() -> dict[str, object]:
    return problem_to_dict(load_problem(FIXTURES_DIR / "tiny_feasible.json"))


def _request(operation: str) -> dict[str, object]:
    return {"operation": operation, "problem": _problem_dict()}


def _error_code(payload: dict[str, object]) -> str:
    error = cast(dict[str, object], payload["error"])
    return cast(str, error["code"])


def test_valid_solve_request_returns_verified_solution_shape() -> None:
    """Solve requests return the stable Solution contract with explanations."""
    status, payload = handle_request(_request("solve"))

    assert status == 200
    assert payload["status"] in {"optimal", "feasible"}
    assert payload["engine"] == "cpsat"
    assert set(payload) == {
        "status",
        "engine",
        "seed",
        "assignments",
        "metrics",
        "explanations",
        "diagnostics",
    }
    assert payload["assignments"]
    assert set(cast(dict[str, object], payload["assignments"])) == set(
        cast(dict[str, object], payload["explanations"])
    )
    assert solution_to_dict(solution_from_dict(payload)) == payload


def test_explain_request_returns_explanations_without_assignment_mutation() -> None:
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    previous = solve(problem)
    original_assignments = dict(previous.assignments)
    status, payload = handle_request(
        {
            "operation": "explain",
            "problem": problem_to_dict(problem),
            "solution": solution_to_dict(previous),
        }
    )

    assert status == 200
    explanations = cast(dict[str, object], payload["explanations"])
    assert set(explanations) == set(original_assignments)
    assert previous.assignments == original_assignments


def test_malformed_json_returns_structured_validation_error() -> None:
    status, payload = handle_json_request('{"operation":')

    assert status == 400
    assert _error_code(payload) == "malformed_json"


def test_missing_problem_returns_structured_validation_error() -> None:
    status, payload = handle_request({"operation": "solve"})

    assert status == 400
    error = cast(dict[str, object], payload["error"])
    issues = cast(list[dict[str, object]], error["issues"])
    assert issues[0]["code"] == "missing_field"


def test_unknown_assignment_ids_are_rejected_by_explain_request() -> None:
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    previous = solve(problem)
    request = {
        "operation": "explain",
        "problem": problem_to_dict(problem),
        "solution": solution_to_dict(
            replace(previous, assignments={"UNKNOWN_HOUSEHOLD": "UNKNOWN_TABLE"})
        ),
    }

    status, payload = handle_request(request)

    assert status == 400
    issues = cast(list[dict[str, object]], cast(dict[str, object], payload["error"])["issues"])
    assert "unknown_household" in {cast(str, issue["code"]) for issue in issues}


def test_successful_repair_request_returns_serializable_repair_result() -> None:
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    previous = solve(problem)
    delta = {
        "kind": "add_household",
        "payload": {
            "household": {
                "id": "H_APP_LATE",
                "name": "Late family",
                "guestIds": ["G_APP_LATE"],
                "side": "both",
                "tier": "normal",
            },
            "guests": [
                {
                    "id": "G_APP_LATE",
                    "name": "Late guest",
                    "householdId": "H_APP_LATE",
                    "needs": [],
                }
            ],
        },
        "receivedAt": "2026-12-17T12:00:00Z",
    }
    request = {
        "operation": "repair",
        "problem": problem_to_dict(problem),
        "previousSolution": solution_to_dict(previous),
        "delta": delta,
    }

    status, payload = handle_request(request)

    assert status == 200
    assert payload["status"] == "PROPOSED"
    assert set(payload) == {
        "status",
        "problem",
        "solution",
        "diff",
        "previousAssignments",
        "updatedAssignments",
        "guestsAffected",
        "deactivatedRuleIds",
        "summary",
    }
    restored = repair_result_from_dict(payload)
    assert repair_result_to_dict(restored) == payload


def test_pinned_household_lost_table_returns_infeasible_repair() -> None:
    raw = _problem_dict()
    households = cast(list[dict[str, object]], raw["households"])
    first_id = cast(str, households[0]["id"])
    unpinned_problem = problem_from_dict(raw)
    baseline = solve(unpinned_problem)
    assert baseline.status in {"optimal", "feasible"}
    pinned_table_id = baseline.assignments[first_id]
    for household in households:
        if household["id"] == first_id:
            household["pinnedTableId"] = pinned_table_id
            break
    problem = problem_from_dict(raw)
    previous = solve(problem)
    assert previous.status in {"optimal", "feasible"}
    request = {
        "operation": "repair",
        "problem": problem_to_dict(problem),
        "previousSolution": solution_to_dict(previous),
        "delta": {
            "kind": "remove_table",
            "payload": {"tableId": pinned_table_id},
            "receivedAt": "2026-12-17T12:00:00Z",
        },
    }

    status, payload = handle_request(request)

    assert status == 200
    assert payload["status"] == "INFEASIBLE"
    assert cast(dict[str, object], payload["solution"])["status"] == "infeasible"
    diagnostics = cast(dict[str, object], payload["solution"])["diagnostics"]
    assert diagnostics is not None


def test_solver_unknown_is_returned_as_error_not_infeasible(monkeypatch) -> None:
    import application

    def unknown_solution(problem, *, variant):
        del variant
        return Solution(
            status="error",
            engine="cpsat",
            seed=problem.seed,
            diagnostics=Diagnostics(
                reasons=["CP-SAT returned UNKNOWN"],
                suggestions=["Retry with more time."],
            ),
        )

    monkeypatch.setattr(application, "_solve", unknown_solution)
    status, payload = handle_request(_request("solve"))

    assert status == 200
    assert payload["status"] == "error"
    assert payload["diagnostics"] == {
        "reasons": ["CP-SAT returned UNKNOWN"],
        "suggestions": ["Retry with more time."],
        "relaxedGroups": [],
    }


def test_unknown_diagnosis_solve_is_not_reported_as_infeasible(monkeypatch) -> None:
    import application

    def unknown_solution(problem, *, variant="balanced"):
        del variant
        return Solution(status="error", engine="cpsat", seed=problem.seed)

    monkeypatch.setattr(application, "_solve", unknown_solution)
    status, payload = handle_request(
        {
            "operation": "diagnose",
            "problem": problem_to_dict(load_problem(FIXTURES_DIR / "no_accessible_table.json")),
        }
    )

    assert status == 503
    assert _error_code(payload) == "solver_unknown"


def test_repair_timeout_returns_error_status_not_infeasible(monkeypatch) -> None:
    import seating.repair as repair_module

    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    previous = solve(problem)
    late_household = {
        "id": "H_APP_TIMEOUT",
        "name": "Late household",
        "guestIds": ["G_APP_TIMEOUT"],
        "side": "both",
        "tier": "normal",
    }
    late_guest = {
        "id": "G_APP_TIMEOUT",
        "name": "Late guest",
        "householdId": "H_APP_TIMEOUT",
        "needs": [],
    }

    def unknown_repair_solve(problem, prev, fixed_households, max_moves):
        del prev, fixed_households, max_moves
        return Solution(
            status="error",
            engine="cpsat",
            seed=problem.seed,
            diagnostics=Diagnostics(
                reasons=["CP-SAT returned UNKNOWN"],
                suggestions=["Retry with more time."],
            ),
        )

    monkeypatch.setattr(repair_module, "_solve_repair", unknown_repair_solve)
    status, payload = handle_request(
        {
            "operation": "repair",
            "problem": problem_to_dict(problem),
            "previousSolution": solution_to_dict(previous),
            "delta": {
                "kind": "add_household",
                "payload": {"household": late_household, "guests": [late_guest]},
                "receivedAt": "2026-12-17T12:00:00Z",
            },
        }
    )

    assert status == 200
    assert payload["status"] == "ERROR"
    assert cast(dict[str, object], payload["solution"])["status"] == "error"


def test_diagnosis_rejects_proven_feasible_problem() -> None:
    status, payload = handle_request(
        {
            "operation": "diagnose",
            "problem": _problem_dict(),
        }
    )

    assert status == 409
    assert _error_code(payload) == "problem_feasible"


def test_runtime_error_is_sanitized_and_does_not_leak_guest_name(monkeypatch) -> None:
    import application

    def fail_solver(problem, *, variant):
        del problem, variant
        raise RuntimeError("solver failed for Named Guest")

    monkeypatch.setattr(application, "_solve", fail_solver)
    status, payload = handle_request(_request("solve"))

    assert status == 500
    assert "Named Guest" not in json.dumps(payload)
    assert _error_code(payload) == "solver_runtime_error"


def test_lambda_handler_returns_deterministic_json_envelope() -> None:
    problem = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    event = {
        "body": json.dumps(
            {"operation": "diagnose", "problem": problem_to_dict(problem)}
        )
    }
    first = lambda_handler(event, None)
    second = lambda_handler(event, None)

    assert first == second
    assert first["statusCode"] == 200
    body = json.loads(cast(str, first["body"]))
    assert set(body) == {"diagnostics"}


def test_repair_result_serializer_round_trips_error_and_diagnostics() -> None:
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    result = RepairResult(
        status="ERROR",
        problem=problem,
        solution=Solution(
            status="error",
            engine="cpsat",
            seed=problem.seed,
            diagnostics=Diagnostics(
                reasons=["Solver status unknown."],
                suggestions=["Retry."],
                relaxedGroups=["capacity"],
            ),
        ),
        diff=Diff(),
        previousAssignments={},
        updatedAssignments={},
        summary="Retry required.",
    )

    encoded = repair_result_to_dict(result)
    decoded = repair_result_from_dict(encoded)

    assert repair_result_to_dict(decoded) == encoded
