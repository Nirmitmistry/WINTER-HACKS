# DynamoDB cost optimization investigation

**Status:** read-only architecture recommendation; no cloud storage adapter or
AWS resource is implemented. **Review date:** 2026-12-20 UTC. The user reports
that the AWS project is in Mumbai (`ap-south-1`), on the Free Plan, with $100
credits. Those account facts were not independently inspected. Credit expiry,
scope, eligible services, and remaining balance were not verified. The approved
out-of-pocket limit remains ₹0. The user authorizes the full available credits
only for eligible Free Plan project usage; this does not authorize a Paid Plan
upgrade, paid-only feature, out-of-pocket use, or resource creation in this
phase.

## Decision summary

Recommend the **hybrid option (D)** for a 400-guest event: keep small mutable
ownership, revision-head, plan-pointer, job, idempotency, outbox, repair-decision,
lease and verification metadata in DynamoDB; store immutable complete event and
repair-candidate snapshots as private S3 objects; atomically publish only their
checksummed pointers in DynamoDB. Keep smaller plan/result and history records in
DynamoDB only after measuring them. This is an architectural recommendation, not
an implementation or an authorization to deploy.

The actual fixture is substantially smaller in DynamoDB's native Map/List
representation than the previous 99 KiB assumption. Its canonical compact JSON
is 58,825 bytes. A recursive DynamoDB item-size estimate for the inline revision,
including representative keys and metadata, is 45,004 bytes, or 44 KiB after
1-KiB rounding. A transactional write of that revision item is therefore about
88 WRUs/WCUs for that item alone. AWS server-side item accounting has not been
measured; attribute names, future fields and enabled features can change the
estimate. If the problem is stored as a JSON string instead of a DynamoDB map,
the item is larger. Recalculate against the exact deployed item schema.

S3 is not required to meet DynamoDB's 400-KB item limit for the fixture today.
It is recommended here to remove the large immutable payload from repeated
transactional writes and to leave more headroom for future guest data. The DDB
head/revision pointer and correctness conditions remain transactional; S3 does
not replace those conditions.

## Current contracts and atomic write sets

The implemented Python service/workflow code defines provider-independent
repository requirements. The following DynamoDB designs are proposed only:

| Operation | Required atomic DynamoDB effects | Large data / other reads |
|---|---|---|
| Create event | Put event `META`, immutable revision-1 pointer/manifest and owner-scoped create idempotency record together; fail without partial visibility. | Upload immutable snapshot first for S3-backed designs; transaction publishes its digest/key only after upload verification. |
| Save event | Put next immutable revision record and conditionally advance `META` for exact owner and expected revision; clear/invalidate accepted-plan pointer in the same transaction. | Snapshot is immutable; losing concurrent saves leave an unreferenced S3 object or unpublished DDB chunks for later cleanup. |
| Submit solve/repair | Atomically check owner/current revision (and current accepted base plan for repair), then create idempotency, `JOB`, immutable `INPUT`, and generation-1 `OUTBOX`. Same-key/same-payload retry returns the original job/input; changed payload conflicts. | Input contains the original request/delta and snapshot reference. It does not need to copy the complete event problem. |
| Accept plan | Condition-check source revision, event identity, verifier result and plan order; update accepted pointer and write decision atomically. | Plan/result item can remain immutable and separate. |
| Accept repair | In one transaction, condition repair still pending and based on current accepted plan/revision, publish next revision pointer/head, accept candidate plan pointer and transition decision. No partial event/plan/decision update. | Repair candidate object must exist and match digest before pointer publication. |
| Reject repair | Conditionally transition the same-event pending repair to rejected; no revision or accepted pointer mutation. | Small decision/history record. |
| Dispatch/worker lifecycle | Job/outbox lease, token+epoch fencing, status, deadlines, retries and result publication use the atomic conditions in `CLOUD_DATA_MODEL.md` and `ASYNC_SOLVER_WORKFLOW.md`. | Inputs/results remain immutable and retrievable. Never put guest PII or full snapshots into Step Functions execution payloads. |

