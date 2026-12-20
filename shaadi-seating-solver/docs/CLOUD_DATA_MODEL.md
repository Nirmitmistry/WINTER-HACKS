# Cloud data model proposal (DynamoDB)

**Status: approved target storage design with provider-injected DynamoDB/S3 adapter code now implemented locally in Phase 18.6. No AWS resources, indexes, buckets, or runtime integration have been created or tested. This does not alter `DATA_MODEL.md` or the local SQLite schema. Available credits are authorized only for eligible Free Plan usage; out-of-pocket spend is ₹0. Cost and account/Region eligibility remain unverified.**

The cloud-independent service/repository protocols in `solver/service.py` and
provider-independent workflow records/transitions in `solver/workflow.py` are
implemented and tested with in-memory repositories. Phase 18.2 adds
`SQLiteDurableRepository` plus filesystem snapshots as a separate local contract
adapter. `DynamoDBRepository`, `S3SnapshotStore`, and the explicit runtime
factory are implemented against injected client protocols and deterministic
fakes. They have not been exercised against AWS; IAM, table/index definitions,
bucket policy, quotas, retries, transaction behavior, and deployed runtime
compatibility remain unverified.

The cloud API stores the canonical solver `Problem` as one immutable event-revision
snapshot. This matches the current app, which loads and edits an entire event
problem. The current adapter stores immutable snapshots in S3 before writing
metadata pointers; it does not yet choose inline versus S3 by size. DynamoDB items
are limited to 400 KB; the application budget is 350 KiB to leave room for keys,
attribute names and later schema fields. The checked-in 400-guest fixture is
98,750 bytes as pretty-printed JSON, but its canonical compact JSON is 58,825
bytes. Represented as a DynamoDB Map/List, a representative revision item is
estimated at 45,004 bytes (about 44 KiB after write-unit rounding), including
keys, metadata and digest. This is a local recursive sizing estimate, not a
DynamoDB service measurement; measure the exact production item before deployment.
See [DynamoDB constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html)
and [the cost optimization investigation](DYNAMODB_COST_OPTIMIZATION.md).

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
| Solve/repair job | `EVENT#{eventId}` | `JOB#{createdAt}#{jobId}` | Status lifecycle; source revision and absolute execution deadline immutable |
| Immutable job input | `EVENT#{eventId}` | `INPUT#{jobId}` | Canonical request payload; immutable for the job lifetime |
| Plan result | `EVENT#{eventId}` | `PLAN#{createdAt}#{planId}` | Immutable result and verification metadata; acceptance is in event head/decision item |
| Verification result | `EVENT#{eventId}` | `VERIFY#{verificationId}` | Immutable verifier outcome bound to job, source revision and candidate digest |
| Repair proposal/history | `EVENT#{eventId}` | `REPAIR#{createdAt}#{repairId}` | Immutable request/base/result references with conditional pending-to-decision state |
| Plan decision | `EVENT#{eventId}` | `DECISION#{createdAt}#{decisionId}` | Append-only accept/reject audit record |
| Idempotency record | `ACTOR#{actorSub}` | `IDEMP#{scopeHash}` | Operation/event/key digest, request hash and resulting resource type/ID; expires under approved retention |
| Dispatch outbox | `EVENT#{eventId}` | `OUTBOX#{jobId}#{generation padded to 4 digits}` | Conditional pending/lease/confirmed/dead lifecycle |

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

The dispatch access pattern uses a second sparse GSI on outbox records only:
`GSI2PK=OUTBOX#{shard}` and `GSI2SK={availableAt epoch-seconds padded to 10 digits}#{jobId}#{generation padded to 4 digits}`.
Use a fixed, versioned shard count (initial proposal: 16) and derive the shard
deterministically from a hash of `jobId`. Pending and expired-claim records carry
these attributes with their next eligible timestamp; confirmed, dead and cancelled
records remove them. A scheduler queries each shard for due records. GSI results
are eventually consistent and only nominate work: a conditional transaction on
the base-table outbox and job records must win the lease before any dispatcher
starts an execution. The claim transaction changes the outbox to `CLAIMED`, sets
`leaseToken`/`leaseEpoch`/`leaseExpiresAt`, increments the job's monotonic
`dispatcherEpoch` and `attemptCount`, and moves the job to `DISPATCHING` when
appropriate. Lease release/retry updates the eligible GSI sort key atomically;
it never resets the job epoch.

