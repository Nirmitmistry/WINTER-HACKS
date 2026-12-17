"""Tests for placement explanations and relaxation-based infeasibility diagnosis."""

from pathlib import Path

import pytest

from seating.cpsat import solve
from seating.explain import attach_explanations, diagnose, explain_household, explain_plan
from seating.io import load_problem, problem_from_dict
from seating.model import Solution
from seating.verify import why_not

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


def _make_problem(
    tables: list[dict[str, object]],
    guests: list[dict[str, object]],
    households: list[dict[str, object]],
    rules: list[dict[str, object]] | None = None,
    sources: list[dict[str, object]] | None = None,
):
    """Build a small validated problem for explanation and diagnosis cases."""
    return problem_from_dict(
        {
            "version": 1,
            "seed": 42,
            "hall": {"sources": sources or []},
            "tables": tables,
            "guests": guests,
            "households": households,
            "rules": rules or [],
            "options": {"workers": 1, "timeLimitSec": 4},
        }
    )


def _table(
    table_id: str,
    *,
    capacity: int = 4,
    warmth: int = 50,
    accessible: bool = False,
    wheelchair_bays: int = 0,
    reserved: bool = False,
    x: float = 0.0,
) -> dict[str, object]:
    return {
        "id": table_id,
        "label": table_id,
        "pos": {"x": x, "y": 0.0},
        "capacity": capacity,
        "warmthOverride": warmth,
        "accessible": accessible,
        "wheelchairBays": wheelchair_bays,
        "reserved": reserved,
    }


def _household(household_id: str, guest_id: str, **extra: object) -> dict[str, object]:
    return {
        "id": household_id,
        "name": household_id,
        "guestIds": [guest_id],
        "side": "both",
        "tier": "normal",
        **extra,
    }


def _guest(guest_id: str, household_id: str, needs: list[str] | None = None) -> dict[str, object]:
    return {
        "id": guest_id,
        "name": guest_id,
        "householdId": household_id,
        "needs": needs or [],
    }


def test_explain_household_warmth_rank_and_top_three_blocked_tables() -> None:
    """explain_household returns warmthRank and up to 3 warmer blocked tables."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {
                "id": "T1",
                "label": "T01",
                "pos": {"x": 0.0, "y": 0.0},
                "capacity": 2,
                "warmthOverride": 95,
            },
            {
                "id": "T2",
                "label": "T02",
                "pos": {"x": 5.0, "y": 0.0},
                "capacity": 2,
                "warmthOverride": 88,
            },
            {
                "id": "T3",
                "label": "T03",
                "pos": {"x": 10.0, "y": 0.0},
                "capacity": 2,
                "warmthOverride": 80,
            },
            {
                "id": "T4",
                "label": "T04",
                "pos": {"x": 15.0, "y": 0.0},
                "capacity": 2,
                "warmthOverride": 72,
            },
            {
                "id": "T5",
                "label": "T05",
                "pos": {"x": 20.0, "y": 0.0},
                "capacity": 4,
                "warmthOverride": 50,
            },
        ],
        "guests": [
            {"id": "G1", "name": "G1", "householdId": "H1", "needs": []},
            {"id": "G2", "name": "G2", "householdId": "H2", "needs": []},
            {"id": "G3", "name": "G3", "householdId": "H3", "needs": []},
            {"id": "G4", "name": "G4", "householdId": "H4", "needs": []},
            {"id": "G5", "name": "G5", "householdId": "H5", "needs": []},
            {"id": "G6", "name": "G6", "householdId": "H5", "needs": []},
            {"id": "G7", "name": "G7", "householdId": "H5", "needs": []},
        ],
        "households": [
            {"id": "H1", "name": "H1", "guestIds": ["G1"], "side": "bride", "tier": "critical"},
            {"id": "H2", "name": "H2", "guestIds": ["G2"], "side": "bride", "tier": "high"},
            {"id": "H3", "name": "H3", "guestIds": ["G3"], "side": "groom", "tier": "high"},
            {"id": "H4", "name": "H4", "guestIds": ["G4"], "side": "groom", "tier": "high"},
            {
                "id": "H5",
                "name": "Big",
                "guestIds": ["G5", "G6", "G7"],
                "side": "both",
                "tier": "normal",
            },
        ],
        "rules": [],
    }
    problem = problem_from_dict(raw)
    assignments = {"H1": "T1", "H2": "T2", "H3": "T3", "H4": "T4", "H5": "T5"}
    exp = explain_household(problem, assignments, "H5")
    assert exp.table == "T5"
    assert exp.warmthRank == 1  # T5 is the only eligible table for size 3
    assert len(exp.whyNotBetter) == 3
    assert [b.table for b in exp.whyNotBetter] == ["T1", "T2", "T3"]
    assert all(b.blockedBy == "capacity" for b in exp.whyNotBetter)


def test_explain_plan_and_attach_do_not_mutate_assignments() -> None:
    """explain_plan and attach_explanations cover all households without altering assignments."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    sol = solve(problem)
    original_assignments = dict(sol.assignments)
    explanations = explain_plan(problem, sol)
    assert set(explanations.keys()) == {h.id for h in problem.households}

    enriched = attach_explanations(problem, sol)
    assert enriched.assignments == original_assignments
    assert set(enriched.explanations.keys()) == {h.id for h in problem.households}


