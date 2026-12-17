# fixtures

Deterministic problem and delta files used by tests, the CLI and the demo.

| File | Purpose |
|---|---|
| `tiny_feasible.json` | 12 guests, 3 tables; debugging |
| `wedding_400.json` | The demo wedding (seed 42) |
| `all_want_warm.json` | Contention stress |
| `tight_capacity.json` | Almost no slack |
| `uncles_same_household.json` | Validation error case |
| `no_accessible_table.json` | Infeasible case |
| `late_small_family.json` | Delta: tier 0 |
| `late_big_family.json` | Delta: tier 1 or 2 |
| `late_cancellation.json` | Delta: cancel |
| `late_lost_table.json` | Delta: heater failure |

Generate with `python scripts/generate_fixture.py --seed 42`. Commit generated files; never hand-edit them. Names are synthetic. No real guest data belongs here.
