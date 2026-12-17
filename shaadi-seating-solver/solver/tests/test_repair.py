"""Tests for incremental late-RSVP repair (Tiers 0-3), Diff builder, and invariants."""

import json
from pathlib import Path

import pytest

from seating.cpsat import solve
from seating.io import (
    ValidationError,
    delta_from_dict,
    load_problem,
    problem_from_dict,
    problem_to_dict,
)
from seating.model import Delta, Diagnostics, Metrics, Options, Problem, Solution
from seating.repair import repair
from seating.verify import verify

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"


@pytest.fixture(scope="module")
def wedding_baseline() -> tuple[Problem, Solution]:
    """Solve wedding_400.json once per module for late-RSVP repair tests."""
    wedding = load_problem(FIXTURES_DIR / "wedding_400.json")
    return wedding, solve(wedding)


def _load_delta(filename: str) -> Delta:
    raw = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    return delta_from_dict(raw)


def _assert_invalid_resize(problem: Problem, resize_fields: dict[str, object]) -> None:
    """Assert that invalid resize fields fail before repair invokes the solver."""
    payload: dict[str, object] = {"householdId": "H1", **resize_fields}
    delta = Delta(
        kind="resize",
        payload=payload,  # type: ignore[arg-type]
        receivedAt="2026-12-17T19:15:00Z",
    )
    previous = Solution(status="optimal", engine="cpsat", seed=problem.seed)
    with pytest.raises(ValidationError):
        repair(problem, previous, delta)


def test_late_small_family_uses_tier_0_zero_moves(
    wedding_baseline: tuple[Problem, Solution],
) -> None:
    """late_small_family.json is absorbed at Tier 0 with 0 existing moves and PROPOSED status."""
    wedding, prev = wedding_baseline
    prev_snapshot = dict(prev.assignments)

    delta = _load_delta("late_small_family.json")
    result = repair(wedding, prev, delta)

    assert result.status == "PROPOSED"
    assert result.diff.tier == 0
    assert result.diff.moves == 0
    assert result.diff.added == ["H_LATE_SMALL"]
    assert result.diff.removed == []
    assert result.guestsAffected == 0
    assert verify(result.problem, result.solution.assignments) == []
    # Original approved plan was not mutated
    assert prev.assignments == prev_snapshot
    for hid, tid in prev_snapshot.items():
        assert result.solution.assignments[hid] == tid


def test_late_big_family_respects_move_bound_and_critical_pins(
    wedding_baseline: tuple[Problem, Solution],
) -> None:
    """late_big_family.json repairs with <= 4 moves and preserves critical/pinned households."""
    wedding, prev = wedding_baseline
    delta = _load_delta("late_big_family.json")

    result = repair(wedding, prev, delta)
    assert result.status == "PROPOSED"
    assert result.diff.moves <= 4
    assert result.diff.added == ["H_LATE_BIG"]
    assert verify(result.problem, result.solution.assignments) == []

    for h in wedding.households:
        if h.tier == "critical" or h.pinnedTableId is not None:
            assert result.solution.assignments[h.id] == prev.assignments[h.id]


