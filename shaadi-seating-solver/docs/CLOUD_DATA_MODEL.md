# Cloud data model proposal (DynamoDB)

**Status: approved target storage design; not implemented. This does not alter `DATA_MODEL.md` or the local SQLite schema. Initial AWS spend authorization is ₹0; cost feasibility is unproven.**

The cloud-independent service/repository protocols in `solver/service.py` and
provider-independent workflow records/transitions in `solver/workflow.py` are
implemented and tested locally with in-memory repositories. This DynamoDB layout
and all production storage adapters remain proposed and unimplemented.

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
| Solve/repair job | `EVENT#{eventId}` | `JOB#{createdAt}#{jobId}` | Status lifecycle; source revision and absolute execution deadline immutable |
| Immutable job input | `EVENT#{eventId}` | `INPUT#{jobId}` | Canonical request payload; immutable for the job lifetime |
| Plan result | `EVENT#{eventId}` | `PLAN#{createdAt}#{planId}` | Immutable result and verification metadata; acceptance is in event head/decision item |
| Verification result | `EVENT#{eventId}` | `VERIFY#{verificationId}` | Immutable verifier outcome bound to job, source revision and candidate digest |
| Repair proposal/history | `EVENT#{eventId}` | `REPAIR#{createdAt}#{repairId}` | Immutable request/base/result references with conditional pending-to-decision state |
| Plan decision | `EVENT#{eventId}` | `DECISION#{createdAt}#{decisionId}` | Append-only accept/reject audit record |
| Idempotency record | `ACTOR#{actorSub}` | `IDEMP#{scopeHash}` | Operation/event/key digest, request hash and resulting job ID; expires under approved retention |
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
records define the adapter boundary but are not DynamoDB items or a durable
adapter. The immutable snapshot/decision relationships below map to the described
base-table items; no cloud persistence implementation is present.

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
by `PK=OWNER#{ownerSub}`, `SK=CLAIM#{requestId}` and stores event/job IDs,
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
reserves the key, creates the job, immutable input and outbox record, and
condition-checks event ownership, expected revision, and (for repair) the
currently accepted base plan. A payload mismatch conflicts; a new request with a
stale revision/base plan conflicts without creating a job. The in-memory test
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

### Exact proposed transaction write sets

Each action below addresses a distinct item. DynamoDB prohibits two actions in
one transaction from targeting the same item, so place all conditions for `META`
in its single `Update` condition rather than adding a second `ConditionCheck` for
that head. Use `attribute_not_exists(PK)` for immutable `Put` records. Every
transaction conflict maps to a safe revision/state conflict; no partial write is
visible.

