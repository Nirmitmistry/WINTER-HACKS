# Asynchronous solve and repair workflow proposal

**Status: approved target workflow design. Provider-independent dispatch and worker execution are implemented in `solver/workflow_engine.py` against the separate local SQLite durable repository. No Step Functions or Lambda workflow is deployed. The user authorizes available credits only for eligible Free Plan usage; out-of-pocket spend is ₹0. Deployment is blocked pending account, Region and cost checks.**

The solver itself remains synchronous and AWS-independent. The cloud API makes
solve and repair asynchronous by recording an immutable job input, job,
idempotency reservation and outbox item, then returning a job ID. A dispatcher
starts or reconciles the Step Functions Standard execution. Job states and plans
are durable local records and proposed DynamoDB records. Workflow inputs contain IDs and
revision numbers, not guest records.
The event has one owner; authorization uses verified Cognito JWT claims. The
frontend polls job status. Collaboration and real-time subscriptions are deferred.
The HTTP status envelope, result references, repair-history routes and decision
responses are defined only in the [Cloud API contract](CLOUD_API_CONTRACT.md);
this document defines workflow transitions, not a second HTTP schema.

The provider-independent worker execution boundary is implemented locally in
`solver/handlers/worker.py` and `solver/workflow_engine.py`. It accepts only a
job ID and generation, loads immutable input through the injected durable
repository after a fenced claim, invokes the existing application handler, and
independently verifies feasible results before publication. The ARM64 local
container smoke results and limitations are recorded in
[Worker packaging and local verification](WORKER_PACKAGING.md). The standard
worker Lambda handler still fails closed until trusted runtime bootstrap and
deployed IAM/resources are configured. Phase 18.6 supplies provider-injected
DynamoDB/S3 repository code; fake tests do not verify AWS behavior.

## Workflow envelope

The API writes the complete canonical request as an immutable, owner-scoped
job-input record, together with the queued job, idempotency reservation and
dispatch outbox item in one repository transaction. The job references that input
and pins its source revision and (for repair) base plan ID. A separate dispatcher
claims the outbox before starting the workflow. The provider-independent engine
uses an injected execution starter with the same stable execution name and ID-only
payload. Step Functions receives only:

```json
{
  "jobId": "job_01J...",
  "eventId": "evt_01J...",
  "sourceRevision": 12,
  "kind": "solve",
  "inputId": "input_job_01J..."
}
```

The execution name is derived from durable job ID and dispatch generation. The
400-guest problem, guest names, accessibility needs, repair delta and explanations
are retrieved by authorized service tasks from immutable DynamoDB input/revision
records (or an encrypted S3 snapshot reference).
Workflow states carry only IDs, status codes and bounded metrics. The 256 KiB
Step Functions limit therefore does not depend on event size.

## Lease bounds and absolute job deadline

The provider-independent policy constants in `solver/workflow.py` are:

- Maximum worker lease: **60 seconds**.
- Maximum dispatcher lease: **30 seconds**.
- Maximum total job execution duration: **600 seconds (10 minutes)** from job
  creation.

These are conservative initial limits: the checked-in 400-guest host smoke
measurement is about 20 seconds for the handler, while a 60-second renewable
worker window allows room for task startup and progress reporting. A 30-second
dispatch lease bounds a short claim/start/reconcile operation. Ten minutes gives
the full solve, verification and repair workflow room to run while bounding
abandoned work. These are policy defaults, not AWS performance guarantees; adjust
only after representative load testing and cost review.

The repository assigns `executionDeadlineAt = createdAt + 600 seconds` exactly
once in the atomic job-creation transaction and stores it in immutable job
metadata. An idempotent retry returns the original deadline. Worker retries and
new dispatch generations preserve it; no retry resets the execution clock.
Dispatch lease expiry remains a separate, shorter ownership/reconciliation
condition and never changes the job deadline.

