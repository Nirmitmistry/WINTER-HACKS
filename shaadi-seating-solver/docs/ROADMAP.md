# Roadmap and Tickets

Work one ticket at a time. Tag: **[MVP]** must ship, **[STRETCH]** only if time remains.
Suggested time split: P0 10%, P1 25%, P2 25%, P3 25%, P4 15%. Adjust to your real hours.

## Phase 0: Scaffold and spike

| ID | Ticket | Acceptance criteria |
|---|---|---|
| P0-1 [MVP] | Repo scaffold | `Makefile` targets from `AGENTS.md`; `solver/` package with pytest, ruff, mypy; `make check` runs green on an empty test |
| P0-2 [MVP] | Amplify Gen 2 init | Auth and a minimal Data model deploy to a personal sandbox; React app signs in |
| P0-3 [MVP] | **Lambda + OR-Tools spike** (timebox 90 min) | Python Lambda imports OR-Tools, solves a toy model, invoked by a one-state Step Functions machine in the sandbox. Record bundle size and cold-start time in `docs/ARCHITECTURE.md`. Decision: continue with CP-SAT, or switch to the heuristic engine |

## Phase 1: Solver core (local, no AWS)

| ID | Ticket | Acceptance criteria |
|---|---|---|
| P1-1 [MVP] | Data model and validation | Dataclasses match `DATA_MODEL.md`; JSON load/dump; validation errors for the edge cases in `PROBLEM.md` section 7 |
| P1-2 [MVP] | Fixture generator | `scripts/generate_fixture.py --seed 42` writes `wedding_400.json` and the edge-case fixtures deterministically |
| P1-3 [MVP] | Physics | `warmth`, `draught`, `accessible` computed per `DATA_MODEL.md` section 3; unit tests; heat values plausible on the demo hall |
| P1-4 [MVP] | Verifier and `why_not` | Independent of solver code; passes all mutation tests in `TESTING.md` |
| P1-5 [MVP] | CP-SAT, hard constraints only | `wedding_400.json` solves feasible with 0 violations in under 20 s |
| P1-6 [MVP] | Objective | Tiered warmth, max-min fairness, affinity, slack; weight profiles; metrics reported; property tests pass |
| P1-7 [MVP] | Incremental repair | Tiers 0 to 3 implemented; diff builder; late-RSVP fixtures behave as specified in `TESTING.md` |
| P1-8 [MVP] | Explain and diagnose | `explain(h)` for every household; infeasible fixtures return actionable suggestions |
| P1-9 [MVP] | CLI | `python -m seating.cli solve|late-rsvp|verify <file>` prints plan summary and metrics |
| P1-X [CONTINGENCY] | Heuristic engine | Implements the engine interface in pure Python; valid plan on `wedding_400.json`; used if P0-3 fails |

## Phase 2: AWS wiring

| ID | Ticket | Acceptance criteria |
|---|---|---|
| P2-1 [MVP] | Lambda handlers and build | `solver/handlers/*` thin wrappers; `scripts/build_solver.sh` produces `solver/dist`; handler unit tests with sample events |
| P2-2 [MVP] | Amplify Data schema | Models from `DATA_MODEL.md`; owner auth; seed script loads the demo wedding |
| P2-3 [MVP] | State machines | PlanSeating and LateRsvp defined in `backend.ts`; Retry/Catch per `WORKFLOWS.md`; deploys to sandbox |
| P2-4 [MVP] | TS Lambdas | `start-planning`, `save-plan`, `verify-plan`; least-privilege IAM; custom mutations exposed in Data |
| P2-5 [MVP] | End to end without UI | From the CLI or console: start a plan for the demo event; a `READY` Plan row appears; start LateRsvp; a `PROPOSED` plan with a diff appears |

## Phase 3: Frontend

| ID | Ticket | Acceptance criteria |
|---|---|---|
| P3-1 [MVP] | App shell and auth | Authenticator, event picker, routing |
| P3-2 [MVP] | Hall and guest editors | Place tables and sources, edit households and needs, "Load demo wedding" button |
| P3-3 [MVP] | Plan view | SVG floor plan, heat overlay, constraint checklist, explain popover |
| P3-4 [MVP] | Run and progress | Generate button, stepper driven by plan status, variant tabs |
| P3-5 [MVP] | Late RSVP flow | Drawer, run, diff view, Approve |
| P3-6 [STRETCH] | Manual override | Drag to move, live verify, lock |

## Phase 4: Polish and demo

| ID | Ticket | Acceptance criteria |
|---|---|---|
| P4-1 [MVP] | Demo mode | One click resets to the demo state; scripted late RSVP |
| P4-2 [MVP] | Empty, error and infeasible states | Each designed and tested |
| P4-3 [MVP] | Docs and assets | README screenshots, architecture diagram, 2-minute recording as backup |
| P4-4 [STRETCH] | Natural-language rule intake | Amazon Bedrock parses "keep Raju uncle away from Suresh uncle" into a draft rule the planner confirms; never auto-applied |
| P4-5 [STRETCH] | Approval step | `waitForTaskToken` flow |
| P4-6 [STRETCH] | Guest "Find my table" page | Public lookup by name; no sensitive data shown |
| P4-7 [STRETCH] | Printable place cards and table list | PDF export |

## MVP cut line

P0-1 to P0-3, P1-1 to P1-9, P2-1 to P2-5, P3-1 to P3-5, P4-1 to P4-3. Everything else is stretch.

## Risk register

| Risk | Mitigation |
|---|---|
| OR-Tools will not fit or run in Lambda | P0-3 spike first; container image; heuristic engine |
| Amplify and CDK wiring eats hours | Do P2 tickets with the docs open; keep workflows in one stack; first target is a hello-world state machine |
| Solver too slow on stage | `timeLimitSec`, hints, precomputed demo plan as fallback |
| UI scope creep | Floor plan is SVG; no editor polish until P3-5 works |
| Agent invents AWS APIs | Rule 6 in `AGENTS.md`; docs-first prompts in the playbook |
