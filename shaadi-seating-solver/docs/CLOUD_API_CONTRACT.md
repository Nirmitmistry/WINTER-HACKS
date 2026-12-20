# Cloud API contract proposal

**Status: approved target cloud transport contract. The provider-independent HTTP handler is implemented and tested with local durable storage; cloud credential verification and deployment are not.**
The cloud-independent application service and repository protocols are implemented
in `solver/service.py`; `solver/cloud_http.py` routes JSON requests through an
injected identity boundary to that service. Cloud deployment is blocked until
account, Region and ₹0 cost checks pass. Do not change `docs/API_CONTRACT.md` or the
`solver/application.py` operation/result shapes as part of this design.

This document is the canonical source for cloud HTTP routes, headers, status
codes and response envelopes. `CLOUD_DATA_MODEL.md` is canonical for persisted
records and transaction write sets; `ASYNC_SOLVER_WORKFLOW.md` is canonical for
job transitions; other architecture documents summarize and link here.

## Authentication and ownership

In the proposed deployment, every `/v1` route requires a Cognito User Pool
access token in `Authorization: Bearer <access-token>`. The frontend is
configured to obtain it from an Amazon Cognito User Pool session through
Amplify Auth when `VITE_API_MODE=cloud`. The frontend auth client and token
provider are implemented, but no Cognito pool, API Gateway authorizer, cloud
server route or deployment is implemented. API Gateway HTTP API will validate the
configured issuer, audience, expiry and route scope. The trusted backend must
take caller identity exclusively from the validated JWT `sub` claim.
It never trusts owner identity from a request body, query parameter or
client-controlled header. It authorizes the caller against the event owner
before reading or changing any event, revision, job, plan, repair or export.

The provider-independent service now accepts only a `VerifiedPrincipal` created
from an injected credential-verifier result. The `TrustedIdentityBoundary`
does not decode JWTs or establish cryptographic authenticity. The HTTP handler
receives a bearer credential and delegates verification to its injected trusted
verifier (for example, a correctly configured API Gateway JWT authorizer context),
then passes only the resulting principal to `CloudApplicationService`. No JWT
verifier, cloud deployment or live credential validation is implemented. Local mode
continues to use its separate unauthenticated development adapter and does not
construct or require a cloud principal.

An expired or rejected access token may trigger Amplify session refresh and at
most one retry only when refresh succeeds. If refresh is unavailable or fails,
or the retry still receives `401`, clear the in-memory authenticated workspace
and require sign-in; do not repeat a non-idempotent request under a new identity.
An API `401` means the token is missing, invalid or expired; a
`403` is reserved for an authenticated caller lacking a non-resource permission.
Event ownership failures use the non-disclosing `404` policy. A `429` response
includes `Retry-After`; clients pause for at least that duration, apply bounded
jitter, and do not retry a write with changed content under the same key.

Approved v1 policy: exactly one owner per event. Derive the owner from the
verified JWT `sub`, store it on the event head, and enforce ownership server-side
before every event, revision, job, plan, repair-history, decision or export
operation. Ignore or reject client-supplied owner IDs. Return a consistent
non-disclosing `404 not_found` for resources whose event the caller does not own.
There are no invitation, membership, shared ownership or collaboration endpoints
in v1. A future collaboration model requires a separate contract and
authorization review.

## Common rules

- JSON is UTF-8. IDs are opaque stable strings, never display names.
- JSON request bodies must use `Content-Type: application/json` and are limited
  to 1 MiB by the provider-independent handler; larger bodies return `413`.
  CORS headers are emitted only for exact origins in the handler's injected
  allowlist. Wildcard origins and credentialed cookies are not supported.
- Event write routes require `If-Match: "rev-{revision}"`. A mismatch returns
  `409 revision_conflict` and does not write.
