# Solver Design

Engine interface (both engines implement it):

```python
def solve(problem: Problem, prev: Solution | None = None, delta: Delta | None = None) -> Solution: ...
def verify(problem: Problem, assignments: dict[str, str]) -> list[Violation]: ...
def why_not(problem: Problem, assignments: dict[str, str], household: str, table: str) -> str | None: ...
```

Engines: `cpsat` (primary), `heuristic` (pure Python fallback, no native dependencies).

## 1. Model

Sets: households H, tables T (non-reserved).
Constants: `size[h]` (people), `cost[h]` (seat cost), `cap[t]`, `warmth[t]` in 0..100, `draught[t]` in 0..1, `tier[h]`.
Variables: `x[h,t]` boolean, 1 if household h sits at table t.

### Hard constraints

```
C1  sum_t x[h,t] = 1                                      for each h
C2  sum_h cost[h] * x[h,t] <= cap[t]                       for each t
C4  x[h,t] = 0   if h has a draught_sensitive guest and draught[t] > tau
C5  x[h,t] = 0   if h has a wheelchair user and not accessible[t]
    sum_{h with wheelchair} x[h,t] <= bays[t]              for each t
C6  x[a,t] + x[b,t] <= 1                                   for each separate-pair (a,b), each t
    x[a,t] + x[b,t'] <= 1  for t != t' with dist(t,t') < minDistance   (if configured)
Pin x[h,pinned[h]] = 1                                     for pinned households
```

### Objective (integers, maximise)

```
  sum_h  w_tier[h] * size[h] * W(h)                       # tiered warmth, W(h) = sum_t warmth[t] * x[h,t]
+ W_FAIR_NORMAL   * m_normal                              # max-min fairness, normal tier
+ W_FAIR_CRITICAL * m_critical                            # max-min fairness, critical tier
+ W_AFF  * sum_{(a,b) in E} aff[a,b] * y[a,b]             # y[a,b] <= 1 if same table (only explicit edges)
+ W_SIDE * (households seated with their side's majority)   # optional
+ W_SLACK * sum_t hasSlack[t]                             # tables keeping >= 1 free seat
- W_MOVE  * sum_h cost[h] * moved[h]                      # repair mode only
```

Linking constraints:

```
m_normal   <= W(h)  for each normal-tier h            # linear max-min trick
m_critical <= W(h)  for each critical-tier h
y[a,b,t] <= x[a,t],  y[a,b,t] <= x[b,t]   for each t;   y[a,b] = sum_t y[a,b,t]     # 1 only if a and b share table t
hasSlack[t]  =>  load[t] <= cap[t] - 1                # add(...).only_enforce_if(hasSlack[t])
moved[h] >= 1 - x[h, prevTable[h]]
```

Default weights live in `Problem.weights` (see `docs/DATA_MODEL.md`). Profiles:

| Profile | Change versus balanced |
|---|---|
| balanced | defaults |
| warmth_first | tier weights x2, fairness x2, affinity /2 |
| affinity_first | affinity x4, fairness /2 |

### CP-SAT skeleton

```python
from ortools.sat.python import cp_model   # use snake_case API of the pinned version

m = cp_model.CpModel()
x = {(h, t): m.new_bool_var(f"x_{h}_{t}") for h in H for t in eligible[h]}
for h in H:
    m.add_exactly_one(x[h, t] for t in eligible[h])
for t in T:
    m.add(sum(cost[h] * x[h, t] for h in H if (h, t) in x) <= cap[t])
for a, b in separate_pairs:
    for t in T:
        if (a, t) in x and (b, t) in x:
            m.add(x[a, t] + x[b, t] <= 1)
# ... objective terms ...
s = cp_model.CpSolver()
s.parameters.max_time_in_seconds = options.timeLimitSec
s.parameters.random_seed = problem.seed
s.parameters.num_workers = options.workers      # match Lambda vCPUs
status = s.solve(m)
```

Only create `x[h,t]` for eligible pairs. Eligibility pruning (C4, C5, reserved tables) shrinks the model before search.

## 2. Allocating warmth: need, then fairness, then preference