Worker and dispatcher lease requests above their respective maxima are rejected.
Worker claims set expiry to the earlier of `now + requested lease` and the job
deadline. Heartbeats must request no more than 60 seconds from the current time;
the stored expiry is capped at the job deadline. At or after the deadline, new
worker claims, heartbeats and result publication are rejected. A result whose
publication transaction wins before the deadline remains terminal; later replay
returns that same result idempotently. Lease expiry and deadline comparisons use
`expiry <= now` and `now >= executionDeadlineAt` as expired.

Per-lease bounds alone do not bound total execution because repeated heartbeats
could renew forever. A deadline recovery operation therefore conditionally fails
any overdue nonterminal job, clears/fences worker tokens, and marks pending or
claimed outbox work dead; a confirmed outbox remains confirmation of a start that
already occurred. It preserves a recorded workflow-failure classification. The
operation is idempotent for the same deadline failure. The repository must make
the job/outbox changes atomic. A proposed deadline index and scheduled recovery
scan find overdue jobs in every nonterminal state. Local SQLite persistence for
this transition exists in `SQLiteDurableRepository`; the DynamoDB adapter emits
the required sparse index attributes and implements recovery operations, but no
cloud scheduled scan or AWS index has been provisioned or tested.

### Non-reusable lease fencing

Each job keeps independent monotonic `workerEpoch` and `dispatcherEpoch`
counters. A trusted repository generates a cryptographically secure opaque token
independently of request fields, then atomically increments the corresponding
epoch and stores the token and lease. A unique authenticated claim request ID is
bound to owner, event, job, lease type and generation. An exact retry may return
the original grant only while that request's lease remains active and only to
the same authenticated caller. A different request ID cannot retrieve it. An
expired/completed request is permanently ineligible to restore its token; a new
claim uses a new request ID and higher epoch. Worker and dispatcher credentials
are independent. Counters are never reset by retries, generation advance, lease
clearing or recovery. The repository must atomically condition the prior epoch,
record the request, and replace the lease. The pure transition model validates a
repository-issued grant; it does not generate production credentials. Tests use
deterministic fake tokens and do not prove cryptographic or durable guarantees.

Heartbeat, publish/complete, fail and worker-lease recovery require the current
worker token and `workerEpoch`. Dispatch confirmation, reconciliation and
failure require the current dispatcher token and `leaseEpoch`. A repository must
check both values, the current state and the unexpired lease in the same atomic
write as the transition. Deadline recovery compares observed epochs and any
active token/expiry pair while failing the job and closing pending/claimed
outbox work. A trusted finalizer for an already-confirmed workflow checks its
deterministic execution identity and `confirmedByEpoch` because no dispatcher
lease remains. Epoch fencing is a required repository contract; the pure
transition model and in-memory tests do not prove durable transaction behavior.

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
  API->>DB: authorize owner; create job/idempotency/input/outbox atomically
  API-->>UI: 202 QUEUED + jobId
  Dispatcher->>DB: claim due outbox and job lease atomically
  Dispatcher->>SF: StartExecution with deterministic name and ID-only input
  Dispatcher->>SF: inspect execution after uncertain response
  Dispatcher->>DB: reconcile under current unexpired lease
  SF->>DB: load immutable problem revision and authorized job input
  SF->>Solver: solve request using same Python application contract
  Solver->>DB: write candidate result reference
  SF->>Verify: verify candidate against exact immutable revision
  Verify->>DB: write verification result
  SF->>DB: conditionally publish result, verification and terminal state
  UI->>API: poll GET job
  API->>DB: read authorized job and plan
  API-->>UI: status, plan ID and safe result summary
