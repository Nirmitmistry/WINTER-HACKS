# Production architecture proposal

**Status: approved target design; this document does not authorize cloud resource creation or deployment. Provider-independent implementation may proceed as a separately scoped coding milestone. No cloud resources have been created. The user authorizes use of the full available AWS credits for eligible Free Plan project usage only; out-of-pocket spend is ₹0. No Paid Plan upgrade or paid-only feature is authorized.**

This design moves the current local React/Python/SQLite application to AWS while
keeping the seating solver independent of AWS code. The solver's JSON operation
contract remains an internal contract. A separate authenticated cloud API creates
durable jobs around that contract.

## Recommendation

The approved target is static React hosting through S3 and CloudFront, subject
to exact Free Plan eligibility and cost review; Amazon Cognito for authentication; API Gateway HTTP
API with a JWT authorizer; and a small TypeScript API Lambda for application
requests. Enforce one authenticated owner per event, deriving the owner from the
verified JWT `sub` claim and checking ownership server-side on every operation.
Store immutable event revisions, plans, jobs and repair history in DynamoDB. Run
solve and repair asynchronously in Step Functions Standard. Run the existing
Python 3.12 CP-SAT application in an ARM64 Lambda container image from ECR, with
the independent verifier in a separate Lambda task. Use polling for job status.
The proposed initial region is Asia Pacific (Mumbai), `ap-south-1`, subject to
service-availability and account-plan verification. Collaboration, invitations,
shared ownership and real-time subscriptions are out of scope for version one.

This fits the current access pattern: an owner loads and edits a complete event
problem, then asks for a solve or repair against an immutable revision. The checked
in 400-guest fixture is 98,750 bytes as pretty-printed JSON, while its canonical
compact JSON is 58,825 bytes. A representative native Map/List revision item is
estimated at 45,004 bytes (about 44 KiB), below DynamoDB's 400 KB item limit.
Measure the exact item before deployment and use a private S3 object pointer at a
350 KiB application limit. This design is **not yet shown to fit the Free Plan
service/credit constraints**:
DynamoDB's published always-free write allowance is 25 provisioned WCUs, while
the estimated revision item consumes about 88 transactional WCUs for that item
alone. This excludes the event-head and any other transaction items, plus
applicable index writes, so the total transaction may consume more. The
previously proposed on-demand mode is separately metered. A workload cost
estimate and account-plan verification are mandatory before cloud use. This estimate does not
authorize resource creation or out-of-pocket spend. Only eligible Free Plan
project usage may consume the authorized credits. See
[ADR 0001](adr/0001-database.md).

## What exists and what is proposed

| Capability | Current repository | Proposed production design |
|---|---|---|
| Solver | Python CP-SAT, validation, repair, explanation | Reuse through Python worker tasks |
| Verification | Independent Python verifier | Separate verifier task; only verified assignments can become plans |
| Application/workflow contracts | Cloud-independent `solver/service.py` and `solver/workflow.py`: injected caller identity, owner/revision/idempotency policy, lifecycle records and deterministic pure transitions; locally tested | Same contracts behind authenticated cloud transport and durable conditional repositories |
| Repository adapters | Local SQLite store remains functional behind the local HTTP adapter | Phase 18.6 adds provider-injected DynamoDB/S3 repository code with conditional transactions and fake-client tests; no real AWS integration is tested or deployed |
| API | Local Python HTTP adapter; synchronous solver contract; new service is not wired to this local adapter | Authenticated HTTP API that creates jobs and returns job IDs |
| Frontend | React/Vite, local adapter and SQLite | React/Vite has explicit local/cloud API adapters, Amplify Auth client, sign-in state and injected access-token provider; cloud server transport, Cognito resources, API authorization and approved hosting remain unimplemented |
| Persistence | Local SQLite, optimistic revision checks | DynamoDB immutable revisions, plans, jobs and audit records |
| Authentication/ownership | Frontend Amplify Auth integration is implemented but has no configured pool; server authentication/ownership is not implemented | Cognito JWT validation plus backend event ownership checks |
| Cloud orchestration | Not implemented | Step Functions Standard |
| Deployment evidence | No successful target AWS runtime test is documented | Required before claiming production readiness |

## Local and cloud application modes

