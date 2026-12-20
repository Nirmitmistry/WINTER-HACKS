# AWS cost estimate — Phase 17.6

**Review date:** 2026-12-20 UTC. **Target Region:** Mumbai (`ap-south-1`, user
reports this is the project Region; not independently verified). **Approved
out-of-pocket budget:** ₹0. The user reports a Free Plan and $100 credits; credit
balance, expiry and service coverage are not independently verified. This
The user authorizes using the full available AWS credits only for eligible
project usage. The reported Free Plan and $100 balance, remaining amount, expiry
and service coverage are not independently verified. No Paid Plan upgrade,
paid-only feature or out-of-pocket usage is authorized; this estimate does not
authorize resource creation.

Phase 17.6.2 opened the public AWS Pricing Calculator with Mumbai selected but
did not produce a complete saved estimate. See
[AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md](AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md)
for the exact limitation and manual inputs required; no official per-service
prices or monthly total are claimed here.

## How to read this estimate

AWS Free Plan credits, temporary new-customer offers, and ongoing service-level
free allowances are different:

- **Always-free / recurring free allowance:** applies only to the service and
  capacity described by its current pricing terms. It can still be too small,
  apply only to specific account/region/plan conditions, or not cover dependent
  services. AWS pricing pages list service allowances such as DynamoDB 25
  provisioned WCUs/RCUs, 25 GB standard storage; Step Functions Standard 4,000
  transitions/month; SQS 1 million requests/month; and Lambda 1 million requests
  and 400,000 GB-seconds/month. Verify current terms and account eligibility.
- **Temporary Free Plan/free-tier offer:** new-account offers and credits are
  limited by eligibility, account plan, expiry, eligible services, and account
  configuration. AWS's currently published material describes a Free Plan of up
  to six months or until credits are consumed; credit validity differs for
  signup experience and activity credits. The user reports $100 credits, but
  this report does not establish their remaining balance, expiry or eligibility.
- **Metered/paid usage:** usage above allowances, paid-only features, dependent
  services, and some account configurations can incur charges. Some resources
  (for example, provisioned database capacity and stored artifacts) can cost
  while idle. The Free Plan may restrict services/features, and the Paid Plan
  can bill usage beyond applicable allowances.

AWS pages often show US East examples rather than Mumbai rates. The calculations
below separate (a) workload quantities, which can be estimated, from (b) exact
`ap-south-1` currency prices, which must be confirmed in AWS Pricing Calculator
and the account's billing terms. USD values below are **reference illustrations**,
not a guaranteed Mumbai invoice or zero-cost promise. INR totals additionally
depend on exchange rate, payment method and applicable tax.

## Mumbai and Free Plan service check

The current AWS supported-services page for the new AWS experience lists API
Gateway, CloudWatch/Logs, Cognito, DynamoDB, ECR, ECS, SQS, Lambda, S3,
CloudFront, and Step Functions among services included in its Free Tier service set. This means
the service names are listed; it does **not** establish feature-level access,
quota, account eligibility, price allowance, regional deployment permission, or
the compatibility of this app's exact integrations. That page explicitly says
cross-Region features are not supported for any service in the Free experience.
The user reports Mumbai, Free Plan and $100 credits for this project. These are
user-provided facts, not independently verified account/service eligibility.
Amplify Hosting is not listed in the reviewed Free Plan service list; use S3
and CloudFront for static hosting only if their exact features are eligible in
the verified project Region.

The AWS General Reference currently lists Mumbai regional endpoints for API
Gateway, Cognito, DynamoDB, ECR, Lambda, SQS, Step Functions and Amplify. Use the
daily AWS regional services list to check service-level availability for the
actual account. Endpoint listings show a regional API endpoint, not necessarily
that every feature (for example a particular Lambda image setting, API authorizer
option, or Amplify Hosting workflow) is available under the selected account
plan. ECS/Fargate needs both the regional ECS/Fargate availability check and an
account quota check. These public endpoint checks cannot resolve the new Free
experience's India-to-Sydney project mapping or this user's account plan.

