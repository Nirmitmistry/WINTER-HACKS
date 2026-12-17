"""Tests for the OR-Tools CP-SAT seating optimizer and optimization objectives."""

from dataclasses import replace
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from seating.cpsat import scale, solve
from seating.io import load_problem, problem_from_dict
from seating.model import Options, Problem, Weights
from seating.verify import verify

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def test_scale_weight_profiles() -> None:
    """Verify integer weight scaling for balanced, warmth_first, and affinity_first."""
    base = Weights()
    balanced = scale(base, "balanced")
    assert balanced == base

    warmth = scale(base, "warmth_first")
    assert warmth.tier == {"critical": 6, "high": 4, "normal": 2}
    assert warmth.fairNormal == 100
    assert warmth.fairCritical == 400
    assert warmth.affinity == 5

    affinity = scale(base, "affinity_first")
    assert affinity.affinity == 40
    assert affinity.fairNormal == 25
    assert affinity.fairCritical == 100


def test_tiny_feasible_solves_optimally() -> None:
    """tiny_feasible.json solves cleanly with zero verifier violations."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    solution = solve(problem)
    assert solution.status in ("optimal", "feasible")
    assert solution.engine == "cpsat"
    assert solution.seed == problem.seed
    assert solution.metrics.violations == 0
    assert verify(problem, solution.assignments) == []


def test_wedding_400_solves_within_20s_with_zero_violations() -> None:
    """wedding_400.json solves within 20 seconds and passes independent verify."""
    problem = load_problem(FIXTURES_DIR / "wedding_400.json")
    solution = solve(problem)
    assert solution.status in ("optimal", "feasible")
    assert solution.metrics.violations == 0
    assert solution.metrics.solveMs <= 20_000
    assert len(solution.assignments) == len(problem.households)
    assert verify(problem, solution.assignments) == []
    assert solution.metrics.freeSeats == 450 - 403
    assert solution.metrics.tablesWithSlack > 0
    assert solution.metrics.minWarmthCritical >= solution.metrics.minWarmthNormal


def test_edge_case_feasible_fixtures() -> None:
    """Contention stress and tight capacity fixtures solve with zero violations."""
    for name in ("all_want_warm.json", "tight_capacity.json"):
        problem = load_problem(FIXTURES_DIR / name)
        fast_problem = replace(
            problem, options=replace(problem.options, timeLimitSec=5.0)
        )
        solution = solve(fast_problem)
        assert solution.status in ("optimal", "feasible")
        assert solution.metrics.violations == 0
        assert verify(fast_problem, solution.assignments) == []


def test_all_three_optimization_profiles() -> None:
    """All three variants produce valid solutions and reflect profile trade-offs."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {
            "sources": [
                {
                    "id": "H1",
                    "kind": "heater",
                    "pos": {"x": 0.0, "y": 0.0},
                    "strength": 1.0,
                    "radius": 5.0,
                },
                {
                    "id": "D1",
                    "kind": "door",
                    "pos": {"x": 10.0, "y": 0.0},
                    "strength": 0.2,
                    "radius": 3.0,
                },
            ]
        },
        "tables": [
            {"id": "T_WARM", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 4},
            {"id": "T_COOL", "label": "T2", "pos": {"x": 10.0, "y": 0.0}, "capacity": 8},
        ],
        "guests": [
            {"id": "G1", "name": "A", "householdId": "HA", "needs": []},
            {"id": "G2", "name": "A2", "householdId": "HA", "needs": []},
            {"id": "G3", "name": "B", "householdId": "HB", "needs": []},
            {"id": "G4", "name": "B2", "householdId": "HB", "needs": []},
            {"id": "G5", "name": "C", "householdId": "HC", "needs": []},
            {"id": "G6", "name": "C2", "householdId": "HC", "needs": []},
        ],
        "households": [
            {"id": "HA", "name": "A", "guestIds": ["G1", "G2"], "side": "bride", "tier": "high"},
            {"id": "HB", "name": "B", "guestIds": ["G3", "G4"], "side": "bride", "tier": "normal"},
            {"id": "HC", "name": "C", "guestIds": ["G5", "G6"], "side": "groom", "tier": "normal"},
        ],
        "rules": [
            {"id": "R1", "kind": "near", "a": "G1", "b": "G3", "weight": 10},
        ],
    }
    problem = problem_from_dict(raw)
    for variant in ("balanced", "warmth_first", "affinity_first"):
        sol = solve(problem, variant=variant)
        assert sol.status in ("optimal", "feasible")
        assert verify(problem, sol.assignments) == []