1. **Need** is a hard filter: critical households can only use draught-safe tables, so those tables are claimed by constraint, not by luck.
2. **Fairness** is max-min inside each tier so no family is systematically stuck in the cold.
3. **Preference** (affinity, side, slack) fills in what is left.

Optional mitigation output: for households at tables below a warmth threshold, flag "offer blankets" so the planner can act.

## 3. Incremental repair (late RSVP)

```
repair(prev, delta):
  problem' = apply(delta, problem)
  # Tier 0: zero-move insert
  place only the new/changed households in free capacity; keep everyone else fixed.
  if feasible: return diff (moves = 0)
  # Tier 1: bounded local repair
  for K in (2, 4, 8):
      solve with  sum_h moved[h] <= K,  critical and pinned households fixed,  hint = prev
      if feasible: return diff
  # Tier 2: stable re-solve
  solve with large W_MOVE, no cap on moves, critical and pinned fixed, hint = prev
  if feasible: return diff
  # Tier 3: diagnose
  return infeasible + diagnostics + suggestions
```

Move cost: critical and pinned = infinite (fixed); high = 3 × size; normal = 1 × size. Prefer moving small, flexible, normal-tier households.

Delta handling:

| Delta | Handling |
|---|---|
| add_household | tier 0 insert, else tiers 1 to 3 |
| resize (+) | treat as remove + add for that household, but cost the move as 0 if it stays |
| resize (-) / cancel | free seats; no moves; offer optional compaction |
| add_rule | check violations; repair only the violating households |
| remove_table | households at that table become unassigned; tiers 0 to 3 |

**Slack seeding.** Spread free seats up front (`W_SLACK`) so tier 0 succeeds most of the time. This is the cheapest way to make the plan robust.

## 4. Infeasibility diagnosis

Run a short feasibility-only solve with each rule group relaxed one at a time (draught, wheelchair, separation, capacity, pins). The groups whose relaxation restores feasibility are the culprits. Translate to suggestions:

- "Add 1 accessible table or 1 wheelchair bay."
- "Move heater H2 two metres toward T05 to create 2 more draught-safe tables."
- "Raise draught tolerance from 0.30 to 0.35 for 1 household (name the household)."
- "Split household H41 (14 people) across adjacent tables T12 and T13."

## 5. Explainability

`explain(h)` returns the chosen table and its warmth rank among warmer tables that are statically eligible and have room under the current assignments. `whyNotBetter` lists up to 3 warmer theoretical candidates that are blocked by eligibility rules or current occupancy, with the first blocking reason from `why_not` (capacity, draught, separation from X, accessibility, pinned). This keeps full tables out of the available-table rank while still explaining why a warmer option was not chosen. The UI shows this in a popover. This is the main trust feature in the demo.

## 6. Heuristic engine (fallback)

Used if CP-SAT cannot be packaged for Lambda in the P0-3 timebox, and as the cross-check in tests.

1. **Construct**: order households most-constrained first (wheelchair, critical, separation partners, large). Place each at the best eligible table with room; on dead end, backtrack by evicting the lowest-tier household at that table (bounded depth).
2. **Improve**: seeded simulated annealing with moves "relocate household" and "swap two households", never leaving feasibility; objective as above; time budget from `timeLimitSec`.
3. **Repair**: same moves with a move penalty, critical and pinned frozen.

Pure Python, standard library only. Expect lower scores than CP-SAT but a valid plan.

## 7. Performance targets

| Operation | Target |
|---|---|
| Normalize 400 guests | < 100 ms |
| Full solve (CP-SAT, 2 workers) | <= 20 s, usually under 10 s |
| Tier 0 insert | < 1 s |
| Tier 1 to 2 repair | <= 5 s each |
| Verify | < 50 ms |

If CP-SAT is slow: prune eligibility harder, add symmetry breaking between interchangeable tables, give a hint from the heuristic engine, lower `timeLimitSec` and accept `feasible` over `optimal`.

## 8. Determinism

Multi-worker CP-SAT with a time limit is not guaranteed bit-identical between runs. Use `workers = 1` and a fixed seed for reproducible debugging and demos; in tests assert properties, not exact assignments.
