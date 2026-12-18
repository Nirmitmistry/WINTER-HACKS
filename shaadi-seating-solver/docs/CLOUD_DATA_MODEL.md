# Cloud data model proposal (DynamoDB)

**Status: approved target storage design; not implemented. This does not alter `DATA_MODEL.md` or the local SQLite schema. Initial AWS spend authorization is ₹0; cost feasibility is unproven.**

The cloud-independent service and repository protocols in `solver/service.py` are
implemented and tested with in-memory repositories. This DynamoDB layout and all
production storage adapters remain proposed and unimplemented.

The cloud API stores the canonical solver `Problem` as one immutable event-revision
snapshot. This matches the current app, which loads and edits an entire event
problem. The application checks encoded item size before writing. DynamoDB items
are limited to 400 KB; the application budget is 350 KiB to leave room for keys,
attribute names and later schema fields. Larger snapshots use a private S3 object
and a small pointer in the revision item. The checked-in 400-guest fixture is
98,750 bytes as a JSON file; production snapshots must still be measured after
canonical serialization. See [DynamoDB constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html).

## Table and keys

Use one DynamoDB table per environment, initially named
`SeatingData-{environment}`. Capacity mode is not approved until cost estimates
are complete; on-demand mode is metered and not covered by the provisioned
always-free allowance. Primary keys are string attributes `PK` and `SK`. Every
wedding uses `PK = EVENT#{eventId}`. Each event has exactly one `ownerSub` sourced
from verified Cognito JWT `sub`; no membership or invitation entities exist in v1. Event IDs, guest
IDs, household IDs, table IDs and plan IDs remain opaque stable strings from the
canonical data model; display names are never keys.

| Entity | PK | SK | Mutability |
|---|---|---|---|
| Event head | `EVENT#{eventId}` | `META` | Mutable revision and accepted-plan pointers; owner and event metadata |
| Immutable event revision | `EVENT#{eventId}` | `REV#{revision padded to 12 digits}` | Immutable canonical `Problem` or S3 reference |
| Unaccepted repair candidate snapshot | `EVENT#{eventId}` | `CANDIDATE#{jobId}` | Immutable proposed problem snapshot; not the current event revision |
| Solve/repair job | `EVENT#{eventId}` | `JOB#{createdAt}#{jobId}` | Status lifecycle; source revision immutable |
| Plan result | `EVENT#{eventId}` | `PLAN#{createdAt}#{planId}` | Result snapshot immutable; lifecycle/decision fields conditionally transition |
| Repair history | `EVENT#{eventId}` | `REPAIR#{createdAt}#{repairId}` | Append-only request and result reference |
| Plan decision | `EVENT#{eventId}` | `DECISION#{createdAt}#{decisionId}` | Append-only accept/reject audit record |
| Idempotency record | `ACTOR#{actorSub}` | `IDEMP#{scopeHash}` | Operation/event/key digest, request hash and resulting job ID; expires under approved retention |

Owner-scoped access patterns are mandatory. The authoritative event-list
mechanism is a sparse GSI on event-head (`META`) items in the same base table;
there is no separate owner-index item. Each event head stores
`GSI1PK=OWNER#{ownerSub}` and `GSI1SK=EVENT#{eventId}` along with only opaque
event ID and non-sensitive summary attributes needed for listing. Event creation
writes these attributes with the head. Changes to event-list summary fields update
the head item, and DynamoDB maintains the sparse GSI from those attributes.
To list events, query `GSI1PK=OWNER#{verified JWT sub}` and sort/page by
`GSI1SK`. GSI reads are eventually consistent. For every event-specific request,
the API must still read the event head and check `ownerSub == verified JWT sub`
server-side before reading or returning revisions, jobs, plans, repairs, decisions
or artifacts. Jobs and plans inherit parent-event ownership and cannot be
authorized independently. Never trust owner IDs supplied by the client.

## Example items

Event head:

