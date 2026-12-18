"""Incremental late-RSVP repair (Tiers 0 to 3) and Diff builder."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, cast

from seating.explain import attach_explanations, diagnose
from seating.io import (
    ValidationError,
    ValidationIssue,
    problem_from_dict,
    problem_to_dict,
    validate_problem,
)
from seating.model import (
    Delta,
    Diagnostics,
    Diff,
    Household,
    Metrics,
    MovedHousehold,
    Options,
    Problem,
    Rule,
    Solution,
)
from seating.physics import (
    apply_hall_physics,
    is_draught_sensitive,
    seat_cost,
    wheelchair_count,
)
from seating.verify import verify

RepairStatus = Literal["PROPOSED", "INFEASIBLE", "ERROR"]


@dataclass(frozen=True)
class RepairResult:
    """Complete result of applying a Delta and repairing a seating plan."""

    status: RepairStatus
    problem: Problem
    solution: Solution
    diff: Diff
    previousAssignments: dict[str, str]
    updatedAssignments: dict[str, str]
    guestsAffected: int = 0
    deactivatedRuleIds: list[str] = field(default_factory=list)
    summary: str = ""


@dataclass(frozen=True)
class _AppliedDelta:
    problem: Problem
    working_assignments: dict[str, str]
    added: list[str]
    removed: list[str]
    unassigned: list[str]
    deactivated_rules: list[str]
    reason_label: str
    infeasible_diagnostics: Diagnostics | None = None


def _solve_repair(
    problem: Problem,
    prev: Solution,
    fixed_households: Mapping[str, str],
    max_moves: int | None,
) -> Solution:
    """Run the configured CP-SAT repair solve only when optimization is needed.

    Inputs: updated Problem, previous Solution, fixed household placements, and move cap.
    Outputs: CP-SAT Solution.
    Failure modes: import errors propagate to the caller; solver outcomes are returned.
    """
    from seating.cpsat import solve

    return solve(
        problem,
        prev=prev,
        fixed_households=fixed_households,
        max_moves=max_moves,
    )


def _compute_metrics(problem: Problem, assignments: Mapping[str, str]) -> Metrics:
    tables_by_id = {t.id: t for t in problem.tables if not t.reserved}
    loads: dict[str, int] = {tid: 0 for tid in tables_by_id}
    total_guests = 0
    weighted_warmth = 0
    normal_warmths: list[int] = []
    critical_warmths: list[int] = []

    for household in problem.households:
        table_id = assignments.get(household.id)
        if table_id is None or table_id not in tables_by_id:
            continue
        table = tables_by_id[table_id]
        loads[table_id] += household.seatCost
        size = household.size if household.size > 0 else len(household.guestIds)
        warmth_val = table.warmth if table.warmth is not None else 50
        total_guests += size
        weighted_warmth += size * warmth_val
        if household.tier == "normal":
            normal_warmths.append(warmth_val)
        elif household.tier == "critical":
            critical_warmths.append(warmth_val)

    avg_warmth = round(weighted_warmth / total_guests, 1) if total_guests > 0 else 0.0
    free_seats = sum(max(0, t.capacity - loads[t.id]) for t in tables_by_id.values())
    tables_with_slack = sum(1 for t in tables_by_id.values() if loads[t.id] <= t.capacity - 1)
    return Metrics(
        violations=len(verify(problem, assignments)),
        avgWarmth=avg_warmth,
        minWarmthNormal=min(normal_warmths) if normal_warmths else 0,
        minWarmthCritical=min(critical_warmths) if critical_warmths else 0,
        freeSeats=free_seats,
        tablesWithSlack=tables_with_slack,
        solveMs=0,
    )


def _filter_rules_for_guests(
    rules: list[Rule], removed_guest_ids: set[str]
) -> tuple[list[Rule], list[str]]:
    kept: list[Rule] = []
    deactivated: list[str] = []
    for rule in rules:
        refs = {r for r in (rule.a, rule.b, rule.subject) if r is not None}
        if refs & removed_guest_ids:
            deactivated.append(rule.id)
        else:
            kept.append(rule)
    return kept, deactivated


def _apply_delta(
    problem: Problem,
    prev: Solution,
    delta: Delta,
) -> _AppliedDelta:
    normalized = apply_hall_physics(problem)
    working_assignments = dict(prev.assignments)
    raw = problem_to_dict(normalized)

    if delta.kind == "add_household":
        payload_h = delta.payload.get("household")
        if not isinstance(payload_h, Mapping):
            raise ValidationError(
                [ValidationIssue(code="invalid_delta", message="add_household requires household")]
            )
        payload_guests = delta.payload.get("guests", [])
        if not isinstance(payload_guests, list):
            raise ValidationError(
                [ValidationIssue(code="invalid_delta", message="add_household guests must be list")]
            )
        payload_rules = delta.payload.get("rules", [])
        if not isinstance(payload_rules, list):
            raise ValidationError(
                [ValidationIssue(code="invalid_delta", message="add_household rules must be list")]
            )

        raw_households = list(cast(list[object], raw["households"]))
        raw_guests = list(cast(list[object], raw.get("guests", [])))
        raw_rules = list(cast(list[object], raw["rules"]))
        raw_households.append(dict(payload_h))
        raw_guests.extend(payload_guests)
        raw_rules.extend(payload_rules)
        raw["households"] = raw_households
        raw["guests"] = raw_guests
        raw["rules"] = raw_rules

        updated = problem_from_dict(raw)
        new_id = str(payload_h["id"])
        return _AppliedDelta(
            problem=updated,
            working_assignments=working_assignments,
            added=[new_id],
            removed=[],
            unassigned=[new_id],
            deactivated_rules=[],
            reason_label=f"accommodate late household {new_id}",
        )

    if delta.kind == "cancel":
        target_id = str(delta.payload.get("householdId", ""))
        existing_h = next((h for h in normalized.households if h.id == target_id), None)
        if existing_h is None:
            issue = ValidationIssue(
                code="unknown_household", message=f"Unknown household {target_id}"
            )
            raise ValidationError([issue])
        removed_guest_ids = set(existing_h.guestIds)
        kept_rules, deactivated = _filter_rules_for_guests(normalized.rules, removed_guest_ids)
        updated = replace(
            normalized,
            households=[h for h in normalized.households if h.id != target_id],
            guests=[g for g in normalized.guests if g.id not in removed_guest_ids],
            rules=kept_rules,
        )
        validate_problem(updated)
        working_assignments.pop(target_id, None)
        return _AppliedDelta(
            problem=updated,
            working_assignments=working_assignments,
            added=[],
            removed=[target_id],
            unassigned=[],
            deactivated_rules=deactivated,
            reason_label=f"cancelled household {target_id}",
        )

    if delta.kind == "resize":
        target_id = str(delta.payload.get("householdId", ""))
        existing_h = next((h for h in normalized.households if h.id == target_id), None)
        if existing_h is None:
            issue = ValidationIssue(
                code="unknown_household", message=f"Unknown household {target_id}"
            )
            raise ValidationError([issue])

        raw_guests = list(cast(list[object], raw.get("guests", [])))
        raw_households = list(cast(list[object], raw["households"]))
        target_h_dict = next(
            cast(dict[str, object], h)
            for h in raw_households
            if cast(Mapping[str, object], h)["id"] == target_id
        )
        current_gids = list(existing_h.guestIds)
        removed_gids: set[str] = set()

        add_guests = delta.payload.get("addGuests")
        remove_gids = delta.payload.get("removeGuestIds")
        new_size = delta.payload.get("newSize")

        if "addGuests" in delta.payload and not isinstance(add_guests, list):
            raise ValidationError(
                [ValidationIssue(code="invalid_resize", message="addGuests must be a list")]
            )
        if "removeGuestIds" in delta.payload and not isinstance(remove_gids, list):
            raise ValidationError(
                [ValidationIssue(code="invalid_resize", message="removeGuestIds must be a list")]
            )
        if "newSize" in delta.payload and (
            isinstance(new_size, bool) or not isinstance(new_size, int)
        ):
            raise ValidationError(
                [ValidationIssue(code="invalid_resize", message="newSize must be an integer")]
            )
        if isinstance(new_size, int) and new_size < 1:
            raise ValidationError(
                [ValidationIssue(code="invalid_resize", message="newSize must be >= 1")]
            )

        existing_guest_ids = {
            str(cast(Mapping[str, object], guest)["id"]) for guest in raw_guests
        }
        target_guest_ids = set(current_gids)
        added_guests: list[dict[str, object]] = []
        added_guest_ids: set[str] = set()
        if isinstance(add_guests, list):
            for index, raw_guest in enumerate(add_guests):
                if not isinstance(raw_guest, Mapping):
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="invalid_resize",
                                message=f"addGuests[{index}] must be a guest object",
                            )
                        ]
                    )
                guest = dict(cast(Mapping[str, object], raw_guest))
                guest_id = guest.get("id")
                if not isinstance(guest_id, str) or not guest_id:
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="invalid_resize",
                                message=f"addGuests[{index}].id must be a non-empty string",
                            )
                        ]
                    )
                if guest.get("householdId") != target_id:
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="invalid_resize",
                                message=(
                                    f"addGuests[{index}].householdId must be {target_id}"
                                ),
                            )
                        ]
                    )
                if guest_id in existing_guest_ids or guest_id in added_guest_ids:
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="duplicate_guest_id",
                                message=f"Duplicate guest ID in resize: {guest_id}",
                            )
                        ]
                    )
                added_guests.append(guest)
                added_guest_ids.add(guest_id)
                target_guest_ids.add(guest_id)
                current_gids.append(guest_id)

        if isinstance(remove_gids, list):
            requested_removals: list[str] = []
            for index, guest_id in enumerate(remove_gids):
                if not isinstance(guest_id, str) or not guest_id:
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="invalid_resize",
                                message=f"removeGuestIds[{index}] must be a non-empty string",
                            )
                        ]
                    )
                requested_removals.append(guest_id)
            if len(set(requested_removals)) != len(requested_removals):
                raise ValidationError(
                    [
                        ValidationIssue(
                            code="invalid_resize",
                            message="removeGuestIds must not contain duplicate IDs",
                        )
                    ]
                )
            for guest_id in requested_removals:
                if guest_id not in target_guest_ids:
                    raise ValidationError(
                        [
                            ValidationIssue(
                                code="invalid_resize",
                                message=(
                                    f"Guest {guest_id} does not belong to household {target_id}"
                                ),
                            )
                        ]
                    )
            removed_gids = set(requested_removals)
            current_gids = [gid for gid in current_gids if gid not in removed_gids]

        raw_guests.extend(added_guests)

        if isinstance(new_size, int):
            if new_size > len(current_gids):
                for idx in range(len(current_gids) + 1, new_size + 1):
                    synth_id = f"{target_id}_ADD_{idx}"
                    if synth_id in existing_guest_ids or synth_id in added_guest_ids:
                        raise ValidationError(
                            [
                                ValidationIssue(
                                    code="duplicate_guest_id",
                                    message=(
                                        "Generated guest ID collides with existing ID: "
                                        f"{synth_id}"
                                    ),
                                )
                            ]
                        )
                    raw_guests.append(
                        {
                            "id": synth_id,
                            "name": f"Added Guest {idx}",
                            "householdId": target_id,
                            "needs": [],
                        }
                    )
                    existing_guest_ids.add(synth_id)
                    current_gids.append(synth_id)
            elif new_size < len(current_gids):
                removed_gids.update(current_gids[new_size:])
                current_gids = current_gids[:new_size]

        if not current_gids:
            raise ValidationError(
                [
                    ValidationIssue(
                        code="invalid_resize",
                        message=f"Resize cannot leave household {target_id} empty",
                    )
                ]
            )
        if len(set(current_gids)) != len(current_gids):
            raise ValidationError(
                [
                    ValidationIssue(
                        code="duplicate_guest_id",
                        message=f"Resize contains duplicate guest IDs for household {target_id}",
                    )
                ]
            )
        raw_guests = [
            guest
            for guest in raw_guests
            if cast(Mapping[str, object], guest)["id"] not in removed_gids
        ]

        target_h_dict["guestIds"] = current_gids
        target_h_dict["size"] = len(current_gids)
        target_h_dict.pop("seatCost", None)
        raw["guests"] = raw_guests

        updated = problem_from_dict(raw)
        deactivated_resize: list[str] = []
        if removed_gids:
            kept_rules, deactivated_resize = _filter_rules_for_guests(updated.rules, removed_gids)
            updated = replace(updated, rules=kept_rules)

        violations = verify(updated, working_assignments)
        unassigned: list[str] = []
        if any(target_id in v.householdIds for v in violations):
            working_assignments.pop(target_id, None)
            unassigned = [target_id]

        return _AppliedDelta(
            problem=updated,
            working_assignments=working_assignments,
            added=[],
            removed=[],
            unassigned=unassigned,
            deactivated_rules=deactivated_resize,
            reason_label=f"accommodate resized household {target_id}",
        )

    if delta.kind == "add_rule":
        raw_rule = delta.payload.get("rule", delta.payload)
        if not isinstance(raw_rule, Mapping):
            raise ValidationError(
                [ValidationIssue(code="invalid_delta", message="add_rule requires rule object")]
            )
        raw_rules = list(cast(list[object], raw["rules"]))
        raw_rules.append(dict(raw_rule))
        raw["rules"] = raw_rules
        updated = problem_from_dict(raw)
        violations = verify(updated, working_assignments)
        violating_ids = sorted(
            {
                hid
                for v in violations
                for hid in v.householdIds
                if hid in working_assignments
            }
        )
        return _AppliedDelta(
            problem=updated,
            working_assignments=working_assignments,
            added=[],
            removed=[],
            unassigned=violating_ids,
            deactivated_rules=[],
            reason_label=f"satisfy new rule {raw_rule.get('id', '')}".strip(),
        )

    if delta.kind == "remove_table":
        table_id = str(delta.payload.get("tableId", ""))
        if not any(t.id == table_id for t in normalized.tables):
            raise ValidationError(
                [ValidationIssue(code="unknown_table", message=f"Unknown table {table_id}")]
            )
        pinned_conflict = [
            h.id for h in normalized.households if h.pinnedTableId == table_id
        ]
        if pinned_conflict:
            return _AppliedDelta(
                problem=normalized,
                working_assignments=working_assignments,
                added=[],
                removed=[],
                unassigned=pinned_conflict,
                deactivated_rules=[],
                reason_label=f"replace removed table {table_id}",
                infeasible_diagnostics=Diagnostics(
                    reasons=[
                        f"Pinned household(s) {', '.join(pinned_conflict)} cannot stay on "
                        f"removed table {table_id}."
                    ],
                    suggestions=[
                        f"Unpin {', '.join(pinned_conflict)} or restore table {table_id}."
                    ],
                    relaxedGroups=["pins"],
                ),
            )

        remaining_tables = [t for t in normalized.tables if t.id != table_id]
        # Drop any avoid_table rules referencing the removed table.
        remaining_rules = [
            r for r in normalized.rules if not (r.kind == "avoid_table" and r.tableId == table_id)
        ]
        updated = replace(normalized, tables=remaining_tables, rules=remaining_rules)
        validate_problem(updated)

        displaced = [
            hid
            for hid, assigned_tid in list(working_assignments.items())
            if assigned_tid == table_id
        ]
        for hid in displaced:
            working_assignments.pop(hid, None)
        return _AppliedDelta(
            problem=updated,
            working_assignments=working_assignments,
            added=[],
            removed=[],
            unassigned=displaced,
            deactivated_rules=[],
            reason_label=f"re-seat guests from removed table {table_id}",
        )

    raise ValidationError(
        [ValidationIssue(code="invalid_delta", message=f"Unknown delta {delta.kind}")]
    )


def validate_delta(problem: Problem, prev: Solution, delta: Delta) -> None:
    """Validate operation-specific delta data without invoking the optimizer.

    This shares repair's canonical application/validation path with request
    boundaries that must reject malformed changes before queuing work.
    """
    if prev.status not in ("optimal", "feasible") or verify(problem, prev.assignments):
        raise ValidationError(
            [ValidationIssue(code="invalid_base_plan", message="Base plan is not feasible")]
        )
    _apply_delta(problem, prev, delta)


def _frozen_critical_and_pinned(
    problem: Problem,
    working_assignments: Mapping[str, str],
) -> dict[str, str]:
    protected: dict[str, str] = {}
    for household in problem.households:
        if household.id not in working_assignments:
            continue
        if household.tier != "critical" and household.pinnedTableId is None:
            continue
        protected[household.id] = working_assignments[household.id]
    return protected


def _protected_assignment_issue(problem: Problem, prev: Solution) -> str | None:
    """Find a protected household whose prior table cannot satisfy its own hard rules.

    Inputs: updated Problem and previous Solution.
    Outputs: manual-intervention explanation, or None if protected placements remain eligible.
    Failure modes: missing prior assignments are left for normal solver validation.
    """
    tables_by_id = {t.id: t for t in problem.tables}
    guests_by_id = {g.id: g for g in problem.guests}
    households_by_id = {h.id: h for h in problem.households}
    for household_id, table_id in sorted(prev.assignments.items()):
        household = households_by_id.get(household_id)
        if household is None or (household.tier != "critical" and household.pinnedTableId is None):
            continue
        table = tables_by_id.get(table_id)
        if table is None or table.reserved:
            return (
                f"Protected household {household_id} was assigned to table {table_id}, "
                "which is no longer available. Manual intervention is required."
            )
        if household.pinnedTableId is not None and household.pinnedTableId != table_id:
            return (
                f"Pinned household {household_id} is not at its pinned table "
                f"{household.pinnedTableId}. Manual intervention is required."
            )
        cost = household.seatCost or seat_cost(
            household, guests_by_id, problem.options.wheelchairSeatCost
        )
        if table.capacity < cost:
            return (
                f"Protected household {household_id} no longer fits table {table_id}. "
                "Manual intervention is required."
            )
        if is_draught_sensitive(household, guests_by_id):
            table_draught = table.draught if table.draught is not None else 0.0
            if table_draught > problem.options.draughtThreshold:
                return (
                    f"Protected household {household_id} would violate the draught limit "
                    f"at table {table_id}. Manual intervention is required."
                )
        wc_needed = wheelchair_count(household, guests_by_id)
        if wc_needed > 0 and (not table.accessible or table.wheelchairBays < wc_needed):
            return (
                f"Protected household {household_id} would violate wheelchair access "
                f"requirements at table {table_id}. Manual intervention is required."
            )
        for rule in problem.rules:
            if rule.kind != "avoid_table" or rule.tableId != table_id or rule.subject is None:
                continue
            guest = guests_by_id.get(rule.subject)
            if guest is not None and guest.householdId == household_id:
                return (
                    f"New rule {rule.id} blocks protected household {household_id} from "
                    f"table {table_id}. Manual intervention is required."
                )
    return None


def _infeasible_result(
    problem: Problem,
    prev: Solution,
    applied: _AppliedDelta,
    reason: str,
) -> RepairResult:
    """Build a contract-compatible infeasible result requiring planner intervention."""
    diagnostics = Diagnostics(
        reasons=[reason],
        suggestions=["Review the affected hard constraint and update the plan manually."],
        relaxedGroups=["protected_households"],
    )
    solution = Solution(
        status="infeasible",
        engine="cpsat",
        seed=problem.seed,
        assignments={},
        metrics=Metrics(),
        diagnostics=diagnostics,
    )
    return RepairResult(
        status="INFEASIBLE",
        problem=problem,
        solution=solution,
        diff=Diff(added=applied.added, removed=applied.removed, moves=0, tier=3),
        previousAssignments=dict(prev.assignments),
        updatedAssignments={},
        deactivatedRuleIds=applied.deactivated_rules,
        summary=f"Tier 3 infeasible ({applied.reason_label}): {reason}",
    )


def _build_diff_and_result(
    applied: _AppliedDelta,
    prev: Solution,
    solved: Solution,
    tier: int,
) -> RepairResult:
    updated_problem = applied.problem
    households_by_id: dict[str, Household] = {h.id: h for h in updated_problem.households}

    moved: list[MovedHousehold] = []
    guests_affected = 0
    for household_id, new_table in sorted(solved.assignments.items()):
        if household_id in applied.added:
            continue
        old_table = prev.assignments.get(household_id)
        if old_table is not None and old_table != new_table:
            moved.append(
                MovedHousehold(
                    householdId=household_id,
                    fromTable=old_table,
                    toTable=new_table,
                    reason=applied.reason_label,
                )
            )
            household = households_by_id.get(household_id)
            if household is not None:
                guests_affected += (
                    household.size if household.size > 0 else len(household.guestIds)
                )

    prev_metrics = prev.metrics
    new_metrics = solved.metrics
    metrics_delta = {
        "avgWarmth": round(new_metrics.avgWarmth - prev_metrics.avgWarmth, 2),
        "minWarmthNormal": float(new_metrics.minWarmthNormal - prev_metrics.minWarmthNormal),
        "minWarmthCritical": float(new_metrics.minWarmthCritical - prev_metrics.minWarmthCritical),
        "freeSeats": float(new_metrics.freeSeats - prev_metrics.freeSeats),
    }

    diff = Diff(
        moved=moved,
        added=applied.added,
        removed=applied.removed,
        metricsDelta=metrics_delta,
        moves=len(moved),
        tier=tier,
    )
    enriched = attach_explanations(updated_problem, solved)
    summary = (
        f"Tier {tier} ({applied.reason_label}): "
        f"{len(moved)} household(s) moved, {guests_affected} existing guest(s) affected."
    )
    return RepairResult(
        status="PROPOSED",
        problem=updated_problem,
        solution=enriched,
        diff=diff,
        previousAssignments=dict(prev.assignments),
        updatedAssignments=dict(enriched.assignments),
        guestsAffected=guests_affected,
        deactivatedRuleIds=applied.deactivated_rules,
        summary=summary,
    )


def repair(problem: Problem, prev: Solution, delta: Delta) -> RepairResult:
    """Apply a late change Delta and repair the previous plan using Tiers 0 to 3.

    Inputs: original Problem, previous approved Solution, and Delta event.
    Outputs: RepairResult with status 'PROPOSED' or 'INFEASIBLE' (original plan untouched).
    Failure modes: raises ValidationError on invalid delta payload; returns INFEASIBLE on Tier 3.
    """
    applied = _apply_delta(problem, prev, delta)
    updated_problem = applied.problem

    if applied.infeasible_diagnostics is not None:
        infeasible_sol = Solution(
            status="infeasible",
            engine="cpsat",
            seed=updated_problem.seed,
            assignments={},
            metrics=Metrics(),
            diagnostics=applied.infeasible_diagnostics,
        )
        return RepairResult(
            status="INFEASIBLE",
            problem=updated_problem,
            solution=infeasible_sol,
            diff=Diff(added=applied.added, removed=applied.removed, moves=0, tier=3),
            previousAssignments=dict(prev.assignments),
            updatedAssignments={},
            guestsAffected=0,
            deactivatedRuleIds=applied.deactivated_rules,
            summary=f"Tier 3 infeasible ({applied.reason_label}).",
        )

    protected_issue = _protected_assignment_issue(updated_problem, prev)
    if protected_issue is not None:
        return _infeasible_result(updated_problem, prev, applied, protected_issue)

    # Fast path: cancel / non-violating resize / non-violating add_rule with 0 unassigned
    if not applied.unassigned and not verify(updated_problem, applied.working_assignments):
        metrics = _compute_metrics(updated_problem, applied.working_assignments)
        solved_t0 = Solution(
            status="optimal",
            engine="cpsat",
            seed=updated_problem.seed,
            assignments=dict(applied.working_assignments),
            metrics=metrics,
        )
        return _build_diff_and_result(applied, prev, solved_t0, tier=0)

    repair_options = Options(
        timeLimitSec=min(float(updated_problem.options.timeLimitSec), 5.0),
        workers=updated_problem.options.workers,
        variants=updated_problem.options.variants,
        draughtThreshold=updated_problem.options.draughtThreshold,
        wheelchairSeatCost=updated_problem.options.wheelchairSeatCost,
    )
    repair_problem = replace(updated_problem, options=repair_options)

    # Tier 0: zero-move insert (all existing assigned households stay fixed)
    frozen = _frozen_critical_and_pinned(updated_problem, applied.working_assignments)
    fixed_all = {
        hid: tid
        for hid, tid in applied.working_assignments.items()
        if hid not in applied.unassigned
    }
    fixed_all.update(frozen)
    fixed_violations = verify(updated_problem, fixed_all)
    only_expected_unassigned = all(
        v.code == "unassigned_household" and set(v.householdIds) <= set(applied.unassigned)
        for v in fixed_violations
    )
    if only_expected_unassigned:
        tier0_sol = _solve_repair(repair_problem, prev, fixed_all, None)
        if tier0_sol.status in ("optimal", "feasible") and not verify(
            updated_problem, tier0_sol.assignments
        ):
            return _build_diff_and_result(applied, prev, tier0_sol, tier=0)

    prev_hint = replace(prev, assignments=dict(applied.working_assignments))

    # Tier 1: bounded local repair for K in (2, 4, 8)
    for k_budget in (2, 4, 8):
        tier1_sol = _solve_repair(repair_problem, prev_hint, frozen, k_budget)
        if tier1_sol.status in ("optimal", "feasible") and not verify(
            updated_problem, tier1_sol.assignments
        ):
            return _build_diff_and_result(applied, prev, tier1_sol, tier=1)

    # Tier 2: stable full re-solve with high move penalty, critical & pinned still frozen
    high_move_weights = replace(
        repair_problem.weights, move=max(repair_problem.weights.move * 10, 1000)
    )
    tier2_problem = replace(repair_problem, weights=high_move_weights)
    tier2_sol = _solve_repair(tier2_problem, prev_hint, frozen, None)
    if tier2_sol.status in ("optimal", "feasible") and not verify(
        updated_problem, tier2_sol.assignments
    ):
        return _build_diff_and_result(applied, prev, tier2_sol, tier=2)

    # Only a proven Tier 2 infeasibility justifies an INFEASIBLE business result.
    if tier2_sol.status != "infeasible":
        diagnostics = tier2_sol.diagnostics or Diagnostics(
            reasons=["Repair solve did not complete; feasibility is unknown."],
            suggestions=["Retry the repair with a longer time limit."],
            relaxedGroups=[],
        )
        error_solution = replace(
            tier2_sol,
            status="error",
            diagnostics=diagnostics,
        )
        return RepairResult(
            status="ERROR",
            problem=updated_problem,
            solution=error_solution,
            diff=Diff(added=applied.added, removed=applied.removed, moves=0, tier=3),
            previousAssignments=dict(prev.assignments),
            updatedAssignments={},
            deactivatedRuleIds=applied.deactivated_rules,
            summary=(
                f"Repair incomplete ({applied.reason_label}): "
                f"{'; '.join(diagnostics.reasons)}"
            ),
        )

    # Tier 3: proven infeasibility diagnosis.
    diag = diagnose(updated_problem)
    infeasible_sol = Solution(
        status="infeasible",
        engine="cpsat",
        seed=updated_problem.seed,
        assignments={},
        metrics=Metrics(),
        diagnostics=diag,
    )
    return RepairResult(
        status="INFEASIBLE",
        problem=updated_problem,
        solution=infeasible_sol,
        diff=Diff(added=applied.added, removed=applied.removed, moves=0, tier=3),
        previousAssignments=dict(prev.assignments),
        updatedAssignments={},
        guestsAffected=0,
        deactivatedRuleIds=applied.deactivated_rules,
        summary=f"Tier 3 infeasible ({applied.reason_label}): {'; '.join(diag.reasons)}",
    )