def test_tier_1_bounded_repair_requires_move() -> None:
    """Tier 1 moves 1 normal household to consolidate 4 contiguous seats without moving critical."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {"id": "T1", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 6},
            {"id": "T2", "label": "T2", "pos": {"x": 5.0, "y": 0.0}, "capacity": 6},
        ],
        "guests": [
            {"id": "G1", "name": "C1", "householdId": "H1", "needs": []},
            {"id": "G2", "name": "C2", "householdId": "H1", "needs": []},
            {"id": "G3", "name": "C3", "householdId": "H1", "needs": []},
            {"id": "G4", "name": "C4", "householdId": "H1", "needs": []},
            {"id": "G5", "name": "N1", "householdId": "H2", "needs": []},
            {"id": "G6", "name": "N2", "householdId": "H2", "needs": []},
            {"id": "G7", "name": "N3", "householdId": "H3", "needs": []},
            {"id": "G8", "name": "N4", "householdId": "H3", "needs": []},
        ],
        "households": [
            {
                "id": "H1",
                "name": "Crit",
                "guestIds": ["G1", "G2", "G3", "G4"],
                "side": "bride",
                "tier": "critical",
            },
            {
                "id": "H2",
                "name": "NormA",
                "guestIds": ["G5", "G6"],
                "side": "bride",
                "tier": "normal",
            },
            {
                "id": "H3",
                "name": "NormB",
                "guestIds": ["G7", "G8"],
                "side": "groom",
                "tier": "normal",
            },
        ],
        "rules": [],
        "options": {"timeLimitSec": 5, "workers": 1},
    }
    problem = problem_from_dict(raw)
    prev = Solution(
        status="feasible",
        engine="cpsat",
        seed=42,
        assignments={"H1": "T1", "H2": "T2", "H3": "T2"},
    )
    delta = Delta(
        kind="add_household",
        payload={
            "household": {
                "id": "H4",
                "name": "Late 4",
                "guestIds": ["G9", "G10", "G11", "G12"],
                "side": "both",
                "tier": "normal",
            },
            "guests": [
                {"id": f"G{i}", "name": f"L{i}", "householdId": "H4", "needs": []}
                for i in range(9, 13)
            ],
        },
        receivedAt="2026-12-17T19:00:00Z",
    )
    result = repair(problem, prev, delta)
    assert result.status == "PROPOSED"
    assert result.diff.tier == 1
    assert result.diff.moves == 1
    assert result.guestsAffected == 2
    assert result.solution.assignments["H1"] == "T1"  # Critical never moved
    assert result.solution.assignments["H4"] == "T2"
    assert verify(result.problem, result.solution.assignments) == []


def test_cancellation_resize_and_lost_table_deltas(
    wedding_baseline: tuple[Problem, Solution],
) -> None:
    """Test cancel, resize (+/-), and late_lost_table deltas."""
    wedding, prev = wedding_baseline

    # Cancel H050
    cancel_res = repair(wedding, prev, _load_delta("late_cancellation.json"))
    assert cancel_res.status == "PROPOSED"
    assert cancel_res.diff.tier == 0
    assert cancel_res.diff.moves == 0
    assert cancel_res.diff.removed == ["H050"]
    assert "H050" not in cancel_res.solution.assignments
    assert verify(cancel_res.problem, cancel_res.solution.assignments) == []

    # Resize + on a tiny problem
    tiny = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    tiny_prev = solve(tiny)
    resize_delta = Delta(
        kind="resize",
        payload={"householdId": "H2", "newSize": 5},
        receivedAt="2026-12-17T19:15:00Z",
    )
    resize_res = repair(tiny, tiny_prev, resize_delta)
    assert resize_res.status == "PROPOSED"
    assert verify(resize_res.problem, resize_res.solution.assignments) == []

    # Lost warm table T12 in wedding_400
    lost_res = repair(wedding, prev, _load_delta("late_lost_table.json"))
    protected_on_lost_table = [
        h
        for h in wedding.households
        if (h.tier == "critical" or h.pinnedTableId is not None)
        and prev.assignments[h.id] == "T12"
    ]
    if protected_on_lost_table:
        assert lost_res.status == "INFEASIBLE"
        assert lost_res.solution.diagnostics is not None
        assert any(
            "manual intervention" in reason.lower()
            for reason in lost_res.solution.diagnostics.reasons
        )
    else:
        assert lost_res.status == "PROPOSED"
        assert verify(lost_res.problem, lost_res.solution.assignments) == []
        for h in wedding.households:
            if h.tier == "critical" or h.pinnedTableId is not None:
                assert lost_res.solution.assignments[h.id] == prev.assignments[h.id]
    assert "T12" not in {t.id for t in lost_res.problem.tables}


@pytest.mark.parametrize(
    "add_guests",
    [
        "not-a-list",
        ["not-a-guest-object"],
        [{}],
        [{"id": "G_NEW", "name": "Wrong household", "householdId": "H2", "needs": []}],
    ],
)
def test_resize_rejects_malformed_add_guests(
    add_guests: object,
) -> None:
    """Malformed addGuests collections, entries, IDs, or household links are rejected."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    _assert_invalid_resize(problem, {"addGuests": add_guests})