- A successful event write returns the new `ETag` and revision.
- Event creation uses an owner-scoped `Idempotency-Key` because the event ID is
  allocated by the service. Its namespace is `(verified owner, event-create,
  key)`. The request fingerprint is computed from canonical UTF-8 JSON for the
  normalized `name`, `date`, and complete canonical `problem`; generated event
  IDs and server timestamps are excluded. The event head, revision 1 and
  idempotency record are written atomically. The first request returns `201`;
  a retry with the same key and fingerprint returns the same event and ETag with
  `200`. Reusing the key with a different fingerprint returns `409
  idempotency_key_reused`. After an ambiguous response, retry the exact request
  with the same key; never create a second key to determine whether the first
  event was created. Event-create idempotency retention uses the configured
  idempotency record expiry; the duration remains an operations decision.
  The provider-independent service and separate SQLite durable adapter implement
  owner-scoped event-create idempotency locally. This does not establish a cloud
  transaction guarantee; the local application event flow remains unchanged.
- Solve/repair creation requires an `Idempotency-Key` header. The key namespace is
  `(verified owner, event, operation, key)`. The canonical request digest includes
  the source revision and operation payload. A repeated key and identical digest
  returns the original job, including when its source event has since advanced; a
  repeated key with a different digest returns `409 idempotency_key_reused`.
- A repository creates the idempotency record, job, immutable job-input record and
  outbox record atomically. A retry with the same owner/event/operation/key and
  request digest returns the original job and original immutable input; it cannot
  replace that input. A different digest for the same scoped key conflicts. For a
  genuinely new key, the same atomic operation conditionally checks event ownership,
  expected revision and, for repair, the current accepted base plan. Matching
  existing keys are resolved before mutable revision/base-plan checks. The service
  protocol defines this guarantee; no concrete production adapter currently
  implements it, so cloud concurrency safety is not yet verified.
- At creation, the repository stores one immutable `executionDeadlineAt` in the
  job record, set to `createdAt + 600 seconds`. Matching idempotent retries return
  the original job and deadline; retries and dispatch generations never reset it.
  The provider-independent policy caps individual worker leases at 60 seconds
  and dispatcher leases at 30 seconds. Worker heartbeats must request no more
  than 60 seconds from `now`, are capped at the absolute deadline, and are
  rejected after a workflow-failure marker. Per-lease caps alone are insufficient
  because repeated heartbeats could renew forever, so deadline recovery is required.
- Deadline boundary conditions are strict: worker claim, heartbeat and new result
  publication require `now < executionDeadlineAt`. Lease expiry uses
  `leaseExpiresAt <= now`. A successful publication committed before the deadline
  remains valid and idempotently readable later. At or after the deadline,
  recovery conditionally marks a nonterminal job `FAILED`, preserves any recorded
  workflow-failure code, fences worker/dispatcher tokens, and marks pending or
  claimed outbox work dead. A confirmed outbox remains confirmed. The job/outbox
  update must be atomic. The separate local `SQLiteDurableRepository` persists
  this transition transactionally. The DynamoDB adapter code and sparse scan-key
  attributes exist, but no scheduled cloud scan, provisioned index, or AWS
  recovery behavior is implemented/deployed or verified.
- Worker and dispatcher leases use separate monotonic fencing epochs stored on
  the job (`workerEpoch`, `dispatcherEpoch`). A trusted repository generates a
  cryptographically secure opaque token independently of request-controlled
  values, then atomically increments the corresponding epoch and stores the
  token, epoch and unique authenticated claim request ID. The request ID is
  bound to owner, event, job, lease type and generation. Only the same
  authenticated request may retrieve its original grant, and only while that
  lease remains active; different request IDs cannot retrieve the token, and an
  expired request cannot restore it. Epochs survive retries and dispatch
  generations. Heartbeat, publish, fail, recover, confirm and reconcile
  operations require the current token and matching epoch in the same
  conditional transaction; stale pairs conflict without writes. A trusted
  workflow finalizer for an already-confirmed dispatch checks deterministic
  execution identity and `confirmedByEpoch` instead of an active dispatcher
  lease. This is a required future repository contract; the local transition
  model uses deterministic test tokens and is not durable or cryptographic
  storage evidence.
- Responses never log or echo full guest records in errors. Validation issues may
  contain field paths and opaque IDs, not guest names or accessibility notes.
