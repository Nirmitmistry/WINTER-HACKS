# Cloud API contract proposal

**Status: approved target cloud transport contract; not implemented.** It wraps the
existing Python solver contract. Cloud deployment is blocked until account, Region
and ₹0 cost checks pass. Do not change `docs/API_CONTRACT.md` or the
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
- Solve/repair creation requires an `Idempotency-Key` header. A repeated key and
  identical request returns the original job; a repeated key with a different
  request returns `409 idempotency_key_reused`.
- Responses never log or echo full guest records in errors. Validation issues may
  contain field paths and opaque IDs, not guest names or accessibility notes.
- The canonical `Problem` JSON follows `DATA_MODEL.md`; `seatCost`, `size`, warmth
  and draught are derived/validated on the server.
- Solver statuses remain `optimal`, `feasible`, `infeasible`, `error`. The cloud job
  wrapper adds lifecycle statuses without changing those solver values.

## Event endpoints

| Method and path | Purpose | Response |
|---|---|---|
| `POST /v1/events` | Create event from name/date and a complete canonical problem | `201` with event summary, `revision: 1`, and ETag |
| `GET /v1/events` | List caller-owned event summaries, paginated | `200` |
| `GET /v1/events/{eventId}` | Read event head and current problem revision | `200` with ETag |
| `PUT /v1/events/{eventId}` | Update event metadata and complete canonical problem as one revision | `200` with new revision and ETag |
| `PUT /v1/events/{eventId}/problem` | Validate and publish a complete revised problem (atomic edit boundary) | `200` with new revision and ETag |
| `GET /v1/events/{eventId}/revisions/{revision}` | Read an immutable historical revision | `200` |
| `DELETE /v1/events/{eventId}` | Owner-only deletion request; mark event unavailable and queue purge under approved retention policy | `202` with deletion request ID |

### Guest, household, table and rule endpoints

These resource routes are a REST view of the current revision. Every mutation
requires `If-Match`; the service applies it to a copy of the complete current
problem, validates all relationships and hard-rule references, then publishes one
new immutable revision. The service must not write a guest row while leaving its
household's `guestIds`, `size` or derived `seatCost` inconsistent.

| Resource | Read | Create/update/delete |
|---|---|---|
| Guests | `GET /v1/events/{id}/guests`; `GET /v1/events/{id}/guests/{guestId}` | `POST /v1/events/{id}/guests`; `PUT` or `DELETE /v1/events/{id}/guests/{guestId}` |
| Households | `GET /v1/events/{id}/households`; `GET /v1/events/{id}/households/{householdId}` | `POST /v1/events/{id}/households`; `PUT` or `DELETE /v1/events/{id}/households/{householdId}` |
| Tables/hall | `GET /v1/events/{id}/tables`; `GET /v1/events/{id}/tables/{tableId}` | `POST /v1/events/{id}/tables`; `PUT` or `DELETE /v1/events/{id}/tables/{tableId}` |
| Rules | `GET /v1/events/{id}/rules`; `GET /v1/events/{id}/rules/{ruleId}` | `POST /v1/events/{id}/rules`; `PUT` or `DELETE /v1/events/{id}/rules/{ruleId}` |

Guest/household updates must preserve the data model's single-household membership
and update both sides of that relationship in the same candidate snapshot. A
delete that would leave an empty household, a dangling rule, or an invalid pinned
table is rejected with structured validation issues. A multi-record change can use
`PUT /v1/events/{id}/problem` to submit the complete candidate atomically. Event
deletion is soft/unavailable first; physical purge timing and backup treatment are
blocked on the owner's retention decision.

The `PUT` endpoint is the initial safe write primitive and aligns with the local
API's complete `SolverProblem` save. Guest, household, table and rule forms submit
one validated candidate problem per immutable revision so related changes publish
together. Dedicated partial-write routes are deferred unless they preserve the
same revision transaction and validation.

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
`affinity_first`. The API captures the exact current revision, creates a durable
job and starts a Standard workflow. It returns `202 Accepted` rather than waiting
for CP-SAT:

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

Returns `200` with `QUEUED`, `RUNNING`, `READY`, `PROPOSED`, `INFEASIBLE`,
`ERROR`, `STALE`, or `REJECTED`. `INFEASIBLE` is a completed business outcome,
not an HTTP error. `ERROR` may include a sanitized code such as `SOLVER_TIMEOUT`,
`SOLVER_UNKNOWN`, `SOLVER_FAILURE`, `VERIFICATION_FAILED`, or
`WORKFLOW_FAILURE`. It must never claim proven infeasibility for an unknown or
timed-out solve.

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

### Plan retrieval and decision

- `GET /v1/events/{eventId}/plans` — paginated plan summaries.
- `GET /v1/events/{eventId}/plans/{planId}` — result, metrics, explanation and
  assignments; the server checks current ownership and verification record.
- `POST /v1/events/{eventId}/plans/{planId}/accept` — requires `If-Match` for the
  current event revision. A verified `READY` plan must refer to that revision. A
  verified repair proposal may publish its candidate revision atomically. Returns
  `200` with accepted plan ID and resulting revision.
- `POST /v1/events/{eventId}/plans/{planId}/reject` — explicitly rejects a repair
  proposal; leaves the accepted plan and current revision unchanged.

There is no “accept” operation for `INFEASIBLE`, `ERROR`, stale, or unverified
assignments. A proposed repair is never accepted automatically.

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

The API checks the accepted base plan belongs to the event and is current for the
supplied revision. The existing delta validation remains authoritative. Response
is `202` with a `QUEUED` job. A feasible, verified result ends `PROPOSED`, stores
the complete `RepairResult` contract and movement diff, but leaves the accepted
plan untouched until explicit approval.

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

## Polling

Polling is the approved initial status mechanism. Use `GET /v1/jobs/{id}` at a
bounded interval with exponential backoff and jitter; stop polling at terminal
status and return `Retry-After` while queued/running. Do not run a permanent tight
polling loop. Real-time subscriptions and WebSocket events are deferred.
