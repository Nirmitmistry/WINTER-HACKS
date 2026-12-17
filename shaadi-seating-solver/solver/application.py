"""Transport-independent application boundary for solver operations."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from seating.explain import attach_explanations, diagnose
from seating.io import (
    ValidationError,
    ValidationIssue,
    delta_from_dict,
    diff_from_dict,
    diff_to_dict,
    problem_from_dict,
    problem_to_dict,
    solution_from_dict,
    solution_to_dict,
)
from seating.model import Diagnostics, Problem, Solution, Variant
from seating.repair import RepairResult, repair
from seating.verify import verify

HttpResponse = tuple[int, dict[str, object]]
_VARIANTS = frozenset({"balanced", "warmth_first", "affinity_first"})


class ApplicationError(Exception):
    """Expected non-validation application failure with an HTTP status."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


def diagnostics_to_dict(diagnostics: Diagnostics) -> dict[str, object]:
    """Serialize diagnostics to the documented JSON shape."""
    return {
        "reasons": list(diagnostics.reasons),
        "suggestions": list(diagnostics.suggestions),
        "relaxedGroups": list(diagnostics.relaxedGroups),
    }


def repair_result_to_dict(result: RepairResult) -> dict[str, object]:
    """Serialize every RepairResult field using the established field names."""
    return {
        "status": result.status,
        "problem": problem_to_dict(result.problem),
        "solution": solution_to_dict(result.solution),
        "diff": diff_to_dict(result.diff),
        "previousAssignments": dict(result.previousAssignments),
        "updatedAssignments": dict(result.updatedAssignments),
        "guestsAffected": result.guestsAffected,
        "deactivatedRuleIds": list(result.deactivatedRuleIds),
        "summary": result.summary,
    }


def repair_result_from_dict(data: Mapping[str, object]) -> RepairResult:
    """Parse a serialized RepairResult; malformed fields raise ValidationError."""
    status_value = data.get("status")
    if status_value not in {"PROPOSED", "INFEASIBLE", "ERROR"}:
        raise ValidationError(
            [ValidationIssue(code="invalid_status", message="repair.status is invalid")]
        )
    problem_value = _required_mapping(data, "problem")
    solution_value = _required_mapping(data, "solution")
    diff_value = _required_mapping(data, "diff")
    previous_assignments = _parse_assignments(
        data.get("previousAssignments"), "previousAssignments"
    )
    updated_assignments = _parse_assignments(
        data.get("updatedAssignments"), "updatedAssignments"
    )
    deactivated_rules = data.get("deactivatedRuleIds", [])
    if not isinstance(deactivated_rules, list) or any(
        not isinstance(rule_id, str) or not rule_id for rule_id in deactivated_rules
    ):
        raise ValidationError(
            [
                ValidationIssue(
                    code="invalid_type", message="deactivatedRuleIds must be a list of IDs"
                )
            ]
        )
    guests_affected = data.get("guestsAffected", 0)
    if (
        isinstance(guests_affected, bool)
        or not isinstance(guests_affected, int)
        or guests_affected < 0
    ):
        raise ValidationError(
            [
                ValidationIssue(
                    code="invalid_type", message="guestsAffected must be a non-negative integer"
                )
            ]
        )
    summary = data.get("summary", "")
    if not isinstance(summary, str):
        raise ValidationError(
            [ValidationIssue(code="invalid_type", message="summary must be a string")]
        )

    solution = solution_from_dict(solution_value)
    expected_solution_status = {
        "PROPOSED": {"optimal", "feasible"},
        "INFEASIBLE": {"infeasible"},
        "ERROR": {"error"},
    }
    if solution.status not in expected_solution_status[status_value]:
        raise ValidationError(
            [
                ValidationIssue(
                    code="status_mismatch",
                    message="repair.status does not match solution.status",
                )
            ]
        )

    return RepairResult(
        status=status_value,
        problem=problem_from_dict(problem_value),
        solution=solution,
        diff=diff_from_dict(diff_value),
        previousAssignments=previous_assignments,
        updatedAssignments=updated_assignments,
        guestsAffected=guests_affected,
        deactivatedRuleIds=cast(list[str], deactivated_rules),
        summary=summary,
    )


def handle_request(request: Mapping[str, object]) -> HttpResponse:
    """Dispatch one JSON-decoded application request and return status plus payload.

    Supported operations are solve, repair, explain, and diagnose. Validation and
    runtime failures are returned as structured envelopes; no guest data is logged.
    """
    try:
        operation = request.get("operation")
        if not isinstance(operation, str) or not operation:
            raise _validation("missing_field", "operation is required")
        if operation == "solve":
            return 200, _handle_solve(request)
        if operation == "repair":
            return 200, _handle_repair(request)
        if operation == "explain":
            return 200, _handle_explain(request)
        if operation == "diagnose":
            return 200, _handle_diagnose(request)
        raise _validation(
            "unknown_operation", "operation must be solve, repair, explain, or diagnose"
        )
    except ValidationError as error:
        return 400, _error_response("validation_error", error.issues)
    except ApplicationError as error:
        return error.status_code, _error_response(
            error.code,
            [ValidationIssue(code=error.code, message=error.message)],
        )
    except Exception:
        # Keep runtime details out of the public payload; they may contain input data.
        return 500, {
            "error": {
                "code": "solver_runtime_error",
                "issues": [
                    {
                        "code": "solver_runtime_error",
                        "message": "The solver request could not be completed.",
                        "resolutions": ["Retry the request or contact the service operator."],
                    }
                ],
            }
        }


