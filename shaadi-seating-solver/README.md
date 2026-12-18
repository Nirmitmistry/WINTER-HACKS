# Shaadi Seating Solver

> Seat 400 guests at a winter wedding: grandparents away from the draught, room for wheelchairs, two uncles at separate tables, and a fast, low-disruption re-plan when a family RSVPs at the last minute.

Built for **AWS Winter Hacks** on **AWS Amplify (Gen 2)**, **AWS Step Functions** and **AWS Lambda**.

## The idea in 30 seconds

Seating is not a preference problem. It is a **scarce-resource allocation problem with rules that can never be broken**. Warm, draught-free tables are rare and everyone wants them. So:

1. Turn the rules into **hard constraints** (never violated) and **soft goals** (optimised).
2. Allocate warmth by **need first, fairness second**: vulnerable guests get protected tables, everyone else shares the cold seats fairly.
3. Solve with a real constraint solver (OR-Tools CP-SAT), then **verify** the result with an independent checker.
4. Treat a late RSVP as a **minimum-disruption repair**, not a fresh solve: absorb into spare seats first, swap locally next, re-solve only as a last resort.

## Architecture

```mermaid
flowchart LR
  U["Planner UI<br/>React on Amplify Hosting"] -->|GraphQL| D[("Amplify Data<br/>AppSync + DynamoDB")]
  U -->|sign-in| A["Amplify Auth<br/>Cognito"]
  D -->|custom mutation| S["start-planning<br/>Lambda TS"]
  S -->|StartExecution| W{{"Step Functions<br/>PlanSeating / LateRsvp"}}
  W --> P["Python Lambdas<br/>normalize, solve, verify, explain"]
  W --> V["save-plan<br/>Lambda TS"]
  V --> D
  D -.->|subscription| U
```

Details: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/WORKFLOWS.md](docs/WORKFLOWS.md).

## Repo layout

```
.
├── AGENTS.md              # rules for any coding agent
├── CLAUDE.md              # Claude Code entry point (imports AGENTS.md)
├── README.md
├── Makefile               # setup | test | lint | check | solve | build-solver | sandbox
├── amplify/               # Amplify Gen 2 backend (TypeScript + CDK)
│   ├── backend.ts
│   ├── auth/resource.ts
│   ├── data/resource.ts
│   ├── functions/{start-planning,save-plan,verify-plan}/
│   └── README.md
├── solver/                # Python 3.12 core + Lambda handlers
│   ├── seating/           # pure logic, no AWS imports
│   ├── handlers/          # thin Lambda entry points
│   ├── tests/
│   ├── AGENTS.md
│   └── README.md
├── src/                   # React + TypeScript frontend (Vite)
│   └── README.md
├── fixtures/              # demo wedding + edge-case problems + late-RSVP deltas
├── scripts/               # fixture generator, local workflow runner, build script
└── docs/
```

## Quick start

Prerequisites: Node 20+, Python 3.12, an AWS account with credentials configured.

```bash
make setup                 # npm install + python venv + dev deps
make test                  # solver unit + property tests (no AWS needed)
make solve FIXTURE=fixtures/wedding_400.json    # solve locally, prints plan + metrics
make sandbox               # deploy a personal Amplify sandbox (npx ampx sandbox)
npm run dev                # frontend against the sandbox
```

### Local frontend MVP

The current frontend uses the local Python application boundary and checked-in
synthetic fixtures; it does not require an Amplify sandbox. Install dependencies
once with `npm install`, then run these commands in separate terminals from this
directory:

```bash
solver/.venv/bin/python scripts/dev_solver_server.py
npm run dev
```

Open the Vite URL printed by the second command. The seating page sends the selected
fixture to the Python CP-SAT solver through the local `/api` proxy. Solver failures
are shown as errors; canned plans are not used as successful solver results.
The Python adapter also stores local event data and seating-plan history in
`.local/shaadi.sqlite3`; see [docs/LOCAL_PERSISTENCE.md](docs/LOCAL_PERSISTENCE.md).

Commands are created in ticket P0-1 of the roadmap; this README is the target state.

## Documentation

| Doc | Read it for |
|---|---|
| [docs/PROBLEM.md](docs/PROBLEM.md) | The problem in depth, constraints, assumptions, edge cases |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | AWS design, flows, IAM, decisions |
| [docs/DATA_MODEL.md](docs/DATA_MODEL.md) | Entities, Amplify schema, solver JSON contracts |
| [docs/SOLVER.md](docs/SOLVER.md) | Math model, objective, incremental repair, fallbacks |
| [docs/WORKFLOWS.md](docs/WORKFLOWS.md) | Step Functions state machines |
| [docs/FRONTEND.md](docs/FRONTEND.md) | Screens, components, interactions |
| [docs/TESTING.md](docs/TESTING.md) | Test strategy and fixtures |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Phased tickets with acceptance criteria |
| [docs/DEMO.md](docs/DEMO.md) | Demo script and judge Q&A |
| [docs/AGENT_PLAYBOOK.md](docs/AGENT_PLAYBOOK.md) | How to drive a coding agent through this repo |

## Build status

- [ ] P0 Spike: OR-Tools runs inside Lambda, invoked by Step Functions
- [ ] P1 Solver core: model, verifier, CP-SAT, repair
- [ ] P2 AWS wiring: handlers, state machines, Amplify Data
- [ ] P3 Frontend: floor plan, plan view, late RSVP, diff
- [ ] P4 Polish: demo mode, screenshots, recording
