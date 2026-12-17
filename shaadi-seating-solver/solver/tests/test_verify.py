"""Unit and mutation tests for the independent constraint verifier."""

import ast
from dataclasses import replace
from pathlib import Path

from seating.io import problem_from_dict
from seating.model import Problem
from seating.verify import verify, why_not


def _base_problem() -> Problem:
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {
            "sources": [
                {
                    "id": "HEATER1",
                    "kind": "heater",
                    "pos": {"x": 2.0, "y": 2.0},
                    "strength": 0.9,
                    "radius": 6.0,
                },
                {
                    "id": "DOOR1",
                    "kind": "door",
                    "pos": {"x": 20.0, "y": 2.0},
                    "strength": 0.9,
                    "radius": 5.0,
                },
            ]
        },
        "tables": [
            {
                "id": "T1",
                "label": "T01",
                "pos": {"x": 2.0, "y": 2.0},
                "capacity": 6,
                "wheelchairBays": 1,
                "accessible": True,
            },
            {
                "id": "T2",
                "label": "T02",
                "pos": {"x": 8.0, "y": 2.0},
                "capacity": 4,
                "wheelchairBays": 0,
                "accessible": False,
            },
            {
                "id": "T3",
                "label": "T03",
                "pos": {"x": 19.0, "y": 2.0},
                "capacity": 6,
                "wheelchairBays": 0,
                "accessible": False,
            },
            {
                "id": "T_RES",
                "label": "Head",
                "pos": {"x": 5.0, "y": 10.0},
                "capacity": 4,
                "reserved": True,
            },
        ],
        "guests": [
            {
                "id": "G1",
                "name": "Grandma",
                "householdId": "H_CRIT",
                "age": 78,
                "needs": ["draught_sensitive", "wheelchair"],
            },
            {"id": "G2", "name": "Grandpa", "householdId": "H_CRIT", "age": 80, "needs": []},
            {"id": "G3", "name": "Uncle A", "householdId": "H_UNCLE_A", "age": 55, "needs": []},
            {"id": "G4", "name": "Aunt A", "householdId": "H_UNCLE_A", "age": 52, "needs": []},
            {"id": "G5", "name": "Uncle B", "householdId": "H_UNCLE_B", "age": 58, "needs": []},
            {"id": "G6", "name": "Aunt B", "householdId": "H_UNCLE_B", "age": 54, "needs": []},
            {"id": "G7", "name": "Friend 1", "householdId": "H_PIN", "age": 30, "needs": []},
            {"id": "G8", "name": "Wheelchair 2", "householdId": "H_WC2", "needs": ["wheelchair"]},
        ],
        "households": [
            {
                "id": "H_CRIT",
                "name": "Elders",
                "guestIds": ["G1", "G2"],
                "side": "bride",
                "tier": "critical",
            },
            {
                "id": "H_UNCLE_A",
                "name": "Uncle A Family",
                "guestIds": ["G3", "G4"],
                "side": "bride",
                "tier": "normal",
            },
            {
                "id": "H_UNCLE_B",
                "name": "Uncle B Family",
                "guestIds": ["G5", "G6"],
                "side": "groom",
                "tier": "normal",
            },
            {
                "id": "H_PIN",
                "name": "Pinned Friend",
                "guestIds": ["G7"],
                "side": "both",
                "tier": "high",
                "pinnedTableId": "T2",
            },
            {
                "id": "H_WC2",
                "name": "Guest WC2",
                "guestIds": ["G8"],
                "side": "groom",
                "tier": "normal",
            },
        ],
        "rules": [
            {"id": "R_SEP", "kind": "separate", "a": "G3", "b": "G5", "minDistance": 4.0},
            {"id": "R_AVOID", "kind": "avoid_table", "subject": "G5", "tableId": "T1"},
        ],
    }
    return problem_from_dict(raw)