The correctness boundary is the DynamoDB publication transaction. S3 upload is
performed before it and never changes the visible event by itself. Any proposal
that lets a job, accepted-plan pointer, repair decision, lease or outbox change
without its specified conditional atomic operation is rejected, even if it is
cheaper.

### Sizing method and read units

Fixture source: `fixtures/wedding_400.json`; parsed and serialized with
`seating.io.problem_from_dict` / `problem_to_dict` and compact UTF-8 JSON. It has
400 guests, 118 households, 45 tables and 13 rules. File bytes are 98,750 because
the fixture is formatted; canonical compact problem bytes are 58,825. The
estimated DynamoDB item (PK/SK, revision metadata, digest and problem as native
Map/List) is 45,004 bytes. DynamoDB's published sizing rules count UTF-8 names and
values plus nested Map/List overhead; storage billing adds at least 100 bytes per
item. Thus the estimate is approximately 44 KiB rounded for writes and roughly
45,104 storage bytes before any additional transaction-feature overhead.

Use these formulas for Standard table class:

- `T(k) = 2 × ceil(item_bytes / 1,024)` transactional write units per written
  item. A secondary-index entry affected by an item write adds capacity based on
  that index entry's own projected size. Count all indexes separately.
- `R(k) = 2 × ceil(item_bytes / 4,096)` transactional read units for a
  `ConditionCheck` or transactional read; a normal strong `GetItem` is
  `ceil(item_bytes / 4,096)` and an eventual read is half that. Do not count a
  non-transactional pre-read as atomic protection; the later transaction must
  still enforce its condition.
- Each item in a transaction is rounded independently. The transaction-level
  action count is not a multiplier for item bytes beyond the write for each
  item. GSI writes and retry attempts are additional.

The 44-KiB revision item costs approximately 88 transactional write units alone.
A strong read of that item is approximately 11 RCUs; an eventual read is about
5.5 RCUs; a transactional read is about 22 RCUs. These are capacity quantities,
not USD charges, and depend on the exact physical item size.

## Operation-level write/read quantities

The following estimates use the current proposed item layout and assume the
small metadata/idempotency/job/outbox/decision records and each affected index
projection are at most 1 KiB. `+index` means add `T(projected index entry)` for
every changed GSI entry. `INPUT` is request-sized and is separately rounded.
These are per-operation base-table quantities; actual projections, retries,
consistent reads, and exact metadata sizes remain to be measured.

