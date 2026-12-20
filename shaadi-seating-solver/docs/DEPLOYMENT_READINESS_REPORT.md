# Phase 17.6 — Deployment readiness report

**Review date:** 2026-12-20 UTC
**Region under review:** Asia Pacific (Mumbai), `ap-south-1` (user reports this
is the project Region; not independently verified)
**Spending authorization:** ₹0 out of pocket. The user authorizes use of the
full available credits only for eligible Free Plan project usage. The reported
account and credit balance remain unverified. No Paid Plan upgrade, paid-only
feature, resource creation or deployment is authorized in this phase.

## Executive decision

**Verdict: NOT READY — BLOCKERS REMAIN.** The local frontend, Python
solver, SQLite development adapter, and Linux ARM64 container have useful local
evidence. The application is not cloud deployable end to end: it has no durable
cloud repository, authenticated server API, owner enforcement, dispatcher, or
deployed job workflow. The user reports a Free Plan account and $100 credits;
credit balance/expiry/scope, account feature access, quotas and exact Mumbai
prices have not been independently verified. Do not create cloud resources
until these facts and a complete region-specific estimate are reviewed, the
exact resource list is approved, and projected usage is shown to stay within
eligible credits without out-of-pocket charges. Eligible credit use is
authorized; resource creation and deployment are not authorized in this phase.

The project remains within its current ₹0 authorization by doing no AWS work.
Published Free Tier/Free Plan offers do not establish that this specific account
is eligible or that this architecture will remain free. Billing alarms and
budgets are notifications and controls, not hard spending caps.

## What is real today

| Area | Implemented and locally exercised | Missing for cloud |
|---|---|---|
| Solver | Python validation, CP-SAT, repair, explanation, diagnosis, independent verifier | Target Lambda performance/concurrency test |
| Runtime packaging | Python 3.12 Lambda ARM64 base image, locked OR-Tools closure, build and smoke scripts; local Docker verification passed | ECR image, actual Lambda import/cold-start/runtime verification |
| Python request handler | `solver/handlers/api.py` adapts a JSON solver operation to a Lambda proxy event/response locally | It is not the authenticated `/v1` application API; no JWT validation, owner checks, durable operations or cloud route |
| Local application | React/Vite, Python HTTP bridge, SQLite, local solve/repair and persistence flows | Nothing in this row makes local persistence a cloud service |
| Frontend auth/API | Amplify Auth client and token-provider interface; explicit local/cloud adapter selection; mocked cloud adapter/workspace tests | Cognito pool, deployed API URL, live JWT authorization and live cloud integration |
| Service/workflow policy | `solver/service.py` and `solver/workflow.py` define owner/revision/idempotency/job/outbox/lease transitions and repository protocols | Durable adapter and real multi-process/transaction behavior |
| Cloud persistence/API | Documented owner-scoped API and immutable-record design | API Gateway routes, trusted JWT-to-`sub` boundary, authorization on every operation, DynamoDB access patterns and conditional transactions |
| Async execution | Provider-independent state model, outbox/reconciliation requirements, deadline/lease bounds | Cloud dispatcher, Step Functions integration, recovery scanner/finalizer and durable publication |
| Operations | Security and operations requirements documented | IAM, logging configuration, alarms, backups, incident runbooks, deployment pipeline |

No mocked frontend test is evidence of a live cloud endpoint. No AWS account
credentials were requested or used, no AWS API was called, and no deployment was
attempted.

## AWS account and Free Plan gate

The user reports that the project is in `ap-south-1`, uses the Free Plan and has
$100 credits, and has authorized eligible project usage to consume available
credits. This review did not access the AWS console or APIs. Treat the account
location, plan, balance and eligibility as unverified. The user should privately
check the following details without sharing
credentials, account IDs, invoices, or sensitive screenshots:

1. Account creation date, current plan (Free or Paid), account status, and
   whether advanced features have been enabled.
2. Current credit balance, each credit's expiration date, and the Free Plan
   expiration date. Do not assume the advertised sign-up or activity credits
   were granted. AWS says the new Free plan is for eligible new customers and
   lasts until six months or credit exhaustion; the currently published FAQ
   distinguishes credit expiry based on the signup experience/credit type.
3. Any AWS Organization, consolidated billing, Control Tower, or other account
   arrangement that changes plan or activity-credit eligibility.
4. Whether API Gateway HTTP API, Lambda container images, ECR, DynamoDB,
   Step Functions Standard, SQS (if considered), Cognito User Pools, CloudWatch,
   S3 and CloudFront are available to this account and plan in `ap-south-1`,
   including quotas and any required advanced/paid account features.
5. Restrictions on credits (eligible services, Region, expiration, taxes, and
   account scope) and whether they can cover each charge in the estimate.

AWS documentation says Free plans omit some high-consumption or advanced
features. The current supported-services documentation is not proof that this
account can use every required feature. The AWS General Reference lists Mumbai
service endpoints for Amplify and other services, and AWS's regional service
list is updated daily; endpoint existence is not a guarantee of account-plan
eligibility, regional feature parity, quota approval, or runtime compatibility.
Do not activate advanced features or upgrade the account as part of this phase.

