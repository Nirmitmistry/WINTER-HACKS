# ADR 0001: Cloud persistence database

- **Status:** Accepted target design; deployment blocked pending Free Plan account/Region and credit-eligibility verification. The user authorizes eligible credit usage only; out-of-pocket spend is ₹0.
- **Date:** 2026-12-18

## Context

An event is currently loaded and saved as a complete validated problem snapshot.
The expected problem is about 400 guests, 118 households and 45 tables. The
checked-in fixture JSON is about 99 KB. Cloud storage must support immutable event
revisions, conditional stale-write detection, job/plan history and explicit repair
approval. Cross-event reporting and shared editing requirements are not known.

## Decision

Use one DynamoDB table per environment, with an event partition, immutable revision items, job/plan/repair items and a sparse owner event-list GSI on event-head items. Capacity mode is not approved until cost estimates are complete.
Publish a new revision and advance the event head in one conditional transaction.
Store a complete revision snapshot inline while under a 350 KiB application limit;
use encrypted S3 snapshots above that limit. Keep the accepted plan pointer on the
event head and change it only through explicit, conditional acceptance.

## Alternatives

### Aurora PostgreSQL

Relational constraints, joins and multi-record transactions make collaborative
fine-grained edits and analytical queries easier. It adds database capacity,
connection pooling/proxy, network placement and operational cost decisions. Aurora
Serverless v2 can scale ACUs, but its capacity/auto-pause behavior needs workload
testing.

### DynamoDB normalized child items

One item per guest/household/table/rule is flexible for fine-grained writes, but a
400-guest revision cannot be published in one transaction: DynamoDB transactions
are limited to 100 unique items and 4 MB. Staging and a publication pointer would
be needed. The complete-snapshot item model better matches current client writes.

## Consequences

- The application reads/writes a versioned event snapshot and uses optimistic
  revision checks.
- Arbitrary joins and reporting are not a strength; add a deliberate projection or
  select PostgreSQL if those become requirements.
- Snapshot size must be measured and guarded; DynamoDB's 400 KB item limit is hard.
- The approved v1 model has exactly one owner per event. The owner GSI is keyed by verified Cognito subject; shared collaboration is deferred.
- PITR and other paid backup features require separate cost review and explicit approval under the ₹0 budget; test recovery before production.

## Remaining decisions

1. Confirm measured workload fits Free Plan eligibility and available credits without out-of-pocket charges. The checked-in fixture is 98,750 bytes as pretty JSON and 58,825 bytes as canonical compact JSON; a representative native Map/List revision item is estimated at 45,004 bytes (44 KiB). Its transactional write is about 88 WCU for that item alone, excluding event-head, other transaction items and applicable index writes. This estimate does not establish account access, available credits or zero out-of-pocket exposure.
2. Select capacity mode only after a usage-based pricing review.
3. Define backup, retention and deletion periods. Shared planners are deferred from v1.

See [DynamoDB transaction limits](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html),
[DynamoDB constraints](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Constraints.html),
and [Aurora Serverless capacity](https://docs.aws.amazon.com/AmazonRDS/latest/AuroraUserGuide/aurora-serverless-v2.setting-capacity.html).