- The canonical `Problem` JSON follows `DATA_MODEL.md`; `seatCost`, `size`, warmth
  and draught are derived/validated on the server.
- Solver statuses remain `optimal`, `feasible`, `infeasible`, `error`. The cloud job
  wrapper adds lifecycle statuses without changing those solver values.

## Event endpoints (v1)

| Method and path | Purpose | Response |
|---|---|---|
| `POST /v1/events` | Create event from name/date and a complete canonical problem | `201` with event summary, `revision: 1`, and ETag |
| `GET /v1/events` | List caller-owned event summaries, paginated | `200` |
| `GET /v1/events/{eventId}` | Read event head and current problem revision | `200` with ETag |
| `PUT /v1/events/{eventId}` | Update event metadata and the complete canonical problem as one immutable revision | `200` with new revision and ETag |
| `GET /v1/events/{eventId}/revisions/{revision}` | Read an immutable historical revision | `200` |
| `DELETE /v1/events/{eventId}` | Owner-only deletion request; mark event unavailable and queue purge under approved retention policy | `202` with deletion request ID |

`PUT /v1/events/{eventId}` is the sole event content-update primitive in v1. The body
contains event metadata and a complete canonical `Problem`; `If-Match` is
required. The service validates IDs, relationships and hard-rule references,
derives fields such as household `size` and `seatCost`, and atomically publishes
one new immutable revision. A stale precondition returns `409` without changing
the event. This boundary prevents partial guest/household edits from exposing
inconsistent membership or derived values.

Event collection and detail response envelopes are:

```json
{"events":[{"eventId":"evt_01J...","name":"Winter reception","date":"2027-02-14","revision":1,"createdAt":"2026-12-20T09:31:00Z","updatedAt":"2026-12-20T09:31:00Z"}],"nextCursor":null}
```

`GET /v1/events` accepts `limit` (default 50, maximum 100) and opaque `cursor`
query parameters. It returns all pages through `nextCursor`; the same
`{events,nextCursor}` page envelope is used for plan summaries with the
collection key `plans` and the same limit/cursor rules. `GET
/v1/events/{eventId}` returns a direct event detail object containing the event
summary fields, complete `problem`, and nullable `acceptedPlanId`. The historical
revision route returns a direct `{eventId,revision,createdAt,problem}` object.
Event detail reads and successful writes carry `ETag: "rev-{revision}"`; updates
send the matching quoted value in `If-Match`. `PUT` returns the direct updated
event detail object. `POST /v1/events` returns the direct event summary; after
creation the client reads the detail route to obtain the canonical problem and
accepted-plan reference.

Individual guest, household, table/hall and rule read/write routes are deferred in
v1. Frontend forms may edit those entities locally, but persist a complete
candidate event through the `PUT` above. Event deletion is soft/unavailable first;
physical purge timing and backup treatment require a separate retention decision.
The `DELETE /v1/events/{eventId}` row above remains a target contract only: the
provider-independent handler does not implement deletion requests or a purge
queue until the deletion lifecycle and retention policy are approved.

### Create event example

```http
POST /v1/events
Authorization: Bearer <Cognito access token>
Idempotency-Key: event-create-<client-generated-uuid>
Content-Type: application/json
```

```json
{
  "name": "Winter reception",
  "date": "2027-02-14",
  "problem": { "version": 1, "seed": 42, "hall": { "sources": [] }, "tables": [], "households": [], "guests": [], "rules": [], "weights": {}, "options": {} }
}
```

The client does not supply an event ID; the provider-independent handler allocates
one on the first successful request and passes the canonical request fingerprint
and idempotency key to the service/repository boundary. The local durable adapter
returns the original event for matching retries. The empty arrays here only illustrate the envelope. Production validation returns
field issues if a usable event lacks required tables or valid household references.

## Solve job endpoints

### `POST /v1/events/{eventId}/solve-jobs`

Headers: `Authorization`, `If-Match`, `Idempotency-Key`.

```json
{ "variant": "balanced" }
```