AWS's generic new sign-up project Region mapping lists India under Sydney
(`ap-southeast-2`), and that Free experience does not support cross-Region
features. The user reports this project is already in Mumbai, which may reflect
an existing account or different account path; we have not inspected it. Do not
activate advanced features or upgrade the account to reconcile that difference.

## Architecture recommendation

For the first cloud deployment, keep the approved single-owner model and use the
least service set that satisfies the repository contracts:

1. Static React frontend hosting through S3 plus CloudFront only if the exact
   account/plan features are eligible and the cost model fits authorized credits.
   Amplify Hosting is not the baseline because it is not in the reviewed Free
   Plan supported-service list.
2. Cognito User Pool using the already implemented username/password client,
   configured with the lowest suitable pricing tier and no paid advanced
   security features, SMS MFA, or custom mail service until separately reviewed.
3. API Gateway **HTTP API** with a JWT authorizer and a small API Lambda. Backend
   identity comes only from validated JWT `sub`; every event/plan/job/repair
   operation enforces event ownership. Never trust owner input from the browser.
4. DynamoDB Standard table(s) for event heads, immutable revisions, plans,
   repairs, jobs, idempotency, immutable inputs and outbox. Implement each
   protocol atomic write set with conditional transactions and test it against
   real DynamoDB before release.
5. A minimal Step Functions **Standard** state machine, consistent with the
   existing deterministic-execution, dispatch-reconciliation and terminal
   failure contracts. Use a Python 3.12 ARM64 Lambda container for solving and
   an independent verifier task, followed by conditional result publication.
   Keep only opaque IDs/revision references in workflow payloads.
6. An outbox dispatcher/reconciler and a deadline recovery process, with bounded
   retries, deterministic execution names, idempotent result publication,
   fencing epochs, and cancellation/failure recovery.
7. CloudWatch metrics and redacted logs with finite retention. Use service-managed
   encryption initially. Do not add paid backup, customer-managed KMS, WAF,
   NAT/VPC, or cross-region features under the current budget without separate
   approval.

This is intentionally narrower than adding ECS/Fargate, a relational database,
real-time subscriptions, or collaboration. SQS plus a single worker is a viable
alternative if the team is willing to revise the Step Functions-specific
execution-identity and failure-observation contract and retest recovery. It is
not a drop-in substitution: the current outbox contract reconciles deterministic
workflow executions. Therefore the minimal Step Functions Standard path is the
lowest-risk fit to the approved contract, while Fargate is not justified by
current measurements.

### Compute comparison

| Option | Fit to the current 400-guest evidence | Cost/billing behavior | Decision |
|---|---|---|---|
| ARM64 Lambda container | Current image already runs locally as Linux ARM64, Python 3.12 and OR-Tools. Docker smoke: 400 guests, feasible, verifier 0 violations, 19.774 s handler, 202.1 MiB process RSS. This is not AWS performance evidence. Lambda has up to 10,240 MB memory; CPU scales with memory. | Request and GB-second metering; published monthly free allowance exists but account eligibility and region rates must be checked. Image storage/pulls, logs, data transfer, provisioned concurrency or extra services can add charges. | Recommended first AWS runtime to benchmark. Begin around 3,008 MB and 60 s function timeout for the existing 600 s job-deadline workflow only if the deployed worker's actual path is broken into bounded tasks; otherwise use a timeout safely below the job deadline and leave time for verification/persistence. Benchmark, do not assume. Set reserved concurrency conservatively (initially 1 or 2 workers) and cap job admission. |
| ECS/Fargate ARM task | Can run the same container, but the current test is a short solve and fits the serverless Lambda envelope. Fargate is useful if real AWS measurements exceed Lambda memory/runtime needs or require longer/persistent execution. | Billed by vCPU, memory, architecture and storage from image download through stop; current pricing page states per-second billing with a one-minute minimum for Linux. Networking/public IPv4, logs and registry storage are separate. | Defer. Reconsider only with evidence that Lambda cannot meet the 400-guest SLO or job contract. |

The code's immutable job deadline is 600 seconds, worker leases are capped at 60
seconds, and dispatcher leases at 30 seconds. These are transition-model
contracts, not deployed timeout settings. Lambda can run longer than the present
job deadline, but a service maximum is not an application target. The worker must
stop/fail before the deadline and leave time for the verifier and publication;
actual timing must be measured in the deployed runtime. Cold start, ECR pull,
Lambda CPU allocation, concurrency quotas, and parallel CP-SAT memory are not
measured. The local 202.1 MiB process RSS is not a safe Lambda memory setting.

## Readiness issues by severity

### BLOCKER

- No cloud backend implements API routes or checks verified caller ownership.
- No durable repository implements the documented atomic event, job/input/
  idempotency/outbox, plan publication, repair decision, lease claim, or deadline
  recovery transactions. In-memory protocol tests do not prove DynamoDB behavior.
- No cloud dispatcher/state machine, worker integration, failure finalizer, or
  durable recovery scanner exists.