Deadline recovery uses a third proposed sparse GSI on nonterminal JOB items:
`GSI3PK=JOB-DEADLINE#{shard}` and
`GSI3SK={executionDeadlineAt epoch-seconds padded to 10 digits}#{jobId}`. Use a
fixed versioned shard count and deterministic `jobId` hash. Create the index
attributes with the job and remove them in the same transaction that makes a job
terminal. A scheduled recovery scan queries due shards; results only nominate
jobs, and a conditional transaction rechecks job state and deadline before
failing the job and fencing its worker/dispatcher tokens. This is proposed cloud
indexing, subject to account, cost, and service review; it is not implemented.

The provider-independent persistence records are `EventHeadRecord`,
`EventRevisionRecord`, `JobInputRecord`, `PlanSnapshotRecord`, `VerificationRecord`,
`RepairProposalRecord`, `PlanDecisionRecord`, `JobRecord`, `IdempotencyRecord`, and
`DispatchOutboxRecord` in `solver/workflow.py`. `solver/service.py` retains
application-facing `EventRecord`, `PlanRecord`, and `RepairRecord` DTOs. These
records define the adapter boundary but are not themselves DynamoDB items. The
separate `SQLiteDurableRepository` implements the service/workflow contracts
for local development using a transactional SQLite state row and filesystem
snapshots. Phase 18.6 adds DynamoDB adapter code for these protocols;
deterministic fake tests do not prove service transaction semantics or AWS
compatibility.

## Phase 18.6 adapter mapping and limits

The checked-in repository uses one `PK`/`SK` table and expects four GSIs:

| Index | Sparse records and attributes | Purpose |
|---|---|---|
| GSI1 | Event head: `GSI1PK=OWNER#{ownerSub}`, `GSI1SK=EVENT#{eventId}` | Owner event listing (eventually consistent; each head is rechecked) |
| GSI2 | Pending/claimed outbox: `GSI2PK=OUTBOX#{shard}`, `GSI2SK={dueEpoch}~{jobId}~{generation}` | Bounded dispatcher candidate scan |
| GSI3 | Nonterminal jobs: `GSI3PK=JOB-DEADLINE#{shard}`, `GSI3SK={deadline}~{jobId}` | Deadline recovery candidate scan |
| GSI5 | Running jobs with leases: `GSI5PK=WORKER-LEASE#{shard}`, `GSI5SK={expiry}~{jobId}` | Expired worker recovery candidate scan |

The adapter also uses a base-table `PLANVERSION` item per event to allocate
unique plan versions transactionally, `LOOKUP#{entity}#{id}/ROOT` items for
direct plan/repair/job lookup, and event-partition
`CLAIM#{leaseType}#{jobId}#{requestId}` items as non-reusable claim records.
GSI4 is not used by current direct lookup. Indexes must be provisioned with
these exact keys before use; code does not create them. Query scans are capped
at 20 pages of at most 100 items per query/shard and fail when a bound is
exceeded. Current service protocols return whole lists, so cursor pagination is
not implemented by this adapter; more than 10,000 query results fail safely
rather than truncate. The API cursor contract needs a repository paging
extension before production-scale history use.

Every snapshot is written to the configured S3 bucket before metadata points to
it. The local adapter uses `If-None-Match: *`, requests `AES256` server-side
encryption, reads the object back, and verifies SHA-256 and byte count. Keys are
content addressed under `{prefix}/events/{eventId}/sha256/{digest}.json`. The
adapter lists bounded orphan candidates but exposes no delete method. Cleanup
requires a complete live-reference set and conservative grace period; versioning,
public-access block, lifecycle, retention and bucket policies remain deployment
work and are not configured by these modules.