Local mode remains the default for current development. It uses the existing
React/Vite local adapter, Python development HTTP bridge and SQLite store; the
Vite development server proxies `/api` and `/events` to the local bridge. It
requires no AWS credentials, Cognito configuration or AWS resources. The
frontend now selects its adapter explicitly with `VITE_API_MODE=local` (the
default) or `VITE_API_MODE=cloud`; cloud mode requires `VITE_CLOUD_API_URL`,
`VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_USER_POOL_CLIENT_ID`, and
`VITE_AWS_REGION`. The cloud entry point dynamically loads and configures
Amplify Auth only after cloud mode and Cognito settings validate, then injects
the session-backed token provider into the cloud adapter. Local mode does not
initialize Cognito and requires no AWS settings. The cloud adapter and sign-in
workspace are implemented, but the Cognito pool, cloud server routes, backend
JWT verification, persistence and deployment remain unimplemented. Cloud
request failures never fall back to the local bridge. The Vite values are public
configuration identifiers only; access tokens and credentials never belong in
frontend environment variables. See the canonical
[cloud API contract](CLOUD_API_CONTRACT.md) for routes and payloads.

The current API handler and `application.handle_request` remain useful inside a
Python worker, but neither implements authentication, durable jobs, cloud
ownership, or persistence. No existing local endpoint should be exposed as a
production API without the new authorization and job boundary.

`solver/service.py` is transport and storage independent. Its `CallerIdentity` is
provided by an outer trusted boundary; the service never reads request-body user
IDs or HTTP headers. `EventRepository` scopes event reads by owner and defines
revision-conditional updates. Plan and repair repositories receive event-scoped
operations only after the service authorizes the parent event. `JobRepository`
must atomically resolve an idempotency key, create a new job, immutable input and
generation-1 outbox record, and check current event revision and repair base-plan
state. The service is not yet integrated into the normal local SQLite HTTP
routes. Phase 18.6 adds a DynamoDB adapter implementation with conditional write
construction and deterministic fakes, but no AWS adapter behavior is verified.
There is no JWT verifier, configured cloud runtime, or cloud job dispatcher.

The service repository protocols specify the atomic write sets required for event
revision publication, exact-source-revision plan acceptance, repair acceptance,
and repair rejection. Event edits publish the next immutable revision and
invalidate the current accepted-plan pointer in one operation. Repair acceptance
publishes the next revision, accepted-plan pointer, and proposal decision
together. The DynamoDB adapter now constructs owner/revision/state conditions in
`TransactWriteItems`; local fakes and SQLite tests do not prove DynamoDB
transaction or concurrency behavior.

The provider-independent durable record models and deterministic transition
functions in `solver/workflow.py` are implemented and locally tested. They cover
dispatch leases, worker leases/heartbeats, bounded retry, recovery, cancellation,
terminal-state protection, stale result detection, idempotent result identity,
and terminal Step Functions failure observations. A workflow failure is recorded
with a fixed safe code; when a worker lease is active, the transition defers
final failure until a verified result publishes or the lease expires and fences
the worker. The original lease is the bounded publication grace period:
heartbeats are rejected after failure is recorded, while publication remains
allowed under the original unexpired token. This is transition-model behavior
only; no deployed finalizer,
durable transaction or AWS execution observation path exists.
The centralized initial policy caps worker leases at 60 seconds and dispatcher
leases at 30 seconds, and assigns every job an immutable 10-minute deadline from
creation. Retries preserve that deadline; an overdue job is failed and fenced
even if heartbeats previously renewed its shorter lease. These are provider-
independent transition rules. A durable deadline index/recovery scan and its
atomic job/outbox transaction remain proposed and unimplemented.
Worker and dispatcher claims use separate monotonic job epochs. At the trusted
repository boundary, generate an opaque token using a cryptographically secure
random generator, independently of all caller-controlled request values. Bind
the token to a unique authenticated claim request ID scoped to owner, event, job,
lease type and generation. Atomically compare and increment the epoch and store
the token, lease and request record. Only the same authenticated request may
retrieve the original token while that exact lease is active; another request
cannot retrieve it, and an expired request cannot restore the lease. Request IDs
are not reused across scopes or attempts. Epochs survive retries and generation
changes. Every lease-owned write must condition on both current token and epoch.
Deadline recovery conditions on the observed epochs and active token/expiry
pairs while fencing the worker and updating the outbox. These requirements are
proposed repository behavior; the pure transition model accepts a supplied grant
and its deterministic test issuer does not implement cryptographic issuance.
Phase 18.6 adapter code issues tokens with Python's secure random source and
constructs durable epoch conditions; AWS transaction behavior is not verified.
`classify_solver_status` never maps `UNKNOWN` or timeout to infeasible. No AWS
dispatcher implements these transitions. The cloud design requires atomic
job/idempotency/immutable-input/outbox creation, conditional
outbox/job claims,
deterministic workflow execution names derived from job ID and generation, and a
bounded reconciler for due outbox records and expired leases. Cloud persistence,
dispatcher and recovery guarantees are not AWS-tested or deployed.

