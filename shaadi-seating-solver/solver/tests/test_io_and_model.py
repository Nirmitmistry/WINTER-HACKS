"""Unit tests for data models, JSON serialization, and input validation."""

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from seating.io import (
    ValidationError,
    assess_capacity_and_accessibility,
    delta_from_dict,
    delta_to_dict,
    diff_from_dict,
    diff_to_dict,
    dump_problem,
    load_problem,
    problem_from_dict,
    problem_to_dict,
    solution_from_dict,
    solution_to_dict,
)
from seating.model import Delta, Diff, MovedHousehold, Solution


def _valid_problem_dict() -> dict[str, Any]:
    return {
        "version": 1,
        "seed": 42,
        "hall": {
            "sources": [
                {
                    "id": "SRC1",
                    "kind": "heater",
                    "pos": {"x": 2.0, "y": 2.0},
                    "strength": 0.8,
                    "radius": 6.0,
                },
                {
                    "id": "SRC2",
                    "kind": "door",
                    "pos": {"x": 18.0, "y": 2.0},
                    "strength": 0.9,
                    "radius": 5.0,
                },
            ]
        },
        "tables": [
            {
                "id": "T1",
                "label": "T01",
                "pos": {"x": 2.0, "y": 3.0},
                "capacity": 10,
                "wheelchairBays": 1,
                "accessible": True,
                "reserved": False,
            },
            {
                "id": "T2",
                "label": "T02",
                "pos": {"x": 17.0, "y": 3.0},
                "capacity": 10,
                "wheelchairBays": 0,
                "accessible": False,
                "warmthOverride": 40,
                "reserved": False,
            },
        ],
        "guests": [
            {
                "id": "G1",
                "name": "Dadi",
                "householdId": "H1",
                "age": 76,
                "needs": ["draught_sensitive", "wheelchair"],
            },
            {"id": "G2", "name": "Raju Uncle", "householdId": "H1", "age": 55, "needs": []},
            {"id": "G3", "name": "Suresh Uncle", "householdId": "H2", "age": 58, "needs": []},
            {"id": "G4", "name": "Meera Aunt", "householdId": "H2", "age": 54, "needs": []},
        ],
        "households": [
            {
                "id": "H1",
                "name": "Sharma Elders",
                "guestIds": ["G1", "G2"],
                "side": "bride",
                "tier": "critical",
                "pinnedTableId": "T1",
            },
            {
                "id": "H2",
                "name": "Verma Family",
                "guestIds": ["G3", "G4"],
                "side": "groom",
                "tier": "normal",
            },
        ],
        "rules": [
            {"id": "R1", "kind": "separate", "a": "G2", "b": "G3", "minDistance": 4.0},
        ],
        "weights": {
            "tier": {"critical": 3, "high": 2, "normal": 1},
            "fairNormal": 50,
            "fairCritical": 200,
            "affinity": 10,
            "slack": 5,
            "move": 100,
        },
        "options": {
            "timeLimitSec": 20,
            "workers": 2,
            "variants": ["balanced", "warmth_first", "affinity_first"],
            "draughtThreshold": 0.30,
            "wheelchairSeatCost": 2,
        },
    }


def test_valid_problem_round_trip_and_derived_fields() -> None:
    """Valid problem parses, computes physics and seatCost, and round-trips cleanly."""
    raw = _valid_problem_dict()
    problem = problem_from_dict(raw)

    assert problem.households[0].size == 2
    assert problem.households[0].seatCost == 3  # 1 wheelchair (2) + 1 standard (1)
    assert problem.households[1].size == 2
    assert problem.households[1].seatCost == 2
    assert problem.tables[0].warmth is not None
    assert problem.tables[0].draught is not None
    assert problem.tables[1].warmth == 40  # warmthOverride honored

    serialized = problem_to_dict(problem)
    assert serialized["version"] == 1
    assert serialized["tables"][1]["warmthOverride"] == 40
    assert serialized["households"][0]["seatCost"] == 3
    assert assess_capacity_and_accessibility(problem) == []


def test_solution_delta_diff_json_contracts() -> None:
    """Solution, Delta, and Diff preserve exact DATA_MODEL.md JSON keys."""
    sol_dict = {
        "status": "feasible",
        "engine": "cpsat",
        "seed": 42,
        "assignments": {"H1": "T1", "H2": "T2"},
        "metrics": {
            "violations": 0,
            "avgWarmth": 61.2,
            "minWarmthNormal": 38,
            "minWarmthCritical": 74,
            "freeSeats": 15,
            "tablesWithSlack": 2,
            "solveMs": 1200,
        },
        "explanations": {
            "H2": {
                "table": "T2",
                "warmthRank": 2,
                "whyNotBetter": [{"table": "T1", "blockedBy": "separation from H1"}],
            }
        },
        "diagnostics": None,
    }
    sol = solution_from_dict(sol_dict)
    assert isinstance(sol, Solution)
    assert solution_to_dict(sol) == sol_dict

    delta = delta_from_dict(
        {"kind": "add_household", "payload": {"id": "H3"}, "receivedAt": "2026-12-17T10:00:00Z"}
    )
    assert isinstance(delta, Delta)
    assert delta_to_dict(delta)["kind"] == "add_household"

    diff_raw = {
        "moved": [{"householdId": "H2", "from": "T1", "to": "T2", "reason": "free capacity"}],
        "added": ["H3"],
        "removed": [],
        "metricsDelta": {"avgWarmth": -0.4, "minWarmthNormal": 0.0},
        "moves": 1,
        "tier": 1,
    }
    diff = diff_from_dict(diff_raw)
    assert isinstance(diff, Diff)
    assert diff.moved[0] == MovedHousehold(
        householdId="H2", fromTable="T1", toTable="T2", reason="free capacity"
    )
    assert diff_to_dict(diff) == diff_raw