The runtime factory accepts explicit region/table/bucket/prefix configuration,
imports boto3 only when explicitly called, and otherwise uses the standard
credential-provider chain. Tests inject clients. The Lambda Python base image
supplies boto3; no package was added to the solver lock. The factory does not
configure authentication, IAM, table/index creation, retries or AWS resources.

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
  "acceptedPlanVersion": 4,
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

Job and plan summaries store no guest names. A job uses the provider-independent
states below; `READY`, `PROPOSED`, `ERROR`, and `REJECTED` are API presentation or
repair-decision values, not durable worker states:

```json
{
  "PK": "EVENT#evt_01J...",
  "SK": "JOB#1797759060#job_01J...",
  "jobId": "job_01J...",
  "operation": "repair",
  "status": "RUNNING",
  "sourceRevision": 12,
  "basePlanId": "plan_01H...",
  "inputId": "input-job_01J...",
  "requestHash": "sha256...",
  "attemptCount": 1,
  "dispatchGeneration": 1,
  "workerEpoch": 1,
  "workerLeaseToken": "opaque-fresh-token",
  "workerClaimRequestId": "claim_req_01J...",
  "dispatcherEpoch": 1,
  "createdAt": 1797759060,
  "executionDeadlineAt": 1797759660,
  "workerLeaseExpiresAt": 1797759360,
  "executionFailureState": null,
  "executionFailureName": null,
  "executionFailureGeneration": null,
  "resultOutcome": null,
  "completedAt": null
}
```

`createdAt` and `executionDeadlineAt` are epoch seconds in the JOB item, matching
the provider-independent `JobRecord`; this example uses
`1797759660 = 1797759060 + 600`.

The immutable input item is keyed by `PK=EVENT#{eventId}`, `SK=INPUT#{jobId}`
and contains `inputId`, `jobId`, `ownerSub`, `operation`, `sourceRevision`,
optional `basePlanId`, canonical request JSON and its SHA-256 request digest.
For solve it stores the exact optimization variant and pinned source revision.
For repair it stores the validated delta, pinned source revision and exact base
plan ID. It may include guest names, accessibility needs or other sensitive RSVP
data, so it is confidential event data protected by DynamoDB service-managed
encryption and event-owner authorization. It is never copied into Step Functions
input, execution name, log or error response. The worker loads it using the job's
event/job/input references only after confirming the job relationship. Treat the
input as immutable until the corresponding event/job retention deadline; purge it
with the job under the approved event deletion/retention process, including
backup expiry. Retention timing remains a product decision.

A verification item stores `verificationId`, `jobId`, `sourceRevision`,
`candidateResultDigest`, `outcome` (`PASS` or `FAIL`), `verifierVersion`, and
`createdAt`. The independent verifier writes this immutable item. A PASS applies
only to the exact candidate digest and source revision it checked.

An outbox item contains `jobId`, `generation`, `status`, `attemptCount`,
`availableAt`, deterministic `executionName`, optional lease token/epoch/request
ID/expiry, and a stable sanitized `lastErrorCode`. A claim-request item is keyed
by `PK=EVENT#{eventId}`, `SK=CLAIM#{leaseType}#{jobId}#{requestId}` and stores event/job IDs,
generation, lease type, epoch, opaque token and issue time. The repository
injects `ownerSub` from the verified identity and never trusts a payload field.
The request ID is unique for the owner and is never rebound to another scope.
On retry, a conditional transaction checks the immutable claim-request item and
the current JOB/OUTBOX request ID, token, epoch and `leaseExpiresAt > :now`
before returning the stored token. Otherwise it conflicts and never restores the
old grant. Retain the immutable record as a non-reusable request-ID tombstone for
the full replay/retention period. A new claim atomically writes its record and
replaces the JOB/OUTBOX lease pointer; reclamation never rewrites an old record.
Do not store guest data in job/outbox records,
execution names, or workflow input. A repair proposal stores `basePlanId`,
`sourceRevision`, candidate problem/plan references, verifier outcome and a
`PENDING` decision. Acceptance/rejection is an append-only `DECISION` item plus a
conditional proposal lifecycle update.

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
| Retrieve immutable job input | Read event head and authorize owner, read job, then exact `INPUT#{jobId}`; verify input ID, job/event/owner relationship and digest |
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

