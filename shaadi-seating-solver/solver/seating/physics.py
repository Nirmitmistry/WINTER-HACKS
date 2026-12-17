"""Pure hall physics calculations: draught, heat, warmth, and seat costs."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace

from seating.model import Guest, HallSource, Household, Problem, Table

_DRAUGHT_KINDS = frozenset({"door", "window", "vent"})


def clamp(value: float, low: float, high: float) -> float:
    """Clamp a numeric value into the closed interval [low, high].

    Inputs: value, inclusive lower bound low, inclusive upper bound high.
    Outputs: bounded float value.
    Failure modes: raises ValueError if low > high.
    """
    if low > high:
        raise ValueError(f"Invalid clamp bounds: low={low} > high={high}")
    if value < low:
        return low
    if value > high:
        return high
    return value


def distance_between(table: Table, source: HallSource) -> float:
    """Return Euclidean distance in metres between a table and a hall source.

    Inputs: Table and HallSource instances.
    Outputs: non-negative distance in metres.
    Failure modes: none for finite coordinates.
    """
    return math.hypot(table.pos.x - source.pos.x, table.pos.y - source.pos.y)


def _source_contribution(
    table: Table, sources: Sequence[HallSource], kinds: frozenset[str]
) -> float:
    total = 0.0
    for source in sources:
        if source.kind not in kinds or source.radius <= 0.0:
            continue
        dist = distance_between(table, source)
        falloff = max(0.0, 1.0 - (dist / source.radius))
        total += source.strength * falloff
    return clamp(total, 0.0, 1.0)


def draught(table: Table, sources: Sequence[HallSource]) -> float:
    """Compute draught exposure in [0.0, 1.0] for a table from door/window/vent sources.

    Inputs: Table instance and sequence of HallSource objects.
    Outputs: clamped draught score in [0.0, 1.0].
    Failure modes: sources with radius <= 0 are ignored.
    """
    return _source_contribution(table, sources, _DRAUGHT_KINDS)


def heat(table: Table, sources: Sequence[HallSource]) -> float:
    """Compute heat contribution in [0.0, 1.0] for a table from heater sources.

    Inputs: Table instance and sequence of HallSource objects.
    Outputs: clamped heat score in [0.0, 1.0].
    Failure modes: sources with radius <= 0 are ignored.
    """
    return _source_contribution(table, sources, frozenset({"heater"}))


def warmth(table: Table, sources: Sequence[HallSource]) -> int:
    """Compute integer warmth score in [0, 100], honoring table.warmthOverride.

    Inputs: Table instance and sequence of HallSource objects.
    Outputs: rounded integer warmth in 0..100.
    Failure modes: clamps out-of-range overrides into 0..100.
    """
    if table.warmthOverride is not None:
        return int(clamp(float(table.warmthOverride), 0.0, 100.0))
    table_heat = heat(table, sources)
    table_draught = draught(table, sources)
    raw = 0.5 + (0.6 * table_heat) - (0.6 * table_draught)
    return round(100.0 * clamp(raw, 0.0, 1.0))


def seat_cost(
    household: Household,
    guests_by_id: Mapping[str, Guest],
    wheelchair_seat_cost: int = 2,
) -> int:
    """Compute total seat slots required by a household including wheelchair cost.

    Inputs: Household, mapping of guest IDs to Guest records, and wheelchair slot cost.
    Outputs: positive integer seat cost.
    Failure modes: raises KeyError if any guest ID in household.guestIds is missing,
    or ValueError if wheelchair_seat_cost < 1.
    """
    if wheelchair_seat_cost < 1:
        raise ValueError(f"wheelchair_seat_cost must be >= 1, got {wheelchair_seat_cost}")
    total = 0
    for guest_id in household.guestIds:
        guest = guests_by_id[guest_id]
        if "wheelchair" in guest.needs:
            total += wheelchair_seat_cost
        else:
            total += 1
    return total


def wheelchair_count(household: Household, guests_by_id: Mapping[str, Guest]) -> int:
    """Count guests in a household requiring a wheelchair bay.

    Inputs: Household and mapping of guest IDs to Guest records.
    Outputs: non-negative integer wheelchair guest count.
    Failure modes: raises KeyError if a guest ID is missing from guests_by_id.
    """
    count = 0
    for guest_id in household.guestIds:
        if "wheelchair" in guests_by_id[guest_id].needs:
            count += 1
    return count


def is_draught_sensitive(household: Household, guests_by_id: Mapping[str, Guest]) -> bool:
    """Return True if any guest in the household has the draught_sensitive need.

    Inputs: Household and mapping of guest IDs to Guest records.
    Outputs: boolean draught-sensitivity flag.
    Failure modes: raises KeyError if a guest ID is missing from guests_by_id.
    """
    return any("draught_sensitive" in guests_by_id[gid].needs for gid in household.guestIds)


def is_table_draught_safe(table: Table, draught_threshold: float) -> bool:
    """Return True if table draught is at or below draught_threshold.

    Inputs: Table with computed draught and threshold in [0.0, 1.0].
    Outputs: boolean eligibility for draught-sensitive households.
    Failure modes: raises ValueError if table.draught has not been computed yet.
    """
    if table.draught is None:
        raise ValueError(f"Table {table.id} has no computed draught value")
    return table.draught <= draught_threshold


def apply_table_physics(table: Table, sources: Sequence[HallSource]) -> Table:
    """Return a copy of Table with computed draught and warmth fields populated.

    Inputs: Table instance and hall sources.
    Outputs: updated Table copy.
    Failure modes: none for valid table and sources.
    """
    return replace(
        table,
        draught=draught(table, sources),
        warmth=warmth(table, sources),
    )


def apply_hall_physics(problem: Problem) -> Problem:
    """Return a copy of Problem with table physics and household sizes/seatCosts computed.

    Inputs: Problem instance.
    Outputs: normalized Problem copy.
    Failure modes: raises KeyError if household.guestIds references an unknown guest when
    problem.guests is populated.
    """
    guests_by_id = {guest.id: guest for guest in problem.guests}
    updated_tables = [apply_table_physics(table, problem.hall.sources) for table in problem.tables]

    updated_households: list[Household] = []
    for household in problem.households:
        if guests_by_id:
            computed_size = len(household.guestIds)
            computed_cost = seat_cost(
                household,
                guests_by_id,
                wheelchair_seat_cost=problem.options.wheelchairSeatCost,
            )
        else:
            computed_size = household.size if household.size > 0 else len(household.guestIds)
            computed_cost = household.seatCost if household.seatCost > 0 else computed_size
        updated_households.append(
            replace(household, size=computed_size, seatCost=computed_cost)
        )

    return replace(problem, tables=updated_tables, households=updated_households)
