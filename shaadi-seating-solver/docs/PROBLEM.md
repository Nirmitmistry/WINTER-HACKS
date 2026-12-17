# Problem Brief

## 1. The statement

> **Shaadi Seating Solver.** Seat 400 guests at a winter wedding. Give grandparents a spot away from the draught, leave space for wheelchairs, and keep those two uncles at separate tables.
>
> **The hard part:** Finding a workable seating plan when everyone wants the same warm tables, then adjusting it when a family RSVPs at the last minute.
>
> Suggested services: Amplify, Step Functions, Lambda.

## 2. Plain-English reading

- 400 people arrive as roughly 100 to 130 family groups (households). The hall has roughly 40 to 50 round tables.
- Some tables sit near doors, windows or the kitchen pass, where cold air flows in. Others sit near heaters.
- Everyone prefers warmth, but three kinds of requirement are not preferences: grandparents (cold is a health risk), wheelchair users (they need physical room and a clear path), and two uncles who must not share a table.
- The plan must be valid on day one and must survive change.

## 3. Constraint taxonomy

| # | Requirement | Type | Formal rule | Data needed |
|---|---|---|---|---|
| C1 | Every household gets exactly one table | Hard | sum over t of x[h,t] = 1 | none |
| C2 | Table capacity | Hard | sum over h of cost(h)·x[h,t] <= cap(t) | capacities |
| C3 | Households stay together | Hard | household is the unit of assignment | household grouping |
| C4 | Draught-sensitive guests away from draught | Hard (eligibility) | x[h,t] = 0 if draught(t) > tau and h is draught-sensitive | draught model |
| C5 | Wheelchair space | Hard | table accessible, bay available, wheelchair user costs 2 seat-slots | accessibility flags, bays |
| C6 | Two uncles at separate tables | Hard | x[a,t] + x[b,t] <= 1 for all t (optionally not adjacent) | conflict pair |
| C7 | Warm tables by need | Soft, prioritised | weighted by tier: critical > high > normal | warmth per table |
| C8 | Fairness of the cold seats | Soft | maximise the minimum warmth per tier (max-min) | none |
| C9 | Affinity and sides | Soft | reward friends and family seated together | affinity edges |
| C10 | Stability on change | Soft, dominant in repair | penalise moves versus the previous plan | previous plan |
| C11 | Slack for late RSVPs | Soft | reward tables that keep at least one free seat | none |

## 4. The hard part, decomposed

### 4.1 Contention for warm tables

Suppose 6 of 45 tables are warm and draught-free, and half the guests would like one. Decisions are coupled: if critical households (grandparents) are placed late, the warm tables may already be full and C4 becomes unsatisfiable. The solver must reason about scarce tables globally, not table by table.

Fairness is a separate trap. Maximising total warmth is indifferent to *who* sits in the cold. A pure maximiser can hand the same extended family the worst tables. So we add max-min fairness inside each priority tier.

Key framing: warmth is a **scarce public good**, allocated by need first (tiers), fairness second (max-min), preference third (soft weights).

### 4.2 The late RSVP

By the time a family RSVPs late, place cards are printed and relatives have been told where they sit. The cost of change is social, not computational. A "better" plan that moves 60 people is worse than a slightly weaker plan that moves 2.

So repair uses a different objective: minimise moves, never move critical or pinned households, and prefer moving flexible ones. The plan also reserves **slack** up front (spare seats spread across many tables) so most late RSVPs are absorbed with zero moves.

Late events to support: new household, party size change, cancellation, new rule, lost table (for example a broken heater).

### 4.3 Why naive approaches fail

| Approach | Failure |
|---|---|
| Spreadsheet by hand | Does not scale; one change cascades |
| Greedy placement | Order dependent; cannot prove infeasibility; fails on tight instances |
| Re-run annealing from scratch on every change | High score, but reshuffles everyone |
| Ask an LLM to "just seat them" | No guarantees, nondeterministic, cannot be verified |

LLMs are still useful at the edges (parsing rules from free text, drafting explanations) but must not be the solver. See the stretch goals in `docs/ROADMAP.md`.

## 5. Complexity note

Seating with conflicts generalises bin packing and graph partitioning, so it is NP-hard in general. After grouping guests into households the instance is about 120 items and 45 bins, which modern CP-SAT solvers handle in seconds. We need correct modelling, not approximation theory.

## 6. Assumptions (confirm or override)

| ID | Assumption | Default |
|---|---|---|
| A1 | Tables are round | capacity 10, configurable per table |
| A2 | Hall layout comes as coordinates in metres | demo uses a generated layout |
| A3 | Households are atomic | split only if the planner marks `splittable` |
| A4 | "Grandparents" means guests flagged `draught_sensitive` | age >= 70 suggests the flag; planner confirms |
| A5 | Warmth model | heaters add, draughts subtract, linear falloff to a radius; clamp 0..100 |
| A6 | Draught threshold for sensitive guests | draught <= 0.30 on a 0..1 scale |
| A7 | Wheelchair user | accessible table, one bay, costs 2 seat-slots, companions at the same table |
| A8 | "Uncles apart" | different tables; default also at least 4 m apart (configurable) |
| A9 | Late RSVP never displaces critical or pinned households | enforced |
| A10 | Capacity slack | total capacity >= 1.08 × guests recommended; warn below |

## 7. Edge cases

- Both uncles live in the same household: validation error with resolution options (split household, drop rule, confirm).
- More wheelchair users than total bays: infeasible; diagnosis suggests adding bays or accessible tables.
- Every accessible table is in a draught zone and an elderly wheelchair user needs both: conflict between C4 and C5; suggest moving a heater or relaxing tau.
- A household larger than any table: needs `splittable` with sub-groups at adjacent tables.
- A late household larger than any free block: goes to repair tier 1 or 2.
- Cancellations leave holes: do not reshuffle; offer an optional "compaction" suggestion only.
- Rules that reference guests who later cancel: auto-deactivate and tell the planner.
- Duplicate names: identity is always the ID, never the name.

## 8. Success metrics

| Metric | Target |
|---|---|
| Hard-constraint violations | 0, always |
| Critical households at draught-safe tables | 100% |
| Max-min warmth of the normal tier | maximised, reported |
| Full solve time on the 400-guest fixture | <= 20 s |
| Late RSVP absorbed with 0 moves | >= 80% of typical cases |
| Late RSVP needing moves | <= 4 households moved |
| Every placement explainable | yes |

## 9. Non-goals

Chair-level arrangement within a table, dietary planning, payments, multi-event support, real-time collaborative editing (last write wins is fine).

## 10. Glossary

- **Household**: guests who must sit together; the unit of assignment.
- **Tier**: priority class: `critical` (draught-sensitive, infants, medical), `high` (hosts, VIPs), `normal`.
- **Warmth**: 0..100 score per table from heaters minus draughts.
- **Pinned**: household locked to a table; never moved by repair.
- **Slack**: free seats deliberately spread across tables to absorb late RSVPs.
- **Delta**: a late change event (RSVP, cancellation, new rule, lost table).