Allowed variants match the current Python API: `balanced`, `warmth_first`,
`affinity_first`. The API captures the exact current revision and atomically
creates the idempotency record, job, immutable solve-input record and
outbox item. A matching retry returns the original job and input. A dispatcher
starts a Standard workflow after claiming that item. It returns `202 Accepted`
rather than waiting for CP-SAT:

```json
{
  "jobId": "job_01J...",
  "eventId": "evt_01J...",
  "jobType": "solve",
  "status": "QUEUED",
  "sourceRevision": 12,
  "statusUrl": "/v1/jobs/job_01J..."
}
```

### `GET /v1/jobs/{jobId}`

Returns `200` with this common envelope. `createdAt` is RFC 3339 UTC serialized
from the job creation timestamp. The current `JobRecord` guarantees no
`updatedAt`, `startedAt`, or `completedAt`; those fields are omitted until the
record model persists them. `result` and `error` are mutually exclusive.
`diagnostics` is nullable and may be omitted when the existing `Solution` inside
`result` already carries diagnostics.

```json
{
  "jobId": "job_01J...",
  "eventId": "evt_01J...",
  "jobType": "solve",
  "status": "QUEUED",
  "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z",
  "result": null,
  "error": null,
  "diagnostics": null
}
```

The only job status values are the provider-independent `JobState` values:
`QUEUED`, `DISPATCHING`, `RUNNING`, `SUCCEEDED`, `INFEASIBLE`, `FAILED`,
`CANCELLED`, and `STALE`. `TIMED_OUT` and `ABORTED` are workflow execution
observations, not job states: they produce `status: "FAILED"` with distinct
`WORKFLOW_EXECUTION_TIMED_OUT` or `WORKFLOW_EXECUTION_ABORTED` error codes. A
workflow `FAILED` observation uses `WORKFLOW_EXECUTION_FAILED`. `READY`,
`PROPOSED`, and `ERROR` are not job states; use the result reference or error
object. `REJECTED` is a repair decision, never a job status.

`result` refers to existing plan/repair records or contains the existing
`Solution` where there is no plan to fetch. A solve success references its plan;
a repair success references its repair proposal and candidate plan. The `Solution`
and `RepairResult` content, including explanations and diagnostics, retains the
existing `API_CONTRACT.md` shapes. A stale result has no published result
reference. A terminal job is immutable: subsequent reads return the same status,
safe error/result references and diagnostics; result records are fetched through
the plan or repair detail routes below. Replaying a completed job submission with
the same idempotency key and request digest returns that same job, not a new run.

`error` is either `null` or `{ "code": string, "message": string }`. Codes are
safe allowlisted values such as `SOLVER_TIMEOUT`, `SOLVER_UNKNOWN`,
`SOLVER_FAILURE`, `VERIFICATION_FAILED`, `JOB_DEADLINE_EXCEEDED`,
`WORKER_INTERRUPTED`, `WORKER_LEASE_EXPIRED`, `WORKFLOW_EXECUTION_FAILED`,
`WORKFLOW_EXECUTION_TIMED_OUT`, `WORKFLOW_EXECUTION_ABORTED`, `STALE_REVISION`,
and `STALE_BASE_PLAN`. Messages come from server-side templates. Never include
stack traces, causes, infrastructure details, tokens or guest data. A terminal
job cannot be resumed in place: a new attempt requires a new job and idempotency
key. Request-level `429` and `503` responses are retryable as described below;
`503` means durable job acceptance did not occur, so retry the exact request
with the same key. No unsupported `retryable` field is added to `JobRecord`.

### Job response examples

Running job:

```json
{
  "jobId": "job_run_01J...", "eventId": "evt_01J...", "jobType": "solve",
  "status": "RUNNING", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z", "result": null, "error": null,
  "diagnostics": null
}
```

Successful solve:

```json
{
  "jobId": "job_solve_01J...", "eventId": "evt_01J...", "jobType": "solve",
  "status": "SUCCEEDED", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z",
  "result": { "kind": "plan", "planId": "plan_01J...", "solverStatus": "feasible" },
  "error": null, "diagnostics": null
}
```