| Operation | `TransactWriteItems` actions and conditions |
|---|---|
| Event update | 1. `Put REV#{next}` if absent. 2. `Update META` conditional on `ownerSub=:owner AND currentRevision=:expected`; set next revision and summary/GSI1 values; clear accepted plan ID and version in that same update. |
| Plan acceptance | Read the head and plan. For a new acceptance: 1. `ConditionCheck PLAN` for same event, `sourceRevision=:expected`, verified feasible result and requested version. 2. `Update META` conditional on owner, `currentRevision=:expected`, and `(acceptedPlanVersion < :version OR attribute_not_exists(acceptedPlanVersion))`; set accepted plan ID/version. 3. `Put DECISION` if absent. If the head already points to this same plan/version, issue a conditional no-op `Update META` requiring owner, expected revision, same accepted plan ID and same version; omit the decision `Put`. A race to a different accepted plan conflicts. An older version conflicts. |
| Repair acceptance | 1. `Update REPAIR` conditional on same event, `decision=PENDING`, `sourceRevision=:expected` and persisted base plan; set `decision=ACCEPTED`. 2. `ConditionCheck PLAN` for candidate event/source `:expected`, verified feasible result and candidate version. 3. `Put REV#{next}` if absent from the immutable candidate snapshot. 4. `Update META` conditional on owner, `currentRevision=:expected`, `acceptedPlanId=basePlanId`, and nondecreasing plan version; advance revision and accepted candidate pointer/version. 5. `Put DECISION` if absent. These are five distinct items; a later rejection fails because the repair row is no longer pending. |
| Repair rejection | 1. `ConditionCheck META` for owner. 2. `Update REPAIR` conditional on event and `decision=PENDING`, setting `REJECTED`. 3. `Put DECISION` if absent. No event revision or accepted-plan pointer is written. |
| New solve/repair job | Strongly read the scoped idempotency key first. If absent, transaction: 1. `ConditionCheck META` for owner/current revision and, for repair, accepted base plan. 2. `Put IDEMP` if absent. 3. `Put JOB` as `QUEUED` with `inputId`, immutable `createdAt` and `executionDeadlineAt=createdAt+600s`, `workerEpoch=0`, `dispatcherEpoch=0`, plus active-deadline GSI3 attributes, if absent. 4. `Put INPUT` immutable canonical request if absent. 5. `Put OUTBOX` generation 1 as `PENDING` if absent. If the transaction loses an idempotency race, re-read the key and return the original job/input/deadline only when the request digest matches; otherwise return conflict. |
| Dispatch claim | For due `PENDING` or expired `CLAIMED`, authenticate and scope a unique claim request ID to owner/event/job/type/generation. Generate an opaque token with a cryptographically secure repository-side RNG, independently of caller-controlled values. In one conditional transaction compare the observed JOB `dispatcherEpoch`, increment it, and write token/epoch/request ID to OUTBOX plus the immutable claim-request record. A matching authenticated retry can retrieve the original grant only after a conditional check confirms the exact lease remains active; a different ID cannot. The retained immutable request record prevents ID reuse after expiry and cannot restore its token. For a new pending generation also enter `DISPATCHING`. Require `executionDeadlineAt > :now`; cap lease at 30 seconds. On an expired claim mark reconciliation-required and inspect the same deterministic execution before any new start, regardless of whether the job moved to `RUNNING` or terminal. |
| Dispatch confirmation/reconciliation/failure | Require the current OUTBOX lease token **and** `leaseEpoch`, plus `status=CLAIMED` and `leaseExpiresAt > :now`, in the same transaction as any JOB/OUTBOX writes. Confirmation records `confirmedByToken` and `confirmedByEpoch`. Dispatch failure updates JOB and OUTBOX atomically. A trusted finalizer for an already `CONFIRMED` execution instead conditions on exact deterministic execution identity and confirmed epoch; it cannot present a claimed-lease token. |
| Terminal workflow execution failure | For `FAILED`, `TIMED_OUT`, or `ABORTED`, require the exact deterministic execution name/generation. In one transaction update OUTBOX to `CONFIRMED` (for dispatcher reconciliation, condition on current unexpired dispatcher token and `leaseEpoch`; for a trusted finalizer, use a `ConditionCheck` for already-confirmed identity/epoch) and update JOB. For `DISPATCHING`, condition on matching generation/status and fail with the fixed safe code. For `RUNNING` with an unexpired worker lease and `executionDeadlineAt > :now`, preserve RUNNING and the worker token/epoch/expiry while storing failure state/name/generation and safe code; worker result publication may still win while its lease is valid. The original lease expiry is the bounded publication grace period: heartbeat updates must condition on all failure identity fields being absent, so no heartbeat may extend the lease after a workflow failure is recorded. A valid result publication remains conditional on the original matching worker token and `workerEpoch`, `leaseExpiresAt > :now`, and `executionDeadlineAt > :now`. At or after the job deadline, finalize immediately instead of deferring. For an expired worker lease, condition on the matching token/epoch/generation and `leaseExpiresAt <= :now`, set `FAILED` and clear/fence the worker lease. Repeated matching observations are idempotent; conflicting terminal outcomes do not replace a completed job. If a terminal job already exists while a claimed outbox is being reconciled, confirm the outbox without changing the job. Never store Step Functions cause/error text. |
| Worker claim and mutation | Authenticate and scope a unique claim request ID to owner/event/job/type/generation. The trusted repository generates a cryptographically secure opaque token independently of request fields. A conditional transaction compares the observed JOB `workerEpoch`, increments it, and writes token/epoch/request ID/expiry with the immutable claim-request record. Only the same authenticated request may retrieve the original grant after a conditional check confirms its lease remains active; another ID cannot, and the retained record prevents request ID reuse after expiry. Heartbeat, completion/publication and worker failure require both current token and `workerEpoch`, `RUNNING`, an unexpired lease, and the applicable no-failure/deadline/result conditions. A rejected condition writes nothing. |
| Worker retry/recovery | Worker claims require `executionDeadlineAt > :now`, reject requested leases over 60 seconds, and set expiry to `min(:now + requestedSeconds, executionDeadlineAt)`. Heartbeats require the current unexpired token and epoch, no pending workflow failure, `:now < executionDeadlineAt`, and a requested expiry no later than `:now + 60s`; cap the stored expiry at the job deadline. Expired leases recover at `leaseExpiresAt <= :now`: before the absolute deadline they may retry with capped backoff; at/after the deadline they set `FAILED`, clear/fence the worker, and do not enqueue another generation. The original immutable deadline and worker/dispatcher epochs are never reset. |
| Absolute deadline recovery | Query due active jobs by GSI3, then atomically condition on `executionDeadlineAt <= :now`, a nonterminal state, and the observed worker/dispatcher epochs and any active token/lease pair. Set `FAILED`, clear/fence worker token and expiry, remove active-deadline GSI3 attributes, and preserve any recorded workflow-failure code. A `PENDING` or `CLAIMED` outbox becomes `DEAD` with its dispatcher token cleared; a `CONFIRMED` outbox remains confirmed. Matching repeated recovery is idempotent; terminal outcomes are never replaced. |
| Job cancellation | 1. `ConditionCheck META` for owner. 2. `Update JOB` conditional on `QUEUED`. 3. `Update OUTBOX` conditional on matching generation and `PENDING`, mark both `CANCELLED`. |
| Result publication | Recompute SHA-256 from canonical result bytes. For a current successful result: 1. `ConditionCheck META` for owner/current source revision and, for repair, current accepted base plan. 2. `ConditionCheck VERIFY` for matching job/source/digest and `outcome=PASS`. 3. `Put PLAN` immutable result if absent. 4. `Update JOB` conditional on matching active worker token and `workerEpoch`, `leaseExpiresAt > :now`, `executionDeadlineAt > :now`, generation and nonterminal state; set `SUCCEEDED`, solver `resultOutcome`, and result identity/digest. Infeasible uses no verification check and writes diagnosis plus `INFEASIBLE` and `resultOutcome=INFEASIBLE`. Stale results update only JOB to `STALE`, recording the solver result outcome and digest, conditional on the observed mismatch; they publish no visible result. Replays are idempotent only when both the canonical digest and solver outcome match. |
| Repair proposal finalization | Use distinct `Put CANDIDATE`, `Put PLAN`, and `Put REPAIR` items plus `ConditionCheck META`, `ConditionCheck VERIFY` for matching PASS result, and `Update JOB` for the current unexpired lease. The REPAIR item is `PENDING`; no event revision/head or accepted pointer is changed. If any data is stored in S3, upload immutable objects first and transactionally publish only their references; clean orphaned objects later. |