@pytest.mark.parametrize("new_size", [True, False, "3", 3.0, 3.5])
def test_resize_rejects_non_integer_new_size(new_size: object) -> None:
    """newSize must be an integer and booleans do not count as integers."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    _assert_invalid_resize(problem, {"newSize": new_size})


@pytest.mark.parametrize(
    "remove_guest_ids",
    [
        "G1",
        [1],
        ["G3"],
        ["G1", "G1"],
    ],
)
def test_resize_rejects_invalid_guest_removals(remove_guest_ids: object) -> None:
    """Removal IDs must be a unique list of guests owned by the target household."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    _assert_invalid_resize(problem, {"removeGuestIds": remove_guest_ids})


@pytest.mark.parametrize(
    "add_guests",
    [
        [
            {"id": "G_NEW", "name": "New 1", "householdId": "H1", "needs": []},
            {"id": "G_NEW", "name": "New 2", "householdId": "H1", "needs": []},
        ],
        [{"id": "G3", "name": "Duplicate", "householdId": "H1", "needs": []}],
    ],
)
def test_resize_rejects_duplicate_added_guest_ids(add_guests: object) -> None:
    """Added IDs cannot duplicate each other or any existing guest ID."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    _assert_invalid_resize(problem, {"addGuests": add_guests})


def test_resize_rejects_generated_guest_id_collision() -> None:
    """Synthesized IDs are checked against IDs already present in the problem."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    raw = problem_to_dict(problem)
    raw_guests = raw["guests"]
    assert isinstance(raw_guests, list)
    raw_guests.append(
        {"id": "H1_ADD_3", "name": "Existing guest", "householdId": "H2", "needs": []}
    )
    raw_households = raw["households"]
    assert isinstance(raw_households, list)
    h2 = next(h for h in raw_households if isinstance(h, dict) and h["id"] == "H2")
    assert isinstance(h2, dict)
    guest_ids = h2["guestIds"]
    assert isinstance(guest_ids, list)
    guest_ids.append("H1_ADD_3")
    h2["size"] = len(guest_ids)
    problem_with_collision = problem_from_dict(raw)
    _assert_invalid_resize(problem_with_collision, {"newSize": 3})