def _valid_assignments() -> dict[str, str]:
    # H_CRIT (cost 3, 1 wc) -> T1 (cap 6, 1 bay)
    # H_UNCLE_A (cost 2) -> T2 (cap 4)
    # H_PIN (cost 1, pinned T2) -> T2 (total T2 = 3 <= 4)
    # H_UNCLE_B (cost 2) -> T3 (cap 6, dist(T2, T3) = 11 >= 4)
    # H_WC2 (cost 2, 1 wc) -> NOT in valid base unless T1 has 2 bays or another table is accessible
    return {
        "H_CRIT": "T1",
        "H_UNCLE_A": "T2",
        "H_PIN": "T2",
        "H_UNCLE_B": "T3",
    }


def _base_problem_without_wc2() -> Problem:
    raw_problem = _base_problem()
    guests = [g for g in raw_problem.guests if g.id != "G8"]
    households = [h for h in raw_problem.households if h.id != "H_WC2"]
    return Problem(
        version=raw_problem.version,
        seed=raw_problem.seed,
        hall=raw_problem.hall,
        tables=raw_problem.tables,
        households=households,
        guests=guests,
        rules=raw_problem.rules,
        weights=raw_problem.weights,
        options=raw_problem.options,
    )


def test_verify_architectural_isolation() -> None:
    """verify.py must import only model.py from seating and no solver modules."""
    verify_path = Path(__file__).resolve().parents[1] / "seating" / "verify.py"
    tree = ast.parse(verify_path.read_text(encoding="utf-8"))
    seating_imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("seating"):
                    seating_imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("seating"):
            seating_imports.add(node.module)
    assert seating_imports == {"seating.model"}


def test_valid_plan_passes_with_zero_violations() -> None:
    """A valid seating plan passes verify with zero violations."""
    problem = _base_problem_without_wc2()
    assert verify(problem, _valid_assignments()) == []


def test_mutation_1_draught_violation() -> None:
    """Mutation 1: moving a draught-sensitive household to a draughty table fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    mutated["H_CRIT"] = "T3"  # T3 is near DOOR1
    codes = {v.code for v in verify(problem, mutated)}
    assert "draught_violation" in codes


def test_mutation_2_uncles_together() -> None:
    """Mutation 2: putting separated uncles at the same table (or too close) fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    mutated["H_UNCLE_B"] = "T2"
    codes = {v.code for v in verify(problem, mutated)}
    assert "separate_same_table" in codes


def test_mutation_3_capacity_overflow() -> None:
    """Mutation 3: overfilling a table by one seat fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    # T2 capacity is 4; H_UNCLE_A (2) + H_PIN (1) + H_UNCLE_B (2) = 5 > 4
    mutated["H_UNCLE_B"] = "T2"
    codes = {v.code for v in verify(problem, mutated)}
    assert "capacity_exceeded" in codes


def test_mutation_4_wheelchair_inaccessible_table() -> None:
    """Mutation 4: placing a wheelchair household at a non-accessible table fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    mutated["H_CRIT"] = "T2"  # T2 is not accessible
    codes = {v.code for v in verify(problem, mutated)}
    assert "wheelchair_inaccessible" in codes


def test_mutation_5_wheelchair_bays_exceeded() -> None:
    """Mutation 5: exceeding a table's wheelchair bays fails."""
    problem = _base_problem()  # Includes H_WC2 (1 wheelchair) + H_CRIT (1 wheelchair)
    mutated = dict(_valid_assignments())
    mutated["H_WC2"] = "T1"  # T1 has 1 bay, now 2 wheelchair users at T1 (cost 3+2=5 <= 6)
    violations = verify(problem, mutated)
    codes = {v.code for v in violations}
    assert "wheelchair_bays_exceeded" in codes
    assert "capacity_exceeded" not in codes