def test_warmth_rank_excludes_full_tables_but_reports_them_as_blocked() -> None:
    """warmthRank counts currently usable tables; blocked rows retain full-table reasons."""
    problem = _make_problem(
        tables=[
            _table("T_COLD", capacity=2, warmth=40),
            _table("T_FULL", capacity=1, warmth=95),
            _table("T_OPEN", capacity=2, warmth=80),
        ],
        guests=[_guest("G1", "H1"), _guest("G2", "H2"), _guest("G3", "H3")],
        households=[_household("H1", "G1"), _household("H2", "G2"), _household("H3", "G3")],
    )
    assignments = {"H1": "T_COLD", "H2": "T_FULL", "H3": "T_OPEN"}
    explanation = explain_household(problem, assignments, "H1")
    assert explanation.warmthRank == 2
    assert [(row.table, row.blockedBy) for row in explanation.whyNotBetter] == [
        ("T_FULL", "capacity")
    ]


def test_explain_reports_pinned_reserved_and_avoid_table_reasons() -> None:
    """Hard table restrictions are exposed by why_not and warmer-table explanations."""
    pinned_problem = _make_problem(
        tables=[_table("T1", warmth=40), _table("T2", warmth=90)],
        guests=[_guest("G1", "H1")],
        households=[_household("H1", "G1", pinnedTableId="T1")],
    )
    pinned_exp = explain_household(pinned_problem, {"H1": "T1"}, "H1")
    assert pinned_exp.warmthRank == 1
    assert [(row.table, row.blockedBy) for row in pinned_exp.whyNotBetter] == [("T2", "pinned")]

    reserved_problem = _make_problem(
        tables=[_table("T1"), _table("T_RESERVED", reserved=True, warmth=90)],
        guests=[_guest("G1", "H1")],
        households=[_household("H1", "G1")],
    )
    assert why_not(reserved_problem, {"H1": "T1"}, "H1", "T_RESERVED") == "reserved table"
    reserved_exp = explain_household(reserved_problem, {"H1": "T1"}, "H1")
    assert all(row.table != "T_RESERVED" for row in reserved_exp.whyNotBetter)

    avoid_problem = _make_problem(
        tables=[_table("T1", warmth=40), _table("T2", warmth=90)],
        guests=[_guest("G1", "H1")],
        households=[_household("H1", "G1")],
        rules=[{"id": "R_AVOID", "kind": "avoid_table", "subject": "G1", "tableId": "T2"}],
    )
    avoid_exp = explain_household(avoid_problem, {"H1": "T1"}, "H1")
    assert [(row.table, row.blockedBy) for row in avoid_exp.whyNotBetter] == [
        ("T2", "avoid_table")
    ]


def test_explain_reports_wheelchair_accessibility_and_bay_limits() -> None:
    """Wheelchair eligibility distinguishes inaccessible tables from exhausted bays."""
    problem = _make_problem(
        tables=[
            _table("T1", warmth=40, accessible=True, wheelchair_bays=1),
            _table("T2", warmth=95),
            _table("T3", warmth=85, accessible=True, wheelchair_bays=1),
        ],
        guests=[
            _guest("G1", "H1", ["wheelchair"]),
            _guest("G2", "H2", ["wheelchair"]),
            _guest("G3", "H3"),
        ],
        households=[
            _household("H1", "G1"),
            _household("H2", "G2"),
            _household("H3", "G3"),
        ],
    )
    explanation = explain_household(
        problem,
        {"H1": "T1", "H2": "T3", "H3": "T2"},
        "H1",
    )
    assert explanation.warmthRank == 1
    reasons = {row.table: row.blockedBy for row in explanation.whyNotBetter}
    assert reasons["T2"] == "accessibility"
    assert reasons["T3"] == "wheelchair bays"