Proven infeasible solve:

```json
{
  "jobId": "job_infeasible_01J...", "eventId": "evt_01J...", "jobType": "solve",
  "status": "INFEASIBLE", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z",
  "result": { "kind": "solver_result", "solution": {
    "status": "infeasible", "engine": "cpsat", "seed": 42,
    "assignments": {}, "metrics": null, "explanations": null,
    "diagnostics": { "reasons": ["Capacity is insufficient."],
      "suggestions": ["Add tables or reduce the guest count."],
      "relaxedGroups": [] }
  } },
  "error": null
}
```

For this result variant, diagnostics remain inside the existing `Solution`
object; the optional envelope-level `diagnostics` field is omitted to avoid
duplicating them. The `Solution` object is unchanged.

Successful repair proposal:

```json
{
  "jobId": "job_repair_01J...", "eventId": "evt_01J...", "jobType": "repair",
  "status": "SUCCEEDED", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z",
  "result": { "kind": "repair_proposal", "repairId": "repair_01J...",
    "candidatePlanId": "plan_candidate_01J...", "solverStatus": "feasible" },
  "error": null, "diagnostics": null
}
```

Failed solver job:

```json
{
  "jobId": "job_failed_01J...", "eventId": "evt_01J...", "jobType": "solve",
  "status": "FAILED", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z", "result": null,
  "error": { "code": "SOLVER_FAILURE", "message": "The solver could not complete this request." },
  "diagnostics": null
}
```

Timed-out workflow execution:

```json
{
  "jobId": "job_timeout_01J...", "eventId": "evt_01J...", "jobType": "repair",
  "status": "FAILED", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z", "result": null,
  "error": { "code": "WORKFLOW_EXECUTION_TIMED_OUT", "message": "The workflow timed out." },
  "diagnostics": null
}
```

Stale solve result:

```json
{
  "jobId": "job_stale_01J...", "eventId": "evt_01J...", "jobType": "solve",
  "status": "STALE", "sourceRevision": 12,
  "createdAt": "2026-12-20T09:31:00Z", "result": null,
  "error": { "code": "STALE_REVISION", "message": "The event changed while this job was running." },
  "diagnostics": null
}
```

Cancellation has `status: "CANCELLED"`, `result: null`, `error: null`, and
`diagnostics: null`. The queued envelope above is the accepted-submission example.

`INFEASIBLE` means the solver proved infeasibility under the unchanged hard
constraints. `UNKNOWN`, solver timeout, verification failure, worker failure,
workflow failure, and workflow timeout/abort map to `FAILED` with a safe code,
never `INFEASIBLE`. If a terminal workflow failure is observed while a worker
lease remains active, the bounded publication grace period in
`ASYNC_SOLVER_WORKFLOW.md` applies before the final `FAILED` response is visible.

In the proposed worker repository contract, recording a terminal workflow
failure preserves an active worker's existing lease as a bounded opportunity to
publish a verified result. Heartbeat updates must condition on the absence of
pending workflow-failure identity fields; they cannot extend that lease. At
expiry, recovery finalizes the sanitized workflow error and fences the old token.
The local durable repository applies these workflow transitions, but there is no
cloud workflow finalizer or deployed repository implementation.

### `POST /v1/jobs/{jobId}/cancel`

This proposed owner-only operation cancels only a `QUEUED` job whose outbox is
still `PENDING`. The repository must atomically transition both job and outbox
to `CANCELLED`; if dispatch already claimed the outbox or the worker started, it
returns `409 invalid_operation` and leaves both records unchanged. This remains a
target contract only; neither the local development adapter nor the
provider-independent HTTP handler implements a cancellation route.

### Plan retrieval and decision

- `GET /v1/events/{eventId}/plans` — paginated plan summaries.
- `GET /v1/events/{eventId}/plans/{planId}` — result, metrics, explanation and
  assignments; the server checks current ownership and verification record.
