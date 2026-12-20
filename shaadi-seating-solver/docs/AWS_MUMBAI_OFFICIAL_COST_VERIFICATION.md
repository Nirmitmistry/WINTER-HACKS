# AWS Mumbai official cost verification

**Review date:** 2026-12-20 UTC
**Region requested:** Asia Pacific (Mumbai), `ap-south-1`
**Architecture reviewed:** private S3 immutable snapshots plus DynamoDB metadata,
conditional pointers and transaction state
**Budget authorization:** ₹0 out of pocket. The user authorizes consumption of
the full available credits only for eligible Free Plan project usage. No
Paid Plan upgrade, paid-only feature or out-of-pocket usage is authorized.

## Result

The public AWS Pricing Calculator was opened without signing in, and its region
selector showed Asia Pacific (Mumbai). No complete estimate was saved or
exported, so this report contains **no quoted monthly USD total or per-service
USD price**. The calculator's public service form requires workload-specific
quantities for every service. The repository has illustrative workload counts,
but does not have verified service usage, exact deployed item/index projections,
snapshot retrieval counts, detailed Step Functions transitions, log retention,
or account-wide allowance consumption. Filling those gaps with an unstated
guess would produce a numeric result that looked more reliable than its inputs.

This is a limitation of the estimate inputs, not a claim that the official
calculator is unavailable. The public calculator is a free planning tool and
supports saved public estimate links and CSV/PDF export. A defensible estimate
can be generated after the manual input table below is reviewed and approved.
No calculator export or estimate URL exists for this review.

**Current verdict: NEEDS MANUAL AWS CALCULATOR INPUT.** This is a cost-evidence
blocker, not permission to deploy. The current ₹0 out-of-pocket requirement
remains in force.

## Evidence and account boundary

The calculator page was `https://calculator.aws/` and the region picker was set
to Asia Pacific (Mumbai). It was not signed into an AWS account. The page showed
generic service defaults when a service was opened; those defaults were not
used as project usage. No estimate was saved. Public workload estimates are
pre-tax planning estimates, are based on entered quantities, and do not include
promotional credits.

The project owner has reported seeing a Free Plan, $100 credits, and Mumbai in
the AWS console and has authorized eligible Free Plan usage to consume the full
available credit balance. These remain user-reported observations. This review did not
inspect the account, balance, credit expiry, account history, service access,
quotas, or billing settings. The report therefore does not infer that any
reported credit is available, applicable, or authorized for this application.

## Architecture under estimate

```mermaid
flowchart LR
  Browser[React frontend] -->|HTTPS, JWT| API[API Gateway HTTP API]
  API --> App[API Lambda]
  App -->|conditional transactions and pointers| DDB[(DynamoDB Standard)]
  App -->|private immutable snapshots| S3[(Private S3 bucket)]
  App -->|job + outbox| DDB
  DDB --> Dispatcher[Proposed dispatcher]
  Dispatcher --> SF[Proposed Step Functions Standard]
  SF --> Worker[Python 3.12 ARM64 solver Lambda]
  Worker --> DDB
  Worker --> S3
  API --> Auth[Cognito User Pool]
  App --> Logs[CloudWatch Logs and metrics]
  Worker --> Logs
```

The diagram is a proposed architecture, not an implementation status claim. The
provider-independent workflow contract and local implementation exist, but the
cloud API, durable DynamoDB repository, dispatcher, Step Functions state machine,
cloud Lambda integration and deployed authentication boundary are not deployed.
Only private S3 is considered; public access is excluded. The estimate excludes
optional NAT gateways, customer-managed KMS keys, WAF, custom domains, Route 53,
PITR, provisioned concurrency, cross-Region replication and paid observability
unless separately entered and approved.

## Measured and calculated workload data

The checked-in 400-guest fixture has 400 guests, 118 households, 45 tables and
13 rules. Its formatted file is 98,750 bytes; canonical compact JSON is 58,825
bytes. A representative native DynamoDB Map/List revision record was estimated
locally at 45,004 bytes including representative keys and metadata. DynamoDB
write rounding is per item; using 1-KiB units, a transaction write of this
estimated inline item is approximately `2 × ceil(45,004 / 1,024) = 88` write
request units for this item alone. This excludes all other transaction items,
secondary-index writes, and retries. It is a schema-based estimate, not a
service-measured item size.