| Service | Listed in new Free experience supported-service set? | Public Mumbai regional evidence checked | Account/feature conclusion |
|---|---|---|---|
| Cognito User Pools | Yes | Cognito User Pools endpoint listed in Mumbai | Verify pricing tier, email/SMS and exact User Pool/JWT features; account unknown |
| API Gateway HTTP API | Yes | API Gateway/`execute-api` endpoints listed in Mumbai | Verify HTTP API JWT authorizer, quotas and account region |
| Lambda | Yes | Lambda endpoint listed in Mumbai | Verify Python 3.12 ARM64 container-image options, quotas and ECR path in account |
| DynamoDB | Yes | DynamoDB endpoint listed in Mumbai | Verify table mode, transactions, indexes, quotas and pricing in account |
| ECR private | Yes | ECR API/Docker endpoints listed in Mumbai | Verify private repository capability, storage/retention pricing and account quota |
| Step Functions Standard | Yes | Step Functions endpoint listed in Mumbai | Verify Standard state machine, integrations/quotas and account capability |
| SQS Standard (alternative) | Yes | SQS endpoint listed in Mumbai | Verify queue/event-source permissions, limits and account capability |
| CloudWatch and Logs | Yes | Use AWS's current regional service list and regional endpoints | Verify log groups, metrics/alarms, configuration and included allowance |
| Amplify Hosting | Not listed | Amplify endpoint listed in Mumbai | Not baseline; S3 + CloudFront is a candidate after account/feature review |
| ECS/Fargate (alternative) | ECS is listed; inspect exact Fargate task feature | AWS's daily regional services list is authoritative | Verify ECS Fargate Linux/ARM task availability, quotas and Free Plan behavior |

In the new Free sign-up experience, India is currently assigned to Sydney based
on contact country. The same AWS documentation says projects have a selected
Region and that Free-plan services do not have cross-Region features. The user
reports this project is already in Mumbai; that may reflect an existing account
or another account path, but this review did not inspect it. If an existing
account has a different
project Region or an advanced account path, inspect that account's settings
privately. Do not change account features to test this.

## Workload assumptions

These deliberately simple monthly scenarios estimate billable dimensions. They
are not usage telemetry or a forecast:

| Assumption | Development/demo | Small pilot | Growth |
|---|---:|---:|---:|
| Owners/events | 1 | 5 | 50 |
| Solve/repair jobs | 10 | 50 | 2,500 |
| API requests, including polling | 1,200 | 6,000 | 260,000 |
| Standard workflow transitions per job (assumed) | 8 | 8 | 8 |
| Total Standard workflow transitions | 80 | 400 | 20,000 |
| SQS requests if SQS is used (assumed 4/job) | 40 | 200 | 10,000 |
| Solver invocation size/duration assumption | 3 GiB × 20 s | 3 GiB × 20 s | 3 GiB × 20 s |
| Worker compute | 600 GB-s | 3,000 GB-s | 150,000 GB-s |
| Full problem revision writes (assumed) | 2 | 10 | 100 |
| Application log ingestion assumption | 0.1 GB | 0.5 GB | 10 GB |
| Amplify builds assumption | 1 × 5 min | 4 × 5 min | 20 × 5 min |
| Frontend transfer/storage assumption | 0.5/0.1 GB | 5/1 GB | 20/4 GB |

Worker arithmetic: `job count × 3 GiB × 20 sec`. The 20-second basis is near the
documented local 400-guest run, not a Lambda measurement. It omits possible
startup, input load, verification, persistence, retries, failed attempts and
diagnosis. Three GiB is an initial benchmark assumption from the architecture
proposal, not validated Lambda memory.

The API request assumptions include polling; a high-frequency poll loop can
exceed these counts. “Eight transitions/job” is a provisional planning count;
the final state machine and retry paths must be counted from the deployed
definition. SQS is an alternative to Step Functions and should not be counted as
an additional queue unless the chosen design uses it.

## Service-by-service allowance and cost model

