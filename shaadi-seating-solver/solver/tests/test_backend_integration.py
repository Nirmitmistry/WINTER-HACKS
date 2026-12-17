"""End-to-end contract tests across input, solver, verifier, repair, and explanations."""

from pathlib import Path

from ortools.sat.python import cp_model

from seating.cpsat import solve
from seating.explain import attach_explanations
from seating.io import load_problem, problem_from_dict, validate_problem
from seating.model import Delta
from seating.repair import repair
from seating.verify import verify

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def test_validate_optimize_verify_workflow() -> None:
    """Validated fixture input produces a solver assignment accepted by verify.py."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    validate_problem(problem)

    solution = solve(problem)

    assert solution.status in ("optimal", "feasible")
    assert solution.metrics.violations == 0
    assert verify(problem, solution.assignments) == []


def test_validate_optimize_repair_verify_explain_workflow() -> None:
    """A validated late RSVP yields a verified repair with explanations for every placement."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    validate_problem(problem)
    previous = solve(problem)
    assert previous.status in ("optimal", "feasible")

    delta = Delta(
        kind="add_household",
        payload={
            "household": {
                "id": "H_LATE_INTEGRATION",
                "name": "Late family",
                "guestIds": ["G_LATE_INTEGRATION"],
                "side": "both",
                "tier": "normal",
            },
            "guests": [
                {
                    "id": "G_LATE_INTEGRATION",
                    "name": "Late guest",
                    "householdId": "H_LATE_INTEGRATION",
                    "needs": [],
                }
            ],
        },
        receivedAt="2026-12-17T19:15:00Z",
    )

    result = repair(problem, previous, delta)

    assert result.status == "PROPOSED"
    assert verify(result.problem, result.solution.assignments) == []
    assert set(result.solution.explanations) == set(result.solution.assignments)
    assert result.updatedAssignments == result.solution.assignments


def test_optimize_explain_workflow_preserves_assignments() -> None:
    """Optimizer output receives explanations without changing household placements."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    solution = solve(problem)
    assert solution.status in ("optimal", "feasible")
    original_assignments = dict(solution.assignments)

    explained = attach_explanations(problem, solution)

    assert explained.assignments == original_assignments
    assert set(explained.explanations) == set(original_assignments)
    assert verify(problem, explained.assignments) == []


def test_infeasible_fixture_returns_diagnosis() -> None:
    """An infeasible validated fixture is diagnosed without relaxing the returned problem."""
    problem = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    original_tables = list(problem.tables)

    solution = solve(problem)
    diagnosed = attach_explanations(problem, solution)

    assert solution.status == "infeasible"
    assert diagnosed.status == "infeasible"
    assert diagnosed.diagnostics is not None
    assert "wheelchair" in diagnosed.diagnostics.relaxedGroups
    assert any(
        "accessible" in suggestion.lower() or "bay" in suggestion.lower()
        for suggestion in diagnosed.diagnostics.suggestions
    )
    assert problem.tables == original_tables
    assert verify(problem, solution.assignments)


def test_unknown_solver_status_is_error_with_retry_diagnostic(monkeypatch) -> None:
    """CP-SAT UNKNOWN remains an error and carries an explanation instead of infeasibility."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")

    monkeypatch.setattr(
        cp_model.CpSolver,
        "solve",
        lambda _solver, _model: cp_model.UNKNOWN,
    )
    solution = solve(problem)
    explained = attach_explanations(problem, solution)

    assert solution.status == "error"
    assert solution.diagnostics is not None
    assert "UNKNOWN" in solution.diagnostics.reasons[0]
    assert any("retry" in suggestion.lower() or "time limit" in suggestion.lower()
               for suggestion in solution.diagnostics.suggestions)
    assert explained.status == "error"
    assert explained.diagnostics == solution.diagnostics
    assert explained.assignments == {}


def test_optimizer_recomputes_stale_derived_seat_cost() -> None:
    """A directly parsed stale seatCost cannot override wheelchair cost in optimization."""
    raw_problem = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {
                "id": "T1",
                "label": "T1",
                "pos": {"x": 0.0, "y": 0.0},
                "capacity": 2,
                "accessible": True,
                "wheelchairBays": 1,
                "warmth": 50,
                "draught": 0.0,
            }
        ],
        "guests": [
            {"id": "G1", "name": "Wheelchair guest", "householdId": "H1", "needs": ["wheelchair"]},
            {"id": "G2", "name": "Guest", "householdId": "H2", "needs": []},
        ],
        "households": [
            {
                "id": "H1",
                "name": "H1",
                "guestIds": ["G1"],
                "side": "both",
                "tier": "normal",
                "size": 1,
                "seatCost": 1,
            },
            {
                "id": "H2",
                "name": "H2",
                "guestIds": ["G2"],
                "side": "both",
                "tier": "normal",
                "size": 1,
                "seatCost": 1,
            },
        ],
        "rules": [],
        "options": {"workers": 1, "timeLimitSec": 4},
    }
    problem = problem_from_dict(raw_problem, normalize=False)
    validate_problem(problem)

    solution = solve(problem)

    assert solution.status == "infeasible"
    assert solution.assignments == {}
    assert solution.metrics.violations == 0