| Operation | Base transactional writes (approx.) | Reads / checks (approx.) | Notes |
|---|---:|---:|---|
| Event create with inline problem | 88 revision + 2 `META` + 2 idempotency = **92 WRUs**, plus owner-list GSI entry | Idempotency lookup if retry; normal input validation | Under S3/hybrid, replace the 88-WRU snapshot put with a small pointer/manifest put; S3 snapshot is one PUT. |
| Event save with inline problem | 88 revision + 2 `META` = **90 WRUs**, plus GSI1 if projected summary changes | Head read; transaction still checks owner and exact expected revision | S3/hybrid removes the large DDB revision write; the small pointer/revision metadata and head remain transactional. |
| Solve submission | 2 idempotency + 2 job + `T(INPUT)` + 2 outbox = **6 + T(INPUT)** WRUs, plus GSI2/GSI3 entries (up to about 4 WRUs if each is ≤1 KiB) | Exact idempotency lookup; owner/revision `ConditionCheck` about 2 RRUs if head ≤4 KiB | The job request refers to immutable source revision; it does not copy the problem. |
| Repair submission | Same base as solve submission: **6 + T(INPUT)** WRUs, plus indexes | Idempotency lookup; owner/revision/base-plan condition checks, each rounded separately | Delta payload is preserved in immutable input. Candidate snapshot is created at result finalization, not at submission. |
| Plan acceptance | 2 `META` + 2 decision = **4 WRUs**, plus any projected GSI changes | Plan condition check ~2 RRUs for ≤4-KiB plan item; normal reads may precede transaction | Plan result is an immutable separate item; same-plan replay can be a small conditional no-op. |
| Repair acceptance | 2 repair + 88 next revision + 2 `META` + 2 decision = **94 WRUs**, plus applicable GSI writes | Candidate plan/checks and current owner/revision/base-plan conditions; each rounded | S3/hybrid replaces the 88-WRU revision item with a small pointer. The whole event/accepted-plan/decision transition remains atomic in DDB. |
| Repair rejection | 2 repair + 2 decision = **4 WRUs** | Owner and pending-state checks; a transactional head check is ~2 RRUs if ≤4 KiB | No snapshot write and no event-head/accepted-plan change. |
| Job dispatch claim | 2 `JOB` + 2 `OUTBOX` = **4 WRUs**, plus outbox-index mutation (up to 2 WRUs if ≤1 KiB) | Transaction conditions against job and outbox | Lease token/epoch/job and outbox transition remain one conditional atomic operation. |
| Successful solve result publication | At least 2 `JOB` + 2 plan = **4 WRUs** plus plan-size, verification and index writes | Source revision, worker token/epoch/deadline and PASS verification conditions | Actual plan result size is not measured here. |
| Repair result finalization | Small `JOB` update + `PLAN`/`REPAIR` + candidate pointer; inline candidate adds about **88 WRUs** | Source revision, accepted base plan, worker lease and verifier conditions | S3/hybrid writes the candidate object first and transactionally publishes only its reference. |

## Monthly workload quantities and cost bounds

The earlier planning scenarios remain illustrative, not telemetry. The revised
storage scenarios below use the actual fixture and count only one owner/event's
full-problem revisions. Job and workflow metadata writes are additional.

| Scenario | Full problem revisions | Inline DDB transactional snapshot WRUs alone | Hybrid S3 PUTs for full revisions | S3 object storage at 58,825 B each (rough) |
|---|---:|---:|---:|---:|
| Demo owner | 2 | 176 WRUs/month | 2 | 0.00011 GiB-month if all remain for a full month |
| Small pilot | 10 | 880 WRUs/month | 10 | 0.00055 GiB-month |
| Growth illustration | 100 | 8,800 WRUs/month | 100 | 0.00548 GiB-month |

S3 figures exclude metadata, versioning duplicates, orphan objects, candidate
snapshots, backup copies and minimum billing/retention conditions. Add one S3
GET for each full snapshot retrieval by the application/worker; multiple reads
increase request and transfer quantities. Within one Region, service-to-service
transfer pricing may differ from internet delivery; price both API response egress
and intra-region paths. S3 Standard-IA is not attractive for tiny snapshots
without checking its 128-KB minimum billable object size and 30-day minimum
duration.

Current AWS public pricing pages were checked, but the DynamoDB and S3 pages
available in this review did not expose a stable, directly citable numeric
`ap-south-1` unit-rate quote in the rendered result. The AWS Pricing Calculator
is the official next source, but this audit did not create/save a calculator
estimate or use AWS account services. Therefore this document **does not claim a
verified Mumbai dollar total**. The formulas and quantities above can be priced
once current Mumbai rates are captured from the official calculator. Do not
substitute a third-party price mirror or a US East example as an official quote.