| Service | Workload/cost calculation | Free usage and conditions | Other charges / idle risk |
|---|---|---|---|
| API Gateway HTTP API | Requests are 1,200 / 6,000 / 260,000 monthly. After any applicable allowance: `max(0, requests − allowance) × ap-south-1 HTTP request rate`, plus data transfer. Public API pricing page's worked HTTP example shows $1.00 per million requests in **US East (N. Virginia)** for its first tier; do not reuse this as a Mumbai quote. | Published pricing page shows 1M HTTP API calls/month for up to 12 months for new AWS customers. Not assumed eligible. | Metered requests and response bytes; throttling/abuse can drive use. No baseline charge for an unused HTTP API is stated on the page, but verify the chosen deployment features. |
| API Lambda | If each request averages 256 MiB × 100 ms: `API requests × 0.0256 GB-s` = 30.72 / 153.6 / 6,656 GB-s; API invocation count equals requests. | Lambda pricing currently lists 1M requests and 400,000 GB-s/month. Verify account offer/plan and combined account use. | Beyond free, request + architecture-specific GB-second charges; provisioned concurrency, extensions, extra ephemeral storage, logs and calls to other services add cost. |
| Python solver Lambda ARM64 | `jobs × 3 GiB × 20 s` = 600 / 3,000 / 150,000 GB-s; 10 / 50 / 2,500 invocations before retries. AWS Lambda's published ARM example uses $0.0000133334 per GB-second, yielding reference gross compute of $0.008 / $0.040 / $2.000 before allowance. Those amounts are under the displayed 400,000 GB-s monthly allowance in isolation. | Same 1M request / 400,000 GB-s monthly allowance; allowance may be pooled and account conditions matter. | AWS rate page example is not an `ap-south-1` quote. 400-guest AWS time/memory not tested. Higher memory increases cost per second while also giving more CPU. Retries count. API worker plus verifier Lambda invocations also count. |
| DynamoDB Standard | Canonical compact fixture JSON is 58,825 bytes; a native Map/List revision item is estimated at 45,004 bytes (44 KiB), or about 88 transactional WRUs for that item. The 2 / 10 / 100 revision-write scenarios are about 176 / 880 / 8,800 WRUs for snapshot items alone. Add head, idempotency/job/input/outbox, conditions, index entries, plans, retries and other workflow records. | Pricing page describes 25 provisioned WCUs, 25 RCUs and 25 GB Standard storage subject to terms. An 88-WCU item is larger than 25 WCU as a steady peak and can throttle; this is not a claim about a one-time request charge. | Exact Mumbai unit rates were not obtained from a stable official quote in this review. On-demand is metered and not covered by provisioned WCU allowance; provisioned throughput can recur while idle. Indexes, backups/PITR, exports, restore and cross-region replication add charges. See [DYNAMODB_COST_OPTIMIZATION.md](DYNAMODB_COST_OPTIMIZATION.md) for operation-level quantities and storage alternatives. |
| SQS Standard (alternative) | At 4 requests/job: 40 / 200 / 10,000 requests, not counting redelivery, receive/delete/visibility, dispatcher activity, or long-poll requests. | AWS pricing says 1M SQS requests/month free for all customers. Check whether account plan permits chosen features. | Above allowance, regional request and transfer rates apply. Larger messages can be metered in 64 KB request chunks; retries increase actions. No minimum queue fee is stated, but monitoring and Lambda event-source execution are separate. |
| Step Functions Standard (recommended to preserve current contract) | At 8 transitions/job: 80 / 400 / 20,000. The last scenario has 16,000 above the published 4,000/month allowance. At the pricing page's N. Virginia example of $0.000025/transition, that is `$0.40` reference overage; calculate with the Mumbai rate instead. Retries add transitions. | 4,000 Standard transitions/month; AWS states this allowance does not automatically expire after the 12-month Free Tier period and is available to new/existing customers. Still verify plan/feature availability. | Above allowance each state transition is metered. Express has a different price model and does not fit the documented long-running Standard design. Step Functions is proposed, not implemented. |
| ECR private image | One image plus retained prior digests. Local image is 1,116,064,532 bytes **uncompressed**; compressed registry storage is unknown and must be measured after push (which is not authorized now). | AWS pricing page lists 500 MB/month private storage for new ECR customers for one year. Not assumed eligible. | Storage beyond allowance is metered at the region's rate; image retention can recur while idle. Same-region pulls are described as no transfer charge. Do not use public ECR for a private application image. |
| CloudWatch Logs/metrics | Assumed ingestion 0.1 / 0.5 / 10 GB per month. Keep guest names, full problem bodies, access tokens and error traces out of logs. | Pricing page currently shows 5 GB of log data (ingestion, archive storage and Logs Insights scanned data) in its Free Tier table; confirm exact account/period and which dimensions aggregate. | At the page's US East log example $0.50/GB, 10 GB ingestion would make 5 GB above threshold × $0.50 = $2.50 reference, before retention/query/metric/alarms. Retained logs can continue to occupy paid storage after ingestion; explicitly expire logs. Some alarms/metrics have a limited allowance; extra alarms/custom metrics are metered. |
| Amplify Hosting (comparison only; not selected) | Assumed 5 / 20 / 100 build minutes; 0.5 / 5 / 20 GB transfer; 0.1 / 1 / 4 GB stored. | Amplify Hosting is not in the reviewed public Free Plan supported-service list. Its pricing page's offer must not be treated as account eligibility. | Public pricing dimensions are retained for comparison only. Static hosting candidate is S3 + CloudFront after account/feature verification; price storage, requests and transfer separately. |
| Cognito | 1 / 5 / 50 direct username/password MAU assumed. | Current pricing page shows 10,000 MAUs/month free for Lite or Essentials for direct/social sign-in, and no such free tier for Plus. Verify pricing tier/eligibility. | SMS MFA/verification/recovery and email are separate SNS/SES charges; advanced security has add-on cost. Keep SMS, paid advanced security and unnecessary custom email out of the MVP. |
| Data transfer | Small problem/plan JSON and static assets assumed; no accurate monthly bytes are measured. | Applicable aggregate data transfer allowances vary by service and account. Do not assume one service's allowance covers all paths. | API responses, CloudFront/Amplify, public IPv4 and cross-region transfer may be billed. Keep all services in one region, avoid oversized poll responses, and price exact egress. |
| Backups/S3/KMS/Domain | S3 snapshot scenario: one PUT per full revision and one GET per full snapshot retrieval; at 2 / 10 / 100 revisions, 2 / 10 / 100 PUTs before retries/orphans. Retained fixture payload is about 0.00011 / 0.00055 / 0.00548 GiB-month if all objects remain for one month. | No assumption that S3 is covered by an always-free allowance. The user-reported credits may have restrictions. Service-managed encryption is the initial design. | S3 Standard storage and request charges, S3 versions/retention, orphan objects, DynamoDB PITR, on-demand backups, customer-managed KMS, Route 53, cross-region copies and restore tests may cost. Do not enable without an official line-item estimate and approval. |