```

### Solve states

1. **Queue and dispatch:** API has authorized the caller, checked `If-Match`, and
   atomically stored the idempotency record, immutable job input, `QUEUED` job and
   generation-1 outbox.
   The dispatcher conditionally claims both outbox and job. If start returns an
   uncertain error, reconcile the deterministic execution name and identical
   input before retrying; keep the same generation/name while the result is
   uncertain. Retry dispatch with bounded backoff, then mark `FAILED` only after
   exhaustion. A reconciler scans due outbox shards and expired leases so a
   committed job cannot be abandoned.
2. **Load and validate:** Worker authorizes the job/input relationship through
   the event owner, loads the immutable job input and source revision, and validates
   them through the existing parser. Invalid input returns a structured error.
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
   current revision to `sourceRevision`. If equal, the durable workflow job becomes
   `SUCCEEDED`; the job API response retains that status and includes a typed
   solve-plan or repair-proposal result reference. `READY` and `PROPOSED` may be
   used as result/presentation labels, never as job statuses. A repair remains
   available for explicit acceptance through its repair ID. If different, the job
   becomes `STALE`; it cannot change the event head or accepted-plan pointer.

7. **Reconcile terminal execution failure:** A Step Functions execution observed
   as `FAILED`, `TIMED_OUT`, or `ABORTED` is not solver infeasibility. For a
   `DISPATCHING` job, atomically mark the job `FAILED` and confirm its outbox. For
   a `RUNNING` job with a live worker lease, confirm the outbox and persist the
   exact execution name/generation and safe failure code, but defer final failure
   until the worker publishes or its lease expires. The worker may still publish
   a verified result during its valid lease; publication clears the pending
   workflow failure. That original worker lease is the bounded publication
   grace period: once workflow failure is recorded, heartbeats are rejected and
   cannot extend it. At expiry, recovery marks the job `FAILED` and clears the
   worker lease, fencing late writes. Repeated matching observations are
   idempotent. A stale execution identity/token or conflicting terminal result
   conflicts. Persist only `WORKFLOW_EXECUTION_FAILED`,
   `WORKFLOW_EXECUTION_TIMED_OUT`, or `WORKFLOW_EXECUTION_ABORTED`, never raw
   provider error/cause text.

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
  API->>DB: authorize, validate base plan/revision, persist job/idempotency/input/outbox atomically
  Dispatcher->>DB: claim outbox and job lease
  Dispatcher->>SF: StartExecution with references only
  Dispatcher->>SF: inspect execution after uncertain response
  Dispatcher->>DB: reconcile under matching unexpired lease
  API-->>UI: 202 QUEUED
  SF->>DB: read source revision, accepted plan and immutable job input
  SF->>Solver: apply delta and execute repair tiers
  Solver->>DB: store candidate problem and result reference
  SF->>Verify: verify candidate against candidate problem
  Verify->>DB: store verification outcome
  SF->>DB: conditionally persist proposal/result, verification and job state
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
- A deterministic execution name is derived from opaque `jobId` plus dispatch
  generation and contains no PII. Repeated starts for uncertain outcomes use the
  same generation/name and byte-identical input. Increment generation only for a
  new worker retry after the previous execution is known closed. Standard
  `StartExecution` idempotency applies to the same name and input while execution
  is running; after it closes, the name cannot be reused for 90 days. Therefore
  reconciliation must query known execution state and must not blindly start a
  second generation after an uncertain response. Keep API idempotency because
  requests can race before dispatch. Reconciliation returns `STARTED` for a
  matching running or completed execution, `RETRY` only after confirmed absence,
  and `UNRESOLVED` for unknown state. An unresolved observation retains the claim;
  it cannot create a new execution identity or invoke dispatch failure handling.
  Reconciliation and dispatch failure require the current unexpired outbox lease.
- Keep solver `timeLimitSec` separate from Lambda timeout. The solver budget is
  currently 20 seconds; Lambda timeout must include runtime startup, input load,
  normalization, solver work, explanation, verification and output storage.
- Treat Lambda timeout, workflow timeout, OR-Tools `UNKNOWN`, and missing candidate
  output as durable `FAILED` with a safe `SOLVER_TIMEOUT` or `SOLVER_UNKNOWN`
  code (presented as API `ERROR`), never `INFEASIBLE`.
- A catch/finalizer records terminal failure data and emits metrics. A
  sweeper/alert detects jobs left queued/running beyond the approved job SLO.

Step Functions Standard supports durable executions up to one year; that ceiling
is not a target job duration. Express has a five-minute maximum and at-least-once
delivery, so Standard is the safer fit for these auditable, low-volume solve and
repair jobs. See [workflow type guidance](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html),
[service quotas](https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html),
and [StartExecution](https://docs.aws.amazon.com/step-functions/latest/apireference/API_StartExecution.html).

## State and outcome mapping

The provider-independent transition model in `solver/workflow.py` defines these
durable job states and pure transitions. It has no clock access, storage, network,
AWS import or solver dependency. The workflow repository protocol describes the
atomic conditional operations required from a repository. A provider-injected
DynamoDB repository implementation now exists, but no AWS guarantee is
established. No cloud dispatcher is implemented. The local
`DurableWorkflowEngine` and `SQLiteDurableRepository` implement dispatcher and
worker behavior against this contract; they do not provide AWS service behavior.

```mermaid
stateDiagram-v2
  [*] --> QUEUED
  QUEUED --> DISPATCHING: outbox lease claimed
  QUEUED --> CANCELLED: cancelled before dispatch
  DISPATCHING --> RUNNING: worker claims lease
  DISPATCHING --> QUEUED: bounded dispatch retry, same generation
  DISPATCHING --> FAILED: dispatch retry exhausted
  DISPATCHING --> FAILED: workflow execution FAILED/TIMED_OUT/ABORTED
  RUNNING --> SUCCEEDED: verified feasible result
  RUNNING --> INFEASIBLE: proven solver infeasibility
  RUNNING --> STALE: event revision/base changed
  RUNNING --> QUEUED: bounded worker retry, generation + 1
  RUNNING --> FAILED: nonretryable/exhausted failure
  RUNNING --> FAILED: workflow failure after worker lease expires
  SUCCEEDED --> [*]
  INFEASIBLE --> [*]
  STALE --> [*]
  FAILED --> [*]
  CANCELLED --> [*]
