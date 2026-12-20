# SQLite to cloud migration plan

**Status: approved target migration approach; no local database was migrated. Initial AWS spending authorization is ₹0; migration is blocked until account, Region and cost checks are approved.** The current local
adapter stores events and related records in SQLite at `.local/shaadi.sqlite3` by
default, or at the path configured by `SHAADI_DB_PATH`. A local development
database is not a production backup and must not be uploaded without the owner's
explicit approval. Phase 18.2's cloud-contract test adapter uses a separately
configured `SQLiteDurableRepository` database and a sibling private snapshot
directory; it does not open, migrate, or replace the application's local DB.
The new adapter is not a migration target or a cloud service.

## Goals and safeguards

- Preserve stable event, guest, household, table, rule and plan identifiers.
- Preserve event revision numbers, timestamps, plan versions, acceptance state and
  repair history references where present.
- Revalidate all domain records with the existing Python data model.
- Independently verify every imported accepted plan before it becomes the cloud
  accepted plan.
- Keep the local source unchanged. Never delete or overwrite it during migration.
- Avoid printing event payloads, guest names, accessibility needs or SQLite rows
  into logs or migration reports.
- Make import idempotent and stop on ID or revision conflicts.

## Migration stages

### 1. Inventory and owner approval

1. The owner identifies the exact SQLite file and its wedding events.
2. Confirm the single owner identity for each event, destination account and
   proposed `ap-south-1` Region, retention, cost estimate and event selection. Do
   not select a database by filename alone. Verify account-plan access to the
   target Region: India maps to Sydney in the current new Free account experience,
   so Mumbai access must not be assumed. No migration occurs without explicit
   pre-deployment and cost approval.
3. Record the source file size, modification time, schema version and a SHA-256
   digest in a restricted migration record; never include guest contents.
4. Make a read-only backup copy in an encrypted local location before export.
   Leave the original in place.

### 2. Export

Use a versioned exporter that reads through `SQLiteRepository` in a read-only
transaction and emits one canonical JSON package per event containing:

- Event metadata, `revision`, `createdAt`, `updatedAt`.
- The complete validated `Problem` snapshot with stable IDs and relationships.
- Plan versions, timestamps, plan problems/results, and which plan is currently
  accepted.
- Repair request/result history and previous/result plan IDs.
- Export schema version and source digest.

Write the package to a restricted encrypted staging location. Keep manifests to
counts, IDs, digest and validation outcomes; do not include names in console logs.

### 3. Validate before import

For each package:

1. Validate JSON shape and schema version.
2. Parse the problem through `problem_from_dict`; recompute household `size`,
   wheelchair `seatCost`, warmth and draught using current model rules.
3. Confirm each guest is in the correct household, all references resolve, IDs are
   unique, and IDs/timestamps remain unchanged.
4. Independently verify each accepted plan against its exact saved problem.
5. Mark invalid plans as not accepted and quarantine the event for planner review;
   never repair or relax rules silently.
6. Compare counts and content digests after canonical serialization. Reports may
   identify event/plan IDs and field paths, but not guest names or needs.

### 4. Import to DynamoDB

1. Run first against a dedicated migration/test environment using synthetic data,
   only after mandatory budget, account eligibility and Region checks pass.
2. Create the immutable initial/current revision record and event head with a
   conditional transaction. Preserve the source revision number; if the target
   already contains the event or revision, compare digests and stop on mismatch.
3. Import plans and repair records in deterministic order using stable source IDs
   or an explicit ID mapping. Preserve timestamps and plan version order.
4. Import accepted-plan pointer only after independent verification succeeds and
   imported plan data matches the imported revision.
5. Use a migration marker containing source digest and completion status to make
   reruns idempotent. Never use blind overwrite/batch put for existing records.

Large problem/result snapshots use the same private S3-reference path as normal
cloud writes, with service-managed encryption by default. Check DynamoDB item size
before every write. The checked-in fixture is 98,750 bytes as pretty JSON and
58,825 bytes as canonical compact JSON; a representative native Map/List revision
item is estimated at 45,004 bytes (44 KiB), or about 88 WCU for that item alone
when written with `TransactWriteItems`. This excludes other transaction items
and applicable index writes, so the complete transaction may consume more. This
is not a dependable single-second write at 25 provisioned WCU; on-demand capacity
is metered. Include migration and ongoing writes in cost estimates and block
migration if the ₹0 target cannot be met. This estimate does not authorize
deployment or paid AWS usage. See [DYNAMODB_COST_OPTIMIZATION.md](DYNAMODB_COST_OPTIMIZATION.md).

### 5. Verify and cut over

Compare source/export/target counts for events, guests, households, tables, rules,
plans and repairs. Read each target event back, recalculate its canonical digest,
and independently verify the accepted plan again. Run event load, plan history,
solve and repair smoke workflows with synthetic data before any production user
cutover.

For a one-time cutover, schedule a brief edit freeze: export, validate, import,
verify, then point the frontend to the cloud API. If a freeze is unacceptable,
design a change-capture/delta process separately; do not improvise dual writes.
Keep SQLite as a read-only rollback source until the owner-approved rollback window
ends.

### 6. Rollback

If import or cloud validation fails before cutover, stop the migration and continue
using the untouched SQLite source. If cloud writes have begun after cutover, do not
switch back without reconciling those writes; export the cloud delta and obtain an
owner decision about which side is authoritative. Never overwrite a newer cloud
revision with an older SQLite revision.

## ID and timestamp rules

Preserve existing opaque IDs when they do not collide. Do not use guest names to
resolve collisions. On a collision, stop and provide an ID-only conflict report;
only an explicit mapping approved by the event owner can remap an identifier.
Preserve ISO-8601 timestamps and original plan versions as provenance fields. If
cloud-native audit timestamps are added, keep them separate from source timestamps.

`seatCost` and household `size` are derived values: validate and recompute using the
current `options.wheelchairSeatCost`; retain source values only in a migration
audit if useful. If recomputed values differ, show a non-PII review report and do
not accept an affected plan until its exact imported problem has been verified.

## Migration acceptance checklist

- [ ] AWS account eligibility and plan verified; no credit/offer eligibility assumed.
- [ ] Required services/features verified in `ap-south-1`; India Free account region mapping resolved.
- [ ] Usage costs estimated and fit approved ₹0; any chargeable usage explicitly approved before resource creation.
- [ ] Owner explicitly selected source DB and events.
- [ ] Encrypted backup and source digest recorded; original unchanged.
- [ ] Schema and all foreign references validate.
- [ ] IDs, timestamps, event revisions and plan version order preserved.
- [ ] Accepted plans independently verify with zero violations.
- [ ] Cloud snapshots and histories read back with matching digests/counts.
- [ ] Idempotent rerun tested without duplicate or overwrite.
- [ ] Cloud solve, repair proposal, explicit acceptance and stale revision tests pass.
- [ ] Rollback owner and retention deadline documented.