def test_resize_rejects_empty_household() -> None:
    """A resize cannot remove every guest from an existing household."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    _assert_invalid_resize(problem, {"removeGuestIds": ["G1", "G2"]})


def test_add_conflicting_rule_and_infeasible_tier_3() -> None:
    """add_rule repairs conflicts cleanly; unresolvable conflict enters Tier 3 diagnosis."""
    raw = {
        "version": 1,
        "seed": 42,
        "hall": {"sources": []},
        "tables": [
            {"id": "T1", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 6},
            {"id": "T2", "label": "T2", "pos": {"x": 10.0, "y": 0.0}, "capacity": 6},
        ],
        "guests": [
            {"id": "G1", "name": "A", "householdId": "H1", "needs": []},
            {"id": "G2", "name": "B", "householdId": "H2", "needs": []},
            {"id": "G3", "name": "C", "householdId": "H3", "needs": []},
        ],
        "households": [
            {
                "id": "H1",
                "name": "PinnedCrit",
                "guestIds": ["G1"],
                "side": "bride",
                "tier": "critical",
                "pinnedTableId": "T1",
            },
            {"id": "H2", "name": "Flex", "guestIds": ["G2"], "side": "groom", "tier": "normal"},
            {
                "id": "H3",
                "name": "Pinned2",
                "guestIds": ["G3"],
                "side": "groom",
                "tier": "high",
                "pinnedTableId": "T1",
            },
        ],
        "rules": [],
        "options": {"timeLimitSec": 5, "workers": 1},
    }
    problem = problem_from_dict(raw)
    prev = Solution(
        status="optimal",
        engine="cpsat",
        seed=42,
        assignments={"H1": "T1", "H2": "T1", "H3": "T1"},
    )

    # Separating H1 and H2 moves flexible H2 to T2
    sep_flex = Delta(
        kind="add_rule",
        payload={"rule": {"id": "R1", "kind": "separate", "a": "G1", "b": "G2"}},
        receivedAt="2026-12-17T20:00:00Z",
    )
    res_ok = repair(problem, prev, sep_flex)
    assert res_ok.status == "PROPOSED"
    assert res_ok.solution.assignments["H2"] == "T2"
    assert res_ok.solution.assignments["H1"] == "T1"
    assert verify(res_ok.problem, res_ok.solution.assignments) == []

    # Adding a wheelchair guest without any accessible table -> Tier 3 diagnosis
    no_acc = load_problem(FIXTURES_DIR / "no_accessible_table.json")
    base_no_wc = Problem(
        version=no_acc.version,
        seed=no_acc.seed,
        hall=no_acc.hall,
        tables=no_acc.tables,
        households=[no_acc.households[1]],
        guests=[g for g in no_acc.guests if g.householdId == "H002"],
        rules=[],
        weights=no_acc.weights,
        options=Options(timeLimitSec=5, workers=1),
    )
    prev_ok = solve(base_no_wc)
    bad_delta = Delta(
        kind="add_household",
        payload={
            "household": {
                "id": "H_WC",
                "name": "WC Late",
                "guestIds": ["G_WC"],
                "side": "bride",
                "tier": "critical",
            },
            "guests": [
                {
                    "id": "G_WC",
                    "name": "WC Guest",
                    "householdId": "H_WC",
                    "needs": ["wheelchair"],
                }
            ],
        },
        receivedAt="2026-12-17T20:05:00Z",
    )
    res_fail = repair(base_no_wc, prev_ok, bad_delta)
    assert res_fail.status == "INFEASIBLE"
    assert res_fail.diff.tier == 3
    assert res_fail.solution.status == "infeasible"
    assert res_fail.solution.diagnostics is not None
    assert "wheelchair" in res_fail.solution.diagnostics.relaxedGroups


def test_tier_2_stable_resolve_when_more_than_8_moves_needed() -> None:
    """When > 8 moves are required, Tier 2 solves stably while keeping critical/pinned fixed."""
    # T1..T9 (cap 10) each hold a critical household of 9 (1 free each);
    # T10 (cap 10) holds 9 single-guest normal households, so adding a family of 10
    # requires moving all 9 normal households off T10 (> K=8).
    tables = [
        {"id": f"T{i}", "label": f"T{i}", "pos": {"x": float(i * 5), "y": 0.0}, "capacity": 10}
        for i in range(1, 11)
    ]
    guests = []
    households = []
    prev_assignments = {}
    g_seq = 1
    for i in range(1, 10):
        h_id = f"H_CRIT_{i}"
        g_ids = []
        for _ in range(9):
            gid = f"G{g_seq}"
            g_seq += 1
            guests.append({"id": gid, "name": gid, "householdId": h_id, "needs": []})
            g_ids.append(gid)
        households.append(
            {"id": h_id, "name": h_id, "guestIds": g_ids, "side": "bride", "tier": "critical"}
        )
        prev_assignments[h_id] = f"T{i}"
    for i in range(1, 10):
        h_id = f"H_NORM_{i}"
        gid = f"G{g_seq}"
        g_seq += 1
        guests.append({"id": gid, "name": gid, "householdId": h_id, "needs": []})
        households.append(
            {"id": h_id, "name": h_id, "guestIds": [gid], "side": "groom", "tier": "normal"}
        )
        prev_assignments[h_id] = "T10"

    problem = problem_from_dict(
        {
            "version": 1,
            "seed": 42,
            "hall": {"sources": []},
            "tables": tables,
            "guests": guests,
            "households": households,
            "rules": [],
            "options": {"timeLimitSec": 5, "workers": 1},
        }
    )
    prev = Solution(status="optimal", engine="cpsat", seed=42, assignments=prev_assignments)
    late_10_guests = [
        {"id": f"G_LATE_{j}", "name": f"L{j}", "householdId": "H_LATE_10", "needs": []}
        for j in range(1, 11)
    ]
    delta = Delta(
        kind="add_household",
        payload={
            "household": {
                "id": "H_LATE_10",
                "name": "Late 10",
                "guestIds": [g["id"] for g in late_10_guests],
                "side": "both",
                "tier": "normal",
            },
            "guests": late_10_guests,
        },
        receivedAt="2026-12-17T20:10:00Z",
    )
    result = repair(problem, prev, delta)
    assert result.status == "PROPOSED"
    assert result.diff.tier == 2
    assert result.diff.moves == 9
    assert result.guestsAffected == 9
    assert result.solution.assignments["H_LATE_10"] == "T10"
    for i in range(1, 10):
        assert result.solution.assignments[f"H_CRIT_{i}"] == f"T{i}"
    assert verify(result.problem, result.solution.assignments) == []


def test_removed_table_with_critical_household_requires_manual_intervention() -> None:
    """A lost table never causes repair to silently relocate a critical household."""
    problem = problem_from_dict(
        {
            "version": 1,
            "seed": 42,
            "hall": {"sources": []},
            "tables": [
                {"id": "T1", "label": "T1", "pos": {"x": 0.0, "y": 0.0}, "capacity": 4},
                {"id": "T2", "label": "T2", "pos": {"x": 5.0, "y": 0.0}, "capacity": 4},
            ],
            "guests": [
                {"id": "G1", "name": "Critical", "householdId": "H1", "needs": []},
                {"id": "G2", "name": "Normal", "householdId": "H2", "needs": []},
            ],
            "households": [
                {
                    "id": "H1",
                    "name": "Critical",
                    "guestIds": ["G1"],
                    "side": "bride",
                    "tier": "critical",
                },
                {
                    "id": "H2",
                    "name": "Normal",
                    "guestIds": ["G2"],
                    "side": "groom",
                    "tier": "normal",
                },
            ],
            "rules": [],
            "options": {"timeLimitSec": 5, "workers": 1},
        }
    )
    prev = Solution(
        status="optimal", engine="cpsat", seed=42, assignments={"H1": "T1", "H2": "T2"}
    )
    result = repair(
        problem,
        prev,
        Delta(kind="remove_table", payload={"tableId": "T1"}, receivedAt="2026-12-17T20:30:00Z"),
    )
    assert result.status == "INFEASIBLE"
    assert result.updatedAssignments == {}
    assert result.solution.diagnostics is not None
    assert "H1" in result.solution.diagnostics.reasons[0]
    assert "manual intervention" in result.solution.diagnostics.reasons[0].lower()


def test_unknown_solver_result_is_not_reported_as_infeasible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A solver error/timeout outcome remains ERROR instead of a business infeasibility."""
    problem = load_problem(FIXTURES_DIR / "tiny_feasible.json")
    prev = solve(problem)
    late = Delta(
        kind="add_household",
        payload={
            "household": {
                "id": "H_TIMEOUT",
                "name": "Late",
                "guestIds": ["G_TIMEOUT"],
                "side": "both",
                "tier": "normal",
            },
            "guests": [
                {"id": "G_TIMEOUT", "name": "Late guest", "householdId": "H_TIMEOUT", "needs": []}
            ],
        },
        receivedAt="2026-12-17T20:35:00Z",
    )
    unresolved = Solution(
        status="error",
        engine="cpsat",
        seed=problem.seed,
        metrics=Metrics(),
        diagnostics=Diagnostics(
            reasons=["CP-SAT did not complete the solve (status: UNKNOWN)."],
            suggestions=["Increase the time limit or retry the solve."],
        ),
    )
    monkeypatch.setattr("seating.cpsat.solve", lambda *args, **kwargs: unresolved)
    result = repair(problem, prev, late)
    assert result.status == "ERROR"
    assert result.solution.status == "error"
    assert "UNKNOWN" in result.summary