The result-publication write sets do not mutate `META`; its condition is a single
`ConditionCheck`, with an additional distinct `VERIFY` condition for successful
plans. The job result reference and immutable result item are written together, so
API reads require both the terminal job result reference and its matching result
item. The repository recomputes the canonical result digest and checks the
persisted verification record inside the same transaction. These expressions
and item shapes still need implementation review and AWS integration testing
before claiming a cloud guarantee.

DynamoDB `TransactWriteItems` supports at most 100 unique items and 4 MB aggregate
transaction data, with a maximum 400 KB per item. No operation above approaches
the item-count ceiling, but the complete inline revision plus other transaction
items must fit the aggregate limit. Transactional writes consume twice normal
write capacity. The roughly 99 KiB revision item therefore costs approximately
198 WCU for that item alone, subject to item-size rounding; this excludes other
transaction items and applicable index writes. The 400-guest snapshot is below
the item ceiling, but serialization size must be checked before every write.
These AWS limits and estimates are design inputs only; they have not been tested
against AWS and do not authorize paid use under the ₹0 budget. See [DynamoDB
transaction API limits](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html)
and [DynamoDB constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html).

## Durable job dispatch recovery (adapter future work, not implemented)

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
them to a sanitized terminal dispatch error. The outbox, dispatcher, workflow
start and queued-job recovery are not implemented in this repository.

The job state machine is provider-independent and implemented in
`solver/workflow.py`; repository persistence/transactions remain unimplemented.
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
independent. These guarantees require a durable adapter to persist the token
securely and enforce the full transaction; the local test issuer uses
deterministic fake tokens only.

Every lease-owned mutation must carry both the persisted token and its matching
epoch. The same transaction conditionally checks both against the current JOB or
OUTBOX item and checks lease status/expiry before writing. This includes worker
heartbeat, result publication and failure/recovery, and dispatcher confirmation,
reconciliation and failure. An old token/epoch pair, or an old token paired with
a newer epoch, cannot mutate a reclaimed lease. Recovery scan updates compare
the epochs and active token/lease pairs from the current item; finalizer writes
for an already-confirmed execution instead check exact execution identity and
`confirmedByEpoch`. These are required future repository conditions; the
provider-independent transition tests do not prove durable atomicity.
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