- `POST /v1/events/{eventId}/plans/{planId}/accept` — accepts a verified solve
  plan only, requires `If-Match` for the current event revision, and requires the
  plan's `sourceRevision` to match it. Metadata-only edits also make older plans
  stale. Returns `200` with `{"planId":"...","resultingRevision":13}`; the
  client then reads the plan detail route for the accepted plan. Repair
  proposals are decided through the repair-ID routes below.

The plan collection uses `{ "plans": [...], "nextCursor": null }` and accepts
`limit` and opaque `cursor` query parameters. Plan detail routes return the direct
plan summary fields plus the complete `problem` and nested `solution`.

There is no “accept” operation for `INFEASIBLE`, `FAILED`, `STALE`, or unverified
assignments. A proposed repair is never accepted automatically.

### Repair history and decisions

- `GET /v1/events/{eventId}/repairs?limit={n}&cursor={opaque}` — returns one
  owner-authorized page, default `limit=50`, maximum `100`, ordered by
  `createdAt` descending then `repairId` ascending. Response:
  `{"repairs":[...],"nextCursor":"..."}`; `nextCursor` is `null` on the last
  page. The cursor is opaque and scoped to the owner and event.
- `GET /v1/events/{eventId}/repairs/{repairId}` — returns one history item and
  its existing `RepairResult` when available. Cross-owner and nonexistent
  resources both return the non-disclosing `404 not_found` response.
- `POST /v1/events/{eventId}/repairs/{repairId}/accept` — requires
  `If-Match: "rev-{sourceRevision}"`. Atomically confirms the proposal is
  `PENDING`, belongs to the event, was built from the currently accepted
  `basePlanId` and current source revision, and has a verified feasible
  candidate. It publishes that candidate as the next immutable event revision,
  advances the accepted-plan pointer and records acceptance in one transaction.
  Returns `200` with the updated repair item, accepted `candidatePlanId` and
  `resultingRevision`. On stale state it returns `409 revision_conflict` without
  changing the event or proposal decision.
- `POST /v1/events/{eventId}/repairs/{repairId}/reject` — requires no
  `If-Match`, because rejection changes only the pending proposal decision and
  not the event revision or accepted plan. The repository atomically changes
  `PENDING` to `REJECTED`. Returns `200` with the updated repair item.

`repairId` identifies the proposal/history record; `candidatePlanId` identifies
the immutable candidate result and is not interchangeable with `repairId`.
`jobId` identifies the asynchronous computation that produced the proposal.
History items contain `repairId`, `eventId`, `jobId`, `status`, `decisionStatus`,
`basePlanId`, `sourceRevision`, nullable `candidatePlanId`, `createdAt`, nullable
`decisionAt`, and a result/detail reference. Timestamps are RFC 3339 UTC;
`decisionAt` is `null` while pending. For example:

```json
{
  "repairId": "repair_01J...",
  "eventId": "evt_01J...",
  "jobId": "job_repair_01J...",
  "status": "PROPOSED",
  "decisionStatus": "PENDING",
  "basePlanId": "plan_01H...",
  "sourceRevision": 12,
  "candidatePlanId": "plan_candidate_01J...",
  "createdAt": "2026-12-20T09:31:20Z",
  "decisionAt": null
}
```

`status` is `PROPOSED` for a
successfully created proposal; `decisionStatus` is `PENDING`, `ACCEPTED`, or
`REJECTED`. Processing attempts that end `INFEASIBLE`, `FAILED`, `CANCELLED`, or
`STALE` remain job records and do not create a repair proposal. A pending proposal
is stale when its source revision or base plan no longer matches the event's
current revision and accepted plan; this is derived state, not a new decision or
workflow status. Explanation and diagnostics reuse the existing
`RepairResult.solution.explanations` and `.diagnostics` shapes.

`createdAt`, `jobId`, `decisionAt`, and the optional `RepairResult` are carried
by the provider-independent repair projection and persisted by the local durable
adapter. The HTTP handler authorizes through the owning event before returning
that projection. No cloud repository or deployed repair-history route exists.