Cloud API v1 uses `PUT /v1/events/{eventId}` with `If-Match` to publish a complete
event problem and metadata as one immutable revision. Individual guest,
household, table and rule mutation routes are deferred; client forms submit a
validated complete problem. Solve and repair job creation is asynchronous,
requires `Idempotency-Key`, and returns a job ID for polling. A repair stays a
separate candidate until explicit owner acceptance; acceptance re-verifies it and
conditionally publishes the next revision and accepted-plan pointer together.
See [the v1 API contract](CLOUD_API_CONTRACT.md).

## Components and responsibilities

| Component | Responsibility |
|---|---|
| Static hosting | Serve the built React SPA from S3 through CloudFront, if the exact Free Plan features are eligible |
| Cognito User Pool | Authenticate planners and issue JWTs; federation and account recovery are configuration decisions |
| API Gateway HTTP API | TLS entry point, route limits, JWT validation, throttling and access logs with body logging disabled |
| TypeScript API Lambda | Check caller identity and event ownership, validate cloud requests, enforce revisions/idempotency, atomically write job/idempotency/input/outbox records |
| Dispatch/recovery worker/scheduler | Claim due outbox records, start deterministic workflow executions, reconcile uncertain starts, and recover expired leases/jobs by immutable deadline |
| DynamoDB | Event head, immutable revisions, jobs/deadlines, immutable inputs, plans, decisions, repair history, idempotency and dispatch outbox records |
| Step Functions Standard | Durable asynchronous solve/repair orchestration, explicit retry/catch paths and execution history |
| Python solver Lambda image | Load a pinned event revision and invoke the existing application/solver functions; write a candidate result |
| Python verifier Lambda | Independently verify the candidate assignments against the exact immutable problem snapshot |
| ECR | Store versioned ARM64 Lambda container images |
| S3 (conditional) | Store oversized immutable snapshots/results and downloadable exports; not the default data store |
| CloudWatch and CloudTrail | Operational metrics/logs and AWS control-plane audit events |
| Encryption | Service-managed encryption defaults; separately chargeable customer-managed KMS keys require explicit cost approval |
| GitHub Actions OIDC | Short-lived CI/CD credentials for infrastructure and ECR deployment; no long-lived AWS keys in GitHub |

The first version is single-owner per event and uses polling. Do not add
invitations, shared ownership, collaboration or real-time subscriptions. A future
collaboration design may add membership records with explicit roles,
owner-approved invitations and revocation, while retaining server-side
authorization on every operation; that is a later design and is not implemented.

## Deployment topology

Use environment isolation only after cost and account approval. Avoid a
customer-managed KMS key in the initial ₹0 design unless separately costed and
approved; use service-managed encryption defaults. Do not copy production guest
data into development. The proposed initial region is `ap-south-1` (Mumbai),
subject to per-service availability and account-plan verification. AWS's current
new Free account sign-up experience maps an India contact address to Sydney
(`ap-southeast-2`); Mumbai access may require advanced signup/features. That path
is not assumed eligible for the ₹0 budget and must be resolved before deployment.

```mermaid
flowchart LR
  Browser[Planner browser<br/>React SPA] -->|sign in| Cognito[Cognito User Pool]
  Browser -->|JWT + HTTPS| HttpApi[API Gateway HTTP API<br/>JWT authorizer]
  HttpApi --> ApiLambda[TypeScript API Lambda]
  ApiLambda -->|transaction: job + idempotency + immutable input + outbox| DDB[(DynamoDB<br/>revisions, jobs, inputs, outbox, plans)]
  Dispatcher[Outbox dispatcher] -->|claim/reconcile lease| DDB
  DeadlineRecovery[Proposed deadline recovery scan] -->|query due active jobs; conditional fence| DDB
  Dispatcher -->|StartExecution with IDs only| SFN{{Step Functions Standard}}
  SFN -->|jobId, eventId, revision| Solver[Python 3.12 ARM64<br/>solver Lambda image]
  DDB -->|authorized immutable input + revision| Solver
  Solver -->|candidate result| Verify[Independent verifier Lambda]
  Verify -->|verification record| DDB
  Solver -->|candidate reference| DDB
  SFN --> Finalize[Finalizer Lambda]
  Finalize -->|conditional result publication| DDB
  DDB -. oversized snapshots / exports .-> S3[(Private S3 bucket<br/>service-managed encryption)]
  Browser -->|poll job/plan| HttpApi
  ECR[(Amazon ECR)] --> Solver
  ECR --> Verify
  CW[CloudWatch metrics, alarms and redacted logs] -. monitors .-> ApiLambda
  CW -. monitors .-> SFN
  CW -. monitors .-> Solver
  GH[GitHub Actions OIDC] -->|deploy role| ECR
  GH -->|deploy role| AWS[AWS infrastructure deployment]
```

