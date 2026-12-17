"""Domain dataclasses and type aliases matching docs/DATA_MODEL.md."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

SourceKind = Literal["door", "window", "vent", "heater"]
Need = Literal["draught_sensitive", "wheelchair", "infant", "child", "vip", "medical"]
Tier = Literal["critical", "high", "normal"]
Side = Literal["bride", "groom", "both"]
RuleKind = Literal["separate", "together", "near", "avoid_table"]
Variant = Literal["balanced", "warmth_first", "affinity_first"]
SolutionStatus = Literal["optimal", "feasible", "infeasible", "error"]
EngineKind = Literal["cpsat", "heuristic"]
DeltaKind = Literal["add_household", "resize", "cancel", "add_rule", "remove_table"]

JsonPrimitive = str | int | float | bool | None
JsonValue = JsonPrimitive | list["JsonValue"] | dict[str, "JsonValue"]


@dataclass(frozen=True)
class Point:
    """2D coordinate in metres from the hall's top-left origin."""

    x: float
    y: float


@dataclass(frozen=True)
class HallSource:
    """Heat or draught source placed inside the hall."""

    id: str
    kind: SourceKind
    pos: Point
    strength: float
    radius: float


@dataclass(frozen=True)
class Hall:
    """Hall layout containing environmental heat and draught sources."""

    sources: list[HallSource] = field(default_factory=list)


@dataclass(frozen=True)
class Table:
    """Round banquet table with capacity, accessibility, and thermal state."""

    id: str
    label: str
    pos: Point
    capacity: int = 10
    wheelchairBays: int = 0
    accessible: bool = False
    warmthOverride: int | None = None
    reserved: bool = False
    warmth: int | None = None
    draught: float | None = None


@dataclass(frozen=True)
class Guest:
    """Individual wedding guest belonging to a household."""

    id: str
    name: str
    householdId: str
    age: int | None = None
    needs: list[Need] = field(default_factory=list)


@dataclass(frozen=True)
class Household:
    """Atomic seating group of guests."""

    id: str
    name: str
    guestIds: list[str]
    side: Side
    tier: Tier
    pinnedTableId: str | None = None
    splittable: bool = False
    size: int = 0
    seatCost: int = 0


@dataclass(frozen=True)
class Rule:
    """Seating rule referencing guest IDs and optional table or distance parameters."""

    id: str
    kind: RuleKind
    a: str | None = None
    b: str | None = None
    minDistance: float | None = None
    weight: int | None = None
    subject: str | None = None
    tableId: str | None = None


@dataclass(frozen=True)
class Weights:
    """Integer objective weights for warmth, fairness, affinity, slack, and moves."""

    tier: dict[Tier, int] = field(
        default_factory=lambda: {"critical": 3, "high": 2, "normal": 1}
    )
    fairNormal: int = 50
    fairCritical: int = 200
    affinity: int = 10
    slack: int = 5
    move: int = 100


@dataclass(frozen=True)
class Options:
    """Solver execution parameters and problem thresholds."""

    timeLimitSec: float = 20.0
    workers: int = 2
    variants: list[Variant] = field(
        default_factory=lambda: ["balanced", "warmth_first", "affinity_first"]
    )
    draughtThreshold: float = 0.30
    wheelchairSeatCost: int = 2


@dataclass(frozen=True)
class Problem:
    """Complete seating problem contract passed to validation, solvers, and verifier."""

    version: int = 1
    seed: int = 42
    hall: Hall = field(default_factory=Hall)
    tables: list[Table] = field(default_factory=list)
    households: list[Household] = field(default_factory=list)
    guests: list[Guest] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    weights: Weights = field(default_factory=Weights)
    options: Options = field(default_factory=Options)


@dataclass(frozen=True)
class Metrics:
    """Aggregate quality and performance metrics for a seating plan."""

    violations: int = 0
    avgWarmth: float = 0.0
    minWarmthNormal: int = 0
    minWarmthCritical: int = 0
    freeSeats: int = 0
    tablesWithSlack: int = 0
    solveMs: int = 0


@dataclass(frozen=True)
class BlockedTableReason:
    """Explains why a warmer candidate table was not chosen for a household."""

    table: str
    blockedBy: str


@dataclass(frozen=True)
class HouseholdExplanation:
    """Placement explanation for one household."""

    table: str
    warmthRank: int
    whyNotBetter: list[BlockedTableReason] = field(default_factory=list)


@dataclass(frozen=True)
class Diagnostics:
    """Actionable relaxation diagnosis when a problem is infeasible."""

    reasons: list[str] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    relaxedGroups: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Solution:
    """Solver output contract matching docs/DATA_MODEL.md."""

    status: SolutionStatus
    engine: EngineKind
    seed: int
    assignments: dict[str, str] = field(default_factory=dict)
    metrics: Metrics = field(default_factory=Metrics)
    explanations: dict[str, HouseholdExplanation] = field(default_factory=dict)
    diagnostics: Diagnostics | None = None


@dataclass(frozen=True)
class Delta:
    """Late RSVP or hall change event applied to an existing plan."""

    kind: DeltaKind
    payload: dict[str, JsonValue]
    receivedAt: str


@dataclass(frozen=True)
class MovedHousehold:
    """Record of one household moved during incremental repair."""

    householdId: str
    fromTable: str
    toTable: str
    reason: str


@dataclass(frozen=True)
class Diff:
    """Summary of changes produced by incremental repair."""

    moved: list[MovedHousehold] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    metricsDelta: dict[str, float] = field(default_factory=dict)
    moves: int = 0
    tier: int = 0


@dataclass(frozen=True)
class Violation:
    """Hard constraint violation reported by the independent verifier."""

    code: str
    message: str
    householdIds: list[str] = field(default_factory=list)
    tableIds: list[str] = field(default_factory=list)
    ruleId: str | None = None