Decision operations are compare-and-set operations, not idempotent commands.
Concurrent accept/reject requests serialize on the pending decision condition;
exactly one can succeed and the other receives `409 invalid_operation` or
`revision_conflict`. Repeating an already completed decision also returns `409`
and does not change state. After an ambiguous response, fetch repair detail and
the event to reconcile; do not blindly resubmit the decision. Acceptance is
revision-sensitive and uses `If-Match`; rejection is not. The current service
does not support decision idempotency keys, so the contract does not claim it.
An acceptance response includes the updated history item and `resultingRevision`;
a rejection response includes the updated history item and leaves event revision
and accepted plan unchanged.

## Repair job endpoints

### `POST /v1/events/{eventId}/repair-jobs`

Headers: `Authorization`, `If-Match`, `Idempotency-Key`.

```json
{
  "basePlanId": "plan_01H...",
  "delta": {
    "kind": "resize",
    "payload": { "householdId": "H01", "newSize": 5, "addGuests": [], "removeGuestIds": [] },
    "receivedAt": "2026-12-20T09:31:00Z"
  }
}
```

For a new key, the API checks the accepted base plan belongs to the event and is
current for the supplied revision. It atomically creates the idempotency record,
job, immutable repair-input record (including the validated delta, source revision
and base-plan ID) and outbox item. A matching retry returns the original job and
input before mutable revision/base-plan checks; it does not rewrite the input.
Before reserving a new key, operation-specific delta validation applies the
canonical repair transformation in memory; invalid cancel, resize, add-household,
add-rule or table-removal payloads create no job. Response is `202` with a
`QUEUED` job. A feasible, verified result ends the job as `SUCCEEDED` and creates
a repair proposal with `decisionStatus: "PENDING"`; it stores the complete
`RepairResult` contract, movement diff and separate candidate problem, but leaves
both the active event revision and accepted-plan pointer untouched until explicit
approval. A stale proposal cannot be rebased automatically.

## Error envelope and HTTP status codes

```json
{
  "error": {
    "code": "revision_conflict",
    "message": "The event changed in another save.",
    "requestId": "req_01J...",
    "issues": [{ "field": "event.revision", "code": "stale_revision", "resolutions": ["Reload the latest event."] }]
  }
}
```

| HTTP | Meaning |
|---|---|
| `200` | Read or completed plan decision |
| `201` | Event created |
| `202` | Solve or repair job accepted; poll status URL |
| `400` | Malformed JSON, invalid schema or unsupported variant/delta |
| `401` | Missing, expired, or invalid JWT |
| `403` | Authenticated caller lacks a non-resource permission; event ownership failures use the consistent non-disclosing `404` policy |
| `404` | Event, plan or job does not exist (or intentionally hidden by policy) |
| `409` | Stale revision, duplicate idempotency key with a different body, or invalid state transition |
| `413` | Request exceeds configured body limit |
| `429` | API throttling; client honors `Retry-After` |
| `500` | Sanitized unexpected API failure |
| `503` | Job submission unavailable before durable acceptance; retry with same idempotency key |

Solver infeasibility and solver runtime errors are delivered in job data, not
transport status. The existing local contract's validation envelope and
`Solution`/`RepairResult` fields remain unchanged inside the worker boundary.
The application service exposes a public-safe `ServiceError` serializer that
contains only its stable code, safe message, and validation issue codes. Its
separate diagnostic category is allowlisted for internal logs; raw exception
messages, exception chains, SQL text and request bodies must not be returned or
logged.

## Implemented service boundary versus proposed transport

`solver/service.py` defines an injected `VerifiedPrincipal`, owner-scoped event
operations, job status reads, plan/repair access and decisions, revision checks,
validated complete problem updates, and job idempotency semantics through
repository protocols. The `TrustedIdentityBoundary` and credential-verifier
protocol are provider-independent; no verifier implementation exists. The HTTP
handler maps safe service errors to the documented status/envelope shapes. Tests
use in-memory and separate temporary SQLite repositories.
`SQLiteDurableRepository` implements service/workflow contracts locally. Phase
18.6 also adds provider-injected DynamoDB/S3 adapter code, but no AWS calls,
provisioned resources or deployed persistence are present. The local HTTP adapter continues to use
`SQLiteRepository` directly and is a separate, unauthenticated development
interface. Cognito JWT verification, AWS API Gateway integration, DynamoDB/S3
resource configuration, cloud job dispatch, and cloud deployment remain
unimplemented. A
provider-independent API Gateway-shaped event translator exists for local tests.

