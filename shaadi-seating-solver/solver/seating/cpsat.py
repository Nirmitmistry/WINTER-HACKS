"""OR-Tools CP-SAT constraint optimization engine for Shaadi Seating Solver."""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import replace

from ortools.sat.python import cp_model

from seating.model import (
    Delta,
    Diagnostics,
    Guest,
    Metrics,
    Problem,
    Solution,
    SolutionStatus,
    Table,
    Tier,
    Variant,
    Weights,
)
from seating.physics import (
    apply_hall_physics,
    is_draught_sensitive,
    is_table_draught_safe,
    seat_cost,
    wheelchair_count,
)
from seating.verify import verify

_SIDE_PENALTY = 4


def scale(weights: Weights, variant: Variant = "balanced") -> Weights:
    """Scale integer objective weights according to the selected optimization profile.

    Inputs: base Weights dataclass and Variant ('balanced', 'warmth_first', 'affinity_first').
    Outputs: Weights dataclass with integer-scaled coefficients.
    Failure modes: raises ValueError if variant is unrecognized.
    """
    if variant == "balanced":
        return weights
    if variant == "warmth_first":
        scaled_tier: dict[Tier, int] = {
            tier: val * 2 for tier, val in weights.tier.items()
        }
        return replace(
            weights,
            tier=scaled_tier,
            fairNormal=weights.fairNormal * 2,
            fairCritical=weights.fairCritical * 2,
            affinity=max(1, weights.affinity // 2),
        )
    if variant == "affinity_first":
        return replace(
            weights,
            affinity=weights.affinity * 4,
            fairNormal=max(1, weights.fairNormal // 2),
            fairCritical=max(1, weights.fairCritical // 2),
        )
    raise ValueError(f"Unknown optimization variant: {variant}")


def _ensure_normalized(problem: Problem) -> Problem:
    return apply_hall_physics(problem)


def _table_distance(table_a: Table, table_b: Table) -> float:
    return math.hypot(table_a.pos.x - table_b.pos.x, table_a.pos.y - table_b.pos.y)


def _warmth_upper_bound(tables: Sequence[Table], required_cost: int) -> int:
    if required_cost <= 0 or not tables:
        return 100
    sorted_tables = sorted(
        tables,
        key=lambda t: t.warmth if t.warmth is not None else 50,
        reverse=True,
    )
    cumulative_capacity = 0
    for table in sorted_tables:
        cumulative_capacity += table.capacity
        if cumulative_capacity >= required_cost:
            return table.warmth if table.warmth is not None else 50
    last = sorted_tables[-1]
    return last.warmth if last.warmth is not None else 50


def _avoid_table_map(problem: Problem, guests_by_id: Mapping[str, Guest]) -> dict[str, set[str]]:
    avoided: dict[str, set[str]] = defaultdict(set)
    for rule in problem.rules:
        if rule.kind == "avoid_table" and rule.subject is not None and rule.tableId is not None:
            guest = guests_by_id.get(rule.subject)
            if guest is not None:
                avoided[guest.householdId].add(rule.tableId)
    return avoided


def _compute_eligible_tables(
    problem: Problem,
    active_tables: Sequence[Table],
    guests_by_id: Mapping[str, Guest],
    avoided: Mapping[str, set[str]],
    fixed_households: Mapping[str, str] | None,
) -> dict[str, list[Table]]:
    eligible: dict[str, list[Table]] = {}
    for household in problem.households:
        cost = (
            household.seatCost
            if household.seatCost > 0
            else seat_cost(household, guests_by_id, problem.options.wheelchairSeatCost)
        )
        wc_needed = wheelchair_count(household, guests_by_id)
        draught_sensitive = is_draught_sensitive(household, guests_by_id)
        avoid_set = avoided.get(household.id, set())
        forced_table = household.pinnedTableId
        if forced_table is None and fixed_households is not None:
            forced_table = fixed_households.get(household.id)

        candidates: list[Table] = []
        for table in active_tables:
            if forced_table is not None and table.id != forced_table:
                continue
            if table.id in avoid_set:
                continue
            if table.capacity < cost:
                continue
            if draught_sensitive and not is_table_draught_safe(
                table, problem.options.draughtThreshold
            ):
                continue
            if wc_needed > 0 and (not table.accessible or table.wheelchairBays < wc_needed):
                continue
            candidates.append(table)
        eligible[household.id] = candidates
    return eligible


def _build_infeasible_diagnostics(
    problem: Problem,
    active_tables: Sequence[Table],
    guests_by_id: Mapping[str, Guest],
    eligible: Mapping[str, list[Table]],
) -> Diagnostics:
    reasons: list[str] = []
    suggestions: list[str] = []
    relaxed_groups: list[str] = []

    total_cap = sum(t.capacity for t in active_tables)
    total_cost = sum(
        h.seatCost
        if h.seatCost > 0
        else seat_cost(h, guests_by_id, problem.options.wheelchairSeatCost)
        for h in problem.households
    )
    if total_cost > total_cap:
        reasons.append(f"Total seat demand ({total_cost}) exceeds hall capacity ({total_cap}).")
        suggestions.append(f"Add tables or seats to cover {total_cost - total_cap} more slot(s).")
        relaxed_groups.append("capacity")

    total_wc = sum(wheelchair_count(h, guests_by_id) for h in problem.households)
    total_bays = sum(t.wheelchairBays for t in active_tables if t.accessible)
    if total_wc > total_bays:
        reasons.append(
            f"Wheelchair demand ({total_wc} guest(s)) exceeds accessible bays ({total_bays})."
        )
        suggestions.append(
            f"Mark {total_wc - total_bays} more table(s) accessible with wheelchair bays."
        )
        relaxed_groups.append("wheelchair")

    for household in problem.households:
        if not eligible[household.id]:
            wc_needed = wheelchair_count(household, guests_by_id)
            cost = household.seatCost
            max_cap = max((t.capacity for t in active_tables), default=0)
            if wc_needed > 0 and not any(
                t.accessible and t.wheelchairBays >= wc_needed for t in active_tables
            ):
                if "wheelchair" not in relaxed_groups:
                    reasons.append(
                        f"Household {household.id} requires an accessible table with "
                        f"{wc_needed} wheelchair bay(s)."
                    )
                    suggestions.append("Add an accessible table with wheelchair bay(s).")
                    relaxed_groups.append("wheelchair")
            elif cost > max_cap:
                reasons.append(
                    f"Household {household.id} seat cost ({cost}) exceeds max table "
                    f"capacity ({max_cap})."
                )
                suggestions.append(
                    f"Split household {household.id} across adjacent tables or increase table size."
                )
                relaxed_groups.append("capacity")
            elif is_draught_sensitive(household, guests_by_id):
                reasons.append(
                    f"No draught-safe eligible table found for household {household.id}."
                )
                suggestions.append(
                    "Move a heater closer to an eligible table or raise draughtThreshold."
                )
                relaxed_groups.append("draught")
            else:
                reasons.append(f"Household {household.id} has no eligible table.")
                suggestions.append(f"Review pins or avoid_table rules for {household.id}.")
                relaxed_groups.append("rules")

    if not reasons:
        reasons.append("Hard constraints could not all be satisfied simultaneously.")
        suggestions.append(
            "Try relaxing draught threshold, separation distance, or adding spare capacity."
        )
        relaxed_groups.append("constraints")

    return Diagnostics(
        reasons=reasons,
        suggestions=suggestions,
        relaxedGroups=relaxed_groups,
    )


def _compute_metrics(
    problem: Problem,
    active_tables: Sequence[Table],
    assignments: Mapping[str, str],
    guests_by_id: Mapping[str, Guest],
    violations_count: int,
    solve_ms: int,
) -> Metrics:
    tables_by_id = {t.id: t for t in active_tables}
    loads: dict[str, int] = {t.id: 0 for t in active_tables}
    total_guests = 0
    weighted_warmth = 0
    normal_warmths: list[int] = []
    critical_warmths: list[int] = []

    for household in problem.households:
        table_id = assignments.get(household.id)
        if table_id is None or table_id not in tables_by_id:
            continue
        table = tables_by_id[table_id]
        cost = (
            household.seatCost
            if household.seatCost > 0
            else seat_cost(household, guests_by_id, problem.options.wheelchairSeatCost)
        )
        loads[table_id] += cost
        size = household.size if household.size > 0 else len(household.guestIds)
        table_warmth = table.warmth if table.warmth is not None else 50
        total_guests += size
        weighted_warmth += size * table_warmth
        if household.tier == "normal":
            normal_warmths.append(table_warmth)
        elif household.tier == "critical":
            critical_warmths.append(table_warmth)

    avg_warmth = round(weighted_warmth / total_guests, 1) if total_guests > 0 else 0.0
    free_seats = sum(max(0, t.capacity - loads[t.id]) for t in active_tables)
    tables_with_slack = sum(1 for t in active_tables if loads[t.id] <= t.capacity - 1)

    return Metrics(
        violations=violations_count,
        avgWarmth=avg_warmth,
        minWarmthNormal=min(normal_warmths) if normal_warmths else 0,
        minWarmthCritical=min(critical_warmths) if critical_warmths else 0,
        freeSeats=free_seats,
        tablesWithSlack=tables_with_slack,
        solveMs=solve_ms,
    )


def solve(
    problem: Problem,
    prev: Solution | None = None,
    delta: Delta | None = None,
    *,
    variant: Variant = "balanced",
    fixed_households: Mapping[str, str] | None = None,
    max_moves: int | None = None,
) -> Solution:
    """Solve the Shaadi seating optimization problem using OR-Tools CP-SAT.

    Inputs: Problem, optional previous Solution, optional Delta, optimization Variant,
    optional fixed household assignments, and optional move budget cap.
    Outputs: Solution verified against verify.py, or infeasible/error Solution with diagnostics.
    Failure modes: returns status='infeasible' only when infeasibility is proven; returns
    status='error' for invalid models or an unknown/time-limited solve.
    """
    del delta  # Delta application is handled by repair.py before calling solve.
    started_at = time.perf_counter()
    normalized = _ensure_normalized(problem)
    scaled_weights = scale(normalized.weights, variant)

    active_tables = [table for table in normalized.tables if not table.reserved]
    guests_by_id = {guest.id: guest for guest in normalized.guests}
    avoided = _avoid_table_map(normalized, guests_by_id)
    eligible = _compute_eligible_tables(
        normalized, active_tables, guests_by_id, avoided, fixed_households
    )

    if any(not eligible[h.id] for h in normalized.households):
        elapsed_ms = int((time.perf_counter() - started_at) * 1000)
        return Solution(
            status="infeasible",
            engine="cpsat",
            seed=normalized.seed,
            assignments={},
            metrics=Metrics(solveMs=elapsed_ms),
            diagnostics=_build_infeasible_diagnostics(
                normalized, active_tables, guests_by_id, eligible
            ),
        )

    model = cp_model.CpModel()
    x: dict[tuple[str, str], cp_model.IntVar] = {}
    for household in normalized.households:
        for table in eligible[household.id]:
            x[(household.id, table.id)] = model.new_bool_var(f"x_{household.id}_{table.id}")

    # C1: Every household gets exactly one table.
    for household in normalized.households:
        model.add_exactly_one(x[(household.id, t.id)] for t in eligible[household.id])

    # C2 & C5: Table seat-cost capacity and wheelchair bay limits.
    for table in active_tables:
        cap_terms = [
            h.seatCost * x[(h.id, table.id)]
            for h in normalized.households
            if (h.id, table.id) in x
        ]
        if cap_terms:
            model.add(sum(cap_terms) <= table.capacity)

        if table.accessible and table.wheelchairBays > 0:
            wc_terms = [
                wheelchair_count(h, guests_by_id) * x[(h.id, table.id)]
                for h in normalized.households
                if wheelchair_count(h, guests_by_id) > 0 and (h.id, table.id) in x
            ]
            if wc_terms:
                model.add(sum(wc_terms) <= table.wheelchairBays)

    # C6, together, and affinity edge extraction.
    affinity_edges: dict[tuple[str, str], int] = defaultdict(int)
    for rule in normalized.rules:
        if rule.kind in ("separate", "together", "near") and rule.a and rule.b:
            guest_a = guests_by_id.get(rule.a)
            guest_b = guests_by_id.get(rule.b)
            if guest_a is None or guest_b is None:
                continue
            h_a, h_b = guest_a.householdId, guest_b.householdId

            if rule.kind == "separate":
                for table in active_tables:
                    var_a = x.get((h_a, table.id))
                    var_b = x.get((h_b, table.id))
                    if var_a is not None and var_b is not None:
                        model.add(var_a + var_b <= 1)
                if rule.minDistance is not None and rule.minDistance > 0:
                    for table_a in eligible[h_a]:
                        var_a = x[(h_a, table_a.id)]
                        too_close = [
                            x[(h_b, table_b.id)]
                            for table_b in eligible[h_b]
                            if table_b.id != table_a.id
                            and _table_distance(table_a, table_b) < rule.minDistance
                        ]
                        if too_close:
                            model.add(sum(too_close) == 0).only_enforce_if(var_a)

            elif rule.kind == "together":
                for table in active_tables:
                    var_a = x.get((h_a, table.id))
                    var_b = x.get((h_b, table.id))
                    if var_a is not None and var_b is not None:
                        model.add(var_a == var_b)
                    elif var_a is not None:
                        model.add(var_a == 0)
                    elif var_b is not None:
                        model.add(var_b == 0)

            elif rule.kind == "near" and rule.weight is not None and rule.weight > 0:
                pair = (h_a, h_b) if h_a < h_b else (h_b, h_a)
                affinity_edges[pair] += rule.weight

    # Objective terms (all integer coefficients).
    objective_terms: list[cp_model.LinearExprT] = []

    normal_warmths: list[cp_model.LinearExprT] = []
    critical_warmths: list[cp_model.LinearExprT] = []

    for household in normalized.households:
        warmth_expr = sum(
            (table.warmth if table.warmth is not None else 50) * x[(household.id, table.id)]
            for table in eligible[household.id]
        )
        tier_weight = scaled_weights.tier.get(household.tier, 1)
        size = household.size if household.size > 0 else len(household.guestIds)
        objective_terms.append(tier_weight * size * warmth_expr)
        if household.tier == "normal":
            normal_warmths.append(warmth_expr)
        elif household.tier == "critical":
            critical_warmths.append(warmth_expr)

    if normal_warmths:
        normal_cost = sum(
            h.seatCost if h.seatCost > 0 else len(h.guestIds)
            for h in normalized.households
            if h.tier == "normal"
        )
        ub_normal = _warmth_upper_bound(active_tables, normal_cost)
        m_normal = model.new_int_var(0, ub_normal, "m_normal")
        for expr in normal_warmths:
            model.add(m_normal <= expr)
        objective_terms.append(scaled_weights.fairNormal * m_normal)

    if critical_warmths:
        critical_cost = sum(
            h.seatCost if h.seatCost > 0 else len(h.guestIds)
            for h in normalized.households
            if h.tier == "critical"
        )
        safe_tables = [
            t
            for t in active_tables
            if is_table_draught_safe(t, normalized.options.draughtThreshold)
        ]
        ub_critical = _warmth_upper_bound(safe_tables or active_tables, critical_cost)
        m_critical = model.new_int_var(0, ub_critical, "m_critical")
        for expr in critical_warmths:
            model.add(m_critical <= expr)
        objective_terms.append(scaled_weights.fairCritical * m_critical)

    for (h_a, h_b), edge_weight in affinity_edges.items():
        for table in eligible[h_a]:
            if (h_b, table.id) not in x:
                continue
            y_pair_t = model.new_bool_var(f"y_{h_a}_{h_b}_{table.id}")
            model.add(y_pair_t <= x[(h_a, table.id)])
            model.add(y_pair_t <= x[(h_b, table.id)])
            objective_terms.append(scaled_weights.affinity * edge_weight * y_pair_t)

    # Side cohesion: gentle integer penalty when bride and groom households share a table.
    bride_ids = {h.id for h in normalized.households if h.side == "bride"}
    groom_ids = {h.id for h in normalized.households if h.side == "groom"}
    for table in active_tables:
        bride_vars = [x[(hid, table.id)] for hid in bride_ids if (hid, table.id) in x]
        groom_vars = [x[(hid, table.id)] for hid in groom_ids if (hid, table.id) in x]
        if bride_vars and groom_vars:
            has_bride = model.new_bool_var(f"has_bride_{table.id}")
            has_groom = model.new_bool_var(f"has_groom_{table.id}")
            mixed = model.new_bool_var(f"mixed_{table.id}")
            for b_var in bride_vars:
                model.add(b_var <= has_bride)
            model.add(has_bride <= sum(bride_vars))
            for g_var in groom_vars:
                model.add(g_var <= has_groom)
            model.add(has_groom <= sum(groom_vars))
            model.add(has_bride + has_groom - 1 <= mixed)
            objective_terms.append(-_SIDE_PENALTY * mixed)

        # Slack preference: reward tables that keep >= 1 spare seat.
        load_vars = [
            h.seatCost * x[(h.id, table.id)]
            for h in normalized.households
            if (h.id, table.id) in x
        ]
        if load_vars and scaled_weights.slack > 0:
            has_slack = model.new_bool_var(f"slack_{table.id}")
            model.add(sum(load_vars) <= table.capacity - 1).only_enforce_if(has_slack)
            objective_terms.append(scaled_weights.slack * has_slack)

    # Repair mode: hints, move penalties, and optional move budget.
    if prev is not None:
        moved_bools: list[cp_model.IntVar] = []
        for household in normalized.households:
            prev_table_id = prev.assignments.get(household.id)
            if prev_table_id is None:
                continue
            prev_var = x.get((household.id, prev_table_id))
            moved = model.new_bool_var(f"moved_{household.id}")
            if prev_var is not None:
                model.add_hint(prev_var, 1)
                model.add(moved >= 1 - prev_var)
            else:
                model.add(moved == 1)
            moved_bools.append(moved)
            objective_terms.append(-scaled_weights.move * household.seatCost * moved)
        if max_moves is not None and moved_bools:
            model.add(sum(moved_bools) <= max_moves)

    model.maximize(sum(objective_terms))

    setup_elapsed = time.perf_counter() - started_at
    solver_budget = max(0.05, float(normalized.options.timeLimitSec) - setup_elapsed - 0.35)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = solver_budget
    solver.parameters.random_seed = normalized.seed
    solver.parameters.num_workers = normalized.options.workers
    solver.parameters.relative_gap_limit = 0.01

    raw_status = solver.solve(model)
    elapsed_ms = int((time.perf_counter() - started_at) * 1000)

    if raw_status == cp_model.INFEASIBLE:
        return Solution(
            status="infeasible",
            engine="cpsat",
            seed=normalized.seed,
            assignments={},
            metrics=Metrics(solveMs=elapsed_ms),
            diagnostics=_build_infeasible_diagnostics(
                normalized, active_tables, guests_by_id, eligible
            ),
        )
    if raw_status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        status_name = solver.status_name(raw_status)
        is_unknown = raw_status == cp_model.UNKNOWN
        return Solution(
            status="error",
            engine="cpsat",
            seed=normalized.seed,
            assignments={},
            metrics=Metrics(solveMs=elapsed_ms),
            diagnostics=Diagnostics(
                reasons=[f"CP-SAT did not complete the solve (status: {status_name})."],
                suggestions=(
                    ["Increase the time limit or retry the solve."]
                    if is_unknown
                    else ["Correct the model before retrying the solve."]
                ),
                relaxedGroups=[],
            ),
        )

    assignments: dict[str, str] = {}
    for household in normalized.households:
        for table in eligible[household.id]:
            if solver.value(x[(household.id, table.id)]) == 1:
                assignments[household.id] = table.id
                break

    violations = verify(normalized, assignments)
    metrics = _compute_metrics(
        normalized, active_tables, assignments, guests_by_id, len(violations), elapsed_ms
    )
    if violations:
        return Solution(
            status="error",
            engine="cpsat",
            seed=normalized.seed,
            assignments=assignments,
            metrics=metrics,
            diagnostics=Diagnostics(
                reasons=[v.message for v in violations],
                suggestions=["Internal verification failed; inspect constraint modeling."],
                relaxedGroups=[],
            ),
        )

    status_str: SolutionStatus = "optimal" if raw_status == cp_model.OPTIMAL else "feasible"
    return Solution(
        status=status_str,
        engine="cpsat",
        seed=normalized.seed,
        assignments=assignments,
        metrics=metrics,
        explanations={},
        diagnostics=None,
    )