Lambda roles should use exact table, bucket-prefix, function and state-machine
resources for each environment. Do not put the full event problem into a Step
Functions input, execution name, log, or API Gateway access log. Workflow states
carry opaque IDs, revision numbers, variant, and artifact references only.

## Request and data flows

### Read and edit an event

1. The SPA obtains a Cognito access token and sends it as `Authorization: Bearer`.
2. API Gateway validates issuer, audience, token expiry and configured scopes.
3. The API Lambda takes the actor ID from the validated `sub` claim, never from the
   request body. It checks that actor's ownership before reading or changing an
   event.
4. `PUT /v1/events/{eventId}` supplies the complete event metadata and canonical
   `Problem` with `If-Match`. The API validates it using the same solver data
   model, derives `size` and `seatCost`, writes a new immutable revision, and
   conditionally advances the event head. Individual entity mutation routes are
   deferred in v1.
5. If the head changed since the client read it, the API returns `409
   revision_conflict`; it does not overwrite the newer revision.

### Solve

The API checks event ownership, idempotency key, and `If-Match` revision; validates
the selected optimization profile; atomically creates the job, idempotency record,
immutable input record and outbox item; and returns `202 Accepted` promptly. A
separate dispatcher claims the outbox/job lease before starting a Standard workflow with
`{jobId,eventId,sourceRevision}`.
The solver task loads that immutable revision itself. A feasible result is stored
as a candidate; the verifier task reads the exact same problem revision and
candidate. Only a zero-violation verification can be saved as a `READY` plan. A
proven infeasible result is a normal completed job with diagnosis. Timeout,
`UNKNOWN`, invalid solver output and infrastructure faults end as an error, never as
proven infeasibility.

### Repair and approval

The API records the accepted plan ID and current event revision with the repair
job. The repair task invokes the existing repair contract and returns a proposed
problem/assignment. The independent verifier checks it. A verified outcome is
stored as a repair proposal; the accepted plan pointer and current event revision
do not change. The planner must explicitly accept it. The API provides a
paginated repair-history list/detail and repair-ID accept/reject routes; the job
itself retains its actual `JobState` status, and `PROPOSED` is a
result/presentation description. Acceptance conditionally publishes the proposed
revision and accepted plan pointer together. Rejection leaves the accepted state
unchanged. See the [canonical v1 API contract](CLOUD_API_CONTRACT.md) for exact
response fields, pagination, status codes and decision conflict behavior.

If durable job creation succeeds but workflow start fails, the future dispatcher
must retry with the same generation-specific deterministic execution name,
reconcile uncertain responses against job/execution state, and avoid creating
another job. A bounded retry policy and scheduled reconciliation must find due or
expired outbox claims and retry or expose a sanitized terminal dispatch error.
This outbox/reconciliation path is defined by provider-independent contracts and
documentation but has no durable implementation.

## Performance and reliability

The product target is approximately 400 guests, 118 households and 45 tables. The
existing solver default gives CP-SAT 20 seconds. Phase 14's local browser run
reported a feasible 400-guest result in 19.7 seconds, but this is one local
measurement, not a cloud benchmark or a P95 guarantee. It leaves almost no margin
for Lambda cold start, input loading, verification, explanations and persistence.
Clarify whether “20 seconds” means CP-SAT time or end-to-end response time. The
recommended asynchronous API keeps the browser request short; job status remains
durable even if the browser disconnects.