The cloud API also defines owner-scoped event-creation idempotency in
`CLOUD_API_CONTRACT.md`. The proposed event-create idempotency record uses
`(ownerSub, "event-create", key)` as its namespace and stores the canonical
fingerprint of normalized name, date and complete problem plus the resulting
event ID. In one `TransactWriteItems` operation, create the event head, immutable
revision 1 and idempotency record. A matching retry returns that event; a changed
fingerprint conflicts. The current `CloudApplicationService.create_event` and
`EventRepository` protocol do not implement this idempotency operation, so a
future cloud repository/transport extension is required. This proposal does not
change local HTTP or SQLite behavior.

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
returns the existing job and its original input; for a new key it atomically
reserves the key, creates the job, immutable input reference and outbox record,
and condition-checks event ownership, expected revision, and (for repair) the
currently accepted base plan. A payload mismatch conflicts; a new request with a
stale revision/base plan conflicts without creating a job. `SQLiteDurableRepository`
exercises these local guarantees using one transactional SQLite state row;
`DynamoDBRepository` constructs conditional cloud writes for the same contract,
but its fake tests do not prove service behavior. The record retention window remains a business and operations
choice; DynamoDB TTL cleanup is asynchronous, so application logic must check
expiry rather than relying on immediate deletion.

## Required repository transaction semantics

These are required contracts. The local SQLite durable adapter exercises the
transitions and atomicity with real temporary databases and independent
connections, but does not prove DynamoDB transaction behavior. Repository
methods that publish state must be conditional transactions with no partial writes:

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

For DynamoDB, the adapter constructs these checks with `TransactWriteItems`, `ConditionCheck`
or conditional `Put`/`Update` operations on the exact event-head, immutable
revision, plan and repair keys. Keep the entire acceptance write set in one
transaction and translate conditional cancellation to a conflict. DynamoDB
transaction limits, item sizes and any referenced S3 artifact consistency must be
accounted for. Local tests exercise the separate SQLite adapter and deterministic
fake DynamoDB client; they do not prove DynamoDB serialization, transaction
capacity, or failure behavior. This adapter needs integration tests against an
approved test environment before those guarantees can be claimed.

### Exact proposed transaction write sets

Each action below addresses a distinct item. DynamoDB prohibits two actions in
one transaction from targeting the same item, so place all conditions for `META`
in its single `Update` condition rather than adding a second `ConditionCheck` for
that head. Use `attribute_not_exists(PK)` for immutable `Put` records. Every
transaction conflict maps to a safe revision/state conflict; no partial write is
visible.

