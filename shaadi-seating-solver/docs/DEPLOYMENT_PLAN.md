# Cloud deployment plan

**Status:** proposed, not an authorization to deploy. The user has authorized
use of the full available AWS credits only for eligible Free Plan project
usage; the maximum out-of-pocket spend is ₹0. Do not create resources, activate
advanced features, upgrade an account, or enable paid-only usage. Resource
creation still requires the account/Region/cost gate and separate approval of
the exact resource list.

The user reports that this project uses the Free Plan in Mumbai
(`ap-south-1`) with $100 credits. This is not independently verified; credit
balance, expiry, eligible services and account feature access remain to be
checked privately. The out-of-pocket limit remains ₹0; the reported balance is
not assumed present or eligible.

The project currently runs locally. Cloud API, durable persistence, cloud
dispatch and server-side authorization are not implemented; frontend cloud
tests are mocked. A successful local container test is not an AWS test.

## Stage A — Account, budget and region eligibility (NO-GO until complete)

**Prerequisites**

- An account owner reviews the AWS Billing/Account console privately; no
  credentials or sensitive billing artifacts are shared with the development
  team.
- Confirm creation date, current Free/Paid plan, account status, advanced-feature
  status, remaining credits and per-credit expiry, Free Plan expiry, and whether
  an AWS Organization/Control Tower or prior account makes the account ineligible.
- Confirm the actual plan permits each service/feature listed below in
  `ap-south-1`: API Gateway HTTP API/JWT authorizer, Lambda ARM64 image runtime,
  ECR private repository, DynamoDB Standard/transactions, Step Functions
  Standard, Cognito User Pool Lite/Essentials, CloudWatch, S3 and CloudFront.
  Amplify Hosting is not in the reviewed public Free Plan service list.
- Verify account quotas and regional prices in the AWS Pricing Calculator.

**Deliverables**

- A dated account-plan/credit/expiry eligibility note with no secrets or account
  identifiers.
- A service-by-service list marking availability as verified/blocked/unknown.
- A workload calculator export/table for demo, pilot and growth, including
  DynamoDB transaction item sizes, polls, retries, logs, image digests and
  storage/retention.
- Private confirmation of the actual available credit balance and expiry. The
  user authorizes eligible project usage only; out-of-pocket remains ₹0 and
  paid-only features/upgrades are prohibited.

**Cost risks:** ineligible/free credits unavailable, Free Plan feature access
blocked, regional price differences, Free allowance shared with other account
use, taxes/conversion, credits expiring, transaction writes requiring capacity
beyond 25 provisioned WCUs, image/log/hosting overages.

**Rollback/exit:** no AWS resources are created at this stage. If the budget or
feature conditions cannot be proven, stop and continue local development only.
Do not “test” by upgrading or provisioning resources.

## Stage B — Architecture and infrastructure-as-code review

**Prerequisites:** Stage A passes, actual Free Plan/credit eligibility is
verified, and the user separately approves a concrete resource list and maximum
credit consumption. The existing credit authorization does not approve
resource creation. Team selects a pinned
and reviewed infrastructure-as-code tool; this repository does not currently
contain a cloud stack.

**Deliverables:** threat model and data-flow diagram; per-resource least-privilege
IAM; environment separation; owner-scoped DynamoDB key/index design; transaction
write-set mapping for each repository operation; resource retention/deletion
policy; CORS/throttle plan; log fields/retention; encrypted data path; cost tags;
rollback plan; a template diff review before deployment.

**Cost risks:** state buckets/registries, retained logs, alarms, DNS, NAT/public
IPv4, KMS, backup and WAF options may recur or be billed even when application
traffic is low. Exclude all unapproved paid adjuncts. DynamoDB's 100-action/4 MB
transaction limits and the fixture's approximately 44-KiB/88-WRU revision item
estimate must be demonstrated against the selected schema.

**Rollback:** destroy only resources created by this approved environment after
checking data-retention and recovery requirements. Keep production data separate;
no broad account-level stack deletion.

## Stage C — Identity and authenticated API boundary

**Prerequisites:** approved Stage B design and verified Cognito/API Gateway
availability. Account owner confirms the Cognito pricing tier and whether
verification email/SMS behavior is billable. No custom paid security tier, SMS
MFA, or third-party identity provider without separate approval.