### DynamoDB write estimate and feasibility

AWS documents transactional writes as two underlying writes per item and rounds
each item to 1 KiB units. The actual canonical fixture problem is 58,825 compact
JSON bytes; as a native Map/List plus representative revision keys/metadata, its
estimated DynamoDB item is 45,004 bytes, rounding to 44 KiB and about 88
transactional write units **for that item only**. The complete
`TransactWriteItems` can additionally write/check event head, idempotency, job,
immutable input, outbox, plan/repair decision, and applicable index entries.
Successful all-or-nothing writes can require sufficient capacity for the whole
transaction. DynamoDB currently supports up to 100 transaction actions and a 4
MB aggregate item size, but these are structural limits, not free capacity. The
25-WCU allowance is insufficient as a reliable sustained peak for this single
item. Exact burst handling is not a correctness guarantee. The design must
choose an approved capacity/storage strategy before AWS use. See
[DYNAMODB_COST_OPTIMIZATION.md](DYNAMODB_COST_OPTIMIZATION.md) for option
comparison and write-set quantities. Exact Mumbai prices were not verified from
an official calculator estimate; this remains a blocker under the ₹0 out-of-pocket
budget, not permission to pay for more capacity. The public calculator was
opened in Phase 17.6.2, but no defensible multi-service estimate was saved
because workload and account inputs remain unresolved; see
[AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md](AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md).

## Scenario summary and interpretation

The metered-service gross reference amounts that can be calculated without
account-specific or Mumbai inputs are:

| Scenario | Worker Lambda compute (reference gross) | Step Functions reference overage | API/queue/log/hosting reference overage | DynamoDB and total |
|---|---:|---:|---|---|
| Development/demo | $0.008 | $0.00 | Listed allowances cover assumed counts, if eligible | Cannot finalize; transaction capacity and exact table rates unresolved |
| Small pilot | $0.040 | $0.00 | Listed allowances cover assumed counts, if eligible | Cannot finalize; transaction capacity and exact table rates unresolved |
| Growth | $2.000 | $0.40 at N. Virginia example only | Amplify transfer $0.75 and CloudWatch logs $2.50 at cited examples; API/other regional rates not filled | Cannot finalize; transaction capacity and exact table rates unresolved |

