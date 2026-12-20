# Shaadi Seating Solver

**Project links:** [GitHub repository](https://github.com/Nirmitmistry/WINTER-HACKS) ·
[Project directory](https://github.com/Nirmitmistry/WINTER-HACKS/tree/main/shaadi-seating-solver) ·
[Two-minute demo guide](docs/DEMO.md)

**A constraint-based wedding seating planner for a 400-guest winter wedding.**
It keeps vulnerable guests away from draughts, reserves accessible seating for
wheelchair users, keeps protected households together, separates specified
guests, and uses scarce warm tables fairly. When an RSVP changes, it proposes a
low-disruption repair for the planner to review.

## What the demo does

- Loads synthetic 400-guest, small, and edge-case fixtures.
- Creates and reopens local wedding events, with guests, households, hall
  tables, and supported rules saved in SQLite.
- Solves with OR-Tools CP-SAT under hard seating constraints and selectable
  `balanced`, `warmth_first`, and `affinity_first` objective profiles.
- Independently verifies every feasible plan before it is presented or saved.
- Shows table placements, guest/table counts, accessible table and wheelchair
  bay counts, warmth and capacity metrics, and household placement explanations.
- Creates a late-RSVP repair proposal, shows moved households and affected
  guests, then lets the planner explicitly accept or reject it.
- Saves repair decisions and plan history locally.

Hard constraints are never traded for a better score. If the solver proves the
problem infeasible, the UI shows diagnosis and suggestions. A timeout or solver
error is not presented as proven infeasibility.

## Architecture

### Working local demo

```mermaid
flowchart LR
  UI[React + Vite planner] -->|HTTP via Vite proxy| API[Local Python HTTP adapter]
  API -->|solve / repair| APP[Python application boundary]
  APP --> CP[OR-Tools CP-SAT]
  APP --> VERIFY[Independent verifier]
  API --> DB[(Local SQLite events, plans, repairs)]
  CP --> UI
  VERIFY --> UI
```

The local app is the primary demo and needs no AWS account, cloud credentials,
or deployed services. The development server defaults to
`.local/shaadi.sqlite3`. Keep that file if you want to retain demo events.

### AWS direction and current status

The project was designed for **AWS Amplify, Step Functions, and Lambda**. The
React client has explicit cloud mode and Amplify Auth client integration. The
Python repository also contains provider-injected DynamoDB/S3 adapters,
composition code, and Lambda-shaped API/worker handlers with local fake-based
tests. These are integration foundations only:

- There is no deployed Amplify app, Cognito User Pool, API Gateway, Lambda,
  DynamoDB table, S3 bucket, Step Functions state machine, or IAM policy.
- No production Cognito/JWKS credential verifier or Step Functions execution
  starter is implemented.
- The normal local development path uses the existing Python adapter and
  SQLite; it does not silently switch to AWS.
- No live AWS behavior, account eligibility, or cost has been verified.

See [production architecture](docs/PRODUCTION_ARCHITECTURE.md), [cloud API
contract](docs/CLOUD_API_CONTRACT.md), [cloud data model](docs/CLOUD_DATA_MODEL.md),
and [deployment status](docs/DEPLOYMENT.md) for the proposed design and exact
limitations. Do not run `make sandbox` for the local demo; it creates cloud
resources.

## How optimization works

1. Parse and normalize the complete problem. Household `size` and `seatCost`
   are derived from guest membership and accessibility needs; hall geometry
   determines table warmth and draught unless an explicit override is used.
2. Build a CP-SAT model. It keeps households atomic, enforces capacity,
   accessible-table and wheelchair-bay requirements, reserved tables, pins,
   together/separate/avoid-table rules, and draught protection.
3. Optimize soft goals such as warmth allocation, fairness by priority tier,
   and affinity using the selected profile. Profiles change objective weights,
   not hard rules.
4. Independently verify feasible assignments before display or persistence.
5. For late RSVPs, try documented repair tiers to minimize movement while
   preserving critical and pinned placements. An unsafe or infeasible repair
   remains a proposal/error for review; the solver does not silently relax hard
   constraints or replace the accepted plan.

The solver is in [`solver/seating/`](solver/seating/). The independent verifier
is [`solver/seating/verify.py`](solver/seating/verify.py). See
[`docs/SOLVER.md`](docs/SOLVER.md) and [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)
for the complete model and constraints.

## Technology

- Frontend: React 18, TypeScript, Vite, Vitest.
- Backend and solver: Python 3.12, OR-Tools CP-SAT, independent Python verifier.
- Local persistence: SQLite for events/plans/repair history; separate local
  durable workflow storage is used by cloud-boundary tests.
- Cloud direction: Amplify Auth/Hosting, API Gateway, Lambda, DynamoDB, S3, and
  Step Functions, subject to account eligibility, security review, and cost
  approval. No cloud infrastructure is deployed.

## Run locally

Prerequisites: Node.js 20+ and Python 3.12. From the repository root:

```bash
make setup
```

Then start the Python adapter and Vite in **separate terminals**, both from the
repository root:

```bash
solver/.venv/bin/python scripts/dev_solver_server.py
```

```bash
npm run dev
```

Open the URL printed by Vite (normally `http://localhost:5173`). Local mode is
the default. The first terminal reports the Python adapter address, normally
`http://127.0.0.1:8765`.

To use a different local SQLite file, set `SHAADI_DB_PATH` only for the Python
server command. For example:

```bash
SHAADI_DB_PATH=/tmp/shaadi-demo.sqlite3 solver/.venv/bin/python scripts/dev_solver_server.py
```

This keeps the demo data isolated from the default local database.

## Judge demo (about two minutes)

1. Start both local processes above and open the Vite page.
2. In the **Demo fixture** control, select **Winter wedding · 400 guests**.
3. Choose **New event** and create an event from that fixture. Wait for the save
   indicator to confirm it is saved.
4. Open **Seating plan** and choose **Solve seating**. Show the plan status,
   household placements, warmth/capacity metrics, and independent-verification
   message.
5. Point to accessible tables and wheelchair bays, then open a household
   explanation. Show how constraints and remaining warmer capacity shaped its
   placement.
6. Open **Late RSVP / repair**, add the demo family/guest delta, and submit a
   repair. Show the proposed moves, affected guest count, and explanation.
7. Explicitly accept or reject the proposal. Confirm the saved status and
   repair history, then switch away and reopen the event to demonstrate local
   persistence.

For a short machine-readable 400-guest solver + independent-verifier check, run
from the repository root:

```bash
PYTHONPATH=solver solver/.venv/bin/python - <<'PY'
from pathlib import Path
from seating.io import load_problem
from seating.cpsat import solve
from seating.verify import verify

problem = load_problem(Path("fixtures/wedding_400.json"))
solution = solve(problem)
violations = verify(problem, solution.assignments) if solution.status in {"optimal", "feasible"} else []
print({"status": solution.status, "guests": len(problem.guests), "households": len(problem.households), "tables": len(problem.tables), "solver_ms": solution.metrics.solveMs, "violations": len(violations)})
assert solution.status in {"optimal", "feasible"} and not violations
PY
```

## Verification commands

```bash
make check
npm test
npm run build
npm run lint
npm run typecheck
git diff --check
```

`npm test` includes the local Vite/Python proxy integration test and may require
permission to bind to loopback on restricted machines. `make check` runs the
backend suite, Ruff, strict mypy, and frontend lint.

Last local verification: `make check` passed with 383 backend tests; `npm test`
passed with 143 frontend tests plus the Vite/Python proxy integration; build,
lint, typecheck and `git diff --check` passed. The 400-guest fixture returned a
feasible result with all 118 households assigned, 45 tables, and zero
independent-verifier violations in about 19.7 seconds on the local host. Solve
time varies by machine and run.

## Known limitations

- Local HTTP mode is for development/demo use and is not authenticated or
  internet-facing.
- Cloud mode cannot reach a deployed backend because no cloud application
  infrastructure or production token verifier exists.
- DynamoDB/S3 and AWS runtime code is fake/local tested only; no AWS calls or
  live transaction tests have been made.
- Solver results can vary between runs; correctness is established by hard
  constraints and the independent verifier, not identical seating snapshots.
- The 400-guest fixture is synthetic. Do not add real guest information to
  fixtures, logs, screenshots, or public submissions.