For scale, public indexed non-AWS price mirrors ([DynamoDB](https://clowdey.ai/blog/dynamodb-costs/),
[S3](https://cloud-credits.org/prices/s3/ap-south-1)) have recently reported
Mumbai Standard DynamoDB on-demand prices around `$0.71 / million WRU` and
`$0.1425 / million RRU`, and Standard S3 examples around `$0.005 / 1,000 PUT`,
`$0.0004 / 1,000 GET`, and `$0.025 / GiB-month`. These are **secondary-source
sanity-check values only**, not an approved price basis. At those illustrative
rates, 8,800 WRUs are about `$0.0062` and 100 S3 PUTs are `$0.0005`, before all
other writes, requests, data transfer, storage and service costs. The low
request-level result does not prove a free deployment; the $100 user-reported
credit balance and any Free Plan allowances have account restrictions and can
expire.

### Allowances and charges

- AWS's DynamoDB pricing page currently describes an ongoing allowance of 25
  provisioned WCUs, 25 RCUs and 25 GB of Standard storage, subject to its terms.
  That is a throughput allowance, not a per-operation write-size exemption. A
  single 88-WCU transactional snapshot write cannot be supported at a sustained
  peak by a 25-WCU setting; burst behavior is not a correctness or availability
  guarantee. This is not a claim that a one-off request necessarily produces a
  specific bill.
- Provisioned capacity can incur hourly charges above the included amount even
  while idle. On-demand capacity is metered per request unit; it is not the same
  as the provisioned 25-WCU allowance.
- AWS Free Plan allowances, temporary promotional credits and service free tiers
  are different. The user's reported $100 credits are not independently
  validated, and do not make all dependent services free or authorize spending.
- S3 object storage and requests, DynamoDB index writes, backup/PITR, logs,
  Lambda, Step Functions, ECR, API, hosting, egress, taxes and account-specific
  paid features remain separate cost dimensions. Budget alerts are not a hard
  spending cap.

## Architecture comparison

### A. Optimized DynamoDB

Keep compact head, idempotency, job and history metadata in small records; use
short attribute names, exclude derived fields, avoid duplicate snapshots in
`JOB`/`INPUT`, and store the snapshot only once per immutable revision. This
removes accidental duplication but the 44-KiB base revision still costs about
88 transactional WRUs whenever copied into a new revision or repair acceptance.
It is simplest to deploy and keeps DDB reads consistent with the existing whole-
problem API, but still requires capacity above 25 WCU for serialized writes and
has less size headroom.

### B. DynamoDB + S3 snapshots

Write each canonical snapshot to a private S3 object using a key containing event,
revision/candidate identity and digest. Verify the object checksum and metadata,
then transact the immutable DDB revision pointer/manifest and conditional event
head update. For an ambiguous DDB response, read the head/revision and compare
the exact revision and digest before returning success or retrying. Never upload
over an immutable key with different contents.

If upload succeeds and publication fails, the object is invisible to the API and
becomes an orphan; remove only after a grace period and checking that no revision,
candidate, plan or job references it. If upload fails, publish no DDB pointer.
Concurrent editors can upload distinct candidate keys, but only one expected-
revision transaction wins. Use S3 checksum plus application canonical SHA-256;
the DDB transaction stores both object key/version and expected digest. Object
versioning may aid recovery but adds storage. Keep private bucket access, server-
side encryption, retention and backup policy explicit.

### C. Chunked DynamoDB

Split one logical immutable revision into smaller chunks, write all chunks before
publishing a small manifest/head pointer, and make chunks immutable. Do not try
to put hundreds of guest/table records in one transaction: `TransactWriteItems`
has a 100-action/4-MB aggregate limit, and a 400-guest problem plus metadata can
exceed the action limit if represented per domain entity. Multi-batch staging
means unpublished chunks can be orphaned and require cleanup. Each item rounds
independently to 1 KiB; small records can increase total charged units compared
with one packed item. Reads need pagination/batch retrieval and a manifest digest
check. This can preserve correctness but is more complex and not automatically
cheaper.

### D. Hybrid: S3 immutable snapshots + DynamoDB transactional metadata

Use S3 for full immutable event revisions and repair candidates; DynamoDB holds
small owner-scoped event heads and revision manifests, plan/result metadata,
jobs, immutable request inputs, idempotency records, outbox, lease state,
verification metadata and repair decisions. Candidate/plan result binaries may
also use S3 only if measured item size justifies it. Keep DDB transactions around
all concurrency-sensitive pointers, decisions and state transitions. Upload
objects first, verify hashes, and publish pointers atomically after the event
head/base-plan conditions pass. This reduces large transactional write units,
preserves atomic publication, and has straightforward orphan recovery. It adds
cross-service reconciliation and backup/restore obligations.

## Required correctness controls for B/D

```mermaid
sequenceDiagram
  participant API
  participant S3
  participant DDB as DynamoDB transaction
  API->>API: Validate full problem and compute canonical SHA-256
  API->>S3: Put immutable object (event/revision/digest)
  S3-->>API: Confirm object version and checksum
  API->>DDB: Conditional transaction: Put immutable manifest + Update META
  Note over DDB: Condition owner + expected revision; advance pointer atomically
  DDB-->>API: Commit or revision conflict
  alt DDB conflict/failed condition
    API->>API: Keep object unreferenced; cleanup later after reference scan + grace period
  else uncertain DDB response
    API->>DDB: Read META and manifest; reconcile exact revision + digest
  end
```

This sequencing keeps the visible revision either old or fully readable at its
new pointer. A recovery process must verify object existence and checksum before
serving a pointer; corruption/missing object is an integrity incident, not a
reason to fall back silently. S3 and DynamoDB do not share a transaction, so
orphan cleanup and backup/restore reconciliation are required. Restore DDB
metadata and object data as a consistent set; retain object versions for at least
the associated revision/plan/job retention period.

## Ranking and recommendation

| Rank | Option | Correctness fit | Relative cost | Complexity | Reliability / 400-guest suitability |
|---:|---|---|---|---|---|
| 1 | D. Hybrid S3 + DDB | High if publication transactions and object digests/retention are implemented as above | Lowest expected repeated large-write capacity; adds S3 requests/storage | Medium-high | Good: snapshots are small objects; DDB transaction stays small and below action limits |
| 2 | B. DDB + S3 snapshots | High, same atomic pointer protocol | Similar to D; less normalized metadata | Medium | Good and likely simplest first S3-backed variant |
| 3 | A. Optimized DDB | High; no cross-service consistency | Moderate; ~88 WRU per 400-guest snapshot transaction item | Low | Fits current item-size limit, but small fixture still creates a large transactional write |
| 4 | C. Chunked DDB | High only with invisible staged chunks + atomic manifest publication + digest/recovery | Uncertain; per-item rounding and many writes can erase savings | Highest | Possible but transaction action limit, read fan-out and orphan handling add avoidable risk |

The hybrid recommendation is not a claim that S3 is necessarily cheapest at the
account's final rate, or that it is permitted by the Free Plan. At one small
owner/event, absolute request charges may be tiny compared with solver compute,
but the ₹0 guardrail and Free Plan access/credit conditions dominate. Before
choosing B/D, price S3, DynamoDB transactions/indexes and backup requirements in
the official Mumbai calculator and validate service eligibility privately.

## Sources and limitations

Official AWS sources reviewed:

- [DynamoDB item sizing](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/CapacityUnitCalculations.html) (map/list overhead and storage overhead).
- [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/) (free allowance, 1-KiB write and 4-KiB read unit rules, transactional 2× rates, and additional backups/storage dimensions).
- [DynamoDB transaction behavior](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html) and [TransactWriteItems limits](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html).
- [S3 pricing](https://aws.amazon.com/s3/pricing/) (storage/request/transfer/feature charge dimensions, object-size/minimum-duration caveats, and calculator direction).
- [AWS Pricing Calculator](https://calculator.aws/) is the official source to produce a dated Mumbai quote; no saved estimate was made in this read-only phase.

The item size above is a reproducible local estimate, not a DynamoDB service
measurement. No AWS APIs, account console, price-list API, resource, or deployment
were used. Exact Mumbai unit rates, credit service coverage/expiry, Free Plan
feature eligibility and account-level remaining allowance still need owner-side
verification. No architecture here is promised to run for ₹0.