These are not monthly totals. They exclude API Lambda compute (under the simple
assumptions), unpriced DynamoDB writes/storage, database transaction retries,
ECR image storage, API data transfer, Cognito message delivery, taxes, network
and monitoring add-ons. If an account's verified Free Plan credits are approved
and service-eligible, they might cover some metered use temporarily. No such
credits are assumed or counted. Free allowances are not fungible across every
service. Therefore **the model does not prove that any scenario costs ₹0**.

## Fargate comparison estimate

The actual tested image is already Lambda-compatible and the local solve is
about 20 seconds. Fargate has no documented need here. To make its dimensions
visible, a hypothetical ECS Linux/ARM task using 1 vCPU and 3 GB for 25 seconds
of execution/image startup is rounded up to Fargate's one-minute minimum:

- Per task billed resource time: `1 vCPU × 60 s = 60 vCPU-s` and `3 GB × 60 s
  = 180 GB-s`.
- At 10 / 50 / 2,500 tasks: 600 / 3,000 / 150,000 vCPU-s and 1,800 / 9,000 /
  450,000 GB-s.
- Multiply these quantities by the current `ap-south-1` ECS Linux/ARM vCPU-second
  and GB-second prices. Do not use the pricing page's N. Virginia rates as a
  Mumbai quote. Pull/startup time could make each task bill longer than one
  minute. Logs, image storage, public IPv4, data transfer, load balancers or
  cluster adjuncts are additional.

Fargate's minute minimum makes per-job ephemeral tasks less attractive at this
workload, and its regional price and Free Plan eligibility are unverified. A
continuously running service would add idle compute charges. Reconsider only if
AWS tests show Lambda cannot meet runtime/memory or concurrency needs.

## Cost-control plan

1. No infrastructure until the account/plan/credit/Region gate is signed off.
2. No paid-plan upgrade, customer-managed KMS, DynamoDB PITR, NAT gateway,
   provisioned Lambda concurrency, always-on Fargate, paid WAF, multi-region
   replication, or third-party observability without separately itemized
   approval.
3. Use API throttling and job admission control; reserve very low solver
   concurrency initially; bound polling and retries; set DynamoDB table mode and
   caps only after transaction measurements; limit outbox/dead-letter retention.
4. Set CloudWatch log retention (e.g., 14 days after owner approval), structured
   ID/count-only logs, and no guest PII. Measure actual log volume and alarm
   count.
5. Configure billing notifications/budgets only after checking their cost and
   SNS/email delivery path. Alerts can lag and are **not** a guaranteed hard
   spending cap. A cost budget does not stop requests or resource creation.
6. Tag all resources by environment/owner, set removal policies intentionally,
   document cleanup, and run post-deletion inventory checks. Do not rely on
   account alerts alone for a ₹0 guarantee.

## Sources and date

Official AWS pricing/account references checked 2026-12-20 UTC:

- [Free Plan and Paid Plan](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [Free Tier FAQ](https://aws.amazon.com/free/free-tier-faqs/), [tracking usage](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html).
- [Supported services for the new AWS experience](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html), [project Region mapping](https://docs.aws.amazon.com/accounts/latest/reference/project-regions.html), [Region enablement](https://docs.aws.amazon.com/accounts/latest/reference/manage-acct-regions.html), and [daily regional services list](https://aws.amazon.com/about-aws/global-infrastructure/regional-product-services/).
- [Lambda pricing](https://aws.amazon.com/lambda/pricing/), [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html), [Lambda memory and CPU](https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html).
- [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/), [transaction capacity/read-write units](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/read-write-operations.html), [transaction actions and aggregate limits](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html).
- [Step Functions pricing](https://aws.amazon.com/step-functions/pricing/), [SQS pricing](https://aws.amazon.com/sqs/pricing/), [API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/), [Cognito pricing](https://aws.amazon.com/cognito/pricing/), [Amplify pricing](https://aws.amazon.com/amplify/pricing/), [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/), [ECR pricing](https://aws.amazon.com/ecr/pricing/), [Fargate pricing](https://aws.amazon.com/fargate/pricing/).

Pricing pages can change and some values above are their US East examples. Before
any deployment approval, reproduce all quantities in the AWS Pricing Calculator
for `ap-south-1` and current account, then reconcile Free Tier/credit terms. If
the resulting maximum exposure cannot be held within explicitly approved
credits with an operational stop plan, the deployment remains no-go.
