"""Placement explainability and relaxation-based infeasibility diagnosis."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

from seating.model import (
    BlockedTableReason,
    Diagnostics,
    Guest,
    Household,
    HouseholdExplanation,
    Options,
    Problem,
    Solution,
    Table,
)
from seating.physics import (
    apply_hall_physics,
    is_draught_sensitive,
    is_table_draught_safe,
    seat_cost,
    wheelchair_count,
)
from seating.verify import why_not


def _ensure_normalized(problem: Problem) -> Problem:
    return apply_hall_physics(problem)


def _eligible_tables_for_household(
    problem: Problem,
    household: Household,
    active_tables: Sequence[Table],
    guests_by_id: Mapping[str, Guest],
) -> list[Table]:
    avoided: set[str] = set()
    for rule in problem.rules:
        if rule.kind == "avoid_table" and rule.subject is not None and rule.tableId is not None:
            guest = guests_by_id.get(rule.subject)
            if guest is not None and guest.householdId == household.id:
                avoided.add(rule.tableId)

    cost = (
        household.seatCost
        if household.seatCost > 0
        else seat_cost(household, guests_by_id, problem.options.wheelchairSeatCost)
    )
    wc_needed = wheelchair_count(household, guests_by_id)
    draught_sensitive = is_draught_sensitive(household, guests_by_id)

    eligible: list[Table] = []
    for table in active_tables:
        if household.pinnedTableId is not None and table.id != household.pinnedTableId:
            continue
        if table.id in avoided or table.capacity < cost:
            continue
        if draught_sensitive and not is_table_draught_safe(table, problem.options.draughtThreshold):
            continue
        if wc_needed > 0 and (not table.accessible or table.wheelchairBays < wc_needed):
            continue
        eligible.append(table)
    return eligible


def explain_household(
    problem: Problem,
    assignments: Mapping[str, str],
    household_id: str,
) -> HouseholdExplanation:
    """Build placement explanation for a single assigned household without changing assignments.

    Inputs: Problem, assignments mapping (householdId -> tableId), and target household_id.
    Outputs: HouseholdExplanation with assigned table, warmthRank among warmer eligible tables
    with current capacity, and up to 3 blocked warmer whyNotBetter rows.
    Failure modes: raises KeyError if household_id is unassigned or unknown.
    """
    normalized = _ensure_normalized(problem)
    tables_by_id = {t.id: t for t in normalized.tables}
    households_by_id = {h.id: h for h in normalized.households}
    guests_by_id = {g.id: g for g in normalized.guests}

    household = households_by_id[household_id]
    assigned_table_id = assignments[household_id]
    assigned_table = tables_by_id[assigned_table_id]
    assigned_warmth = assigned_table.warmth if assigned_table.warmth is not None else 50

    active_tables = [t for t in normalized.tables if not t.reserved]
    eligible = _eligible_tables_for_household(normalized, household, active_tables, guests_by_id)
    warmer_available_count = sum(
        1
        for table in eligible
        if (table.warmth if table.warmth is not None else 50) > assigned_warmth
        and why_not(normalized, assignments, household_id, table.id) is None
    )
    warmth_rank = 1 + warmer_available_count

    warmer_candidates = sorted(
        (t for t in active_tables if (t.warmth if t.warmth is not None else 50) > assigned_warmth),
        key=lambda t: (-(t.warmth if t.warmth is not None else 50), t.id),
    )
    blocked: list[BlockedTableReason] = []
    for candidate in warmer_candidates:
        reason = why_not(normalized, assignments, household_id, candidate.id)
        if reason is not None:
            blocked.append(BlockedTableReason(table=candidate.id, blockedBy=reason))
        if len(blocked) >= 3:
            break

    return HouseholdExplanation(
        table=assigned_table_id,
        warmthRank=warmth_rank,
        whyNotBetter=blocked,
    )


def explain_plan(
    problem: Problem,
    solution: Solution,
) -> dict[str, HouseholdExplanation]:
    """Generate placement explanations for every assigned household in a Solution.

    Inputs: Problem and Solution instances.
    Outputs: mapping of householdId -> HouseholdExplanation.
    Failure modes: skips households missing from solution.assignments.
    """
    normalized = _ensure_normalized(problem)
    explanations: dict[str, HouseholdExplanation] = {}
    for household in normalized.households:
        if household.id in solution.assignments:
            explanations[household.id] = explain_household(
                normalized, solution.assignments, household.id
            )
    return explanations


def _probe_feasible(problem: Problem) -> bool | None:
    """Probe one relaxed problem, returning None if the solver could not decide.

    Inputs: candidate Problem with one constraint group relaxed.
    Outputs: True if feasible, False if proven infeasible, None for timeout or solver error.
    Failure modes: CP-SAT import errors propagate; unresolved solver outcomes return None.
    """
    from seating.cpsat import solve

    probe_options = replace(
        problem.options,
        timeLimitSec=min(problem.options.timeLimitSec, 1.5),
        workers=1,
    )
    result = solve(replace(problem, options=probe_options))
    if result.status in ("optimal", "feasible"):
        return True
    if result.status == "infeasible":
        return False
    return None


def diagnose(problem: Problem) -> Diagnostics:
    """Identify blocking constraint groups by testing single-group relaxations.

    Inputs: infeasible Problem instance.
    Outputs: Diagnostics listing relaxedGroups, concrete reasons, and planner suggestions.
    Failure modes: falls back to a multi-constraint message if no single relaxation succeeds.
    """
    normalized = _ensure_normalized(problem)
    guests_by_id = {g.id: g for g in normalized.guests}
    active_tables = [t for t in normalized.tables if not t.reserved]

    relaxed_groups: list[str] = []
    reasons: list[str] = []
    suggestions: list[str] = []
    probe_incomplete = False

    def restores_feasibility(candidate: Problem) -> bool:
        """Record inconclusive probes without treating them as infeasibility."""
        nonlocal probe_incomplete
        result = _probe_feasible(candidate)
        if result is None:
            probe_incomplete = True
        return result is True

    # 1. Wheelchair accessibility relaxation
    wc_households = [
        h for h in normalized.households if wheelchair_count(h, guests_by_id) > 0
    ]
    if wc_households:
        wc_tables = [
            replace(
                t,
                accessible=True,
                wheelchairBays=max(
                    t.wheelchairBays,
                    t.capacity // max(1, normalized.options.wheelchairSeatCost),
                ),
            )
            if not t.reserved
            else t
            for t in normalized.tables
        ]
        if restores_feasibility(replace(normalized, tables=wc_tables)):
            relaxed_groups.append("wheelchair")
            reasons.append(
                f"{len(wc_households)} wheelchair household(s) could not fit into "
                "accessible bays."
            )
            suggestions.append("Add 1 accessible table or increase wheelchair bays.")

    # 2. Draught threshold relaxation
    draught_households = [
        h for h in normalized.households if is_draught_sensitive(h, guests_by_id)
    ]
    if draught_households:
        relaxed_draught = replace(
            normalized,
            options=Options(
                timeLimitSec=normalized.options.timeLimitSec,
                workers=1,
                variants=normalized.options.variants,
                draughtThreshold=1.0,
                wheelchairSeatCost=normalized.options.wheelchairSeatCost,
            ),
        )
        if restores_feasibility(relaxed_draught):
            relaxed_groups.append("draught")
            reasons.append(
                f"Draught-sensitive household(s) {', '.join(h.id for h in draught_households[:3])} "
                "lack enough draught-safe seats."
            )
            suggestions.append(
                f"Raise draughtThreshold above {normalized.options.draughtThreshold:.2f} "
                "or move a heater closer to draughty tables."
            )

    # 3. Separation rules relaxation
    sep_rules = [r for r in normalized.rules if r.kind == "separate"]
    if sep_rules:
        no_sep = [r for r in normalized.rules if r.kind != "separate"]
        if restores_feasibility(replace(normalized, rules=no_sep)):
            relaxed_groups.append("separation")
            reasons.append(
                f"Separation rule(s) {', '.join(r.id for r in sep_rules[:3])} "
                "block feasible seating."
            )
            suggestions.append(
                "Relax separation minDistance or reassign one separated household."
            )

    # 4. Together rules relaxation
    tog_rules = [r for r in normalized.rules if r.kind == "together"]
    if tog_rules:
        no_tog = [r for r in normalized.rules if r.kind != "together"]
        if restores_feasibility(replace(normalized, rules=no_tog)):
            relaxed_groups.append("together")
            reasons.append(
                f"Together rule(s) {', '.join(r.id for r in tog_rules[:3])} over-constrain tables."
            )
            suggestions.append(
                "Relax together-table rules so households can sit at adjacent tables."
            )

    # 5. Avoid-table rules relaxation
    avoid_rules = [r for r in normalized.rules if r.kind == "avoid_table"]
    if avoid_rules:
        no_avoid = [r for r in normalized.rules if r.kind != "avoid_table"]
        if restores_feasibility(replace(normalized, rules=no_avoid)):
            relaxed_groups.append("avoid_table")
            reasons.append("One or more avoid_table rules prevent a valid assignment.")
            suggestions.append("Remove an avoid_table constraint on a constrained household.")

    # 6. Pinned tables relaxation
    pinned_households = [h for h in normalized.households if h.pinnedTableId is not None]
    if pinned_households:
        unpinned = [replace(h, pinnedTableId=None) for h in normalized.households]
        if restores_feasibility(replace(normalized, households=unpinned)):
            relaxed_groups.append("pins")
            reasons.append(
                f"Pinned household(s) {', '.join(h.id for h in pinned_households[:3])} "
                "conflict with updated constraints."
            )
            suggestions.append("Unpin one or more locked households to allow local movement.")

    # 7. Capacity relaxation
    max_table_cap = max((t.capacity for t in active_tables), default=0)
    oversized = [h for h in normalized.households if h.seatCost > max_table_cap]
    total_cost = sum(
        h.seatCost
        if h.seatCost > 0
        else seat_cost(h, guests_by_id, normalized.options.wheelchairSeatCost)
        for h in normalized.households
    )
    total_cap = sum(t.capacity for t in active_tables)
    max_h_cost = max((h.seatCost for h in normalized.households), default=0)
    boost = max(10, total_cost - total_cap + 10, max_h_cost)
    cap_tables = [
        replace(t, capacity=t.capacity + boost) if not t.reserved else t
        for t in normalized.tables
    ]
    if restores_feasibility(replace(normalized, tables=cap_tables)):
        relaxed_groups.append("capacity")
        if oversized:
            big = oversized[0]
            reasons.append(
                f"Household {big.id} (seat cost {big.seatCost}) exceeds max table capacity "
                f"({max_table_cap})."
            )
            suggestions.append(
                f"Split household {big.id} across adjacent tables or increase table capacity."
            )
        else:
            deficit = max(1, total_cost - total_cap)
            reasons.append("Hall table capacities are too tight to pack all households.")
            suggestions.append(f"Add at least {deficit} extra seat(s) or an additional table.")

    if not relaxed_groups:
        if probe_incomplete:
            relaxed_groups.append("unknown")
            reasons.append(
                "Diagnosis is incomplete because one or more solver probes timed out or failed."
            )
            suggestions.append(
                "Retry diagnosis with a longer time limit before changing constraints."
            )
        else:
            relaxed_groups.append("multiple")
            reasons.append(
                "No single tested relaxation restored feasibility; multiple constraints or "
                "an untested interaction may be involved."
            )
            suggestions.append(
                "Review capacity, accessibility, draught, separation, and pins together; "
                "test planner-approved combinations one at a time."
            )
    elif probe_incomplete:
        reasons.append(
            "Some relaxation probes timed out or failed; additional causes may be present."
        )
        suggestions.append(
            "Retry diagnosis with a longer time limit to check remaining constraint groups."
        )

    return Diagnostics(
        reasons=reasons,
        suggestions=suggestions,
        relaxedGroups=relaxed_groups,
    )


def attach_explanations(problem: Problem, solution: Solution) -> Solution:
    """Return a copy of Solution populated with explanations or infeasibility diagnostics.

    Inputs: Problem and Solution instances.
    Outputs: enriched Solution copy (assignments are never modified).
    Failure modes: none for valid solutions.
    """
    if solution.status in ("optimal", "feasible"):
        return replace(solution, explanations=explain_plan(problem, solution))
    if solution.status == "infeasible":
        return replace(solution, diagnostics=diagnose(problem))
    return solution