Phase 18.7 adds `solver/aws_runtime.py`, `solver/handlers/aws_api.py`, and
`solver/handlers/aws_worker.py`. The HTTP entry point accepts API Gateway HTTP
API payload format `2.0`, validates the envelope, preserves `rawQueryString`,
then delegates to `CloudHttpApplication`; it does not trust authorizer claims
or identity headers. The application verifies the bearer credential through
the injected `CredentialVerifier`. The worker entry point accepts exactly
`{"jobId": ..., "generation": ...}` and delegates to the durable workflow
engine; event/guest data is loaded from persisted job input after fenced claim.
Both use an explicitly configured warm process runtime and fail closed if it is
missing. They reject work with under one second of Lambda time remaining and
use the existing 1 MiB HTTP request limit. These handlers and the composition
are unit-tested with fakes/local repositories only. No Cognito JWT verifier,
IAM invoke policy, API Gateway integration, Step Functions starter, configured
or live AWS runtime, or deployment exists. Restrict worker invocation at the Lambda resource-policy
boundary to the exact approved workflow principal and state-machine ARN before
any future deployment.

The verifier injection contract is intentionally stronger than mere JWT
decoding: the production adapter must validate the signature against trusted
keys and check the exact configured issuer, audience/client ID, expiration and
`token_use`; key caching must have bounded lifetime and fail closed when key
retrieval or validation fails. No verifier implementation or JWKS cache is
included in this phase. API Gateway HTTP payload v2 includes `rawQueryString`;
the AWS API adapter carries it into the shared route parser so documented
pagination parameters are retained. See the [official payload v2 shape](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html#api-gateway-payload-format-version).

The React frontend has separate local and cloud HTTP adapters for the routes and
DTOs in this contract. Cloud mode is selected explicitly with
`VITE_API_MODE=cloud` and `VITE_CLOUD_API_URL`; its entry point validates
`VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_USER_POOL_CLIENT_ID`, and
`VITE_AWS_REGION`, then configures Amplify Auth and injects its session token
provider. The access token itself must never be placed in Vite environment
variables. This frontend implementation does not imply that any cloud route,
Cognito resource, authorizer or deployment exists or is reachable.

The service protocols require adapters to implement atomic event, plan and repair
state transitions with conditional transaction semantics. The provider-independent
job/outbox records and transition functions in `solver/workflow.py` are
implemented and tested locally. `SQLiteDurableRepository` applies them in real
temporary SQLite transactions. DynamoDB adapter code has deterministic fake
tests, but no real DynamoDB repository integration, cloud dispatcher, or deployed
transport exists. The provider-independent local workflow engine uses
an injected execution starter, not a cloud service integration. The synchronized in-memory test double checks service-level
behavior only; SQLite evidence does not prove AWS transaction behavior. Durable
job creation must write the outbox atomically with the job and idempotency record.
A dispatcher must claim with a lease, use a
deterministic execution name derived from job ID and generation, reconcile
uncertain start responses, retry with bounded backoff, and recover due/expired
outbox records. See `ASYNC_SOLVER_WORKFLOW.md` and `CLOUD_DATA_MODEL.md` for the
proposed exact transaction design. These AWS persistence and dispatch guarantees
remain unimplemented and unverified.

## Polling

Polling is the approved initial status mechanism. Use `GET /v1/jobs/{id}` at a
bounded interval with exponential backoff and jitter; stop polling at terminal
status. A nonterminal job response includes an integer-seconds `Retry-After`
header as the server's minimum suggested delay. Clients wait at least that long
before polling again; `429` uses the same minimum-delay rule. Terminal responses
omit this polling header. Do not run a permanent tight polling loop. Real-time
subscriptions and WebSocket events are deferred.