```json
{
  "PK": "EVENT#evt_01J...",
  "SK": "META",
  "ownerSub": "cognito-subject",
  "name": "Winter reception",
  "date": "2027-02-14",
  "currentRevision": 12,
  "acceptedPlanId": "plan_01J...",
  "createdAt": "2026-12-18T16:00:00Z",
  "updatedAt": "2026-12-20T09:30:00Z",
  "GSI1PK": "OWNER#cognito-subject",
  "GSI1SK": "EVENT#evt_01J..."
}
```

Inline revision (the problem is the canonical `DATA_MODEL.md` JSON, including
guests, households, tables, rules, weights and options):

```json
{
  "PK": "EVENT#evt_01J...",
  "SK": "REV#000000000012",
  "revision": 12,
  "parentRevision": 11,
  "createdBy": "cognito-subject",
  "createdAt": "2026-12-20T09:30:00Z",
  "problem": { "version": 1, "seed": 42, "guests": [], "households": [], "tables": [], "rules": [] },
  "sha256": "canonical-snapshot-digest"
}
```

Oversized revision variant:

```json
{
  "PK": "EVENT#evt_01J...",
  "SK": "REV#000000000013",
  "revision": 13,
  "parentRevision": 12,
  "snapshot": { "bucket": "environment-specific-private-bucket", "key": "events/evt_01J/revisions/13.json", "versionId": "..." },
  "contentLength": 412000,
  "sha256": "canonical-snapshot-digest"
}
```

Job and plan summaries store no guest names:

```json
{
  "PK": "EVENT#evt_01J...",
  "SK": "JOB#2026-12-20T09:31:00Z#job_01J...",
  "jobId": "job_01J...",
  "kind": "repair",
  "status": "PROPOSED",
  "sourceRevision": 12,
  "basePlanId": "plan_01H...",
  "candidatePlanId": "plan_01J...",
  "stateMachineExecutionArn": "arn:...",
  "createdAt": "2026-12-20T09:31:00Z",
  "completedAt": "2026-12-20T09:31:24Z"
}
```

The plan record contains the unchanged solver `Solution` or `RepairResult` fields,
the source revision, the solver variant, verification outcome, and a result/snapshot
reference. It does not silently become the accepted plan when written. Acceptance
is represented by the event head pointer plus a separate decision record.

## Access patterns

| Need | Operation |
|---|---|
| List events owned by caller | Query `GSI1PK=OWNER#{sub}`; filter/continue by `GSI1SK` |
| Read event head | Strongly consistent `GetItem(EVENT#{id}, META)` after owner authorization |
| Read current problem | Read head, then strong `GetItem(EVENT#{id}, REV#{currentRevision})`; fetch S3 object only when referenced |
| Read a historical revision | Strong `GetItem` by exact event/revision key |
| List plans, jobs or repairs for event | Query `PK=EVENT#{id}` with the relevant `SK` prefix and a pagination cursor |
| Read job/plan | Exact event partition and sort key; verify owner before returning |
| Check idempotency | Exact `ACTOR#{sub}` / `IDEMP#{scopeHash}` read |
| Download oversized plan/snapshot | Short-lived pre-signed S3 URL after event/plan authorization |

Paginate all history reads. The UI requests only a bounded page and can fetch a
selected full plan separately. Do not return all revisions or artifacts by default.

## Revision writes and concurrency

The v1 event content-update API is `PUT /v1/events/{eventId}` with event metadata and
the complete canonical `Problem`; individual guest, household, table and rule
mutation routes are deferred. Every accepted edit creates a new immutable
revision; it never edits a prior snapshot. The API normalizes and validates the complete candidate `Problem`,
recomputes derived `size`/`seatCost` and physics through the existing model, and
computes a canonical digest. It then uses a `TransactWriteItems` operation to:

1. Put `REV#{nextRevision}` with a condition that the key does not already exist.
2. Update the event head only if its current revision equals the caller's expected
   revision and `ownerSub` equals the authenticated actor. Advance the revision,
   update summary/owner-index attributes, and clear `acceptedPlanId` (the old plan
   remains historical) in that one head update.