**Deliverables:** Cognito test pool; API Gateway HTTP API JWT authorizer; small
TypeScript API Lambda; owner identity sourced only from verified token `sub`;
non-disclosing resource ownership policy; schema/request validation; safe error
mapping; no request-body identity authority; CORS allow-list and throttling.
Test 401, 403, non-disclosing 404, 409, 429/Retry-After, malformed/oversized
payloads, wrong owner and token expiry.

**Cost risks:** Cognito email/SMS and feature tiers; API calls/data out; Lambda
requests/GB-seconds; API/Function logs and alarms. Prevent abuse with per-owner
and aggregate limits.

**Rollback:** disable the test API stage and test Cognito pool after preserving
only approved non-production evidence; revoke test identities. No production
guest data at this stage.

## Stage D — Durable event and plan repository

**Prerequisites:** Stage C identity boundary and an approved DynamoDB model,
capacity plan, data retention policy and realistic write estimate.

**Deliverables:** DynamoDB repository implementation for owner-scoped event
heads, immutable revisions, plans, repair history and idempotency; conditional
revision updates; atomic transaction write sets; repository contract suite run
against DynamoDB; test of contention, the measured fixture revision item,
index fan-out, throttling,
item/transaction limits, owner isolation and restore/export behavior. The
in-memory double is not sufficient evidence. Do not mirror or import the
production database directly from SQLite; use a reviewed, validated export/import
with checksums if migration becomes approved.

**Cost risks:** provisioned throughput/transaction bursts, on-demand request
units, hot owner partitions, item storage, indexes, Streams, backups/PITR and
retained revisions. The AWS Free Tier's 25 WCUs/RCUs must not be assumed to
serve an approximately 88-WRU transactional fixture revision item as a steady
peak. Keep snapshots below the model's app threshold and document the private-
object strategy if required.

**Rollback:** stop writes, retain immutable records and logs only under the
approved retention policy, and restore to an isolated table before redirecting
traffic. Never silently fall back to a stale SQLite copy.

## Stage E — Durable asynchronous jobs and solver worker

**Prerequisites:** Stage D transactional repository passes and exact worker
failure/recovery contracts are mapped to the durable implementation.

**Deliverables:** atomic job + idempotency + immutable input + outbox creation;
outbox dispatcher/reconciler; deterministic Step Functions Standard execution
identity; Python 3.12 ARM64 Lambda image from private ECR; independent verifier;
conditional result publication; worker/dispatcher token+epoch fencing; deadline
scanner/finalizer; retry, cancellation, workflow failure, timeout and duplicate
delivery tests. Only IDs/revision references go into Step Functions payloads.
Test the actual Lambda runtime on the 400-guest, infeasible and repair cases and
record cold start, memory, CPU, elapsed time, verifier output and charges.

**Initial limits for benchmark:** keep job deadline at 600 seconds, worker lease
at 60 seconds maximum and dispatcher lease at 30 seconds maximum; choose Lambda
memory/timeout from real results. Begin with low reserved concurrency (for
example 1–2 workers) and finite job admission. A Lambda service maximum is not a
target. The job deadline must leave time for independent verification and
conditional publication.

**Cost risks:** solver memory × execution time, worker retries, Lambda/ECR,
Step Functions transitions, dispatcher/recovery invocations, logs, transaction
capacity and duplicate work. Track cost per successful job. Do not use Fargate
unless measured Lambda limits fail the workload; Fargate has compute/resource
charges, at least a one-minute Linux task charge per invocation under current
pricing, and may add public IPv4/log/transfer costs.

**Rollback:** stop admitting new jobs and disable dispatch. Let active bounded
leases expire or finish; preserve job/outbox state and accepted plans. Reconcile
all started execution identities before resuming. Never retry an uncertain
workflow with a new identity or publish a stale result.

## Stage F — Frontend cloud configuration and hosting

**Prerequisites:** Stage C–E test environment works, Cloud API contract is
implemented server-side, CORS/authorization passed, and S3/CloudFront static
hosting eligibility and cost are verified. Amplify Hosting is not in the
reviewed public Free Plan service list.

**Deliverables:** configure public Vite identifiers (`VITE_API_MODE=cloud`, API
URL, Cognito pool/client/region) as non-secret build config; keep access tokens in
memory and never in Vite variables; host the static SPA through an eligible
S3/CloudFront configuration; verify auth, event
ownership, revisions, asynchronous jobs, repair history, explicit decisions,
refresh recovery and errors against actual services. The current frontend
already has adapter/auth integration but only mocked cloud transport tests.

