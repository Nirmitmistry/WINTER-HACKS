# Asynchronous solve and repair workflow proposal

**Status: approved target workflow design; no Step Functions or Lambda workflow is deployed. Initial AWS spend authorization is ₹0; deployment is blocked pending account, Region and cost checks.**

The solver itself remains synchronous and AWS-independent. The cloud API makes
solve and repair asynchronous by recording a job, starting a Step Functions
Standard execution, and returning a job ID. Job states and plans are durable in
DynamoDB. Workflow inputs contain IDs and revision numbers, not guest records.
The event has one owner; authorization uses verified Cognito JWT claims. The
frontend polls job status. Collaboration and real-time subscriptions are deferred.

## Workflow envelope

The API writes the complete request and event revision to durable records before
starting the workflow. Step Functions receives only:

```json
{
  "jobId": "job_01J...",
  "eventId": "evt_01J...",
  "sourceRevision": 12,
  "kind": "solve",
  "variant": "balanced"
}
```

The execution name is derived from the durable job ID. The 400-guest problem,
guest names, accessibility needs, deltas and explanations are retrieved by
authorized service tasks from DynamoDB (or an encrypted S3 snapshot reference).
Workflow states carry only IDs, status codes and bounded metrics. The 256 KiB
Step Functions limit therefore does not depend on event size.

## Solve lifecycle

```mermaid
sequenceDiagram
  actor Planner
  participant UI as React app
  participant API as HTTP API + API Lambda
  participant DB as DynamoDB
  participant SF as Step Functions Standard
  participant Solver as Python solver Lambda
  participant Verify as Independent verifier Lambda

  Planner->>UI: Solve current event revision
  UI->>API: POST solve job + If-Match + Idempotency-Key
  API->>DB: authorize owner; validate revision; create job/idempotency record
  API->>SF: StartExecution(jobId, eventId, sourceRevision)
  API-->>UI: 202 QUEUED + jobId
  SF->>DB: load immutable problem revision
  SF->>Solver: solve request using same Python application contract
  Solver->>DB: write candidate result reference
  SF->>Verify: verify candidate against exact immutable revision
  Verify->>DB: write verification result
  SF->>DB: finalize READY / INFEASIBLE / ERROR / STALE
  UI->>API: poll GET job
  API->>DB: read authorized job and plan
  API-->>UI: status, plan ID and safe result summary
```

### Solve states

1. **Start:** API has already authorized the caller, checked `If-Match`, and stored
   the idempotency record and `QUEUED` job. If starting the execution fails, mark
   the job `ERROR` or safely retry start with the same execution name; never leave
   an untracked job.
2. **Load and validate:** Worker loads the immutable source revision and validates
   it through the existing parser. Invalid input returns a structured error.
3. **Solve:** Python worker calls the existing `application.handle_request` solve
   operation with the requested profile. It does not copy solver logic into an
   AWS handler. CP-SAT hard constraints stay hard.
4. **Branch on solver status:** `infeasible` runs diagnosis and completes as
   `INFEASIBLE`. `error`, `UNKNOWN`, timeout without a solution, or an exception
   goes to an error path. A feasible result proceeds to independent verification.
5. **Verify:** A separate Lambda task invokes the independent verifier module on
   the exact revision and assignment. Any violation or missing/unknown assignment
   fails verification; it is not saved as a ready plan.
6. **Finalize:** Store immutable result data and conditionally compare the event's
   current revision to `sourceRevision`. If equal, job becomes `READY` and plan is
   available for explicit acceptance. If different, job becomes `STALE`; it cannot
   change the event head or accepted-plan pointer.

The independent verifier module must continue to import only the data model and
must not import CP-SAT, repair or optimizer modules. A separate Lambda task makes
the trust boundary and deployment failure visible; it is not a substitute for
keeping the verifier implementation independent.

## Repair lifecycle

```mermaid
sequenceDiagram
  actor Planner
  participant UI as React app
  participant API as HTTP API + API Lambda
  participant DB as DynamoDB
  participant SF as Step Functions Standard
  participant Solver as Python repair task
  participant Verify as Independent verifier

  Planner->>UI: Submit late RSVP delta
  UI->>API: POST repair job + accepted plan + revision + idempotency key
  API->>DB: authorize, validate base plan/revision, persist QUEUED job
  API->>SF: StartExecution with references only
  API-->>UI: 202 QUEUED
  SF->>DB: read source revision and accepted plan snapshot
  SF->>Solver: apply delta and execute repair tiers
  Solver->>DB: store candidate problem and result reference
  SF->>Verify: verify candidate against candidate problem
  Verify->>DB: store verification outcome
  SF->>DB: persist PROPOSED or INFEASIBLE / ERROR / STALE
  UI->>API: poll; show movements and explanation
  Planner->>UI: explicitly accept proposal
  UI->>API: POST accept + If-Match source revision
  API->>DB: transactionally publish candidate revision and accepted plan pointer
  API-->>UI: committed plan + new revision
```