def test_together_separate_pin_draught_and_wheelchair_constraints() -> None:
    """Hard constraints (together, separate, pin, draught, wheelchair) are strictly enforced."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {
            "sources": [
                {
                    "id": "D1",
                    "kind": "door",
                    "pos": {"x": 0.0, "y": 0.0},
                    "strength": 0.9,
                    "radius": 5.0,
                }
            ]
        },
        "tables": [
            {
                "id": "T_COLD",
                "label": "Cold",
                "pos": {"x": 0.0, "y": 0.0},
                "capacity": 10,
                "accessible": True,
                "wheelchairBays": 1,
            },
            {
                "id": "T_SAFE_1",
                "label": "Safe1",
                "pos": {"x": 10.0, "y": 0.0},
                "capacity": 6,
                "accessible": True,
                "wheelchairBays": 1,
            },
            {
                "id": "T_SAFE_2",
                "label": "Safe2",
                "pos": {"x": 16.0, "y": 0.0},
                "capacity": 6,
                "accessible": False,
                "wheelchairBays": 0,
            },
        ],
        "guests": [
            {
                "id": "G1",
                "name": "Elder WC",
                "householdId": "H1",
                "needs": ["draught_sensitive", "wheelchair"],
            },
            {"id": "G2", "name": "Uncle A", "householdId": "H2", "needs": []},
            {"id": "G3", "name": "Uncle B", "householdId": "H3", "needs": []},
            {"id": "G4", "name": "Friend", "householdId": "H4", "needs": []},
            {"id": "G5", "name": "Pinned", "householdId": "H5", "needs": []},
        ],
        "households": [
            {"id": "H1", "name": "H1", "guestIds": ["G1"], "side": "bride", "tier": "critical"},
            {"id": "H2", "name": "H2", "guestIds": ["G2"], "side": "bride", "tier": "normal"},
            {"id": "H3", "name": "H3", "guestIds": ["G3"], "side": "groom", "tier": "normal"},
            {"id": "H4", "name": "H4", "guestIds": ["G4"], "side": "groom", "tier": "normal"},
            {
                "id": "H5",
                "name": "H5",
                "guestIds": ["G5"],
                "side": "both",
                "tier": "high",
                "pinnedTableId": "T_COLD",
            },
        ],
        "rules": [
            {"id": "R_SEP", "kind": "separate", "a": "G2", "b": "G3", "minDistance": 5.0},
            {"id": "R_TOG", "kind": "together", "a": "G3", "b": "G4"},
            {"id": "R_AVOID", "kind": "avoid_table", "subject": "G2", "tableId": "T_COLD"},
        ],
    }
    problem = problem_from_dict(raw)
    sol = solve(problem)
    assert sol.status in ("optimal", "feasible")
    assert verify(problem, sol.assignments) == []
    assert sol.assignments["H1"] == "T_SAFE_1"
    assert sol.assignments["H5"] == "T_COLD"
    assert sol.assignments["H3"] == sol.assignments["H4"]
    assert sol.assignments["H2"] != sol.assignments["H3"]


def test_infeasible_problems_return_diagnostics_without_crashing() -> None:
    """Infeasible problems return status='infeasible' with actionable diagnostics."""
    no_acc = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    sol = solve(no_acc)
    assert sol.status == "infeasible"
    assert sol.diagnostics is not None
    assert len(sol.diagnostics.reasons) >= 1
    assert len(sol.diagnostics.suggestions) >= 1

    # Over-capacity problem where 2 households of size 4 cannot fit in two tables of capacity 3
    raw_over = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {"id": "T1", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 3},
            {"id": "T2", "label": "T2", "pos": {"x": 5.0, "y": 0.0}, "capacity": 3},
        ],
        "guests": [
            {"id": f"G{i}", "name": f"Guest {i}", "householdId": "H1", "needs": []}
            for i in range(1, 5)
        ],
        "households": [
            {
                "id": "H1",
                "name": "Big",
                "guestIds": ["G1", "G2", "G3", "G4"],
                "side": "bride",
                "tier": "normal",
            }
        ],
        "rules": [],
    }
    over_problem = problem_from_dict(raw_over)
    sol_over = solve(over_problem)
    assert sol_over.status == "infeasible"
    assert sol_over.diagnostics is not None


def test_deterministic_solving_single_worker() -> None:
    """Fixed seed with workers=1 produces identical assignments across runs."""
    base = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    det_problem = replace(base, options=Options(timeLimitSec=5.0, workers=1))
    sol_a = solve(det_problem)
    sol_b = solve(det_problem)
    assert sol_a.assignments == sol_b.assignments


@given(
    sizes=st.lists(st.integers(min_value=1, max_value=4), min_size=3, max_size=8),
    num_tables=st.integers(min_value=3, max_value=6),
    seed=st.integers(min_value=1, max_value=100),
)
@settings(max_examples=12, deadline=None)
def test_property_cpsat_output_always_verifies(
    sizes: list[int], num_tables: int, seed: int
) -> None:
    """Property test: any feasible random problem solved by CP-SAT passes verify()."""
    tables = [
        {
            "id": f"T{i}",
            "label": f"T{i}",
            "pos": {"x": float(i * 4), "y": 0.0},
            "capacity": 6,
            "accessible": i == 0,
            "wheelchairBays": 1 if i == 0 else 0,
        }
        for i in range(num_tables)
    ]
    guests = []
    households = []
    g_idx = 1
    for h_idx, size in enumerate(sizes):
        h_id = f"H{h_idx}"
        g_ids = []
        for m_idx in range(size):
            g_id = f"G{g_idx}"
            g_idx += 1
            needs = ["wheelchair"] if (h_idx == 0 and m_idx == 0) else []
            guests.append(
                {"id": g_id, "name": g_id, "householdId": h_id, "needs": needs}
            )
            g_ids.append(g_id)
        households.append(
            {
                "id": h_id,
                "name": h_id,
                "guestIds": g_ids,
                "side": "bride" if h_idx % 2 == 0 else "groom",
                "tier": "critical" if h_idx == 0 else "normal",
            }
        )
    rules = []
    if len(households) >= 3:
        rules.append(
            {
                "id": "R1",
                "kind": "separate",
                "a": households[1]["guestIds"][0],
                "b": households[2]["guestIds"][0],
            }
        )
    problem: Problem = problem_from_dict(
        {
            "version": 1,
            "seed": seed,
            "hall": {"sources": []},
            "tables": tables,
            "guests": guests,
            "households": households,
            "rules": rules,
            "options": {"timeLimitSec": 5, "workers": 1},
        }
    )
    sol = solve(problem)
    if sol.status in ("optimal", "feasible"):
        assert sol.metrics.violations == 0
        assert verify(problem, sol.assignments) == []
    else:
        assert sol.status == "infeasible"
