# Local durable repository foundation

**Status:** provider-independent repository contracts and a local correctness
adapter are implemented. This is not AWS persistence and is not connected to the
frontend or local wedding database.

## Components

- `solver/service.py` defines the owner-scoped event, plan, repair, and job
  repository contracts.
- `solver/workflow.py` defines immutable workflow records, pure transitions,
  worker/dispatcher fencing, and the `WorkflowRepository` contract.
- `solver/snapshot_store.py` defines `SnapshotObjectStore` and its local
  `FilesystemSnapshotStore` implementation. Objects are content-addressed within
  an event scope, written atomically with restrictive local permissions, and
  SHA-256/length-checked on read.
- `solver/durable_store.py` implements the service and workflow protocols as
  `SQLiteDurableRepository`. It requires an explicit database path and defaults
  to a sibling `.objects` directory. It never discovers or opens
  `.local/shaadi.sqlite3` or `SHAADI_DB_PATH`.

## Local transaction and snapshot behavior

The adapter writes compact metadata, job inputs' immutable snapshot references,
idempotency records, jobs, outboxes, decisions, verifications, and lease grants
inside a separate SQLite database. For a deliberately simple local transaction
proof, those records are currently encoded in one state row. Each writer uses
`BEGIN IMMEDIATE`, updates the row once, and commits; independent connections
therefore serialize conditional state changes. This coarse representation is
appropriate for deterministic tests and small local experiments, not for 400-
guest production scale or a cloud table design.

Event problems, plan problem/solution payloads, job request payloads, and solver
results are written to the filesystem object store before a metadata transaction
publishes their pointer. A failed metadata transaction leaves the prior visible
revision/decision/job state unchanged and may leave an unreferenced object.
`orphan_snapshot_keys()` only reports objects older than a caller-supplied grace
cutoff which are not referenced by current metadata. It does not delete them.
Deletion is intentionally not automated: an operator must re-read authoritative
references after the grace period and prove the object remains unreferenced.
Never delete an object while a revision, plan, repair/candidate, or job input
references it.

The local adapter uses one SQLite transaction for:

- Owner and expected-revision checks with immutable revision pointer plus event
  head advancement.
- Plan acceptance, accepted pointer/version, and decision record.
- Repair acceptance with next revision, accepted candidate pointer, plan
  acceptance flags, repair decision, and audit decision; repair rejection with
  its decision record.
- Job creation with owner-scoped idempotency, immutable input reference, job and
  generation-one outbox; matching retries return the original records.
- Job/outbox transitions for dispatch, worker claims/heartbeats, retries,
  cancellation, workflow failure, deadline recovery, and result publication.

Claim tokens use Python's cryptographic `secrets` source, independent of request
IDs. Token, epoch, request identity and lease state are committed together.
Mutations call the existing pure transition functions while holding the SQLite
write transaction and persist only if the transition succeeds. SQLite restart,
rollback, concurrent revision, accept/reject and stale-lease tests exercise this
local adapter. They do not establish multi-region behavior or prove AWS
transaction semantics.

## Future DynamoDB and S3 adapter requirements

A future adapter must implement the existing service and workflow protocols,
retain the owner-scoped conditional checks, and map each complete repository
operation to a DynamoDB conditional transaction. The S3 object is uploaded and
verified before a pointer is published. A failed pointer transaction leaves an
orphan; cleanup must use a conservative grace period and recheck authoritative
references before deletion. S3 and DynamoDB do not share a transaction.

Before claiming cloud durability, integration tests must cover DynamoDB
transaction action/item and aggregate-size limits, cancellation reasons,
idempotent retries, ownership and revision races, repair accept/reject races,
claim-token persistence, lease fencing across multiple processes, pagination,
timeouts, and recovery after uncertain S3/DynamoDB responses. S3 consistency,
retry behavior, bucket versioning, object retention, and orphan cleanup also
remain to be tested against the selected AWS configuration. No AWS SDK,
DynamoDB client, S3 client, Cognito verifier, or Step Functions client is
implemented by this phase.

## Existing local data

The application `SQLiteRepository` and its database are unchanged. No existing
local event or guest data was opened or migrated. The eventual import process is
described in [SQLITE_MIGRATION_PLAN.md](SQLITE_MIGRATION_PLAN.md): an owner must
select the source and events, create a read-only export/backup, validate all
references and independently verify accepted plans, then import each owner-scoped
event with digest and conflict checks. Never use the Phase 18.2 database as an
implicit migration source.