**Cost risks:** build minutes, CDN storage/transfer, SSR if enabled, custom domain,
WAF, API polling. Use static SPA hosting; no SSR/WAF/custom domain for a no-cost
pilot unless separately approved. Bound polling and avoid rebuilding on every
small commit.

**Rollback:** switch the Hosting branch to a known local/demo or previous frontend
build, revoke the cloud API configuration, and disable cloud writes if an
authorization/data consistency issue appears. Do not silently switch a cloud
session to local storage.

## Stage G — Integration, privacy and disaster-recovery verification

**Prerequisites:** stages C–F have explicit approval and a non-production test
environment with synthetic guest data only.

**Deliverables:** end-to-end tests for owner isolation, revision conflicts,
idempotency, solve/repair, verified plan acceptance, uncertain dispatch recovery,
worker/dispatcher fencing, cancellation races, budget/usage alarms, log-redaction
inspection, data export/delete, backup restore and account/region failure. Run
load tests with capped concurrency and measure deployed 400-guest performance.
Document service-specific SLOs and operational ownership.

**Cost risks:** load tests, duplicate work, log ingestion, restore copies and
repeated image builds can exceed test estimates. Bound the test window and
review usage after each run.

**Rollback:** stop traffic/job admission, preserve last accepted verified plans,
disable dispatch, snapshot/recover only according to approved policy, rotate
test credentials, and remove non-production resources that are safe to delete.

## Stage H — Demo readiness and monitored pilot

**Prerequisites:** all prior security and correctness gates pass; a named service
owner can monitor usage; the expected credit consumption is approved and all
usage is covered by verified Free Plan protections. ₹0 out-of-pocket remains a
hard stop.

**Deliverables:** one owner per event, synthetic/sample data first, published
demo checklist, usage dashboard, tested alerts, support/rollback owner, maximum
poll/jobs/concurrency quotas, release and recovery runbooks. Expand only after a
measured bill and cost-per-solve review.

**Cost risks:** usage grows through repeated solves, polling and retries; credits
expire; domain/WAF/backups add recurring costs. No architecture is “guaranteed
free” because typical workload numbers are small.

**Rollback:** pause new solves/repairs, allow active jobs to resolve under
deadline/fencing rules, retain the last verified accepted plans, disable cloud
write endpoints, and keep local mode available. Do not delete user data as a
cost-reduction shortcut.

## Mandatory pre-deployment checklist

- [ ] Verify AWS account eligibility and account plan.
- [ ] Verify account creation date, current Free/Paid plan, remaining credit
      balance, each credit expiration date and Free Plan expiration date.
- [ ] Verify organization/account configuration and promotional-credit
      restrictions; do not assume eligibility for new-customer credits.
- [ ] Verify service and feature availability, access, quotas and ARM64 support
      in `ap-south-1` for the account's actual plan.
- [ ] Calculate development, pilot and growth usage with current regional prices,
      transaction item-size/index write sets, polls, logs, backups and ECR image
      storage.
- [ ] Configure billing alerts/budget notifications only after checking their
      availability and cost. Treat them as delayed notifications, not hard caps.
- [ ] Set low concurrency/admission limits, finite log retention, SQS DLQ/retention
      (if SQS is selected), and an approved cleanup inventory.
- [ ] Obtain explicit approval before creating any resource that might incur a
      charge, use paid-only service features, or require account upgrade.
- [ ] Confirm explicit user authorization for the exact resource list, regions,
      maximum expected credit consumption and permitted out-of-pocket amount.

Until every applicable box is complete, deployment is NO-GO. The current phase
does not perform any checklist action in AWS.

## Implementation order and evidence sources

The implementation sequence is A → B → C → D → E → F → G → H, with independent
review gates at A, B, D, E and G. Never deploy frontend cloud mode before a
server-side authenticated API and durable repository exist. The service/workflow
contracts and architecture details are in [production architecture](PRODUCTION_ARCHITECTURE.md),
[cloud API contract](CLOUD_API_CONTRACT.md), [cloud data model](CLOUD_DATA_MODEL.md),
[async workflow](ASYNC_SOLVER_WORKFLOW.md), and [security/operations](SECURITY_AND_OPERATIONS.md).
Current amounts and allowances are summarized in [AWS cost estimate](AWS_COST_ESTIMATE.md).