@pytest.mark.parametrize(
    ("rule_kind", "expected_reason"),
    [("together", "together with H2"), ("separate", "separation from H2")],
)
def test_explain_reports_together_and_separate_restrictions(
    rule_kind: str, expected_reason: str
) -> None:
    """Rule-based placement blockers name the related household."""
    problem = _make_problem(
        tables=[_table("T1", warmth=40), _table("T2", warmth=90)],
        guests=[_guest("G1", "H1"), _guest("G2", "H2")],
        households=[_household("H1", "G1"), _household("H2", "G2")],
        rules=[{"id": "R_PAIR", "kind": rule_kind, "a": "G1", "b": "G2"}],
    )
    assignments = {"H1": "T1", "H2": "T1" if rule_kind == "together" else "T2"}
    explanation = explain_household(problem, assignments, "H1")
    assert [(row.table, row.blockedBy) for row in explanation.whyNotBetter] == [
        ("T2", expected_reason)
    ]


def test_incomplete_explain_plan_skips_unassigned_without_mutating_assignments() -> None:
    """Plan explanations cover assigned households only and preserve the input mapping."""
    problem = _make_problem(
        tables=[_table("T1")],
        guests=[_guest("G1", "H1"), _guest("G2", "H2")],
        households=[_household("H1", "G1"), _household("H2", "G2")],
    )
    assignments = {"H1": "T1"}
    snapshot = dict(assignments)
    explanations = explain_plan(
        problem,
        Solution(status="feasible", engine="cpsat", seed=42, assignments=assignments),
    )
    assert set(explanations) == {"H1"}
    assert assignments == snapshot
    with pytest.raises(KeyError):
        explain_household(problem, assignments, "H2")


def test_why_not_reports_unknown_household_and_table_ids() -> None:
    """Unknown IDs return explicit reasons instead of being mistaken for eligibility."""
    problem = _make_problem(
        tables=[_table("T1")],
        guests=[_guest("G1", "H1")],
        households=[_household("H1", "G1")],
    )
    assignments = {"H1": "T1"}
    assert why_not(problem, assignments, "MISSING", "T1") == "unknown household"
    assert why_not(problem, assignments, "H1", "MISSING") == "unknown table"
    with pytest.raises(KeyError):
        explain_household(problem, assignments, "MISSING")
    with pytest.raises(KeyError):
        explain_household(problem, {"H1": "MISSING"}, "H1")


def test_diagnose_identifies_relaxation_culprit_for_no_accessible_table() -> None:
    """diagnose identifies wheelchair accessibility relaxation and suggests a fix."""
    problem = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    diag = diagnose(problem)
    assert "wheelchair" in diag.relaxedGroups
    assert any("accessible" in s.lower() or "bay" in s.lower() for s in diag.suggestions)


def test_diagnose_identifies_draught_and_separation_culprits() -> None:
    """diagnose isolates draught and separation conflicts via relaxation tests."""
    raw_draught = {
        "version": 1,
        "seed": 42,
        "hall": {
            "sources": [
                {
                    "id": "D1",
                    "kind": "door",
                    "pos": {"x": 0.0, "y": 0.0},
                    "strength": 0.9,
                    "radius": 10.0,
                }
            ]
        },
        "tables": [{"id": "T1", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 6}],
        "guests": [
            {"id": "G1", "name": "Elder", "householdId": "H1", "needs": ["draught_sensitive"]}
        ],
        "households": [
            {"id": "H1", "name": "H1", "guestIds": ["G1"], "side": "bride", "tier": "critical"}
        ],
        "rules": [],
    }
    diag = diagnose(problem_from_dict(raw_draught))
    assert "draught" in diag.relaxedGroups
    assert any("draught" in s.lower() or "heater" in s.lower() for s in diag.suggestions)


