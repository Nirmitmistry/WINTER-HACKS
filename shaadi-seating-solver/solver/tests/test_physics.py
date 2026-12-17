"""Unit tests for physics calculations (draught, heat, warmth, seatCost)."""

import math

import pytest

from seating.model import Guest, HallSource, Household, Point, Table
from seating.physics import (
    draught,
    heat,
    is_draught_sensitive,
    is_table_draught_safe,
    seat_cost,
    warmth,
    wheelchair_count,
)


def test_draught_and_heat_linear_falloff_and_clamping() -> None:
    """Verify draught and heat compute linear falloff and clamp to [0, 1]."""
    table = Table(id="T1", label="T1", pos=Point(x=2.0, y=0.0), capacity=10)
    sources = [
        HallSource(id="S1", kind="door", pos=Point(x=0.0, y=0.0), strength=0.8, radius=4.0),
        HallSource(id="S2", kind="window", pos=Point(x=10.0, y=0.0), strength=0.5, radius=3.0),
        HallSource(id="S3", kind="heater", pos=Point(x=2.0, y=1.0), strength=0.9, radius=5.0),
    ]
    # Distance to S1 is 2.0 / 4.0 = 0.5 -> 0.8 * (1 - 0.5) = 0.4. S2 is out of radius (dist 8 > 3).
    assert draught(table, sources) == pytest.approx(0.4)
    # Distance to S3 is 1.0 / 5.0 = 0.2 -> 0.9 * (1 - 0.2) = 0.72.
    assert heat(table, sources) == pytest.approx(0.72)

    # Multiple overlapping doors clamp draught at 1.0
    extra_door = HallSource(
        id="S4", kind="vent", pos=Point(x=2.0, y=0.0), strength=0.9, radius=2.0
    )
    assert draught(table, [*sources, extra_door]) == pytest.approx(1.0)


def test_warmth_formula_and_override() -> None:
    """Verify warmth matches DATA_MODEL.md formula and respects warmthOverride."""
    table = Table(id="T1", label="T1", pos=Point(x=0.0, y=0.0), capacity=10)
    sources = [
        HallSource(id="H1", kind="heater", pos=Point(x=0.0, y=0.0), strength=0.5, radius=5.0),
        HallSource(id="D1", kind="door", pos=Point(x=3.0, y=4.0), strength=0.5, radius=10.0),
    ]
    # heat = 0.5, dist(T1, D1) = 5.0 => draught = 0.5 * (1 - 0.5) = 0.25
    # warmth = round(100 * clamp(0.5 + 0.6*0.5 - 0.6*0.25, 0, 1)) = round(100 * 0.65) = 65
    assert math.isclose(draught(table, sources), 0.25)
    assert warmth(table, sources) == 65

    overridden = Table(
        id="T2", label="T2", pos=Point(x=0.0, y=0.0), capacity=10, warmthOverride=92
    )
    assert warmth(overridden, sources) == 92


def test_draught_sensitive_and_seat_cost_calculations() -> None:
    """Verify seatCost and draught sensitivity helpers for households."""
    guests = {
        "G1": Guest(id="G1", name="Dadi", householdId="H1", age=78, needs=["draught_sensitive"]),
        "G2": Guest(id="G2", name="Dada", householdId="H1", age=80, needs=["wheelchair"]),
        "G3": Guest(id="G3", name="Kiran", householdId="H1", age=45, needs=[]),
    }
    household = Household(
        id="H1",
        name="Sharma Elders",
        guestIds=["G1", "G2", "G3"],
        side="bride",
        tier="critical",
    )
    assert seat_cost(household, guests, wheelchair_seat_cost=2) == 4
    assert wheelchair_count(household, guests) == 1
    assert is_draught_sensitive(household, guests) is True

    safe_table = Table(id="T1", label="T1", pos=Point(0.0, 0.0), draught=0.30)
    unsafe_table = Table(id="T2", label="T2", pos=Point(5.0, 0.0), draught=0.31)
    assert is_table_draught_safe(safe_table, draught_threshold=0.30) is True
    assert is_table_draught_safe(unsafe_table, draught_threshold=0.30) is False