def handle_json_request(body: str) -> HttpResponse:
    """Decode a JSON request body and dispatch it without exposing parser details."""
    try:
        request_value = json.loads(body)
    except (json.JSONDecodeError, UnicodeError):
        return 400, _error_response(
            "malformed_json",
            [ValidationIssue(code="malformed_json", message="Request body must be valid JSON")],
        )
    if not isinstance(request_value, Mapping):
        return 400, _error_response(
            "validation_error",
            [ValidationIssue(code="invalid_type", message="Request body must be a JSON object")],
        )
    return handle_request(cast(Mapping[str, object], request_value))


def _handle_solve(request: Mapping[str, object]) -> dict[str, object]:
    problem = _parse_problem(request)
    raw_variant = request.get("variant", "balanced")
    if not isinstance(raw_variant, str) or raw_variant not in _VARIANTS:
        raise _validation(
            "invalid_variant", "variant must be balanced, warmth_first, or affinity_first"
        )
    solution = _solve(problem, variant=cast(Variant, raw_variant))
    if solution.status in {"optimal", "feasible"}:
        _ensure_verified(problem, solution)
        solution = attach_explanations(problem, solution)
    return solution_to_dict(solution)


def _handle_repair(request: Mapping[str, object]) -> dict[str, object]:
    problem = _parse_problem(request)
    previous_value = _required_mapping(request, "previousSolution")
    previous = solution_from_dict(previous_value)
    if previous.status not in {"optimal", "feasible"}:
        raise _validation(
            "invalid_previous_solution", "previousSolution must be feasible or optimal"
        )
    _ensure_verified(problem, previous)
    delta = delta_from_dict(_required_mapping(request, "delta"))
    result = repair(problem, previous, delta)
    if result.status == "PROPOSED":
        _ensure_verified(result.problem, result.solution)
        if result.updatedAssignments != result.solution.assignments:
            raise _validation("invalid_repair_result", "repair assignment fields do not match")
    return repair_result_to_dict(result)


def _handle_explain(request: Mapping[str, object]) -> dict[str, object]:
    problem = _parse_problem(request)
    solution = solution_from_dict(_required_mapping(request, "solution"))
    if solution.status not in {"optimal", "feasible"}:
        raise _validation(
            "invalid_solution_status", "explain requires a feasible or optimal solution"
        )
    _ensure_verified(problem, solution)
    explained = attach_explanations(problem, solution)
    return {"explanations": solution_to_dict(explained)["explanations"]}


def _handle_diagnose(request: Mapping[str, object]) -> dict[str, object]:
    problem = _parse_problem(request)
    feasibility = _solve(problem)
    if feasibility.status == "error":
        raise ApplicationError(
            503, "solver_unknown", "Diagnosis was not run because feasibility is unknown."
        )
    if feasibility.status != "infeasible":
        raise ApplicationError(
            409, "problem_feasible", "Diagnosis requires a proven infeasible problem."
        )
    return {"diagnostics": diagnostics_to_dict(diagnose(problem))}


def _parse_problem(request: Mapping[str, object]) -> Problem:
    return problem_from_dict(_required_mapping(request, "problem"))


def _solve(problem: Problem, *, variant: Variant = "balanced") -> Solution:
    """Import CP-SAT only when needed so packaging failures become safe API errors."""
    from seating.cpsat import solve

    return solve(problem, variant=variant)


def _required_mapping(request: Mapping[str, object], field_name: str) -> Mapping[str, object]:
    value = request.get(field_name)
    if not isinstance(value, Mapping):
        code = "missing_field" if field_name not in request else "invalid_type"
        raise _validation(code, f"{field_name} must be an object")
    return cast(Mapping[str, object], value)


def _parse_assignments(value: object, field_name: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise _validation("invalid_type", f"{field_name} must be an object")
    assignments: dict[str, str] = {}
    for household_id, table_id in value.items():
        if not isinstance(household_id, str) or not household_id:
            raise _validation("invalid_type", f"{field_name} keys must be non-empty strings")
        if not isinstance(table_id, str) or not table_id:
            raise _validation("invalid_type", f"{field_name} values must be non-empty strings")
        assignments[household_id] = table_id
    return assignments


def _ensure_verified(problem: Problem, solution: Solution) -> None:
    violations = verify(problem, solution.assignments)
    if violations:
        issues = [
            ValidationIssue(code=violation.code, message=violation.message)
            for violation in violations
        ]
        raise ValidationError(issues)


def _validation(code: str, message: str) -> ValidationError:
    return ValidationError([ValidationIssue(code=code, message=message)])


def _error_response(code: str, issues: list[ValidationIssue]) -> dict[str, object]:
    return {
        "error": {
            "code": code,
            "issues": [
                {
                    "code": issue.code,
                    "message": issue.message,
                    "resolutions": list(issue.resolutions),
                }
                for issue in issues
            ],
        }
    }