The event head and revision are two distinct items, so the transaction can publish
them atomically. DynamoDB transactions support at most 100 unique items and 4 MB
aggregate transaction data; this write uses a small fixed number. Do not model each
of 400 guests as a separate transaction write in one revision commit. A complete
event snapshot fits this application's aggregate access pattern and avoids partial
guest edits becoming visible. See [DynamoDB transaction behavior and limits](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html).

For a snapshot above the 350 KiB application limit, first write an immutable,
checksummed object to a versioned private S3 bucket with service-managed
encryption, then transact the DynamoDB revision pointer and event-head update. A
customer-managed KMS key is separately chargeable and excluded under the current
₹0 approval unless explicitly reviewed and approved. A revision conflict can leave an
unreferenced object; a scheduled cleanup removes only objects not referenced by a
revision after a conservative grace period. S3 lifecycle/retention must not delete
referenced revision objects.

## Plans, repairs and approval

- Every job permanently stores `sourceRevision`; repair jobs also store the
  accepted `basePlanId` and candidate revision reference.
- A solve plan references the exact immutable source revision.
- A repair proposal stores its immutable candidate snapshot at
  `CANDIDATE#{jobId}` separately from the current event head. It is not a published
  revision while pending; the event revision and accepted-plan pointer remain
  unchanged. Proposal persistence must not mutate the active event snapshot.
- The verifier checks the candidate against the exact problem snapshot and stores
  the violation count/result. Only zero-violation feasible results can be accepted.
- Acceptance requires explicit owner action and `If-Match` for the proposal's
  `sourceRevision`. It rechecks the independent verifier result, then conditionally
  copies the candidate snapshot into the next `REV#...` item, advances the event
  head and points `acceptedPlanId` at the candidate plan in one transaction. The
  transaction also records an append-only acceptance decision and conditionally
  transitions the proposal/job. A stale candidate returns a conflict and remains
  history only; no active event or accepted-plan values change.
- Rejection conditionally records an append-only rejection decision and terminal
  proposal state. It does not update the event head, create an active revision,
  or change the accepted-plan pointer. Refreshing the client only reloads pending
  proposal state; it never implies acceptance.
- A decision record is append-only. Plan result data is immutable; only small
  lifecycle metadata can transition with conditional writes.

## Idempotency

Require an `Idempotency-Key` for solve and repair creation. Define the namespace as
`(verified owner sub, event ID, operation, client key)`. Derive `scopeHash` from a
canonical encoding of `(event ID, operation, client key)` and hash the raw key
before storing it as an attribute; do not put the raw key in a DynamoDB key. Store
the owner, event, operation, key digest, canonical request-body digest, source
revision, job ID and expiry. The request digest includes the source revision and
operation parameters. A retry with the same key and digest returns the original
job even if the event has advanced. Reusing that scoped key with different content
returns `409 idempotency_key_reused`.

The application service defines `create_or_get_job` as one atomic repository
operation. For an existing key, the repository first compares the digest and
returns the existing job; for a new key it atomically reserves the key, creates
the job, and condition-checks event ownership, expected revision, and (for repair)
the currently accepted base plan. A payload mismatch conflicts; a new request with
a stale revision/base plan conflicts without creating a job. The in-memory test
repository exercises duplicate concurrency, but no durable adapter currently
implements these guarantees. The record retention window remains a business and
operations choice; DynamoDB TTL cleanup is asynchronous, so application logic must
check expiry rather than relying on immediate deletion.

## Required repository transaction semantics

These are requirements on a future durable adapter, not behavior verified by the
in-memory test double. Repository methods that publish state must be conditional
transactions with no partial writes:

- `EventRepository.update_event` must transactionally condition-check the head's
  `ownerSub` and exact `revision`, put the next immutable revision only when its
  key is absent, update the event head, and clear `acceptedPlanId` (or explicitly
  mark that pointer non-current) in the same transaction. Existing plan records
  remain historical and immutable. A failed condition leaves the head, revision,
  and plan pointer untouched.