| Operation | `TransactWriteItems` actions and conditions |
|---|---|
| Event creation | 1. `Put META` with `ownerSub`, revision 1, initial accepted-plan state and sparse owner-list GSI attributes, conditional on absent event key. 2. `Put REV#000000000001` with canonical problem and digest, conditional on absent revision key. 3. `Put IDEMP` in the verified owner's partition for `event-create` and the hashed client key, storing request fingerprint and resulting event ID, conditional on absent idempotency key. A transaction race re-reads the idempotency record: matching fingerprint returns the original event; a different fingerprint conflicts. |
| Event update | 1. `Put REV#{next}` if absent. 2. `Update META` conditional on `ownerSub=:owner AND currentRevision=:expected`; set next revision and summary/GSI1 values; clear accepted plan ID and version in that same update. |
| Plan acceptance | Current adapter reads the head and plan. For a new acceptance it conditionally `Put`s the new META pointer, the target PLAN with matching event/source/verified/version, an append-only DECISION, and (when present) the prior accepted PLAN with `accepted=false`. Every write is in one transaction; META compares owner, revision and previous accepted version. Same-plan reacceptance is an idempotent read. Older plan versions conflict. |
| Repair acceptance | Current adapter: conditionally `Put REPAIR` pending-to-accepted, `Put` candidate PLAN with event/source/verified/version conditions, `Put` prior base PLAN with accepted flag cleared, `Put REV#{next}` if absent, `Put META` conditioned on owner/revision/base plan/base version, and `Put DECISION` if absent. These are six distinct items; all commit in one transaction, and a later rejection fails because the repair row is no longer pending. |
| Repair rejection | 1. `ConditionCheck META` for owner. 2. `Update REPAIR` conditional on event and `decision=PENDING`, setting `REJECTED`. 3. `Put DECISION` if absent. No event revision or accepted-plan pointer is written. |
| New solve/repair job | Strongly read the scoped idempotency key first. If absent, transaction: 1. `ConditionCheck META` for owner/current revision and, for repair, accepted base plan. 2. `Put IDEMP` if absent. 3. `Put JOB` as `QUEUED` with `inputId`, immutable `createdAt` and `executionDeadlineAt=createdAt+600s`, `workerEpoch=0`, `dispatcherEpoch=0`, plus active-deadline GSI3 attributes, if absent. 4. `Put INPUT` immutable canonical request if absent. 5. `Put OUTBOX` generation 1 as `PENDING` if absent. If the transaction loses an idempotency race, re-read the key and return the original job/input/deadline only when the request digest matches; otherwise return conflict. |
| Dispatch claim | For due `PENDING` or expired `CLAIMED`, authenticate and scope a unique claim request ID to owner/event/job/type/generation. Generate an opaque token with a cryptographically secure repository-side RNG, independently of caller-controlled values. In one conditional transaction compare the observed JOB `dispatcherEpoch`, increment it, and write token/epoch/request ID to OUTBOX plus the immutable claim-request record. A matching authenticated retry can retrieve the original grant only after a conditional check confirms the exact lease remains active; a different ID cannot. The retained immutable request record prevents ID reuse after expiry and cannot restore its token. For a new pending generation also enter `DISPATCHING`. Require `executionDeadlineAt > :now`; cap lease at 30 seconds. On an expired claim mark reconciliation-required and inspect the same deterministic execution before any new start, regardless of whether the job moved to `RUNNING` or terminal. |
| Dispatch confirmation/reconciliation/failure | Require the current OUTBOX lease token **and** `leaseEpoch`, plus `status=CLAIMED` and `leaseExpiresAt > :now`, in the same transaction as any JOB/OUTBOX writes. Confirmation records `confirmedByToken` and `confirmedByEpoch`. Dispatch failure updates JOB and OUTBOX atomically. A trusted finalizer for an already `CONFIRMED` execution instead conditions on exact deterministic execution identity and confirmed epoch; it cannot present a claimed-lease token. |
| Terminal workflow execution failure | For `FAILED`, `TIMED_OUT`, or `ABORTED`, require the exact deterministic execution name/generation. In one transaction update OUTBOX to `CONFIRMED` (for dispatcher reconciliation, condition on current unexpired dispatcher token and `leaseEpoch`; for a trusted finalizer, use a `ConditionCheck` for already-confirmed identity/epoch) and update JOB. For `DISPATCHING`, condition on matching generation/status and fail with the fixed safe code. For `RUNNING` with an unexpired worker lease and `executionDeadlineAt > :now`, preserve RUNNING and the worker token/epoch/expiry while storing failure state/name/generation and safe code; worker result publication may still win while its lease is valid. The original lease expiry is the bounded publication grace period: heartbeat updates must condition on all failure identity fields being absent, so no heartbeat may extend the lease after a workflow failure is recorded. A valid result publication remains conditional on the original matching worker token and `workerEpoch`, `leaseExpiresAt > :now`, and `executionDeadlineAt > :now`. At or after the job deadline, finalize immediately instead of deferring. For an expired worker lease, condition on the matching token/epoch/generation and `leaseExpiresAt <= :now`, set `FAILED` and clear/fence the worker lease. Repeated matching observations are idempotent; conflicting terminal outcomes do not replace a completed job. If a terminal job already exists while a claimed outbox is being reconciled, confirm the outbox without changing the job. Never store Step Functions cause/error text. |
| Worker claim and mutation | Authenticate and scope a unique claim request ID to owner/event/job/type/generation. The trusted repository generates a cryptographically secure opaque token independently of request fields. A conditional transaction compares the observed JOB `workerEpoch`, increments it, and writes token/epoch/request ID/expiry with the immutable claim-request record. Only the same authenticated request may retrieve the original grant after a conditional check confirms its lease remains active; another ID cannot, and the retained record prevents request ID reuse after expiry. Heartbeat, completion/publication and worker failure require both current token and `workerEpoch`, `RUNNING`, an unexpired lease, and the applicable no-failure/deadline/result conditions. A rejected condition writes nothing. |
| Worker retry/recovery | Worker claims require `executionDeadlineAt > :now`, reject requested leases over 60 seconds, and set expiry to `min(:now + requestedSeconds, executionDeadlineAt)`. Heartbeats require the current unexpired token and epoch, no pending workflow failure, `:now < executionDeadlineAt`, and a requested expiry no later than `:now + 60s`; cap the stored expiry at the job deadline. Expired leases recover at `leaseExpiresAt <= :now`: before the absolute deadline they may retry with capped backoff; at/after the deadline they set `FAILED`, clear/fence the worker, and do not enqueue another generation. The original immutable deadline and worker/dispatcher epochs are never reset. |
| Absolute deadline recovery | Query due active jobs by GSI3, then atomically condition on `executionDeadlineAt <= :now`, a nonterminal state, and the observed worker/dispatcher epochs and any active token/lease pair. Set `FAILED`, clear/fence worker token and expiry, remove active-deadline GSI3 attributes, and preserve any recorded workflow-failure code. A `PENDING` or `CLAIMED` outbox becomes `DEAD` with its dispatcher token cleared; a `CONFIRMED` outbox remains confirmed. Matching repeated recovery is idempotent; terminal outcomes are never replaced. |
| Job cancellation | 1. `ConditionCheck META` for owner. 2. `Update JOB` conditional on `QUEUED`. 3. `Update OUTBOX` conditional on matching generation and `PENDING`, mark both `CANCELLED`. |
| Result publication | Recompute SHA-256 from canonical result bytes. For a current successful result: `ConditionCheck META` for owner/current source revision and, for repair, current accepted base plan; `ConditionCheck VERIFY` for matching job/source/digest and `outcome=PASS`; `Put RESULT`, immutable PLAN, plan ID lookup, and PLANVERSION; optionally `Put` repair and repair ID lookup; and `Put JOB` conditional on matching active worker token/epoch, generation, unexpired lease and deadline. Infeasible writes a result snapshot and INFEASIBLE job state without a PASS verification. A stale outcome is written only by the pure workflow transition. Replays require matching digest and outcome. |
| Repair proposal finalization | The adapter stores repair candidate/result snapshots in immutable S3 objects and publishes PLAN, REPAIR, their ID lookup items, PLANVERSION, RESULT, and JOB metadata in one conditional transaction with matching META and PASS VERIFY checks. It does not create a separate CANDIDATE DynamoDB item. The REPAIR remains PENDING; no event revision/head or accepted pointer is changed. Uploaded objects that lose a transaction race are only orphan candidates and are never automatically deleted. |

