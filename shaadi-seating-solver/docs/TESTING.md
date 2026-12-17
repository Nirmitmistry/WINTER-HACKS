# Testing Strategy

`make check` must run in under 60 seconds and needs no AWS access.

## 1. Pyramid

| Layer | Tooling | Covers |
|---|---|---|
| Unit | pytest | physics (warmth/draught), eligibility, seat costs, diff builder |
| Verifier | pytest + mutation tests | Accepts valid plans, rejects every planted violation |
| Property | hypothesis | Random small problems: solver output always passes the verifier; repair never moves critical or pinned households |
| Scenario | pytest + fixtures | Named situations below |
| Performance | pytest-benchmark (marked slow) | Targets in `docs/SOLVER.md` |
| Workflow | `scripts/run_local_workflow.py` | Runs the handler chain in-process like the state machine does |
| AWS smoke | shell script | `start-execution` against the sandbox with a fixture; asserts a `READY` plan |
| UI smoke (stretch) | Playwright | Load demo, generate plan, add late RSVP, see diff |

## 2. Verifier mutation tests

Take a valid plan and apply each mutation; the verifier must report the matching violation:

1. Move a draught-sensitive household to a draught table.
2. Put both uncles at one table.
3. Overfill a table by one seat.
4. Put a wheelchair user at a non-accessible table.
5. Exceed a table's bays.
6. Drop a household from the assignments.
7. Move a pinned household.

## 3. Fixtures

| File | Purpose | Expectation |
|---|---|---|
| `tiny_feasible.json` | 12 guests, 3 tables; debugging | optimal, instant |
| `wedding_400.json` | Demo: about 118 households, 45 tables, 6 warm tables, 14 critical households, 3 wheelchair users, 1 uncle pair, 12 affinity edges | feasible, 0 violations, under 20 s |
| `all_want_warm.json` | Most households critical; stress contention | feasible or a clear diagnosis |
| `tight_capacity.json` | Guests = capacity minus 2 | feasible; repair tier 2 or diagnosis on late RSVP |
| `uncles_same_household.json` | Rule inside a household | validation error with resolution options |
| `no_accessible_table.json` | Wheelchair user, no accessible table | infeasible with suggestion |
| `late_small_family.json` | Delta: family of 3 | tier 0, 0 moves |
| `late_big_family.json` | Delta: family of 9 | tier 1 or 2, at most 4 moves |
| `late_cancellation.json` | Delta: cancel | 0 moves |
| `late_lost_table.json` | Delta: heater breaks, table loses warmth | repair without moving critical households |

`scripts/generate_fixture.py --seed 42` regenerates `wedding_400.json`. Commit the generated file; do not hand-edit.

## 4. Rules

- Never assert exact assignments from CP-SAT with more than one worker. Assert properties.
- Heuristic engine tests may assert exact output because they are seeded.
- Every bug gets a regression test before the fix.

## 5. Pre-demo checklist

- [ ] `make check` green
- [ ] AWS smoke test green on the sandbox
- [ ] Demo wedding loads and solves in under 20 s on conference wifi
- [ ] Late RSVP demo path tested three times in a row
- [ ] Offline fallback ready (recorded video, local CLI output)
