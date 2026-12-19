# Cloud API contract proposal

**Status: approved target cloud transport contract; HTTP transport is not implemented.**
The cloud-independent application service and repository protocols are implemented
in `solver/service.py`; no production repository adapter or cloud route invokes them
yet. It wraps the existing Python solver contract. Cloud deployment is blocked until
account, Region and ₹0 cost checks pass. Do not change `docs/API_CONTRACT.md` or the
`solver/application.py` operation/result shapes as part of this design.

## Authentication and ownership

Every `/v1` route requires a Cognito User Pool access token in
`Authorization: Bearer <JWT>`. API Gateway HTTP API validates the configured token
issuer, audience, expiry and route scope. The application Lambda takes the caller
identity from the validated `sub` claim. It never trusts `ownerSub`, `userId`, or
similar values in a request body. It authorizes the caller against the event owner
before reading or changing any event, revision, job, plan, repair or export.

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
- Event write routes require `If-Match: "rev-{revision}"`. A mismatch returns
  `409 revision_conflict` and does not write.
- A successful event write returns the new `ETag` and revision.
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
  update must be atomic. This deadline and recovery design is provider-independent;
  it has no durable implementation or cloud verification.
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

Individual guest, household, table/hall and rule read/write routes are deferred in
v1. Frontend forms may edit those entities locally, but persist a complete
candidate event through the `PUT` above. Event deletion is soft/unavailable first;
physical purge timing and backup treatment require a separate retention decision.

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

The empty arrays here only illustrate the envelope. Production validation returns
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
  "kind": "solve",
  "status": "QUEUED",
  "sourceRevision": 12,
  "statusUrl": "/v1/jobs/job_01J..."
}
```

### `GET /v1/jobs/{jobId}`

Returns `200` with a presentation status of `QUEUED`, `DISPATCHING`, `RUNNING`,
`READY`, `PROPOSED`, `INFEASIBLE`, `ERROR`, `STALE`, or `CANCELLED`. The durable
provider-independent job states are `QUEUED`, `DISPATCHING`, `RUNNING`,
`SUCCEEDED`, `INFEASIBLE`, `FAILED`, `CANCELLED`, and `STALE`. A durable
`SUCCEEDED` maps to `READY` for solve and `PROPOSED` for repair; `FAILED` maps to
`ERROR`. `REJECTED` is a repair decision/history state, not a job status.
`INFEASIBLE` is a completed business outcome, not an HTTP error. `ERROR` may
include a sanitized code such as `SOLVER_TIMEOUT`,
`SOLVER_UNKNOWN`, `SOLVER_FAILURE`, `VERIFICATION_FAILED`,
`JOB_DEADLINE_EXCEEDED`,
`WORKFLOW_EXECUTION_FAILED`, `WORKFLOW_EXECUTION_TIMED_OUT`, or
`WORKFLOW_EXECUTION_ABORTED`. It must never claim proven infeasibility for an
unknown or timed-out solve. Workflow execution codes are fixed safe categories;
provider error/cause text is not returned or logged. If a worker still owns a
valid lease when its workflow reports terminal failure, the job remains
recoverable until the worker publishes a verified result or the lease expires
and fences it.

In the proposed worker repository contract, recording a terminal workflow
failure preserves an active worker's existing lease as a bounded opportunity to
publish a verified result. Heartbeat updates must condition on the absence of
pending workflow-failure identity fields; they cannot extend that lease. At
expiry, recovery finalizes the sanitized workflow error and fences the old token.
This cloud behavior is not implemented by the current HTTP adapter or a durable
repository.

```json
{
  "jobId": "job_01J...",
  "eventId": "evt_01J...",
  "kind": "solve",
  "status": "READY",
  "sourceRevision": 12,
  "planId": "plan_01J...",
  "solverStatus": "feasible",
  "verification": { "verified": true, "violations": 0 },
  "createdAt": "2026-12-20T09:31:00Z",
  "completedAt": "2026-12-20T09:31:20Z"
}
```

### `POST /v1/jobs/{jobId}/cancel`

This proposed owner-only operation cancels only a `QUEUED` job whose outbox is
still `PENDING`. The repository must atomically transition both job and outbox
to `CANCELLED`; if dispatch already claimed the outbox or the worker started, it
returns `409 invalid_operation` and leaves both records unchanged. No cancellation
route is implemented in the current local adapter.

### Plan retrieval and decision

- `GET /v1/events/{eventId}/plans` — paginated plan summaries.
- `GET /v1/events/{eventId}/plans/{planId}` — result, metrics, explanation and
  assignments; the server checks current ownership and verification record.
- `POST /v1/events/{eventId}/plans/{planId}/accept` — requires `If-Match` for the
  current event revision. A verified `READY` plan must refer to that exact
  `sourceRevision`; metadata-only edits also make older plans stale. A
  verified repair proposal may publish its candidate revision atomically. Returns
  `200` with accepted plan ID and resulting revision.
- `POST /v1/events/{eventId}/plans/{planId}/reject` — explicitly rejects a repair
  proposal; leaves the accepted plan and current revision unchanged.

There is no “accept” operation for `INFEASIBLE`, `ERROR`, stale, or unverified
assignments. A proposed repair is never accepted automatically. Accepting a repair
must verify the stored candidate again, compare `If-Match` with its
`sourceRevision`, and atomically publish the candidate problem as the next event
revision while advancing the accepted-plan pointer and recording the decision. A
failed check changes none of those active values. Rejecting a pending repair
records rejection while leaving the event revision and accepted-plan pointer
unchanged.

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
`QUEUED` job. A feasible, verified result ends `PROPOSED`, stores
the complete `RepairResult` contract, movement diff and separate candidate problem,
but leaves both the active event revision and accepted-plan pointer untouched
until explicit approval. A stale proposal cannot be rebased automatically.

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

`solver/service.py` defines an injected `CallerIdentity`, owner-scoped event
operations, job status reads, plan/repair access and decisions, revision checks,
validated complete problem updates, and job idempotency semantics through
repository protocols. It has no HTTP status mapping and does not verify JWTs.
Tests use an in-memory
repository double with atomic reservation. The local HTTP adapter continues to
use `SQLiteRepository` directly and is a separate, unauthenticated development
interface; it is not an implementation of the cloud service protocols. Cognito
JWT verification, API Gateway routes, DynamoDB/SQLite repository adapters, job
dispatch, and cloud deployment remain unimplemented.

The service protocols require a future repository to implement atomic event,
plan and repair state transitions with conditional transaction semantics. The
provider-independent job/outbox records and transition functions in
`solver/workflow.py` are implemented and tested locally, but no durable workflow
repository, dispatcher, or cloud transport exists. The synchronized in-memory
test double checks service-level behavior only; it is not evidence of durable
transaction behavior. Durable job creation must write the outbox atomically with
the job and idempotency record. A dispatcher must claim with a lease, use a
deterministic execution name derived from job ID and generation, reconcile
uncertain start responses, retry with bounded backoff, and recover due/expired
outbox records. See `ASYNC_SOLVER_WORKFLOW.md` and `CLOUD_DATA_MODEL.md` for the
proposed exact transaction design. These AWS persistence and dispatch guarantees
remain unimplemented and unverified.

## Polling

Polling is the approved initial status mechanism. Use `GET /v1/jobs/{id}` at a
bounded interval with exponential backoff and jitter; stop polling at terminal
status and return `Retry-After` while queued/running. Do not run a permanent tight
polling loop. Real-time subscriptions and WebSocket events are deferred.