For the proposed hybrid layout, the full problem bytes are in S3 and the
transaction publishes a small pointer/manifest and revision head. The important
transaction write sets remain unchanged for correctness:

| Operation | Approximate DynamoDB base transaction writes using current small-record assumptions | Other usage to enter |
|---|---:|---|
| Create event | Small `META`, pointer/manifest and idempotency records; exact per-item sizes not yet measured | One S3 PUT; owner-list index entry; retries/orphans |
| Save event | Small immutable revision pointer plus conditional `META` head update | One S3 PUT; index projection; one head read/check |
| Solve job creation | About `6 + T(INPUT)` WRUs, plus changed index entries; `T(x)=2×ceil(x/1KiB)` | One job, immutable input, idempotency and outbox; revision condition check |
| Repair job creation | Same shape as solve, plus base-plan/current-event conditions | Delta input size, condition reads and index writes |
| Plan acceptance | About 4 WRUs plus index effects | Plan/verification reads and decision write |
| Repair acceptance | About 8 WRUs plus applicable index effects when the large snapshot is an S3 pointer | One new S3 snapshot PUT; candidate and base-plan checks |
| Repair rejection | About 4 WRUs plus index effects | Owner and pending-state checks |
| Dispatch claim | About 4 WRUs plus outbox index change | Conditional job/outbox update |

`WRU` figures are approximate capacity quantities, not USD. DynamoDB
transactional reads and writes consume more request units than standard
operations; each item rounds independently. Consult the exact rules and recalc
from the final schema, projections, transaction request and retries. The
previous inline-snapshot design's 88-WRU item is not used as the hybrid write
cost, but remains relevant as a comparison and as an indicator of the cost of
reintroducing full snapshots in DynamoDB.

### Explicit scenario assumptions for manual entry

All values below are planning assumptions, not telemetry. They are intended to
make calculator inputs reproducible. The growth scenario uses 20 owners as
requested and assumes three events per owner (60 events). If the actual product
usage differs, replace the inputs before saving an estimate.

| Monthly quantity | A: demo (1 owner, 1 event) | B: small pilot (5 owners, 10 events assumed) | C: growth (20 owners, 60 events assumed) |
|---|---:|---:|---:|
| Solve + repair jobs | 10 | 50 | 2,500 |
| API Gateway requests including event/plan reads and polling | 1,200 | 6,000 | 260,000 |
| Full problem revisions/snapshot objects | 2 | 10 | 100 |
| Step Functions Standard transitions (provisional 8/job) | 80 | 400 | 20,000 |
| Solver Lambda invocations (one per job, before retries) | 10 | 50 | 2,500 |
| Solver Lambda memory × duration assumption | 3 GiB × 20 sec | 3 GiB × 20 sec | 3 GiB × 20 sec |
| Solver Lambda compute | 600 GB-s | 3,000 GB-s | 150,000 GB-s |
| API Lambda assumption: 256 MiB × 100 ms per API request | 30.72 GB-s | 153.6 GB-s | 6,656 GB-s |
| CloudWatch ingestion assumption | 0.1 GB | 0.5 GB | 10 GB |
| Amplify build assumption | 1 × 5 min | 4 × 5 min | 20 × 5 min |
| Frontend transfer / stored artifact assumption | 0.5 / 0.1 GB | 5 / 1 GB | 20 / 4 GB |
| Cognito direct-sign-in MAU assumption | 1 | 5 | 20 |

The 20-second solver duration is based on a local container run, not Lambda.
Three GiB is a calculator assumption, not a verified Lambda memory setting.
Polling request counts, API response sizes, solver cold start, job retries,
workflow failure paths and exact log volume are not measured. Eight transitions
per job is provisional. S3 reads must be entered from the actual access pattern;
for an initial estimate use one GET per snapshot retrieval and separately state
the assumed retrieval count. S3 storage at one month is approximately 58,825
bytes per retained problem snapshot before versions, orphan objects and other
artifacts: 2/10/100 snapshots are approximately 0.00011/0.00055/0.00548
GiB-month respectively. Growth retention is three months per the requested
scenario, so its steady retained snapshot volume is approximately 0.0164
GiB-month if 100 snapshots are added evenly each month and none expire sooner.

## Official calculator configuration to complete