def test_duplicate_ids_rejected() -> None:
    """Duplicate table, source, household, guest, or rule IDs raise ValidationError."""
    raw = _valid_problem_dict()
    raw["tables"].append(deepcopy(raw["tables"][0]))
    with pytest.raises(ValidationError, match="Duplicate table"):
        problem_from_dict(raw)

    raw_g = _valid_problem_dict()
    raw_g["guests"].append(deepcopy(raw_g["guests"][0]))
    with pytest.raises(ValidationError, match="Duplicate guest"):
        problem_from_dict(raw_g)

    raw_h = _valid_problem_dict()
    raw_h["households"].append(deepcopy(raw_h["households"][0]))
    with pytest.raises(ValidationError, match="Duplicate household"):
        problem_from_dict(raw_h)


def test_household_consistency_checks() -> None:
    """Mismatched guest/household links, empty households, and bad pins fail validation."""
    raw = _valid_problem_dict()
    raw["guests"][0]["householdId"] = "H2"
    with pytest.raises(ValidationError, match="household"):
        problem_from_dict(raw)

    raw_empty = _valid_problem_dict()
    raw_empty["households"][1]["guestIds"] = []
    with pytest.raises(ValidationError, match="at least one guest"):
        problem_from_dict(raw_empty)

    raw_pin = _valid_problem_dict()
    raw_pin["tables"][0]["reserved"] = True
    with pytest.raises(ValidationError, match="reserved"):
        problem_from_dict(raw_pin)


def test_wheelchair_capacity_and_warmth_override_validation() -> None:
    """Invalid wheelchair bay geometry and out-of-range warmthOverride raise ValidationError."""
    raw = _valid_problem_dict()
    raw["tables"][1]["wheelchairBays"] = 1  # accessible is False
    with pytest.raises(ValidationError, match="accessible"):
        problem_from_dict(raw)

    raw_bays = _valid_problem_dict()
    raw_bays["tables"][0]["wheelchairBays"] = 6  # 6 * 2 = 12 > capacity 10
    with pytest.raises(ValidationError, match="wheelchairBays"):
        problem_from_dict(raw_bays)

    raw_warm = _valid_problem_dict()
    raw_warm["tables"][1]["warmthOverride"] = 120
    with pytest.raises(ValidationError, match="warmthOverride"):
        problem_from_dict(raw_warm)


def test_no_accessible_table_is_valid_problem_with_capacity_warning() -> None:
    """Wheelchair user with no accessible table parses cleanly for solver diagnosis."""
    raw = _valid_problem_dict()
    raw["tables"][0]["accessible"] = False
    raw["tables"][0]["wheelchairBays"] = 0
    problem = problem_from_dict(raw)
    warnings = assess_capacity_and_accessibility(problem)
    assert any("accessible" in warning.lower() for warning in warnings)


def test_invalid_constraints_and_uncles_same_household() -> None:
    """Uncles in the same household and conflicting rules raise ValidationError."""
    raw = _valid_problem_dict()
    raw["rules"] = [{"id": "R1", "kind": "separate", "a": "G1", "b": "G2"}]
    with pytest.raises(ValidationError) as exc_info:
        problem_from_dict(raw)
    assert any(issue.resolutions for issue in exc_info.value.issues)

    raw_conflict = _valid_problem_dict()
    raw_conflict["rules"] = [
        {"id": "R1", "kind": "separate", "a": "G2", "b": "G3"},
        {"id": "R2", "kind": "together", "a": "G2", "b": "G3"},
    ]
    with pytest.raises(ValidationError, match="Conflicting"):
        problem_from_dict(raw_conflict)


def test_invalid_inputs_and_file_round_trip(tmp_path: Path) -> None:
    """Invalid table/source/option values fail validation; file dump/load round-trips."""
    raw_bad_cap = _valid_problem_dict()
    raw_bad_cap["tables"][0]["capacity"] = 0
    with pytest.raises(ValidationError, match="capacity"):
        problem_from_dict(raw_bad_cap)

    raw_bad_source = _valid_problem_dict()
    raw_bad_source["hall"]["sources"][0]["radius"] = -1.0
    with pytest.raises(ValidationError, match="radius"):
        problem_from_dict(raw_bad_source)

    raw_bad_thresh = _valid_problem_dict()
    raw_bad_thresh["options"]["draughtThreshold"] = 1.5
    with pytest.raises(ValidationError, match="draughtThreshold"):
        problem_from_dict(raw_bad_thresh)

    problem = problem_from_dict(_valid_problem_dict())
    out_file = tmp_path / "problem.json"
    dump_problem(problem, out_file)
    reloaded = load_problem(out_file)
    assert reloaded == problem