def _diagnosis_problem(group: str):
    """Build a compact infeasible case whose named relaxation restores feasibility."""
    if group == "wheelchair":
        return _make_problem(
            tables=[_table("T1", capacity=2)],
            guests=[_guest("G1", "H1", ["wheelchair"])],
            households=[_household("H1", "G1")],
        )
    if group == "draught":
        return _make_problem(
            tables=[_table("T1", capacity=2, x=0.0)],
            guests=[_guest("G1", "H1", ["draught_sensitive"])],
            households=[_household("H1", "G1", tier="critical")],
            sources=[
                {
                    "id": "D1",
                    "kind": "door",
                    "pos": {"x": 0.0, "y": 0.0},
                    "strength": 1.0,
                    "radius": 10.0,
                }
            ],
        )
    if group == "separation":
        return _make_problem(
            tables=[_table("T1", capacity=2)],
            guests=[_guest("G1", "H1"), _guest("G2", "H2")],
            households=[_household("H1", "G1"), _household("H2", "G2")],
            rules=[{"id": "R_SEP", "kind": "separate", "a": "G1", "b": "G2"}],
        )
    if group == "together":
        return _make_problem(
            tables=[_table("T1", capacity=1), _table("T2", capacity=1, x=5.0)],
            guests=[_guest("G1", "H1"), _guest("G2", "H2")],
            households=[_household("H1", "G1"), _household("H2", "G2")],
            rules=[{"id": "R_TOGETHER", "kind": "together", "a": "G1", "b": "G2"}],
        )
    if group == "avoid_table":
        return _make_problem(
            tables=[_table("T1", capacity=2)],
            guests=[_guest("G1", "H1")],
            households=[_household("H1", "G1")],
            rules=[
                {"id": "R_AVOID", "kind": "avoid_table", "subject": "G1", "tableId": "T1"}
            ],
        )
    if group == "pins":
        return _make_problem(
            tables=[_table("T1", capacity=1), _table("T2", capacity=1, x=5.0)],
            guests=[_guest("G1", "H1"), _guest("G2", "H2")],
            households=[
                _household("H1", "G1", pinnedTableId="T1"),
                _household("H2", "G2", pinnedTableId="T1"),
            ],
        )
    if group == "capacity":
        return _make_problem(
            tables=[_table("T1", capacity=1)],
            guests=[_guest("G1", "H1"), _guest("G2", "H1")],
            households=[
                {
                    "id": "H1",
                    "name": "H1",
                    "guestIds": ["G1", "G2"],
                    "side": "both",
                    "tier": "normal",
                }
            ],
        )
    raise AssertionError(f"Unknown diagnosis case: {group}")


@pytest.mark.parametrize(
    "group",
    ["wheelchair", "draught", "separation", "together", "avoid_table", "pins", "capacity"],
)
def test_diagnose_covers_each_documented_constraint_group(group: str) -> None:
    """Each documented hard-rule group has a scenario with a useful relaxation suggestion."""
    diagnostics = diagnose(_diagnosis_problem(group))
    assert group in diagnostics.relaxedGroups
    assert diagnostics.reasons
    assert diagnostics.suggestions


def test_diagnose_reports_multi_constraint_interaction_without_claiming_a_single_cause() -> None:
    """When neither individual wheelchair nor draught relaxation works, say so explicitly."""
    problem = _make_problem(
        tables=[_table("T1", capacity=2, accessible=False, x=0.0)],
        guests=[_guest("G1", "H1", ["wheelchair", "draught_sensitive"])],
        households=[_household("H1", "G1", tier="critical")],
        sources=[
            {
                "id": "D1",
                "kind": "door",
                "pos": {"x": 0.0, "y": 0.0},
                "strength": 1.0,
                "radius": 10.0,
            }
        ],
    )
    diagnostics = diagnose(problem)
    assert diagnostics.relaxedGroups == ["multiple"]
    assert "no single tested relaxation" in diagnostics.reasons[0].lower()
    assert any("one at a time" in suggestion.lower() for suggestion in diagnostics.suggestions)


def test_diagnose_timeout_is_inconclusive_not_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Timed-out probes do not become a claim that a rule group caused infeasibility."""
    import seating.explain as explain_module

    monkeypatch.setattr(explain_module, "_probe_feasible", lambda _candidate: None)
    diagnostics = diagnose(_diagnosis_problem("wheelchair"))
    assert diagnostics.relaxedGroups == ["unknown"]
    assert "incomplete" in diagnostics.reasons[0].lower()
    assert any("retry" in suggestion.lower() for suggestion in diagnostics.suggestions)