- Free Plan and $100 credits, and Mumbai Region, are user-reported but not
  independently verified; credit expiry/scope, service eligibility and feature
  access remain unknown. Zero out-of-pocket use cannot be guaranteed.
- The fixture's canonical compact problem is 58,825 bytes; a representative
  DynamoDB Map/List revision item is estimated at 45,004 bytes (44 KiB), or
  about 88 transactional write units for that item alone, before other
  transaction/index writes. Exact item sizing needs service/schema verification.
- No complete official-price Mumbai estimate exists. The revised byte/WCU
  quantities and architecture options are in
  [DYNAMODB_COST_OPTIMIZATION.md](DYNAMODB_COST_OPTIMIZATION.md); provisioned,
  on-demand, S3 and all dependent service costs still need an official calculator
  estimate and approval under the ₹0 out-of-pocket restriction. The public
  calculator was opened with Mumbai selected, but a complete estimate was not
  saved because service quantities and account-wide allowance usage remain
  unresolved; see
  [AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md](AWS_MUMBAI_OFFICIAL_COST_VERIFICATION.md).

### HIGH

- No live JWT signature/issuer/audience/scope validation, ownership-isolation,
  or authorization tests exist at an actual cloud boundary.
- No real DynamoDB transaction, contention, conditional-write, item-size,
  throttling, or restore test exists. The table design must fit transaction
  limits (up to 100 distinct actions; 4 MB aggregate) and cannot perform two
  actions on one item in a single transaction.
- No deployed 400-guest run establishes Lambda latency, cold-start, peak memory,
  concurrency, timeout or cost. No ECR compressed artifact size has been
  measured; local 1,116,064,532-byte size is uncompressed.
- No production backup/restore and data-retention policy, incident response,
  alerts, or operational ownership has been exercised.
- Guest PII resides in complete problem revisions. IAM, transport, encryption,
  log redaction, deletion/export and backup access controls are not deployed.

### MEDIUM

- The frontend cloud UX and adapters have mocked tests only. There is no live
  cloud contract compatibility run and no end-to-end API throttling/CORS review.
- Credit/free-allowance eligibility, account-level sharing, per-service quotas,
  regional rates, build charges, email/SMS and data-transfer behavior need
  console/calculator confirmation.
- The current architecture includes polling. Excessive polling increases API,
  Lambda and logs usage. A bounded exponential polling policy and server-side
  throttles need implementation and verification.

### LOW

- Custom domain, WAF, multi-region recovery, collaboration and real-time
  subscriptions are unnecessary for the first single-owner pilot and should
  remain deferred.

## Cost safeguards and go/no-go

Before any infrastructure implementation:

- Verify account plan/credit details and service availability using the checklist
  in [deployment plan](DEPLOYMENT_PLAN.md). Do not share credentials.
- Build a calculator estimate in `ap-south-1` using measured deployed settings,
  actual storage writes/item sizes, full workflow transition count, polls, logs,
  API responses and image storage. Convert the approved USD estimate to INR at
  the then-current bank/card/tax terms, or have the billing owner do so.
- Configure billing alerts and a cost budget only after checking any charges for
  budget evaluation, notifications/SNS, and the account's availability. These
  controls alert after measured/forecast usage; they are not a guaranteed hard
  cap. Set service concurrency/admission limits and retention as additional
  controls.
- Obtain explicit user approval before creating any resource or enabling any
  feature that could exceed approved Free Plan credits or charge the account.
  No upgrade or paid-only service is allowed by this review.

**Go/no-go:** proceed only to local/IaC design and code review now. AWS resource
creation remains NO-GO until account/region eligibility and the service-by-service
cost model are verified and explicit approval is obtained. See the [staged
plan](DEPLOYMENT_PLAN.md) and [cost model](AWS_COST_ESTIMATE.md).

## Official references checked on 2026-12-20

- [AWS Free Tier plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [Free Tier FAQs](https://aws.amazon.com/free/free-tier-faqs/), and [tracking usage](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/tracking-free-tier-usage.html).
- [AWS services by Region](https://aws.amazon.com/about-aws/global-infrastructure/regional-product-services/) and [Amplify endpoints](https://docs.aws.amazon.com/general/latest/gr/amplify.html).
- [Lambda pricing](https://aws.amazon.com/lambda/pricing/), [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html), [memory/CPU](https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html), and [container image requirements](https://docs.aws.amazon.com/lambda/latest/dg/images-create.html).
- [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/), [transaction rules](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html), and [transactional write capacity](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/read-write-operations.html).
- [Step Functions pricing](https://aws.amazon.com/step-functions/pricing/), [SQS pricing](https://aws.amazon.com/sqs/pricing/), [API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/), [Cognito pricing](https://aws.amazon.com/cognito/pricing/), [Amplify pricing](https://aws.amazon.com/amplify/pricing/), [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/), [ECR pricing](https://aws.amazon.com/ecr/pricing/), and [Fargate pricing](https://aws.amazon.com/fargate/pricing/).

Service pricing and account-plan rules can change. The links are the evidence
source; re-check them and the AWS Pricing Calculator immediately before any
future approval. Region endpoint existence and published free allowances are not
account-specific deployment verification.