Use the public [AWS Pricing Calculator](https://calculator.aws/) in USD, choose
`Asia Pacific (Mumbai)` / `ap-south-1` for each applicable service, and save
three workload estimates with the scenario assumptions above. Do not use the
calculator's prefilled service defaults. Record the resulting per-service
monthly and upfront amounts and export CSV or PDF. The following fields are the
minimum required inputs; calculator labels can change.

| Service | Configuration and quantities to enter for each scenario | Not included unless explicitly modeled |
|---|---|---|
| DynamoDB | Standard table class; on-demand mode for the first estimate. Enter monthly standard and transactional write request units from the complete operation counts and the final per-item sizes; enter eventually consistent, strongly consistent and transactional read units separately; include table storage in GB, item-size distribution, all GSI projections and index writes. Run a separate provisioned-capacity comparison only after converting actual peak transaction capacity needs. | Free allowance assumptions, PITR, backups, streams, exports, global tables and restore requests |
| S3 | Standard storage; retained bytes using the table above; number of PUT, GET and lifecycle/delete requests; current versions if versioning is chosen; outbound bytes. Keep bucket private. | Orphan cleanup frequency, replication, inventory, object-lock and retrieval features |
| Lambda | ARM64; Python 3.12 container; solver 3 GiB/20 sec and API Lambda 256 MiB/100 ms assumptions; invocation counts, request payload sizes and retries. Enter separate functions if their memory/duration differ. | Provisioned concurrency, extra ephemeral storage, VPC/NAT, ECR transfer and verifier/dispatcher invocations unless counted |
| API Gateway | HTTP API; request count from scenario and average response bytes/data transfer; JWT authorization assumption | REST API, cache, private integration and cross-Region data |
| Cognito | User Pool direct username/password or social sign-in tier actually selected; MAUs from scenario; explicitly set SMS/email/MFA to the real configuration | SMS, custom email, advanced security, federation and MAUs outside the stated count |
| Step Functions | Standard; 8 transitions/job as provisional; add every retry, wait, callback, failure-catcher/finalizer and polling-related workflow transition from the reviewed state machine | Express workflows and unmodeled retries; state-machine definition does not yet exist |
| CloudWatch | Log ingestion GB, retained GB-month, Logs Insights scan GB, custom metrics, alarms and dashboards based on selected retention | Data transfer and other service metrics/logs not included in the inputs |
| Data transfer | API egress and frontend distribution per scenario; use actual bytes/paths and same-Region placement | Cross-Region, internet ingress/egress and amplification not in the measured app |
| Static frontend hosting | S3 storage/requests and CloudFront request/transfer quantities; exact feature configuration | Custom domain/DNS, WAF, SSR/compute and add-ons; Amplify Hosting is not in the reviewed Free Plan service list |
| ECR | Compressed private image size, retained image count and storage duration | The locally recorded image size is uncompressed; compressed registry size has not been measured |

Calculate three values per service: **low**, **expected**, and **high**. Start
from the scenario counts above; for a sensitivity range, use 0.5× / 1× / 2×
of request, job, storage and transfer quantities, while holding the fixed
runtime configuration constant. This sensitivity range is an assumption, not a
confidence interval. Keep provisioned capacity and idle recurring resources as
separate fixed-cost cases. Add applicable account-level service usage before
interpreting allowances.

## Allowance and Free Plan interpretation

Official AWS pages distinguish monthly service allowances, temporary Free Plan
credits and paid usage. Current public documentation describes a Free Plan
period of up to six months or until the credit balance is exhausted, whichever
occurs first, and states that Free Plans have restricted access to services and
features. New-customer credits and eligibility depend on account history and
published terms. Some pricing pages describe monthly allowances that may be
available to new or existing customers, while other offers are limited by
account age, service, region or duration. None of this establishes the
eligibility of this user's account or that every proposed service feature is
available in Mumbai.

Even where an allowance is listed, do not treat it as blanket coverage:

- DynamoDB's listed provisioned 25 WCU/25 RCU and storage allowances are not an
  on-demand budget and do not make a large transactional item free. Indexes and
  every transaction item count separately.
- Lambda, API Gateway, Step Functions, CloudWatch, Cognito, ECR, Amplify and S3
  have distinct billing dimensions and eligibility terms. Email/SMS, logs,
  data transfer, image storage, backups and optional features can add charges.
- The public Calculator does not apply promotional credits and does not know
  the account's remaining balance, credit expiry or restrictions.
- Budget alerts and billing notifications can be delayed and are not hard
  spending caps. They cannot guarantee a ₹0 out-of-pocket result.
- The reported 183-day remaining window is an assumption from the user, not an
  independently checked expiry. Do not multiply a monthly estimate by 6.1 as
  if the account were verified or usage were constant.

Official account documentation says a Free Plan ends after six months or when
credits are exhausted, whichever occurs first; after expiry, access to the
Free Plan account ends unless it is upgraded within the documented period.
Treat this as a potential loss-of-access and data-retention risk, not a safe
cost-control strategy. The user has not authorized an upgrade.

## ₹0 budget assessment

No defensible monthly total or 183-day total can be calculated from the current
evidence. Consequently, this report cannot establish whether even the demo
scenario has zero out-of-pocket exposure. The tiny snapshot storage quantities
do not establish zero cost because write transactions, API/Lambda use, S3
requests, logs, registry storage, hosting, allowances and account restrictions
remain relevant.

Do not proceed to resource creation based on a nominal $100 credit figure, a
free-tier allowance, a calculator total, or this report. A calculator estimate
is not an account-specific bill, a quote, or a hard cap. Eligible credit use is
authorized, but only the actual available balance can be consumed and no
out-of-pocket amount is permitted. The cloud deployment remains no-go until the
account owner verifies the exact Free Plan service/Region protections and the
estimate demonstrates a path that cannot charge out of pocket; continue local
development meanwhile.

### Required pre-deployment gate

Before requesting any resource creation:

1. Verify AWS account eligibility, current account plan, account age and Free
   Plan expiry privately.
2. Verify service and feature availability in `ap-south-1`, including the exact
   API, Lambda ARM64 image, private ECR, DynamoDB transaction/capacity mode,
   Step Functions Standard, Cognito tier, CloudWatch, S3 and CloudFront
   features. Amplify Hosting is not the current Free Plan baseline.
3. Complete and review the official Calculator estimates for demo, pilot and
   growth, with exact index projections, retention, retries, transfer, and
   account-wide allowance usage.
4. Verify credit balance, expiry and eligible services privately. Do not assume
   eligibility for signup credits or activity credits.
5. Estimate usage-based costs and taxes/currency effects, and write down a
   conservative upper bound.
6. Configure billing alerts and budget controls if their own setup/use is
   eligible and approved. Recognize they are notifications, not hard caps.
7. Obtain explicit approval before creating any resource or activating any
   feature that could incur a charge. No such approval is present in this
   phase.

## Official sources

Checked 2026-12-20 UTC. Pricing and terms change; recheck before any deployment.

- [AWS Pricing Calculator](https://calculator.aws/) and [Calculator overview,
  saving/export and source of prices](https://docs.aws.amazon.com/pricing-calculator/latest/userguide/what-is-pricing-calculator.html).
- [Calculator assumptions](https://aws.amazon.com/calculator/calculator-assumptions/) and [AWS Calculator estimates are not bills](https://aws.amazon.com/aws-cost-management/aws-pricing-calculator/faqs/).
- [Free and Paid account plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [AWS Free Tier FAQ](https://aws.amazon.com/free/free-tier-faqs/), and [AWS Free Tier](https://aws.amazon.com/free/).
- [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/) and [DynamoDB item capacity calculation](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/CapacityUnitCalculations.html).
- [S3 pricing](https://aws.amazon.com/s3/pricing/).
- [Lambda pricing](https://aws.amazon.com/lambda/pricing/).
- [API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/).
- [Cognito pricing](https://aws.amazon.com/cognito/pricing/) and [Cognito MAU billing definition](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-pool-based-billing.html).
- [Step Functions pricing](https://aws.amazon.com/step-functions/pricing/).
- [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/).
- [Amplify pricing](https://aws.amazon.com/amplify/pricing/).
- [ECR pricing](https://aws.amazon.com/ecr/pricing/).
- [AWS regional services](https://aws.amazon.com/about-aws/global-infrastructure/regional-product-services/).

These links support the public pricing dimensions and plan caveats. No public
page or console data in this review verifies this account's eligibility,
remaining credits, regional feature access, or final bill.