Repair starts from the accepted plan identified by the request and uses the exact
source event revision. Tier 0, Tier 1, Tier 2 and diagnosis retain the existing
hard-rule behavior, including preserving critical and pinned households. A
candidate repair problem and plan remain separate, durable proposal records until
approval. Creating or refreshing a proposal does not change the active event
revision or accepted-plan pointer. Approval is a distinct owner action after
explicit confirmation; it checks that the event still has the proposal's
`sourceRevision`, re-verifies the exact candidate, and atomically writes the next
event revision, accepted-plan pointer and decision record. If the revision changed,
return a conflict and require a fresh repair; never silently merge a candidate
onto newer guest or rule data. Rejection records the decision and leaves active
event and plan state unchanged. A pending proposal restored after refresh remains
pending and is never accepted implicitly.

## Retries, idempotency and timeouts

- Retry only transient service errors, throttling and Lambda service invocation
  errors, with bounded exponential backoff and jitter.
- Do not retry validation failures or proven infeasibility as though they were
  infrastructure errors.
- Every task reads/writes by `jobId` and a stable step name. Before writing, check
  for an already completed step result. A retry must not create a second plan or
  duplicate a repair-history entry.
- Use Standard `StartExecution` with a deterministic execution name and identical
  input on retries. Also keep the API idempotency record because request retries
  can race before Step Functions starts.
- Keep solver `timeLimitSec` separate from Lambda timeout. The solver budget is
  currently 20 seconds; Lambda timeout must include runtime startup, input load,
  normalization, solver work, explanation, verification and output storage.
- Treat Lambda timeout, workflow timeout, OR-Tools `UNKNOWN`, and missing candidate
  output as `ERROR`/`SOLVER_TIMEOUT` or `SOLVER_UNKNOWN`, never `INFEASIBLE`.
- A catch/finalizer records terminal error data and emits metrics. A sweeper/alert
  detects jobs left queued/running beyond the approved job SLO.

Step Functions Standard supports durable executions up to one year; that ceiling
is not a target job duration. Express has a five-minute maximum and at-least-once
delivery, so Standard is the safer fit for these auditable, low-volume solve and
repair jobs. See [workflow type guidance](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html),
[service quotas](https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html),
and [StartExecution](https://docs.aws.amazon.com/step-functions/latest/apireference/API_StartExecution.html).

## State and outcome mapping

| Solver/workflow event | Durable job state | Plan behavior |
|---|---|---|
| CP-SAT optimal/feasible, independent verifier finds zero violations, source revision current | `READY` | Store unaccepted plan; planner may accept |
| Proven hard-constraint infeasibility | `INFEASIBLE` | Store diagnosis; no assignment can be accepted |
| Feasible repair, independently verified, revision current | `PROPOSED` | Store proposal and diff; accepted plan remains unchanged |
| Solver UNKNOWN/time limit with no solution, solver exception, workflow timeout | `ERROR` | Store safe error code; no plan acceptance |
| Verifier reports violations or incomplete assignment | `ERROR` with `VERIFICATION_FAILED` | Do not present as a valid plan |
| Event revision changed before finalization or acceptance | `STALE` | Keep history; do not update current event or accepted plan |
| Planner rejects repair proposal | `REJECTED` | Keep history; accepted plan and current revision unchanged |

## Explicit approval and race handling

Accept-plan is a conditional database operation, not a UI-only state change. It
checks plan ownership, successful independent verification, allowed result status,
and current event revision. For a repair, one DynamoDB transaction publishes the
candidate event revision and advances the accepted plan pointer. Competing edits
or accepts cause a conflict. The UI must show the revision conflict and reload or
request a fresh repair; it must not silently retry approval against new data.

## Operational limits

The proposed initial region is `ap-south-1` (Mumbai), subject to account access and
service availability checks. Current AWS guidance maps India to Sydney in the new
Free account signup experience; Mumbai access must not be assumed under a ₹0 Free
account plan. The Phase 14 local 400-guest browser solve reported 19.7 seconds.
That is evidence for the local workflow only. It does not establish Lambda
cold-start, ARM64, memory, worker scaling, tail latency, or a cloud 20-second SLA. Benchmark in the
target account and region before choosing memory, timeout, concurrency quota, or a
customer-facing completion promise. Store wall-clock and solver times separately.
