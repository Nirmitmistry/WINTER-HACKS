"""Tests for deterministic fixture generation and contract validation."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from seating.io import (
    ValidationError,
    assess_capacity_and_accessibility,
    delta_from_dict,
    load_problem,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = PROJECT_ROOT / "fixtures"
GENERATOR_SCRIPT = PROJECT_ROOT / "scripts" / "generate_fixture.py"


def test_generator_is_deterministic(tmp_path: Path) -> None:
    """Running generate_fixture.py twice with seed 42 yields byte-identical JSON files."""
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    subprocess.run(
        [sys.executable, str(GENERATOR_SCRIPT), "--seed", "42", "--output-dir", str(dir_a)],
        check=True,
    )
    subprocess.run(
        [sys.executable, str(GENERATOR_SCRIPT), "--seed", "42", "--output-dir", str(dir_b)],
        check=True,
    )

    files_a = sorted(p.name for p in dir_a.iterdir())
    files_b = sorted(p.name for p in dir_b.iterdir())
    assert files_a == files_b
    assert len(files_a) == 10
    for name in files_a:
        assert (dir_a / name).read_text(encoding="utf-8") == (
            dir_b / name
        ).read_text(encoding="utf-8")


def test_wedding_400_fixture_matches_specification() -> None:
    """Verify wedding_400.json matches guest, household, table, and rule targets."""
    problem = load_problem(FIXTURES_DIR / "wedding_400.json")
    assert len(problem.guests) == 400
    assert len(problem.households) == 118
    assert len(problem.tables) == 45

    warm_safe_tables = [
        t
        for t in problem.tables
        if (t.warmth or 0) >= 75
        and (t.draught or 0.0) <= problem.options.draughtThreshold
    ]
    assert len(warm_safe_tables) >= 6

    critical_households = [h for h in problem.households if h.tier == "critical"]
    assert len(critical_households) == 14

    wheelchair_guests = [g for g in problem.guests if "wheelchair" in g.needs]
    assert len(wheelchair_guests) == 3

    separate_rules = [r for r in problem.rules if r.kind == "separate"]
    near_rules = [r for r in problem.rules if r.kind == "near"]
    assert len(separate_rules) == 1
    assert len(near_rules) == 12
    assert assess_capacity_and_accessibility(problem) == []


def test_edge_case_and_late_rsvp_fixtures() -> None:
    """Verify edge-case problems and late-RSVP delta fixtures adhere to DATA_MODEL.md."""
    tiny = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    assert len(tiny.guests) == 12
    assert len(tiny.tables) == 3

    all_warm = load_problem(FIXTURES_DIR / "all_want_warm.json")
    crit_count = sum(1 for h in all_warm.households if h.tier == "critical")
    assert crit_count > len(all_warm.households) / 2

    tight = load_problem(FIXTURES_DIR / "tight_capacity.json")
    total_cap = sum(t.capacity for t in tight.tables)
    total_cost = sum(h.seatCost for h in tight.households)
    assert total_cost == total_cap - 2

    no_acc = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    warnings = assess_capacity_and_accessibility(no_acc)
    assert any("accessible" in warning.lower() for warning in warnings)

    with pytest.raises(ValidationError) as exc_info:
        load_problem(FIXTURES_DIR / "uncles_same_household.json")
    assert any(issue.resolutions for issue in exc_info.value.issues)

    wedding = load_problem(FIXTURES_DIR / "wedding_400.json")
    household_ids = {h.id for h in wedding.households}
    table_ids = {t.id for t in wedding.tables}

    small = delta_from_dict(
        json.loads((FIXTURES_DIR / "late_small_family.json").read_text(encoding="utf-8"))
    )
    assert small.kind == "add_household"

    big = delta_from_dict(
        json.loads((FIXTURES_DIR / "late_big_family.json").read_text(encoding="utf-8"))
    )
    assert big.kind == "add_household"

    cancel = delta_from_dict(
        json.loads((FIXTURES_DIR / "late_cancellation.json").read_text(encoding="utf-8"))
    )
    assert cancel.kind == "cancel"
    assert cancel.payload["householdId"] in household_ids

    lost = delta_from_dict(
        json.loads((FIXTURES_DIR / "late_lost_table.json").read_text(encoding="utf-8"))
    )
    assert lost.kind == "remove_table"
    assert lost.payload["tableId"] in table_ids