Use 3,008 MB and two CP-SAT workers only as the initial benchmark point recorded in
the existing architecture notes. Benchmark ARM64 image cold starts, peak memory,
warm and cold solve/repair wall time, solver status and verification in the target
AWS Region. Configure the Lambda timeout above the measured worst-case task time
with room for import and verification. Do not assume that a Lambda memory setting
or local solve time predicts a cloud result. If the 20-second target cannot be met
with safe margin, adjust the product latency target or benchmark a larger memory
setting before launch; never shorten hard-rule checks or skip verification.

Step Functions Standard is preferred over Express: solve jobs are durable and
auditable, may include multiple tasks, and require careful idempotency. Standard
executions support long-running workflows; Express has a five-minute ceiling and
at-least-once delivery semantics. Both have 256 KiB state/task input/output limits.
The proposed ID-only state avoids the limit by design. API Gateway HTTP API
integrations have a 30-second maximum timeout, another reason not to hold a request
open for solving. See [Step Functions workflow types](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html),
[Step Functions quotas](https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html),
[HTTP API quotas](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-quotas.html),
and [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html).

Step Functions Standard's execution-start idempotency helps, but it does not replace
application idempotency. API job creation, solver writes, verification and final
plan publication must all be safe to retry by `jobId` and task step. See
[StartExecution idempotency](https://docs.aws.amazon.com/step-functions/latest/apireference/API_StartExecution.html).

## Failure handling

- Invalid input is rejected before a job is queued, with structured field issues.
- A proven infeasible solve completes successfully as business data and includes
  diagnosis. It does not run a relaxed-constraint solve.
- Solver `UNKNOWN`, time limit without a solution, model failure, or verifier
  disagreement becomes durable `FAILED` and is presented as `ERROR` (with a
  stable machine code); none is `INFEASIBLE`.
- A stale completion is retained as a stale job/history item, but cannot update the
  event's current revision or accepted plan.
- A retried task checks whether its job/step output already exists before writing.
- The proposed Step Functions failure catcher/finalizer records the sanitized
  workflow execution failure and confirms the dispatch outcome. If no valid
  worker lease exists, it may transition the job directly to terminal `FAILED`.
  If a valid worker lease is active, it records the failure but does not
  immediately terminalize the job: the worker may publish a valid, independently
  verified result with its original token before the original lease expires.
  That lease is the bounded publication grace period; heartbeats cannot extend it
  after the failure marker is recorded. If no result publishes before expiry,
  recovery marks the job `FAILED`, preserves the sanitized workflow failure
  classification, and clears/fences the worker token. A workflow execution
  failure is never represented as solver `INFEASIBLE`. This catcher/finalizer is
  proposed architecture and is not implemented or deployed. An alarm covers jobs
  that remain nonterminal beyond the operational SLO.
- Each job also has an immutable 10-minute execution deadline from creation.
  Worker and dispatcher leases are capped at 60 and 30 seconds respectively;
  worker claims/heartbeats and new result publication require `now` to be before
  the deadline. Deadline recovery atomically fails overdue nonterminal jobs,
  fences active tokens and closes pending/claimed outbox work while preserving a
  confirmed execution record. It preserves any already recorded workflow-failure
  code. A result committed before the deadline remains valid on later reads. A
  proposed GSI and scheduled recovery scan must find overdue queued, dispatching
  and running jobs; no such cloud recovery infrastructure is implemented.
- A failed or rejected repair never changes the active accepted plan.

## Free Plan credit boundary and AWS usage limits

The maximum approved out-of-pocket spend is ₹0. The user authorizes the full
available credits only for usage covered by the Free Plan. Do not upgrade, use
paid-only features, or create resources outside Free Plan protections. Credits,
balance and account eligibility still require private verification. Free Plan
service access and usage terms depend on the service, account, Region, feature
and usage; this design does **not** establish that every feature is available.

| Category | Current published allowance or offer | Budget implication |
|---|---|---|
| Always free | Lambda: 1M requests and 400,000 GB-seconds/month. Step Functions Standard: 4,000 state transitions/month. DynamoDB: 25 GB storage and 25 provisioned WCU/RCU. Cognito Lite/Essentials: 10,000 direct/social MAUs. AWS Budgets without actions: free. | Allowances can be exceeded; DynamoDB on-demand is not covered by provisioned capacity allowance. |
| Free Plan credits | Available credits can cover eligible Free Plan usage; the account closes when credits are exhausted or the plan duration ends. | Actual balance, expiry and service eligibility are unverified. Do not upgrade or use paid-only features. |
| Static frontend hosting | S3 and CloudFront appear in the reviewed Free Plan service list; Amplify Hosting does not. | Exact project/Region feature eligibility and metered dimensions remain unverified; model S3 storage/requests and CloudFront transfer. |
| Billable dimensions | API requests/data transfer, Lambda overages, DynamoDB usage beyond provisioned allowances or on-demand writes, PITR/backups, S3, CloudWatch logs/retention, ECR private storage beyond offers, Cognito SMS/advanced features, optional KMS keys and Step Functions transitions above allowance. | Estimate actual usage and obtain explicit approval before creating/enabling chargeable resources. |

The new AWS Free account plan supports only a subset of services/features and does
not support cross-Region features. Current AWS account-region guidance maps India
to Sydney (`ap-southeast-2`) for the new Free account signup experience; this
design proposes Mumbai (`ap-south-1`). Mumbai access may require advanced signup
or activating advanced features, which cannot be reverted to the Free plan. Do
not activate such features without explicit approval and account/cost review.

Recheck official AWS pricing and account terms at implementation time. Estimate
400-guest snapshot writes, solver duration/memory, polling, logs, image storage,
backups and retention with the actual usage assumptions. Budget alerts are not an
instantaneous hard spend cap. The ₹0 out-of-pocket boundary blocks deployment if
any projected usage is ineligible for Free Plan protection or available credits,
or could otherwise result in an out-of-pocket charge.

Official AWS references checked for this decision: [Free Tier FAQs](https://aws.amazon.com/free/free-tier-faqs/), [account plan limits](https://docs.aws.amazon.com/us_en/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [project Region mapping](https://docs.aws.amazon.com/accounts/latest/reference/project-regions.html), [services supported by the new Free account experience](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html), [Amplify pricing and limits](https://docs.aws.amazon.com/amplify/latest/userguide/pricing.html), [API Gateway pricing](https://aws.amazon.com/api-gateway/pricing/), [Lambda pricing](https://aws.amazon.com/lambda/pricing/), [Step Functions pricing](https://aws.amazon.com/step-functions/pricing/), [DynamoDB pricing](https://aws.amazon.com/dynamodb/pricing/), [Cognito pricing](https://aws.amazon.com/cognito/pricing/), [ECR pricing](https://aws.amazon.com/ecr/pricing/), and [AWS Budgets pricing](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/). Recheck current terms before implementation.

## Mandatory pre-deployment checklist

- [ ] Verify AWS account eligibility, actual plan, available credit balance and expiry privately; use credits only for eligible Free Plan project usage.
- [ ] Verify each required service and feature is available in `ap-south-1` for the actual account plan; resolve the India Free account/Sydney mapping.
- [ ] Estimate usage-based costs for the actual 400-guest workload, ARM64 image, DynamoDB writes, polling, logs, backups and retention.
- [ ] Configure billing alerts and budget controls; understand these do not guarantee a hard ₹0 cap.
- [ ] Obtain explicit approval before creating any resource or enabling any feature that could incur charges or require a paid/advanced account plan.

## Implementation dependencies

1. Confirm the approved owner model, proposed region/account path, retention, expected usage and latency interpretation.
2. Finalize the cloud API and revision/idempotency contracts without changing the
   solver's internal JSON contract.
3. Implement Cognito, API authorization and DynamoDB event/revision storage.
4. Build and target-test the Python ARM64 image and independent verifier task.
5. Implement Standard solve and repair workflows, terminal job storage, stale
   revision checks and explicit plan approval.
6. Implement export/import and migrate selected SQLite events after validation.
7. Connect the frontend to authenticated job polling and approval; then test the
   whole path in a non-production AWS environment.
8. Add backup restore drills, alarms, security review, load testing and production
   release controls.

## Remaining product and implementation decisions

The following business decisions are approved: one owner per event, India as the
initial market, ₹0 initial AWS budget, polling initially, no collaboration and no
real-time subscriptions in version one. Implementation details still requiring
review include:

- Whether the target account can use proposed `ap-south-1` under an account plan consistent with ₹0; the current Free account region mapping is a blocker to verify.
- Guest-data residency, retention, deletion, export and backup periods.
- Expected active planners, events, simultaneous edits and solves.
- Whether the 20-second target is solver time, median job time, or end-to-end percentile objective.
- If actual estimates or usage paths could create out-of-pocket charges or require paid-only features, cloud deployment remains blocked. The existing credit authorization does not permit an upgrade.

Service defaults are not substitutes for these decisions.
