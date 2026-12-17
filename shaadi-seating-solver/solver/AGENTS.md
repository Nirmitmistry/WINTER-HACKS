# solver/AGENTS.md

Scope: everything under `solver/`. Root `AGENTS.md` still applies.

## Module responsibilities

| Module | Owns | Must not |
|---|---|---|
| `model.py` | Types only | Contain logic beyond trivial properties |
| `io.py` | Parsing, validation errors | Import solvers |
| `physics.py` | Warmth, draught, accessibility | Know about assignments |
| `verify.py` | Every hard-rule check, `why_not` | Import `cpsat.py`, `heuristic.py` or `repair.py` |
| `cpsat.py` | CP-SAT model | Import AWS SDKs |
| `heuristic.py` | Fallback engine | Import `ortools`, numpy or pandas |
| `repair.py` | Tiers 0 to 3, diff | Move critical or pinned households |
| `explain.py` | Explanations, diagnosis | Change assignments |
| `handlers/*` | Event in, result out | Contain logic; about 30 lines each |

## Rules

- `mypy --strict` and `ruff` clean on `seating/`.
- Every public function has a docstring stating inputs, outputs and failure modes.
- Seed all randomness from `problem.seed`.
- CP-SAT coefficients must be integers; scale in one place (`cpsat.scale()`).
- Time limits come from `options.timeLimitSec`, never hard-coded.
- A change in the objective needs a before/after metrics table in the PR description.
- Do not add dependencies without asking. Check unzipped bundle size after any change to `requirements.txt` (`scripts/build_solver.sh` prints it).