The result-publication write sets do not mutate `META`; its condition is a single
`ConditionCheck`, with an additional distinct `VERIFY` condition for successful
plans. The job result reference and immutable result item are written together, so
API reads require both the terminal job result reference and its matching result
item. The repository recomputes the canonical result digest and checks the
persisted verification record inside the same transaction. These expressions
and item shapes still need implementation review and AWS integration testing
before claiming a cloud guarantee.

DynamoDB `TransactWriteItems` supports at most 100 unique items and 4 MB aggregate
transaction data, with a maximum 400 KB per item. No current fixed write set
approaches the action-count ceiling, but all transaction items must fit the
aggregate limit. Transactional writes consume twice normal write capacity. The
estimated 45,004-byte Map/List revision item therefore costs about 88 WCU/WRU
(44 normal units doubled) for that item alone, subject to exact item-size
rounding; this excludes other transaction items and applicable index writes.
The pretty JSON file's 98,750-byte size is not the DynamoDB item size. Check the
actual DynamoDB representation before every write.
These AWS limits and estimates are design inputs only; they have not been tested
against AWS and do not authorize resource creation or out-of-pocket use under the ₹0 budget. Eligible Free Plan credits are authorized subject to private account verification. See [DynamoDB
transaction API limits](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)
and [DynamoDB constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html).

