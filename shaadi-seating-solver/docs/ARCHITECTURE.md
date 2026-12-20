# Architecture

> **Legacy architecture sketch — superseded.** This original sketch predates the
> single-owner cloud API and Free Plan cost review. Do not use its Amplify Data,
> AppSync, direct browser data access, mutation or subscription flows as the
> current target. The current provider-independent and AWS target is documented
> in [PRODUCTION_ARCHITECTURE.md](PRODUCTION_ARCHITECTURE.md) and
> [CLOUD_IMPLEMENTATION_PLAN.md](CLOUD_IMPLEMENTATION_PLAN.md). Deployment still
> requires account/Region/feature verification and explicit resource approval.

## 1. Overview

```mermaid
flowchart TB
  subgraph Client
    UI["React app<br/>Amplify Hosting"]
  end
  subgraph Amplify["Amplify Gen 2 backend"]
    AUTH["Auth<br/>Cognito"]
    DATA[("Data<br/>AppSync + DynamoDB")]
    SP["start-planning<br/>Lambda TS"]
    SAVE["save-plan<br/>Lambda TS"]
    VER["verify-plan<br/>Lambda TS"]
  end
  subgraph Workflows["Step Functions (Standard)"]
    PS{{"PlanSeating"}}
    LR{{"LateRsvp"}}
  end
  subgraph Solver["Python 3.12 Lambdas"]
    N["normalize"]
    SO["solve"]
    SEL["select-best"]
    REP["repair"]
    PV["verify"]
    DG["diagnose"]
  end
  UI --> AUTH
  UI <--> DATA
  DATA --> SP
  SP --> PS
  SP --> LR
  PS --> N --> SO --> SEL --> SAVE
  LR --> REP --> PV --> SAVE
  SEL --> DG
  SAVE --> DATA
  UI --> VER --> PV
```

## 2. Components

| Component | Tech | Responsibility |
|---|---|---|
| Frontend | React, TypeScript, Vite, Amplify UI | Hall editor, guest editor, plan view, late RSVP, diff |
| Amplify Auth | Cognito | Planner sign-in; owner-based data access |
| Amplify Data | AppSync + DynamoDB | Events, tables, households, guests, rules, plans |
| start-planning | TS Lambda | Loads event data, builds the solver `Problem`, starts a state machine, returns the plan ID |
| save-plan | TS Lambda | Writes the final `Plan` row through the Amplify Data client |
| verify-plan | TS Lambda | Thin proxy that synchronously invokes the Python verifier for manual-override checks |
| Python Lambdas | Python 3.12 | Normalise, solve, select, repair, verify, diagnose (all call `solver/seating`) |
| PlanSeating | Step Functions Standard | Full plan: normalise, solve variants in parallel, select, save |
| LateRsvp | Step Functions Standard | Tiered repair: insert, local repair, stable re-solve, verify, diff, save |

The browser never calls Python Lambdas directly. Everything goes through Amplify Data custom operations backed by TypeScript functions. This keeps cross-runtime wiring in one place.

## 3. Flows

### 3.1 Generate a plan

```mermaid
sequenceDiagram
  participant UI as React UI
  participant AS as AppSync
  participant SP as start-planning
  participant SF as Step Functions
  participant PY as Python Lambdas
  participant SV as save-plan
  UI->>AS: mutation requestPlan(eventId)
  AS->>SP: invoke
  SP->>AS: load event, tables, households, rules
  SP->>SF: StartExecution(problem)
  SP-->>UI: planId, status RUNNING
  SF->>PY: normalize, solve x3, select-best
  SF->>SV: save-plan(solution)
  SV->>AS: update Plan status READY
  AS-->>UI: subscription update
```

### 3.2 Late RSVP

1. Planner adds a delta (new household, size change, cancellation, new rule, lost table).
2. `start-planning` packages `{problem, previousPlan, delta}` and starts `LateRsvp`.
3. The workflow tries tier 0 (zero-move insert), tier 1 (bounded local repair), tier 2 (stable re-solve), tier 3 (diagnose).
4. A `PROPOSED` plan with a diff is saved. The planner approves; the plan becomes `COMMITTED`.

### 3.3 Manual override

Planner drags a household to another table. UI calls `verifyPlan(planId, assignments)`, shows violations instantly, and locks the household (pinned) on accept.

## 4. Limits and sizing

| Topic | Value | Consequence |
|---|---|---|
| Step Functions payload | 256 KiB per state input/output | 400 guests fit inline (about 100 KB). Switch to S3 pointers if a payload exceeds about 200 KB |
| Lambda sync payload | 6 MB | Not a constraint here |
| DynamoDB item | 400 KB | Plan assignments (about 120 entries) stored in a JSON field are tiny |
| Solver Lambda memory | start at 3008 MB | CPU scales with memory; set CP-SAT workers accordingly |
| Solver timeout | 120 s Lambda, 20 s solver budget | Solver budget is a parameter, not a Lambda limit |

## 5. Error handling

- Retries on `Lambda.ServiceException`, `Lambda.AWSLambdaException`, `Lambda.SdkClientException`, `Lambda.TooManyRequestsException` with exponential backoff.
- A solver variant that errors is caught and returned as `{status: "error"}`; the other variants continue.
- **Infeasible is data, not failure.** The execution succeeds, the plan is saved with `INFEASIBLE` and `diagnostics`.
- A real technical failure writes `ERROR` to the plan through a `Catch` branch so the UI never spins forever.

## 6. Security

- Cognito sign-in; owner-based authorization on every model.
- Least-privilege IAM: `start-planning` may only `states:StartExecution` on the two state machines; `verify-plan` may only `lambda:InvokeFunction` on the verifier.
- No guest names in logs. Logs carry execution ID, plan ID, counts and timings.

## 7. Observability

- CloudWatch Logs with structured JSON.
- The Step Functions execution graph doubles as a demo asset: tier 0, 1, 2 visible as states.
- Optional: X-Ray tracing.

## 8. Cost

Fully serverless. The demo costs cents. Set an AWS budget alert anyway and delete the sandbox when you are done.

## 9. Decision log

| ID | Decision | Why | Revisit if |
|---|---|---|---|
| D1 | Python + OR-Tools CP-SAT | Provable feasibility, fast on this size, natural fit for repair | Bundle will not run in Lambda (use the heuristic engine) |
| D2 | Standard, not Express workflows | Visual history, task tokens for approval, runtime in seconds so cost is trivial | Never for this scope |
| D3 | Inline payloads | Simpler, fits the limit | Guest count grows 3x or more |
| D4 | Python Lambdas defined with CDK in `backend.ts` | Amplify `defineFunction` targets Node | Amplify adds first-class Python |
| D5 | Household is the atomic unit | Matches reality, shrinks the search space 3 to 4x | Large households need splitting |
| D6 | Independent verifier | Catches solver and modelling bugs | Never |
| D7 | Solve 3 weight profiles in a Map state | Shows off Step Functions, gives the planner choice | Solve time becomes an issue |