def test_mutation_6_missing_household() -> None:
    """Mutation 6: dropping a household from assignments fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    del mutated["H_UNCLE_B"]
    codes = {v.code for v in verify(problem, mutated)}
    assert "unassigned_household" in codes


def test_mutation_7_moved_pinned_household() -> None:
    """Mutation 7: moving a pinned household off its pinned table fails."""
    problem = _base_problem_without_wc2()
    mutated = dict(_valid_assignments())
    mutated["H_PIN"] = "T1"
    codes = {v.code for v in verify(problem, mutated)}
    assert "pinned_moved" in codes


def test_together_avoid_reserved_and_why_not_explanations() -> None:
    """Verify together/avoid/reserved checks and why_not blocking explanations."""
    problem = _base_problem_without_wc2()
    assignments = _valid_assignments()

    assert why_not(problem, assignments, "H_PIN", "T1") == "pinned"
    assert why_not(problem, assignments, "H_UNCLE_B", "T1") == "avoid_table"
    assert why_not(problem, assignments, "H_CRIT", "T3") == "draught"
    assert why_not(problem, assignments, "H_CRIT", "T2") == "accessibility"
    assert why_not(problem, assignments, "H_UNCLE_A", "T3") == "separation from H_UNCLE_B"
    assert why_not(problem, assignments, "H_UNCLE_A", "T_RES") == "reserved table"

    # Capacity block check: T1 has H_CRIT (cost 3) + H_UNCLE_A (cost 2) = 5 <= 6;
    # T2 has H_UNCLE_A (cost 2) + H_PIN (cost 1) = 3 <= 4, so H_UNCLE_B (cost 2) exceeds T2 capacity
    assert why_not(problem, assignments, "H_UNCLE_A", "T1") is None
    assert why_not(problem, assignments, "H_UNCLE_B", "T2") == "separation from H_UNCLE_A"

    # Full problem with H_WC2 checks wheelchair bays blocking reason
    full_problem = _base_problem()
    assert why_not(full_problem, assignments, "H_WC2", "T1") == "wheelchair bays"

    # Reserved table in assignments triggers violation
    bad = dict(assignments)
    bad["H_UNCLE_B"] = "T_RES"
    assert "reserved_table" in {v.code for v in verify(problem, bad)}


def test_together_and_separate_min_distance_and_capacity_why_not() -> None:
    """Verify together_split, separate_too_close, and capacity why_not reason."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {"id": "T1", "label": "T01", "pos": {"x": 0.0, "y": 0.0}, "capacity": 4},
            {"id": "T2", "label": "T02", "pos": {"x": 2.0, "y": 0.0}, "capacity": 4},
        ],
        "guests": [
            {"id": "G1", "name": "A", "householdId": "H1", "needs": []},
            {"id": "G2", "name": "A2", "householdId": "H1", "needs": []},
            {"id": "G3", "name": "A3", "householdId": "H1", "needs": []},
            {"id": "G4", "name": "B", "householdId": "H2", "needs": []},
            {"id": "G5", "name": "B2", "householdId": "H2", "needs": []},
            {"id": "G6", "name": "C", "householdId": "H3", "needs": []},
        ],
        "households": [
            {
                "id": "H1",
                "name": "One",
                "guestIds": ["G1", "G2", "G3"],
                "side": "bride",
                "tier": "normal",
            },
            {
                "id": "H2",
                "name": "Two",
                "guestIds": ["G4", "G5"],
                "side": "bride",
                "tier": "normal",
            },
            {"id": "H3", "name": "Three", "guestIds": ["G6"], "side": "groom", "tier": "normal"},
        ],
        "rules": [
            {"id": "R_TOG", "kind": "together", "a": "G1", "b": "G6"},
            {"id": "R_SEP", "kind": "separate", "a": "G1", "b": "G4", "minDistance": 5.0},
        ],
    }
    problem = problem_from_dict(raw)
    assignments = {"H1": "T1", "H2": "T2", "H3": "T2"}
    codes = {v.code for v in verify(problem, assignments)}
    assert "together_split" in codes
    assert "separate_too_close" in codes
    # Remove separate rule to verify together_with and capacity blocking reasons
    problem_no_sep = replace(problem, rules=[problem.rules[0]])
    assert why_not(problem_no_sep, assignments, "H2", "T1") == "capacity"
    # Moving H3 (cost 1) to T2 when H1 is at T1 leaves room (2+1 <= 4),
    # so only the together rule blocks it.
    alt_assignments = {"H1": "T1", "H2": "T2", "H3": "T1"}
    assert why_not(problem_no_sep, alt_assignments, "H3", "T2") == "together with H1"