## Durable job dispatch recovery (adapter code implemented; cloud dispatch unimplemented)

Durable job creation can succeed while `StartExecution` fails or returns an
uncertain network error. The planned adapter must prevent a permanently queued
job from being silently abandoned. Atomically create the job, idempotency record,
immutable job input and outbox/dispatch record in the same DynamoDB transaction. A dispatcher
claims pending outbox records conditionally, starts the Standard workflow with a
deterministic execution name derived from `jobId` and dispatch generation, and
marks dispatch confirmed only after reconciling the response. Dispatch retries
within the same generation use the same job and execution name. `reconcile_dispatch`
accepts only an observation for that exact deterministic execution name and a
matching unexpired outbox lease. Running or completed executions confirm the
existing start; a confirmed absence releases the lease and allows retry using the
same generation/name; unknown state remains unresolved and cannot start another
execution. A bounded retry policy plus a scheduled reconciler
must find old `QUEUED` jobs without confirmed dispatch and retry or transition
them to a sanitized terminal dispatch error. A DynamoDB outbox repository
adapter is implemented and fake-tested. A cloud dispatcher, Step Functions
start, scheduled reconciler and AWS-side integration tests are not implemented.
The provider-independent local `DurableWorkflowEngine` starts and reconciles
through an injected `ExecutionStarter` and performs worker/recovery operations
against `SQLiteDurableRepository`; it does not call cloud workflow services.

The job state machine is provider-independent and implemented in
`solver/workflow.py`. A separate local SQLite adapter now persists workflow
records and applies its pure transitions transactionally. A provider-injected
DynamoDB adapter constructs AWS conditional writes, but they have not been
tested against AWS; a cloud dispatcher remains unimplemented.
States are `QUEUED`, `DISPATCHING`, `RUNNING`, `SUCCEEDED`, `INFEASIBLE`,
`FAILED`, `CANCELLED`, and `STALE`. Terminal states are `SUCCEEDED`,
`INFEASIBLE`, `FAILED`, `CANCELLED`, and `STALE`. Allowed paths are:

```text
QUEUED -> DISPATCHING -> RUNNING -> SUCCEEDED | INFEASIBLE | FAILED | STALE
   |             |             `-> QUEUED (bounded retry, generation + 1)
   |             `-> QUEUED (dispatch retry, same generation/name)
   `-> CANCELLED (only while pending dispatch)
