"""JSON serialization, parsing, and input validation for Shaadi Seating Solver."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from seating.model import (
    BlockedTableReason,
    Delta,
    DeltaKind,
    Diagnostics,
    Diff,
    EngineKind,
    Guest,
    Hall,
    HallSource,
    Household,
    HouseholdExplanation,
    JsonValue,
    Metrics,
    MovedHousehold,
    Need,
    Options,
    Point,
    Problem,
    Rule,
    RuleKind,
    Side,
    Solution,
    SolutionStatus,
    SourceKind,
    Table,
    Tier,
    Variant,
    Weights,
)
from seating.physics import apply_hall_physics, wheelchair_count

_SOURCE_KINDS: frozenset[str] = frozenset({"door", "window", "vent", "heater"})
_NEEDS: frozenset[str] = frozenset(
    {"draught_sensitive", "wheelchair", "infant", "child", "vip", "medical"}
)
_TIERS: frozenset[str] = frozenset({"critical", "high", "normal"})
_SIDES: frozenset[str] = frozenset({"bride", "groom", "both"})
_RULE_KINDS: frozenset[str] = frozenset({"separate", "together", "near", "avoid_table"})
_VARIANTS: frozenset[str] = frozenset({"balanced", "warmth_first", "affinity_first"})
_SOLUTION_STATUSES: frozenset[str] = frozenset({"optimal", "feasible", "infeasible", "error"})
_ENGINE_KINDS: frozenset[str] = frozenset({"cpsat", "heuristic"})
_DELTA_KINDS: frozenset[str] = frozenset(
    {"add_household", "resize", "cancel", "add_rule", "remove_table"}
)


@dataclass(frozen=True)
class ValidationIssue:
    """Structured validation error with optional user resolution actions."""

    code: str
    message: str
    resolutions: list[str] = field(default_factory=list)


class ValidationError(ValueError):
    """Raised when problem or delta input fails structural or rule validation."""

    def __init__(self, issues: list[ValidationIssue]) -> None:
        self.issues = issues
        summary = "; ".join(issue.message for issue in issues)
        super().__init__(summary)


def _single_issue(
    code: str, message: str, resolutions: list[str] | None = None
) -> ValidationError:
    issue = ValidationIssue(code=code, message=message, resolutions=resolutions or [])
    return ValidationError([issue])


def _as_mapping(value: object, context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise _single_issue("invalid_type", f"{context} must be an object")
    return cast(Mapping[str, object], value)


def _as_list(value: object, context: str) -> list[object]:
    if not isinstance(value, list):
        raise _single_issue("invalid_type", f"{context} must be a list")
    return cast(list[object], value)


def _as_str(value: object, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise _single_issue("invalid_type", f"{context} must be a non-empty string")
    return value


def _as_optional_str(value: object, context: str) -> str | None:
    if value is None:
        return None
    return _as_str(value, context)


def _as_int(value: object, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _single_issue("invalid_type", f"{context} must be an integer")
    return value


def _as_optional_int(value: object, context: str) -> int | None:
    if value is None:
        return None
    return _as_int(value, context)


def _as_float(value: object, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _single_issue("invalid_type", f"{context} must be a number")
    return float(value)


def _as_optional_float(value: object, context: str) -> float | None:
    if value is None:
        return None
    return _as_float(value, context)


def _as_bool(value: object, context: str) -> bool:
    if not isinstance(value, bool):
        raise _single_issue("invalid_type", f"{context} must be a boolean")
    return value


def _to_json_value(value: object, context: str) -> JsonValue:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_to_json_value(item, context) for item in value]
    if isinstance(value, Mapping):
        mapping = cast(Mapping[str, object], value)
        return {str(k): _to_json_value(v, f"{context}.{k}") for k, v in mapping.items()}
    raise _single_issue("invalid_type", f"{context} contains non-JSON value")


def _parse_point(raw: object, context: str) -> Point:
    obj = _as_mapping(raw, context)
    return Point(
        x=_as_float(obj.get("x"), f"{context}.x"),
        y=_as_float(obj.get("y"), f"{context}.y"),
    )


def _parse_source(raw: object, index: int) -> HallSource:
    ctx = f"hall.sources[{index}]"
    obj = _as_mapping(raw, ctx)
    kind = _as_str(obj.get("kind"), f"{ctx}.kind")
    if kind not in _SOURCE_KINDS:
        raise _single_issue("invalid_source_kind", f"{ctx}.kind '{kind}' is not valid")
    return HallSource(
        id=_as_str(obj.get("id"), f"{ctx}.id"),
        kind=cast(SourceKind, kind),
        pos=_parse_point(obj.get("pos"), f"{ctx}.pos"),
        strength=_as_float(obj.get("strength"), f"{ctx}.strength"),
        radius=_as_float(obj.get("radius"), f"{ctx}.radius"),
    )


def _parse_table(raw: object, index: int) -> Table:
    ctx = f"tables[{index}]"
    obj = _as_mapping(raw, ctx)
    return Table(
        id=_as_str(obj.get("id"), f"{ctx}.id"),
        label=_as_str(obj.get("label"), f"{ctx}.label"),
        pos=_parse_point(obj.get("pos"), f"{ctx}.pos"),
        capacity=_as_int(obj.get("capacity", 10), f"{ctx}.capacity"),
        wheelchairBays=_as_int(obj.get("wheelchairBays", 0), f"{ctx}.wheelchairBays"),
        accessible=_as_bool(obj.get("accessible", False), f"{ctx}.accessible"),
        warmthOverride=_as_optional_int(obj.get("warmthOverride"), f"{ctx}.warmthOverride"),
        reserved=_as_bool(obj.get("reserved", False), f"{ctx}.reserved"),
        warmth=_as_optional_int(obj.get("warmth"), f"{ctx}.warmth"),
        draught=_as_optional_float(obj.get("draught"), f"{ctx}.draught"),
    )


def _parse_guest(raw: object, index: int) -> Guest:
    ctx = f"guests[{index}]"
    obj = _as_mapping(raw, ctx)
    raw_needs = _as_list(obj.get("needs", []), f"{ctx}.needs")
    needs: list[Need] = []
    for n_idx, item in enumerate(raw_needs):
        need_str = _as_str(item, f"{ctx}.needs[{n_idx}]")
        if need_str not in _NEEDS:
            raise _single_issue("invalid_need", f"{ctx}.needs[{n_idx}] '{need_str}' is invalid")
        needs.append(cast(Need, need_str))
    return Guest(
        id=_as_str(obj.get("id"), f"{ctx}.id"),
        name=_as_str(obj.get("name"), f"{ctx}.name"),
        householdId=_as_str(obj.get("householdId"), f"{ctx}.householdId"),
        age=_as_optional_int(obj.get("age"), f"{ctx}.age"),
        needs=needs,
    )


def _parse_household(raw: object, index: int) -> Household:
    ctx = f"households[{index}]"
    obj = _as_mapping(raw, ctx)
    raw_guest_ids = _as_list(obj.get("guestIds"), f"{ctx}.guestIds")
    guest_ids = [_as_str(gid, f"{ctx}.guestIds[{i}]") for i, gid in enumerate(raw_guest_ids)]
    side = _as_str(obj.get("side"), f"{ctx}.side")
    if side not in _SIDES:
        raise _single_issue("invalid_side", f"{ctx}.side '{side}' is invalid")
    tier = _as_str(obj.get("tier"), f"{ctx}.tier")
    if tier not in _TIERS:
        raise _single_issue("invalid_tier", f"{ctx}.tier '{tier}' is invalid")
    return Household(
        id=_as_str(obj.get("id"), f"{ctx}.id"),
        name=_as_str(obj.get("name"), f"{ctx}.name"),
        guestIds=guest_ids,
        side=cast(Side, side),
        tier=cast(Tier, tier),
        pinnedTableId=_as_optional_str(obj.get("pinnedTableId"), f"{ctx}.pinnedTableId"),
        splittable=_as_bool(obj.get("splittable", False), f"{ctx}.splittable"),
        size=_as_int(obj.get("size", 0), f"{ctx}.size"),
        seatCost=_as_int(obj.get("seatCost", 0), f"{ctx}.seatCost"),
    )


def _parse_rule(raw: object, index: int) -> Rule:
    ctx = f"rules[{index}]"
    obj = _as_mapping(raw, ctx)
    kind = _as_str(obj.get("kind"), f"{ctx}.kind")
    if kind not in _RULE_KINDS:
        raise _single_issue("invalid_rule_kind", f"{ctx}.kind '{kind}' is invalid")
    return Rule(
        id=_as_str(obj.get("id"), f"{ctx}.id"),
        kind=cast(RuleKind, kind),
        a=_as_optional_str(obj.get("a"), f"{ctx}.a"),
        b=_as_optional_str(obj.get("b"), f"{ctx}.b"),
        minDistance=_as_optional_float(obj.get("minDistance"), f"{ctx}.minDistance"),
        weight=_as_optional_int(obj.get("weight"), f"{ctx}.weight"),
        subject=_as_optional_str(obj.get("subject"), f"{ctx}.subject"),
        tableId=_as_optional_str(obj.get("tableId"), f"{ctx}.tableId"),
    )


def _parse_weights(raw: object) -> Weights:
    if raw is None:
        return Weights()
    obj = _as_mapping(raw, "weights")
    defaults = Weights()
    raw_tier = obj.get("tier")
    tier_weights: dict[Tier, int] = dict(defaults.tier)
    if raw_tier is not None:
        tier_map = _as_mapping(raw_tier, "weights.tier")
        for key, value in tier_map.items():
            if key not in _TIERS:
                raise _single_issue("invalid_tier", f"weights.tier key '{key}' is invalid")
            tier_weights[cast(Tier, key)] = _as_int(value, f"weights.tier.{key}")
    return Weights(
        tier=tier_weights,
        fairNormal=_as_int(obj.get("fairNormal", defaults.fairNormal), "weights.fairNormal"),
        fairCritical=_as_int(
            obj.get("fairCritical", defaults.fairCritical), "weights.fairCritical"
        ),
        affinity=_as_int(obj.get("affinity", defaults.affinity), "weights.affinity"),
        slack=_as_int(obj.get("slack", defaults.slack), "weights.slack"),
        move=_as_int(obj.get("move", defaults.move), "weights.move"),
    )


def _parse_options(raw: object) -> Options:
    if raw is None:
        return Options()
    obj = _as_mapping(raw, "options")
    defaults = Options()
    raw_variants = obj.get("variants")
    variants: list[Variant] = list(defaults.variants)
    if raw_variants is not None:
        variants_list = _as_list(raw_variants, "options.variants")
        variants = []
        for idx, item in enumerate(variants_list):
            v_str = _as_str(item, f"options.variants[{idx}]")
            if v_str not in _VARIANTS:
                raise _single_issue("invalid_variant", f"Unknown variant '{v_str}'")
            variants.append(cast(Variant, v_str))
    return Options(
        timeLimitSec=_as_float(
            obj.get("timeLimitSec", defaults.timeLimitSec), "options.timeLimitSec"
        ),
        workers=_as_int(obj.get("workers", defaults.workers), "options.workers"),
        variants=variants,
        draughtThreshold=_as_float(
            obj.get("draughtThreshold", defaults.draughtThreshold), "options.draughtThreshold"
        ),
        wheelchairSeatCost=_as_int(
            obj.get("wheelchairSeatCost", defaults.wheelchairSeatCost),
            "options.wheelchairSeatCost",
        ),
    )


def _check_unique_ids(items: Sequence[str], kind: str, issues: list[ValidationIssue]) -> None:
    seen: set[str] = set()
    for item_id in items:
        if item_id in seen:
            issues.append(
                ValidationIssue(code="duplicate_id", message=f"Duplicate {kind} ID: {item_id}")
            )
        seen.add(item_id)


def _validate_sources_and_tables(
    problem: Problem, issues: list[ValidationIssue]
) -> dict[str, Table]:
    _check_unique_ids([s.id for s in problem.hall.sources], "source", issues)
    for source in problem.hall.sources:
        if not 0.0 <= source.strength <= 1.0:
            issues.append(
                ValidationIssue(
                    code="invalid_source_strength",
                    message=f"Source {source.id} strength must be in [0, 1]",
                )
            )
        if source.radius <= 0.0:
            issues.append(
                ValidationIssue(
                    code="invalid_source_radius",
                    message=f"Source {source.id} radius must be > 0",
                )
            )

    _check_unique_ids([t.id for t in problem.tables], "table", issues)
    tables_by_id: dict[str, Table] = {}
    non_reserved_count = 0
    for table in problem.tables:
        tables_by_id[table.id] = table
        if not table.reserved:
            non_reserved_count += 1
        if table.capacity <= 0:
            issues.append(
                ValidationIssue(
                    code="invalid_table_capacity",
                    message=f"Table {table.id} capacity must be > 0",
                )
            )
        if table.wheelchairBays < 0:
            issues.append(
                ValidationIssue(
                    code="invalid_wheelchair_bays",
                    message=f"Table {table.id} wheelchairBays must be >= 0",
                )
            )
        if table.wheelchairBays > 0 and not table.accessible:
            issues.append(
                ValidationIssue(
                    code="inaccessible_wheelchair_bays",
                    message=f"Table {table.id} has wheelchairBays > 0 but accessible is False",
                )
            )
        if table.wheelchairBays * problem.options.wheelchairSeatCost > table.capacity:
            issues.append(
                ValidationIssue(
                    code="wheelchair_bays_exceed_capacity",
                    message=(
                        f"Table {table.id} wheelchairBays ({table.wheelchairBays}) exceed "
                        f"seat capacity ({table.capacity})"
                    ),
                )
            )
        if table.warmthOverride is not None and not 0 <= table.warmthOverride <= 100:
            issues.append(
                ValidationIssue(
                    code="invalid_warmth_override",
                    message=f"Table {table.id} warmthOverride must be in 0..100",
                )
            )

    if non_reserved_count == 0:
        issues.append(
            ValidationIssue(
                code="no_tables",
                message="Problem must include at least one non-reserved table",
            )
        )
    return tables_by_id


def _validate_households_and_guests(
    problem: Problem,
    tables_by_id: Mapping[str, Table],
    issues: list[ValidationIssue],
) -> tuple[dict[str, Household], dict[str, Guest]]:
    _check_unique_ids([g.id for g in problem.guests], "guest", issues)
    _check_unique_ids([h.id for h in problem.households], "household", issues)

    guests_by_id = {g.id: g for g in problem.guests}
    households_by_id = {h.id: h for h in problem.households}

    for guest in problem.guests:
        if guest.age is not None and guest.age < 0:
            issues.append(
                ValidationIssue(code="invalid_age", message=f"Guest {guest.id} age must be >= 0")
            )
        if guest.householdId not in households_by_id:
            issues.append(
                ValidationIssue(
                    code="unknown_household",
                    message=f"Guest {guest.id} references unknown household {guest.householdId}",
                )
            )
        else:
            household = households_by_id[guest.householdId]
            if guest.id not in household.guestIds:
                issues.append(
                    ValidationIssue(
                        code="household_guest_mismatch",
                        message=(
                            f"Guest {guest.id} lists household {guest.householdId} "
                            "but is missing from household.guestIds"
                        ),
                    )
                )

    for household in problem.households:
        if not household.guestIds:
            issues.append(
                ValidationIssue(
                    code="empty_household",
                    message=f"Household {household.id} must have at least one guest",
                )
            )
        if len(set(household.guestIds)) != len(household.guestIds):
            issues.append(
                ValidationIssue(
                    code="duplicate_guest_in_household",
                    message=f"Household {household.id} contains duplicate guestIds",
                )
            )
        if household.size > 0 and household.size != len(household.guestIds):
            issues.append(
                ValidationIssue(
                    code="household_size_mismatch",
                    message=f"Household {household.id} size does not match guestIds length",
                )
            )
        if guests_by_id:
            for gid in household.guestIds:
                found_guest = guests_by_id.get(gid)
                if found_guest is None:
                    issues.append(
                        ValidationIssue(
                            code="unknown_guest",
                            message=f"Household {household.id} references unknown guest {gid}",
                        )
                    )
                elif found_guest.householdId != household.id:
                    issues.append(
                        ValidationIssue(
                            code="household_guest_mismatch",
                            message=(
                                f"Guest {gid} has householdId={found_guest.householdId}, "
                                f"expected {household.id}"
                            ),
                        )
                    )
        if household.pinnedTableId is not None:
            pinned_table = tables_by_id.get(household.pinnedTableId)
            if pinned_table is None:
                issues.append(
                    ValidationIssue(
                        code="unknown_pinned_table",
                        message=(
                            f"Household {household.id} pinnedTableId "
                            f"{household.pinnedTableId} does not exist"
                        ),
                    )
                )
            elif pinned_table.reserved:
                issues.append(
                    ValidationIssue(
                        code="pinned_to_reserved_table",
                        message=(
                            f"Household {household.id} cannot be pinned to reserved table "
                            f"{pinned_table.id}"
                        ),
                    )
                )
    return households_by_id, guests_by_id


def _validate_rules(
    problem: Problem,
    tables_by_id: Mapping[str, Table],
    households_by_id: Mapping[str, Household],
    guests_by_id: Mapping[str, Guest],
    issues: list[ValidationIssue],
) -> None:
    _check_unique_ids([r.id for r in problem.rules], "rule", issues)

    separate_pairs: set[tuple[str, str]] = set()
    together_pairs: set[tuple[str, str]] = set()

    for rule in problem.rules:
        if rule.kind in ("separate", "together", "near"):
            if rule.a is None or rule.b is None:
                issues.append(
                    ValidationIssue(
                        code="missing_rule_guests",
                        message=f"Rule {rule.id} ({rule.kind}) requires both a and b guest IDs",
                    )
                )
                continue
            if rule.a == rule.b:
                issues.append(
                    ValidationIssue(
                        code="self_rule",
                        message=f"Rule {rule.id} references the same guest {rule.a} twice",
                    )
                )
                continue
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guests_by_id and (guest_a is None or guest_b is None):
                issues.append(
                    ValidationIssue(
                        code="unknown_rule_guest",
                        message=f"Rule {rule.id} references an unknown guest ID",
                    )
                )
                continue
            if guest_a is not None and guest_b is not None:
                if guest_a.householdId == guest_b.householdId:
                    issues.append(
                        ValidationIssue(
                            code="rule_same_household",
                            message=(
                                f"Rule {rule.id} ({rule.kind}) connects guests {rule.a} and "
                                f"{rule.b} in the same household {guest_a.householdId}"
                            ),
                            resolutions=[
                                "Split the household into two households",
                                "Remove this rule",
                                "Confirm seating them together",
                            ],
                        )
                    )
                    continue
                pair = tuple(sorted((guest_a.householdId, guest_b.householdId)))
                ordered_pair = (pair[0], pair[1])
                if rule.kind == "separate":
                    separate_pairs.add(ordered_pair)
                    h_a = households_by_id.get(guest_a.householdId)
                    h_b = households_by_id.get(guest_b.householdId)
                    if (
                        h_a is not None
                        and h_b is not None
                        and h_a.pinnedTableId is not None
                        and h_a.pinnedTableId == h_b.pinnedTableId
                    ):
                        issues.append(
                            ValidationIssue(
                                code="conflicting_pin_and_separate",
                                message=(
                                    f"Rule {rule.id} separates households {h_a.id} and {h_b.id}, "
                                    f"but both are pinned to {h_a.pinnedTableId}"
                                ),
                            )
                        )
                elif rule.kind == "together":
                    together_pairs.add(ordered_pair)
                    h_a = households_by_id.get(guest_a.householdId)
                    h_b = households_by_id.get(guest_b.householdId)
                    if (
                        h_a is not None
                        and h_b is not None
                        and h_a.pinnedTableId is not None
                        and h_b.pinnedTableId is not None
                        and h_a.pinnedTableId != h_b.pinnedTableId
                    ):
                        issues.append(
                            ValidationIssue(
                                code="conflicting_pin_and_together",
                                message=(
                                    f"Rule {rule.id} joins households {h_a.id} and {h_b.id}, "
                                    "but they are pinned to different tables"
                                ),
                            )
                        )

            if rule.kind == "separate" and rule.minDistance is not None and rule.minDistance < 0:
                issues.append(
                    ValidationIssue(
                        code="invalid_min_distance",
                        message=f"Rule {rule.id} minDistance must be >= 0",
                    )
                )
            if rule.kind == "near" and (rule.weight is None or rule.weight <= 0):
                issues.append(
                    ValidationIssue(
                        code="invalid_near_weight",
                        message=f"Rule {rule.id} (near) requires weight > 0",
                    )
                )

        elif rule.kind == "avoid_table":
            if rule.subject is None or rule.tableId is None:
                issues.append(
                    ValidationIssue(
                        code="missing_avoid_table_fields",
                        message=f"Rule {rule.id} (avoid_table) requires subject and tableId",
                    )
                )
                continue
            if rule.tableId not in tables_by_id:
                issues.append(
                    ValidationIssue(
                        code="unknown_rule_table",
                        message=f"Rule {rule.id} references unknown table {rule.tableId}",
                    )
                )
            if guests_by_id:
                guest = guests_by_id.get(rule.subject)
                if guest is None:
                    issues.append(
                        ValidationIssue(
                            code="unknown_rule_guest",
                            message=f"Rule {rule.id} references unknown guest {rule.subject}",
                        )
                    )
                else:
                    household = households_by_id.get(guest.householdId)
                    if household is not None and household.pinnedTableId == rule.tableId:
                        issues.append(
                            ValidationIssue(
                                code="conflicting_pin_and_avoid",
                                message=(
                                    f"Rule {rule.id} avoids table {rule.tableId} for household "
                                    f"{household.id}, which is pinned to that table"
                                ),
                            )
                        )

    for pair in separate_pairs & together_pairs:
        issues.append(
            ValidationIssue(
                code="conflicting_rules",
                message=(
                    f"Conflicting separate and together rules between households "
                    f"{pair[0]} and {pair[1]}"
                ),
            )
        )


def validate_problem(problem: Problem) -> None:
    """Validate structural, consistency, and constraint rules on a Problem.

    Inputs: Problem dataclass instance.
    Outputs: None when valid.
    Failure modes: raises ValidationError containing all detected ValidationIssues.
    """
    issues: list[ValidationIssue] = []
    if problem.version != 1:
        issues.append(ValidationIssue(code="invalid_version", message="version must be 1"))
    if problem.options.timeLimitSec <= 0:
        issues.append(
            ValidationIssue(code="invalid_time_limit", message="options.timeLimitSec must be > 0")
        )
    if problem.options.workers < 1:
        issues.append(
            ValidationIssue(code="invalid_workers", message="options.workers must be >= 1")
        )
    if not 0.0 <= problem.options.draughtThreshold <= 1.0:
        issues.append(
            ValidationIssue(
                code="invalid_draught_threshold",
                message="options.draughtThreshold must be in [0, 1]",
            )
        )
    if problem.options.wheelchairSeatCost < 1:
        issues.append(
            ValidationIssue(
                code="invalid_wheelchair_cost",
                message="options.wheelchairSeatCost must be >= 1",
            )
        )

    tables_by_id = _validate_sources_and_tables(problem, issues)
    households_by_id, guests_by_id = _validate_households_and_guests(
        problem, tables_by_id, issues
    )
    _validate_rules(problem, tables_by_id, households_by_id, guests_by_id, issues)

    if issues:
        raise ValidationError(issues)


def assess_capacity_and_accessibility(problem: Problem) -> list[str]:
    """Check non-fatal capacity slack and wheelchair accessibility warnings.

    Inputs: normalized Problem instance.
    Outputs: list of human-readable warning messages (empty if all checks pass).
    Failure modes: raises KeyError if household guestIds are missing from problem.guests.
    """
    warnings: list[str] = []
    active_tables = [t for t in problem.tables if not t.reserved]
    total_capacity = sum(t.capacity for t in active_tables)
    total_cost = sum(h.seatCost for h in problem.households)

    if total_cost > total_capacity:
        warnings.append(
            f"Total seat cost ({total_cost}) exceeds available capacity ({total_capacity})."
        )
    elif total_cost > 0 and total_capacity < int(total_cost * 1.08):
        warnings.append(
            f"Capacity slack is below recommended 1.08x "
            f"({total_capacity} seats for {total_cost} cost)."
        )

    if problem.guests:
        guests_by_id = {g.id: g for g in problem.guests}
        total_wheelchair_guests = sum(
            wheelchair_count(h, guests_by_id) for h in problem.households
        )
        accessible_tables = [t for t in active_tables if t.accessible]
        total_bays = sum(t.wheelchairBays for t in accessible_tables)
        if total_wheelchair_guests > 0 and not accessible_tables:
            warnings.append("Wheelchair guests present, but no accessible tables are configured.")
        elif total_wheelchair_guests > total_bays:
            warnings.append(
                f"Wheelchair guests ({total_wheelchair_guests}) "
                f"exceed available bays ({total_bays})."
            )
    return warnings


def problem_from_dict(data: Mapping[str, object], *, normalize: bool = True) -> Problem:
    """Parse and validate a Problem from a JSON-decoded dictionary.

    Inputs: mapping matching docs/DATA_MODEL.md Problem JSON contract, and optional normalize flag.
    Outputs: validated Problem (with computed physics and seatCost when normalize=True).
    Failure modes: raises ValidationError on malformed types, bad references, or invalid rules.
    """
    hall_obj = _as_mapping(data.get("hall", {"sources": []}), "hall")
    raw_sources = _as_list(hall_obj.get("sources", []), "hall.sources")
    raw_tables = _as_list(data.get("tables", []), "tables")
    raw_guests = _as_list(data.get("guests", []), "guests")
    raw_households = _as_list(data.get("households", []), "households")
    raw_rules = _as_list(data.get("rules", []), "rules")

    problem = Problem(
        version=_as_int(data.get("version", 1), "version"),
        seed=_as_int(data.get("seed", 42), "seed"),
        hall=Hall(sources=[_parse_source(s, i) for i, s in enumerate(raw_sources)]),
        tables=[_parse_table(t, i) for i, t in enumerate(raw_tables)],
        households=[_parse_household(h, i) for i, h in enumerate(raw_households)],
        guests=[_parse_guest(g, i) for i, g in enumerate(raw_guests)],
        rules=[_parse_rule(r, i) for i, r in enumerate(raw_rules)],
        weights=_parse_weights(data.get("weights")),
        options=_parse_options(data.get("options")),
    )
    validate_problem(problem)
    if normalize:
        return apply_hall_physics(problem)
    return problem


def problem_to_dict(problem: Problem) -> dict[str, object]:
    """Serialize a Problem dataclass to a JSON-compatible dictionary.

    Inputs: Problem instance.
    Outputs: dictionary matching docs/DATA_MODEL.md Problem contract.
    Failure modes: none for valid Problem instances.
    """
    tables_out: list[dict[str, object]] = []
    for table in problem.tables:
        table_dict: dict[str, object] = {
            "id": table.id,
            "label": table.label,
            "pos": {"x": table.pos.x, "y": table.pos.y},
            "capacity": table.capacity,
            "wheelchairBays": table.wheelchairBays,
            "accessible": table.accessible,
            "reserved": table.reserved,
        }
        if table.warmthOverride is not None:
            table_dict["warmthOverride"] = table.warmthOverride
        if table.warmth is not None:
            table_dict["warmth"] = table.warmth
        if table.draught is not None:
            table_dict["draught"] = table.draught
        tables_out.append(table_dict)

    households_out: list[dict[str, object]] = []
    for household in problem.households:
        h_dict: dict[str, object] = {
            "id": household.id,
            "name": household.name,
            "guestIds": list(household.guestIds),
            "side": household.side,
            "tier": household.tier,
            "splittable": household.splittable,
            "size": household.size,
            "seatCost": household.seatCost,
        }
        if household.pinnedTableId is not None:
            h_dict["pinnedTableId"] = household.pinnedTableId
        households_out.append(h_dict)

    guests_out: list[dict[str, object]] = []
    for guest in problem.guests:
        g_dict: dict[str, object] = {
            "id": guest.id,
            "name": guest.name,
            "householdId": guest.householdId,
            "needs": list(guest.needs),
        }
        if guest.age is not None:
            g_dict["age"] = guest.age
        guests_out.append(g_dict)

    rules_out: list[dict[str, object]] = []
    for rule in problem.rules:
        r_dict: dict[str, object] = {"id": rule.id, "kind": rule.kind}
        if rule.a is not None:
            r_dict["a"] = rule.a
        if rule.b is not None:
            r_dict["b"] = rule.b
        if rule.minDistance is not None:
            r_dict["minDistance"] = rule.minDistance
        if rule.weight is not None:
            r_dict["weight"] = rule.weight
        if rule.subject is not None:
            r_dict["subject"] = rule.subject
        if rule.tableId is not None:
            r_dict["tableId"] = rule.tableId
        rules_out.append(r_dict)

    sources_out: list[dict[str, object]] = [
        {
            "id": s.id,
            "kind": s.kind,
            "pos": {"x": s.pos.x, "y": s.pos.y},
            "strength": s.strength,
            "radius": s.radius,
        }
        for s in problem.hall.sources
    ]

    result: dict[str, object] = {
        "version": problem.version,
        "seed": problem.seed,
        "hall": {"sources": sources_out},
        "tables": tables_out,
        "households": households_out,
        "rules": rules_out,
        "weights": {
            "tier": dict(problem.weights.tier),
            "fairNormal": problem.weights.fairNormal,
            "fairCritical": problem.weights.fairCritical,
            "affinity": problem.weights.affinity,
            "slack": problem.weights.slack,
            "move": problem.weights.move,
        },
        "options": {
            "timeLimitSec": problem.options.timeLimitSec,
            "workers": problem.options.workers,
            "variants": list(problem.options.variants),
            "draughtThreshold": problem.options.draughtThreshold,
            "wheelchairSeatCost": problem.options.wheelchairSeatCost,
        },
    }
    if problem.guests:
        result["guests"] = guests_out
    return result


def solution_from_dict(data: Mapping[str, object]) -> Solution:
    """Parse a Solution from a JSON-decoded dictionary.

    Inputs: mapping matching docs/DATA_MODEL.md Solution contract.
    Outputs: Solution dataclass.
    Failure modes: raises ValidationError on invalid fields or enum values.
    """
    status = _as_str(data.get("status"), "solution.status")
    if status not in _SOLUTION_STATUSES:
        raise _single_issue("invalid_status", f"Unknown solution status '{status}'")
    engine = _as_str(data.get("engine"), "solution.engine")
    if engine not in _ENGINE_KINDS:
        raise _single_issue("invalid_engine", f"Unknown engine '{engine}'")

    raw_assignments = _as_mapping(data.get("assignments", {}), "solution.assignments")
    assignments = {
        _as_str(k, "solution.assignments key"): _as_str(v, f"solution.assignments[{k}]")
        for k, v in raw_assignments.items()
    }

    raw_metrics = _as_mapping(data.get("metrics", {}), "solution.metrics")
    metrics = Metrics(
        violations=_as_int(raw_metrics.get("violations", 0), "solution.metrics.violations"),
        avgWarmth=_as_float(raw_metrics.get("avgWarmth", 0.0), "solution.metrics.avgWarmth"),
        minWarmthNormal=_as_int(
            raw_metrics.get("minWarmthNormal", 0), "solution.metrics.minWarmthNormal"
        ),
        minWarmthCritical=_as_int(
            raw_metrics.get("minWarmthCritical", 0), "solution.metrics.minWarmthCritical"
        ),
        freeSeats=_as_int(raw_metrics.get("freeSeats", 0), "solution.metrics.freeSeats"),
        tablesWithSlack=_as_int(
            raw_metrics.get("tablesWithSlack", 0), "solution.metrics.tablesWithSlack"
        ),
        solveMs=_as_int(raw_metrics.get("solveMs", 0), "solution.metrics.solveMs"),
    )

    raw_explanations = _as_mapping(data.get("explanations", {}), "solution.explanations")
    explanations: dict[str, HouseholdExplanation] = {}
    for hid, exp_val in raw_explanations.items():
        exp_obj = _as_mapping(exp_val, f"solution.explanations[{hid}]")
        raw_blocked = _as_list(
            exp_obj.get("whyNotBetter", []), f"solution.explanations[{hid}].whyNotBetter"
        )
        blocked: list[BlockedTableReason] = []
        for idx, b_item in enumerate(raw_blocked):
            b_obj = _as_mapping(b_item, f"solution.explanations[{hid}].whyNotBetter[{idx}]")
            blocked.append(
                BlockedTableReason(
                    table=_as_str(b_obj.get("table"), "whyNotBetter.table"),
                    blockedBy=_as_str(b_obj.get("blockedBy"), "whyNotBetter.blockedBy"),
                )
            )
        explanations[_as_str(hid, "explanation household ID")] = HouseholdExplanation(
            table=_as_str(exp_obj.get("table"), f"solution.explanations[{hid}].table"),
            warmthRank=_as_int(
                exp_obj.get("warmthRank"), f"solution.explanations[{hid}].warmthRank"
            ),
            whyNotBetter=blocked,
        )

    diagnostics: Diagnostics | None = None
    raw_diag = data.get("diagnostics")
    if raw_diag is not None:
        diag_obj = _as_mapping(raw_diag, "solution.diagnostics")
        diagnostics = Diagnostics(
            reasons=[
                _as_str(r, "diagnostics.reasons")
                for r in _as_list(diag_obj.get("reasons", []), "diagnostics.reasons")
            ],
            suggestions=[
                _as_str(s, "diagnostics.suggestions")
                for s in _as_list(diag_obj.get("suggestions", []), "diagnostics.suggestions")
            ],
            relaxedGroups=[
                _as_str(g, "diagnostics.relaxedGroups")
                for g in _as_list(diag_obj.get("relaxedGroups", []), "diagnostics.relaxedGroups")
            ],
        )

    return Solution(
        status=cast(SolutionStatus, status),
        engine=cast(EngineKind, engine),
        seed=_as_int(data.get("seed", 42), "solution.seed"),
        assignments=assignments,
        metrics=metrics,
        explanations=explanations,
        diagnostics=diagnostics,
    )


def solution_to_dict(solution: Solution) -> dict[str, object]:
    """Serialize a Solution dataclass to a JSON-compatible dictionary.

    Inputs: Solution instance.
    Outputs: dictionary matching docs/DATA_MODEL.md Solution contract.
    Failure modes: none.
    """
    explanations_out: dict[str, object] = {
        hid: {
            "table": exp.table,
            "warmthRank": exp.warmthRank,
            "whyNotBetter": [
                {"table": item.table, "blockedBy": item.blockedBy} for item in exp.whyNotBetter
            ],
        }
        for hid, exp in solution.explanations.items()
    }
    diagnostics_out: dict[str, object] | None = None
    if solution.diagnostics is not None:
        diagnostics_out = {
            "reasons": list(solution.diagnostics.reasons),
            "suggestions": list(solution.diagnostics.suggestions),
            "relaxedGroups": list(solution.diagnostics.relaxedGroups),
        }
    return {
        "status": solution.status,
        "engine": solution.engine,
        "seed": solution.seed,
        "assignments": dict(solution.assignments),
        "metrics": {
            "violations": solution.metrics.violations,
            "avgWarmth": solution.metrics.avgWarmth,
            "minWarmthNormal": solution.metrics.minWarmthNormal,
            "minWarmthCritical": solution.metrics.minWarmthCritical,
            "freeSeats": solution.metrics.freeSeats,
            "tablesWithSlack": solution.metrics.tablesWithSlack,
            "solveMs": solution.metrics.solveMs,
        },
        "explanations": explanations_out,
        "diagnostics": diagnostics_out,
    }


def delta_from_dict(data: Mapping[str, object]) -> Delta:
    """Parse a Delta event from a JSON-decoded dictionary.

    Inputs: mapping matching docs/DATA_MODEL.md Delta contract.
    Outputs: Delta dataclass.
    Failure modes: raises ValidationError if kind, payload, or receivedAt is invalid.
    """
    kind = _as_str(data.get("kind"), "delta.kind")
    if kind not in _DELTA_KINDS:
        raise _single_issue("invalid_delta_kind", f"Unknown delta kind '{kind}'")
    raw_payload = _as_mapping(data.get("payload", {}), "delta.payload")
    payload = {
        _as_str(k, "delta.payload key"): _to_json_value(v, f"delta.payload.{k}")
        for k, v in raw_payload.items()
    }
    return Delta(
        kind=cast(DeltaKind, kind),
        payload=payload,
        receivedAt=_as_str(data.get("receivedAt"), "delta.receivedAt"),
    )


def delta_to_dict(delta: Delta) -> dict[str, object]:
    """Serialize a Delta dataclass to a JSON-compatible dictionary.

    Inputs: Delta instance.
    Outputs: dictionary matching docs/DATA_MODEL.md Delta contract.
    Failure modes: none.
    """
    return {
        "kind": delta.kind,
        "payload": dict(delta.payload),
        "receivedAt": delta.receivedAt,
    }


def diff_from_dict(data: Mapping[str, object]) -> Diff:
    """Parse a Diff from a JSON-decoded dictionary.

    Inputs: mapping matching docs/DATA_MODEL.md Diff contract.
    Outputs: Diff dataclass.
    Failure modes: raises ValidationError on invalid fields.
    """
    raw_moved = _as_list(data.get("moved", []), "diff.moved")
    moved: list[MovedHousehold] = []
    for idx, item in enumerate(raw_moved):
        obj = _as_mapping(item, f"diff.moved[{idx}]")
        moved.append(
            MovedHousehold(
                householdId=_as_str(obj.get("householdId"), f"diff.moved[{idx}].householdId"),
                fromTable=_as_str(obj.get("from"), f"diff.moved[{idx}].from"),
                toTable=_as_str(obj.get("to"), f"diff.moved[{idx}].to"),
                reason=_as_str(obj.get("reason"), f"diff.moved[{idx}].reason"),
            )
        )
    raw_metrics_delta = _as_mapping(data.get("metricsDelta", {}), "diff.metricsDelta")
    metrics_delta = {
        _as_str(k, "diff.metricsDelta key"): _as_float(v, f"diff.metricsDelta.{k}")
        for k, v in raw_metrics_delta.items()
    }
    return Diff(
        moved=moved,
        added=[_as_str(a, "diff.added") for a in _as_list(data.get("added", []), "diff.added")],
        removed=[
            _as_str(r, "diff.removed") for r in _as_list(data.get("removed", []), "diff.removed")
        ],
        metricsDelta=metrics_delta,
        moves=_as_int(data.get("moves", len(moved)), "diff.moves"),
        tier=_as_int(data.get("tier", 0), "diff.tier"),
    )


def diff_to_dict(diff: Diff) -> dict[str, object]:
    """Serialize a Diff dataclass to a JSON-compatible dictionary.

    Inputs: Diff instance.
    Outputs: dictionary matching docs/DATA_MODEL.md Diff contract.
    Failure modes: none.
    """
    return {
        "moved": [
            {
                "householdId": m.householdId,
                "from": m.fromTable,
                "to": m.toTable,
                "reason": m.reason,
            }
            for m in diff.moved
        ],
        "added": list(diff.added),
        "removed": list(diff.removed),
        "metricsDelta": dict(diff.metricsDelta),
        "moves": diff.moves,
        "tier": diff.tier,
    }


def load_problem(path: str | Path, *, normalize: bool = True) -> Problem:
    """Load, parse, and validate a Problem JSON file from disk.

    Inputs: path to JSON file and optional normalize flag.
    Outputs: validated Problem dataclass.
    Failure modes: raises FileNotFoundError, json.JSONDecodeError, or ValidationError.
    """
    raw_text = Path(path).read_text(encoding="utf-8")
    parsed = json.loads(raw_text)
    return problem_from_dict(_as_mapping(parsed, "problem"), normalize=normalize)


def dump_problem(problem: Problem, path: str | Path) -> None:
    """Write a Problem dataclass to disk as formatted JSON.

    Inputs: Problem instance and destination file path.
    Outputs: None (writes UTF-8 JSON file).
    Failure modes: raises OSError if destination cannot be written.
    """
    Path(path).write_text(json.dumps(problem_to_dict(problem), indent=2) + "\n", encoding="utf-8")