```

Terminal states are `SUCCEEDED`, `INFEASIBLE`, `FAILED`, `CANCELLED`, and
`STALE`; terminal records cannot transition to another outcome. Replaying the
same canonical result digest and solver outcome is idempotent. A conflicting
digest or outcome is a conflict. A
successful result requires independent verification; timeout, `UNKNOWN`,
unrecognized solver status, worker exception and verifier failure are not
infeasibility.

| Solver/workflow event | Durable job state | Plan behavior |
|---|---|---|
| CP-SAT optimal/feasible, independent verifier finds zero violations, source revision current | Durable job `SUCCEEDED`; job response references the solve plan | Store unaccepted plan; planner may accept |
| Proven hard-constraint infeasibility | `INFEASIBLE` | Store diagnosis; no assignment can be accepted |
| Feasible repair, independently verified, revision current | Durable job `SUCCEEDED`; job response references a pending repair proposal | Store proposal and diff; accepted plan remains unchanged |
| Solver UNKNOWN/time limit with no solution, solver exception, workflow timeout | `FAILED` with safe error code | No plan acceptance |
| Step Functions execution `FAILED`, `TIMED_OUT`, or `ABORTED` | `FAILED` with a corresponding safe workflow error, unless a worker lease is still active | Confirm dispatch; defer final failure while the lease is valid so a verified result can still win; fence worker on expiry |
| Verifier reports violations or incomplete assignment | `FAILED` with `VERIFICATION_FAILED` | Do not present as a valid plan |
| Event revision changed before finalization or acceptance | `STALE` | Keep history; do not update current event or accepted plan |
| Planner rejects repair proposal | Repair decision `REJECTED`; job remains its prior terminal result | Keep history; accepted plan and current revision unchanged |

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