```

Claims are compare-and-set transitions with opaque lease tokens, fencing epochs
and expiry. JOB items retain separate monotonic `workerEpoch` and
`dispatcherEpoch` counters. An outbox item retains its current `leaseEpoch` and,
after confirmation, `confirmedByEpoch`; the epoch belongs to the dispatch claim
and is not the Step Functions generation.
The implemented pure transition defaults are 60 seconds maximum per worker
lease, 30 seconds maximum per dispatcher lease, and an immutable 600-second job
execution deadline assigned from `createdAt`. The durable JOB item must retain
that deadline unchanged across attempts and generations. Heartbeats extend only
an unexpired current lease, cannot request more than 60 seconds from `now`, and
are capped at the job deadline. Claims and publication require the deadline to
remain in the future; equality is expired. Expired workers are recovered to a new
queued generation with capped exponential backoff only before the deadline, or
`FAILED` at/after the deadline. Deadline recovery fences the worker and atomically
closes pending/claimed outbox work; a confirmed outbox remains confirmed. If a
terminal workflow execution failure was recorded while a worker lease was active,
recovery instead marks the job `FAILED` with its saved safe code and does not
enqueue another generation. A worker can publish a verified result before expiry,
which clears the pending workflow-failure marker; after expiry its token is
fenced. `classify_solver_status` maps only `optimal` or
`feasible` to `SUCCEEDED`, and proven `infeasible` to `INFEASIBLE`; `UNKNOWN`,
timeout, errors, and unrecognized statuses remain failures/retry candidates.

### Lease fencing contract

The JOB record carries independent, nonnegative integer `workerEpoch` and
`dispatcherEpoch` counters. Each successful new worker/dispatcher claim must
atomically increment its counter and persist the incremented epoch with its
lease. A counter is preserved across retries, outbox generations and lease
reclamation; it is never reset when a lease is cleared. A claim request contains
a unique request ID bound to the verified owner, event, job, lease type and generation;
it contains no token nonce from which a credential is derived. At the trusted
repository boundary, generate a cryptographically secure opaque token
independently of all caller-controlled request fields and atomically write the
new epoch, token, lease, and immutable claim-request record. The record binds
the unique request ID to the authenticated owner and complete request scope,
token and epoch. A matching authenticated retry may receive the same
token only while that exact claim remains active. A different request ID cannot
retrieve it. Mark completed/expired request records as non-reusable tombstones;
never issue an old grant after expiry or reclamation. Reusing a request ID with
a different scope is a conflict. Worker and dispatcher credentials are
independent. The DynamoDB adapter uses a cryptographically secure token source
and constructs conditional persistence of the token/epoch/request record. Its
fake tests do not prove AWS atomicity; the pure transition test issuer uses
deterministic tokens.

Every lease-owned mutation must carry both the persisted token and its matching
epoch. The same transaction conditionally checks both against the current JOB or
OUTBOX item and checks lease status/expiry before writing. This includes worker
heartbeat, result publication and failure/recovery, and dispatcher confirmation,
reconciliation and failure. An old token/epoch pair, or an old token paired with
a newer epoch, cannot mutate a reclaimed lease. Recovery scan updates compare
the epochs and active token/lease pairs from the current item; finalizer writes
for an already-confirmed execution instead check exact execution identity and
`confirmedByEpoch`. The adapter constructs these conditions; deterministic local
tests do not prove durable AWS atomicity.
Successful results require independent verification. Result publication must be
idempotent for the same result digest, reject a conflicting result, and perform
source-revision/base-plan checks atomically with visible result publication. A
stale solve/repair result becomes `STALE` without publishing a plan or changing
the event head. The transition tests use an injected integer clock and no sleeps;
they test pure contracts, not storage concurrency or AWS transaction behavior.

Step Functions Standard execution names should be deterministic from the job ID,
but task writes still need conditional idempotency. A workflow Retry can replay an
integration after an uncertain response.

## DynamoDB versus PostgreSQL

DynamoDB is the approved database choice for the first cloud version. It matches
single-owner access to complete versioned snapshots, avoids connection
management, and supports conditional revision publication. Capacity mode and
production feasibility remain blocked on the ₹0 cost review. The 400-guest
fixture's estimated Map/List revision item is about 44 KiB and costs about 88
transactional WCU/WRU for the revision item alone. This excludes the event-head
and other transaction items and applicable index writes. A 25-WCU provisioned
allowance does not support this item as a steady peak write rate; it is not a
per-operation free-size exemption. On-demand mode is metered and is not included
in that provisioned allowance. See
[DYNAMODB_COST_OPTIMIZATION.md](DYNAMODB_COST_OPTIMIZATION.md) for sizing,
operation estimates and options. Do not claim free cloud use until actual item
sizes, index fan-out, account terms and official Mumbai prices are reviewed; this
estimate does not authorize deployment or paid AWS usage under the ₹0 budget.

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
