"""Independent hard-constraint verifier and blocking-reason explainer."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping

from seating.model import Guest, Household, Problem, Table, Violation

_DRAUGHT_KINDS = frozenset({"door", "window", "vent"})


def _table_draught(table: Table, problem: Problem) -> float:
    if table.draught is not None:
        return table.draught
    total = 0.0
    for source in problem.hall.sources:
        if source.kind not in _DRAUGHT_KINDS or source.radius <= 0.0:
            continue
        dist = math.hypot(table.pos.x - source.pos.x, table.pos.y - source.pos.y)
        falloff = max(0.0, 1.0 - (dist / source.radius))
        total += source.strength * falloff
    if total < 0.0:
        return 0.0
    if total > 1.0:
        return 1.0
    return total


def _household_seat_cost(
    household: Household,
    guests_by_id: Mapping[str, Guest],
    wheelchair_seat_cost: int,
) -> int:
    if not guests_by_id:
        if household.seatCost > 0:
            return household.seatCost
        return len(household.guestIds)
    cost = 0
    for guest_id in household.guestIds:
        guest = guests_by_id.get(guest_id)
        if guest is not None and "wheelchair" in guest.needs:
            cost += wheelchair_seat_cost
        else:
            cost += 1
    return cost


def _household_wheelchair_count(
    household: Household,
    guests_by_id: Mapping[str, Guest],
) -> int:
    count = 0
    for guest_id in household.guestIds:
        guest = guests_by_id.get(guest_id)
        if guest is not None and "wheelchair" in guest.needs:
            count += 1
    return count


def _household_is_draught_sensitive(
    household: Household,
    guests_by_id: Mapping[str, Guest],
) -> bool:
    for guest_id in household.guestIds:
        guest = guests_by_id.get(guest_id)
        if guest is not None and "draught_sensitive" in guest.needs:
            return True
    return False


def _table_distance(table_a: Table, table_b: Table) -> float:
    return math.hypot(table_a.pos.x - table_b.pos.x, table_a.pos.y - table_b.pos.y)


def _check_assignments_and_tables(
    problem: Problem,
    assignments: Mapping[str, str],
    tables_by_id: Mapping[str, Table],
    households_by_id: Mapping[str, Household],
    violations: list[Violation],
) -> None:
    for household in problem.households:
        if household.id not in assignments:
            violations.append(
                Violation(
                    code="unassigned_household",
                    message=f"Household {household.id} is not assigned to any table.",
                    householdIds=[household.id],
                )
            )

    for household_id, table_id in assignments.items():
        if household_id not in households_by_id:
            violations.append(
                Violation(
                    code="unknown_household",
                    message=f"Assignment references unknown household {household_id}.",
                    householdIds=[household_id],
                    tableIds=[table_id],
                )
            )
            continue
        table = tables_by_id.get(table_id)
        if table is None:
            violations.append(
                Violation(
                    code="unknown_table",
                    message=f"Household {household_id} assigned to unknown table {table_id}.",
                    householdIds=[household_id],
                    tableIds=[table_id],
                )
            )
        elif table.reserved:
            violations.append(
                Violation(
                    code="reserved_table",
                    message=f"Household {household_id} assigned to reserved table {table_id}.",
                    householdIds=[household_id],
                    tableIds=[table_id],
                )
            )


def _check_table_loads_and_needs(
    problem: Problem,
    assignments: Mapping[str, str],
    tables_by_id: Mapping[str, Table],
    households_by_id: Mapping[str, Household],
    guests_by_id: Mapping[str, Guest],
    violations: list[Violation],
) -> None:
    households_at_table: dict[str, list[Household]] = defaultdict(list)
    for household_id, table_id in assignments.items():
        household = households_by_id.get(household_id)
        table = tables_by_id.get(table_id)
        if household is None or table is None:
            continue
        households_at_table[table_id].append(household)

        if household.pinnedTableId is not None and table_id != household.pinnedTableId:
            violations.append(
                Violation(
                    code="pinned_moved",
                    message=(
                        f"Pinned household {household.id} moved from "
                        f"{household.pinnedTableId} to {table_id}."
                    ),
                    householdIds=[household.id],
                    tableIds=[table_id, household.pinnedTableId],
                )
            )

        if _household_is_draught_sensitive(household, guests_by_id):
            table_draught = _table_draught(table, problem)
            if table_draught > problem.options.draughtThreshold:
                violations.append(
                    Violation(
                        code="draught_violation",
                        message=(
                            f"Draught-sensitive household {household.id} placed at {table.id} "
                            f"(draught {table_draught:.2f} > "
                            f"{problem.options.draughtThreshold:.2f})."
                        ),
                        householdIds=[household.id],
                        tableIds=[table.id],
                    )
                )

        wc_count = _household_wheelchair_count(household, guests_by_id)
        if wc_count > 0 and not table.accessible:
            violations.append(
                Violation(
                    code="wheelchair_inaccessible",
                    message=(
                        f"Household {household.id} needs wheelchair access, "
                        f"but table {table.id} is not accessible."
                    ),
                    householdIds=[household.id],
                    tableIds=[table.id],
                )
            )

    for table_id, seated in households_at_table.items():
        table = tables_by_id[table_id]
        total_cost = sum(
            _household_seat_cost(h, guests_by_id, problem.options.wheelchairSeatCost)
            for h in seated
        )
        if total_cost > table.capacity:
            violations.append(
                Violation(
                    code="capacity_exceeded",
                    message=(
                        f"Table {table.id} seat load ({total_cost}) exceeds "
                        f"capacity ({table.capacity})."
                    ),
                    householdIds=[h.id for h in seated],
                    tableIds=[table.id],
                )
            )

        wc_households = [h for h in seated if _household_wheelchair_count(h, guests_by_id) > 0]
        total_wc = sum(_household_wheelchair_count(h, guests_by_id) for h in wc_households)
        if total_wc > table.wheelchairBays:
            violations.append(
                Violation(
                    code="wheelchair_bays_exceeded",
                    message=(
                        f"Table {table.id} wheelchair count ({total_wc}) exceeds "
                        f"bays ({table.wheelchairBays})."
                    ),
                    householdIds=[h.id for h in wc_households],
                    tableIds=[table.id],
                )
            )


def _check_rules(
    problem: Problem,
    assignments: Mapping[str, str],
    tables_by_id: Mapping[str, Table],
    guests_by_id: Mapping[str, Guest],
    violations: list[Violation],
) -> None:
    for rule in problem.rules:
        if rule.kind == "separate" and rule.a is not None and rule.b is not None:
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guest_a is None or guest_b is None:
                continue
            h_a, h_b = guest_a.householdId, guest_b.householdId
            t_a_id, t_b_id = assignments.get(h_a), assignments.get(h_b)
            if t_a_id is None or t_b_id is None:
                continue
            if t_a_id == t_b_id:
                violations.append(
                    Violation(
                        code="separate_same_table",
                        message=f"Separated households {h_a} and {h_b} share table {t_a_id}.",
                        householdIds=[h_a, h_b],
                        tableIds=[t_a_id],
                        ruleId=rule.id,
                    )
                )
            elif rule.minDistance is not None and rule.minDistance > 0:
                table_a = tables_by_id.get(t_a_id)
                table_b = tables_by_id.get(t_b_id)
                if table_a is not None and table_b is not None:
                    dist = _table_distance(table_a, table_b)
                    if dist < rule.minDistance:
                        violations.append(
                            Violation(
                                code="separate_too_close",
                                message=(
                                    f"Separated households {h_a} and {h_b} are {dist:.2f} m apart "
                                    f"(< {rule.minDistance:.2f} m)."
                                ),
                                householdIds=[h_a, h_b],
                                tableIds=[t_a_id, t_b_id],
                                ruleId=rule.id,
                            )
                        )

        elif rule.kind == "together" and rule.a is not None and rule.b is not None:
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guest_a is None or guest_b is None:
                continue
            h_a, h_b = guest_a.householdId, guest_b.householdId
            t_a_id, t_b_id = assignments.get(h_a), assignments.get(h_b)
            if t_a_id is not None and t_b_id is not None and t_a_id != t_b_id:
                violations.append(
                    Violation(
                        code="together_split",
                        message=(
                            f"Together-rule households {h_a} and {h_b} "
                            f"are on {t_a_id} and {t_b_id}."
                        ),
                        householdIds=[h_a, h_b],
                        tableIds=[t_a_id, t_b_id],
                        ruleId=rule.id,
                    )
                )

        elif rule.kind == "avoid_table" and rule.subject is not None and rule.tableId is not None:
            guest = guests_by_id.get(rule.subject)
            if guest is None:
                continue
            h_id = guest.householdId
            if assignments.get(h_id) == rule.tableId:
                violations.append(
                    Violation(
                        code="avoid_table_violated",
                        message=f"Household {h_id} must avoid table {rule.tableId}.",
                        householdIds=[h_id],
                        tableIds=[rule.tableId],
                        ruleId=rule.id,
                    )
                )


def verify(problem: Problem, assignments: Mapping[str, str]) -> list[Violation]:
    """Verify every hard seating constraint independently of any solver module.

    Inputs: Problem definition and mapping of householdId -> tableId.
    Outputs: list of Violation objects (empty when the plan is valid).
    Failure modes: returns violations cleanly rather than raising on bad assignments.
    """
    tables_by_id = {table.id: table for table in problem.tables}
    households_by_id = {household.id: household for household in problem.households}
    guests_by_id = {guest.id: guest for guest in problem.guests}

    violations: list[Violation] = []
    _check_assignments_and_tables(
        problem, assignments, tables_by_id, households_by_id, violations
    )
    _check_table_loads_and_needs(
        problem, assignments, tables_by_id, households_by_id, guests_by_id, violations
    )
    _check_rules(problem, assignments, tables_by_id, guests_by_id, violations)
    return violations


def why_not(
    problem: Problem,
    assignments: Mapping[str, str],
    household: str,
    table: str,
) -> str | None:
    """Return the first hard-rule blocking reason for placing a household at a table.

    Inputs: Problem, current assignments mapping, target household ID, and candidate table ID.
    Outputs: human-readable blocking reason string, or None if placing household there is valid.
    Failure modes: returns descriptive string if household or table ID does not exist.
    """
    tables_by_id = {t.id: t for t in problem.tables}
    households_by_id = {h.id: h for h in problem.households}
    guests_by_id = {g.id: g for g in problem.guests}

    target_household = households_by_id.get(household)
    if target_household is None:
        return "unknown household"
    target_table = tables_by_id.get(table)
    if target_table is None:
        return "unknown table"
    if target_table.reserved:
        return "reserved table"

    if target_household.pinnedTableId is not None and target_household.pinnedTableId != table:
        return "pinned"

    for rule in problem.rules:
        if rule.kind == "avoid_table" and rule.subject is not None and rule.tableId == table:
            subject_guest = guests_by_id.get(rule.subject)
            if subject_guest is not None and subject_guest.householdId == household:
                return "avoid_table"

    if (
        _household_is_draught_sensitive(target_household, guests_by_id)
        and _table_draught(target_table, problem) > problem.options.draughtThreshold
    ):
        return "draught"

    wc_needed = _household_wheelchair_count(target_household, guests_by_id)
    if wc_needed > 0:
        if not target_table.accessible:
            return "accessibility"
        wc_used_else = 0
        for other_id, assigned_table_id in assignments.items():
            if other_id == household or assigned_table_id != table:
                continue
            other_h = households_by_id.get(other_id)
            if other_h is not None:
                wc_used_else += _household_wheelchair_count(other_h, guests_by_id)
        if wc_used_else + wc_needed > target_table.wheelchairBays:
            return "wheelchair bays"

    for rule in problem.rules:
        if rule.kind == "separate" and rule.a is not None and rule.b is not None:
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guest_a is None or guest_b is None:
                continue
            h_a, h_b = guest_a.householdId, guest_b.householdId
            other_h_id: str | None = None
            if h_a == household:
                other_h_id = h_b
            elif h_b == household:
                other_h_id = h_a
            if other_h_id is not None:
                other_table_id = assignments.get(other_h_id)
                if other_table_id == table:
                    return f"separation from {other_h_id}"
                if (
                    rule.minDistance is not None
                    and rule.minDistance > 0
                    and other_table_id is not None
                ):
                    other_table = tables_by_id.get(other_table_id)
                    if (
                        other_table is not None
                        and _table_distance(target_table, other_table) < rule.minDistance
                    ):
                        return f"separation from {other_h_id}"

        elif rule.kind == "together" and rule.a is not None and rule.b is not None:
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guest_a is None or guest_b is None:
                continue
            h_a, h_b = guest_a.householdId, guest_b.householdId
            partner_id: str | None = None
            if h_a == household:
                partner_id = h_b
            elif h_b == household:
                partner_id = h_a
            if partner_id is not None:
                partner_table = assignments.get(partner_id)
                if partner_table is not None and partner_table != table:
                    return f"together with {partner_id}"

    load_without_target = 0
    for other_id, assigned_table_id in assignments.items():
        if other_id == household or assigned_table_id != table:
            continue
        other_h = households_by_id.get(other_id)
        if other_h is not None:
            load_without_target += _household_seat_cost(
                other_h, guests_by_id, problem.options.wheelchairSeatCost
            )
    target_cost = _household_seat_cost(
        target_household, guests_by_id, problem.options.wheelchairSeatCost
    )
    if load_without_target + target_cost > target_table.capacity:
        return "capacity"

    return None