- `PlanRepository.accept_plan` must condition-check event ownership/revision and
  the plan's event ID, exact `sourceRevision`, verification result and version
  ordering before updating the accepted pointer and decision metadata. Repeating
  acceptance of that same pointer may return idempotently; an older version must
  not change it.
- `RepairRepository.accept_repair` must condition-check owner, event revision,
  repair event/state/source revision, current accepted `basePlanId`, candidate
  identity/source and verified result; then put the next immutable event
  revision, advance the head and accepted-plan pointer, and mark the proposal
  accepted as one transaction. Concurrent acceptances based on the same old
  head must leave at most one winner; all failed writes leave every item intact.
- `RepairRepository.reject_repair` must condition-check owner, event relationship
  and `decision = PENDING`, then transition the decision once. It must not write
  the event head, revision or accepted-plan pointer.

For DynamoDB, implement these checks with `TransactWriteItems`, `ConditionCheck`
or conditional `Put`/`Update` operations on the exact event-head, immutable
revision, plan and repair keys. Keep the entire acceptance write set in one
transaction and translate conditional cancellation to a conflict. DynamoDB
transaction limits, item sizes and any referenced S3 artifact consistency must be
accounted for. Local tests exercise service semantics and a synchronized in-memory
double only; they do not prove DynamoDB serialization, transaction capacity, or
failure behavior. A future adapter needs integration tests against an approved
test environment before those guarantees can be claimed.

## Job dispatch recovery (future, not implemented)

Durable job creation can succeed while `StartExecution` fails or returns an
uncertain network error. The planned adapter must prevent a permanently queued
job from being silently abandoned. Atomically create the job, idempotency record
and an outbox/dispatch record in the same DynamoDB transaction. A dispatcher
claims pending outbox records conditionally, starts the Standard workflow with a
deterministic execution name derived from `jobId`, and marks dispatch confirmed
only after reconciling the response. Retries use the same job and execution name;
an uncertain start is reconciled by querying the known execution/job state rather
than creating another job. A bounded retry policy plus a scheduled reconciler
must find old `QUEUED` jobs without confirmed dispatch and retry or transition
them to a sanitized terminal dispatch error. The outbox, dispatcher, workflow
start and queued-job recovery are not implemented in this repository.

Step Functions Standard execution names should be deterministic from the job ID,
but task writes still need conditional idempotency. A workflow Retry can replay an
integration after an uncertain response.

## DynamoDB versus PostgreSQL

DynamoDB is the approved database choice for the first cloud version. It matches
single-owner access to complete versioned snapshots, avoids connection
management, and supports conditional revision publication. Capacity mode and
production feasibility remain blocked on the ₹0 cost review: the checked-in
roughly 99 KiB revision snapshot consumes about 198 WCU for that item alone in a
`TransactWriteItems` operation (about 99 normal WCUs by item-size rounding,
doubled for transactional writes). This excludes the event-head and other
transaction items and applicable index writes, so the complete transaction may
consume more. This exceeds the published always-free allowance of 25 provisioned
WCU/RCU. The previously proposed on-demand mode is metered and not included in
that allowance. Do not claim free cloud use until measured write patterns and a
valid estimate establish otherwise; this estimate does not authorize deployment
or paid AWS usage under the ₹0 budget.

PostgreSQL is better if requirements become relational: concurrent fine-grained
edits, collaborative ownership joins, reporting across weddings, arbitrary
queries, or constraints spanning multiple entities. Its multi-row transactions
make those writes easier to reason about, but Lambda connection pooling, VPC
networking, failover behavior, and database capacity need operational design. An
Aurora Serverless v2 PostgreSQL cluster can scale capacity, including auto-pause on
supported versions, but cold-resume behavior and cost need measurement. See
[Aurora Serverless v2 scaling](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2.setting-capacity.html).

Shared collaboration is explicitly deferred. A future model could add membership
records keyed by event and user, explicit roles, owner-issued invitations with
expiring token hashes, revocation and audited ownership transfer. Every API
operation would still authorize server-side. Do not add these records or flows in
v1. Reconsider PostgreSQL through a separate decision if collaborative relational
writes or reporting become requirements.
