# Cloud implementation plan

**Status:** proposed implementation sequence. No AWS resources, account APIs or
deployments were used to prepare this plan.
**Financial boundary:** use only AWS Free Plan eligible usage and whatever
project credits are actually available; maximum authorized out-of-pocket spend
is ₹0. Do not upgrade, enable paid-only features, or change payment settings.
**Target:** Mumbai (`ap-south-1`), conditional on the actual Free Plan project
being able to use that Region and the exact services/features there.
**Product boundary:** one authenticated owner per event; no collaboration,
invites, shared ownership, or real-time subscriptions in v1.

## 1. Final architecture decision

Use Cognito User Pools for authentication, API Gateway HTTP API for JWT
validation, and a small Python/TypeScript application Lambda for owner-scoped
API operations. Store event metadata and immutable revision pointers, plans,
jobs, idempotency, workflow records and repair decisions in DynamoDB. Store
large immutable event and repair snapshots in a private S3 bucket. Use
conditional DynamoDB transactions to publish references and preserve revision,
plan, repair, idempotency, job and outbox invariants. Use Step Functions Standard
for asynchronous orchestration only after the exact state machine and required
integrations are confirmed accessible under this account's Free Plan. Run the
existing solver in a Python 3.12 ARM64 Lambda container. Keep logs bounded and
PII-free in CloudWatch.

For the static React frontend, use private S3 origin plus CloudFront only if the
exact account and features are Free Plan eligible in the verified project
Region. AWS's current public Free Plan supported-service list includes S3 and
CloudFront but does not list Amplify Hosting; therefore Amplify is not the
baseline deployment choice. S3/CloudFront still have request, storage, transfer
and feature conditions and are not assumed to be zero cost. Do not use paid
features or a different Region to work around account restrictions.

```mermaid
flowchart LR
  UI[React static app: S3 + CloudFront, if eligible] -->|TLS, Cognito JWT| APIGW[API Gateway HTTP API + JWT authorizer]
  APIGW --> API[Application Lambda]
  API -->|owner checks and conditional transactions| DDB[(DynamoDB)]
  API -->|verified immutable snapshot upload| S3[(Private S3 snapshots)]
  API -->|job + immutable input + outbox| DDB
  DDB --> DISP[Outbox dispatcher Lambda]
  DISP --> SF[Step Functions Standard, if eligible]
  SF --> SOLVER[Python 3.12 ARM64 solver Lambda]
  SF --> VERIFY[Independent verifier Lambda]
  SOLVER --> DDB
  VERIFY --> DDB
  API --> CW[CloudWatch: bounded retention]
  SOLVER --> CW
  APIGW --> AUTH[Cognito User Pool]
```

This architecture is a target. The local application SQLite adapter, separate
`SQLiteDurableRepository` contract test adapter, filesystem snapshots, shared
service and workflow policy, provider-independent identity boundary, frontend
cloud client, Linux ARM64 smoke test, provider-independent HTTP handler, and
provider-independent dispatcher/worker engine exist. The identity boundary has
no credential verifier implementation. Phase 18.6 adds provider-injected
DynamoDB/S3 adapter code and deterministic fake-client tests. No real AWS
repository call, infrastructure, JWT authorizer, Step Functions integration,
or live cloud integration has been tested or deployed.

## 2. Free Plan and region gate

AWS's current public documentation describes the Free Plan as a restricted
account plan. Eligible usage is covered by Free Tier credits while the account
remains on the Free Plan and the relevant service/feature is eligible. When
credits are exhausted or the plan duration expires, whichever occurs first, the
Free Plan account closes automatically; AWS states that resources and data
become inaccessible, are retained for 90 days, and are then permanently deleted
unless the account is upgraded. This plan explicitly forbids upgrading, so the
shutdown/export procedure below is required before either boundary. This is
distinct from a Paid Plan, where usage beyond credits can be billed.

Do not rely on a budget alert as a hard spending limit. Do not perform actions
AWS documents as automatically upgrading a Free Plan, including joining an AWS
Organization, setting up Control Tower, joining AWS Partner Network, creating a
Professional Services contract, enrolling in an Enterprise Agreement, buying a
Skill Builder Team subscription, or designating the account HIPAA/SEC compliant.
Do not activate advanced AWS features, paid-only service options, hardware,
commitments, Marketplace offers, or an ineligible service.

### Public service-list status as of 2026-12-20

AWS's public supported-services list for the new Free experience includes API
Gateway, CloudWatch/Logs, Cognito, DynamoDB, S3, Lambda, Step Functions, ECR and
CloudFront. It does not list Amplify Hosting. That list establishes only that
the service family is included in the Free Plan experience; it does not verify
the exact API mode, JWT authorizer, Python image/architecture, Standard workflow
integration, account quota, Region, or project-level entitlement. Public AWS
documentation maps India to Sydney (`ap-southeast-2`) for the generic new
sign-up project experience and says cross-Region features are not supported
there. The user reports Mumbai (`ap-south-1`), but that account setting and
access path were not verified. No deployment to Mumbai is authorized until the
account owner privately confirms that the existing Free Plan project supports
the exact Regional services there without activation or upgrade.

| Component | Public Free Plan service-list check | Account/feature status |
|---|---|---|
| Cognito User Pools | Service listed | Mumbai project, tier, JWT issuer/client settings and sign-in features unverified |
| API Gateway | Service listed | HTTP API, JWT authorizer and Mumbai availability unverified |
| Lambda | Service listed | ARM64 container support, Python 3.12 runtime, timeout/quota and Mumbai availability unverified |
| ECR private | Service listed | Private registry, region, image storage entitlement and quota unverified |
| DynamoDB | Service listed | Transactions, selected capacity mode, indexes and Mumbai project access unverified |
| S3 | Service listed | Bucket features, data handling and Mumbai project access unverified |
| Step Functions | Service listed | Standard workflow, service integrations, quotas and Mumbai project access unverified |
| CloudWatch/Logs | Service listed | Log groups, alarms, dimensions, retention and Mumbai project access unverified |
| CloudFront | Service listed | Static distribution configuration, pricing dimensions and project entitlement unverified |
| Amplify Hosting | Not listed in the reviewed Free Plan service list | Do not use as the baseline; prefer S3/CloudFront only after eligibility and cost review |

**Implementation can start without an account upgrade** for provider-independent
code, unit tests, emulator/local repository work, documentation and deployment
templates that do not create resources. AWS account-specific integration tests
and any resource creation remain blocked by the private account/region/service
gate. If Mumbai or a required feature is unavailable while Free Plan restrictions
remain, do not silently move data to Sydney or activate advanced features. Pause
cloud deployment and continue local development, or ask for a new explicit
architecture/budget decision.

## 3. Free Plan shutdown and data-export runbook

Prepare and rehearse this before any live guest data is stored. Account owner
checks plan/credit balance and expiry privately; no credentials, account IDs or
billing screenshots are sent to the development team.

1. At least 30 days before the earlier of credit exhaustion or plan expiry,
   freeze new production onboarding and measure remaining credits and usage.
   Repeat at 14 and 7 days and daily in the final week if access permits.
2. At the stop threshold approved by the owner, disable event writes, solve and
   repair submissions, and outbox dispatch. Let only already-running bounded
   jobs finish or fail under the immutable deadline; do not start retries after
   the shutdown cutoff. Preserve accepted verified plans and repair decisions.
3. Export owner-authorized events, every required revision, plans, repair
   history/decisions and relevant job metadata. Export S3 snapshots by exact
   version/key and verify SHA-256 digests against DynamoDB. Produce a manifest
   of object keys, versions, byte lengths and checksums. Do not export access
   tokens, secrets, or unnecessary logs.
4. Store export artifacts in an owner-approved encrypted location with
   access-limited permissions. Validate that snapshots parse with the existing
   data model and that accepted plans pass the independent verifier against
   their source revisions. Record counts/checksums and a restore test result.
5. Keep local SQLite recovery isolated. Import only through a reviewed migration
   process with event-owner authorization and duplicate/reference checks. Never
   replace existing SQLite data automatically.
6. Verify no jobs remain dispatchable, then remove or expire cloud resources
   only under an approved deletion checklist while access remains available.
   Export verification precedes deletion. Do not rely on post-expiry access;
   AWS documents loss of access when the Free Plan closes.
7. After export/decommission, confirm the application is in local-only mode,
   revoke cloud client configuration and credentials through the account owner,
   and retain a dated, non-sensitive inventory and checksum manifest.

If a 30-day warning window is unavailable, start export immediately. Plan expiry
is an access-loss boundary, not a backup strategy.

## 4. Hybrid persistence contract

### DynamoDB records and keys

Use one table per environment with `PK` and `SK`; keep one owner per event.
Every event partition is `PK=EVENT#{eventId}`. Event ownership is stored in the
`META` head and checked server-side against the verified Cognito JWT `sub` on
every event-specific operation. The owner never comes from browser input.

| Record | Key / layout | Rule |
|---|---|---|
| Event head | `PK=EVENT#{eventId}`, `SK=META` | Mutable owner, current revision, accepted plan ID/version and summary |
| Event revision | `PK=EVENT#{eventId}`, `SK=REV#{revision:012d}` | Immutable problem reference, digest, parent revision and creator/time |
| Repair candidate snapshot reference | `PK=EVENT#{eventId}`, `SK=CANDIDATE#{jobId}` | Immutable pending candidate; does not change current revision or accepted plan |
| Plan | `PK=EVENT#{eventId}`, `SK=PLAN#{createdAt}#{planId}` | Immutable solution/result reference, source revision, solver outcome and verifier identity |
| Verification | `PK=EVENT#{eventId}`, `SK=VERIFY#{verificationId}` | Immutable digest/job/revision/outcome binding |
| Repair proposal | `PK=EVENT#{eventId}`, `SK=REPAIR#{createdAt}#{repairId}` | Base plan, source revision, candidate reference, status and decision state |
| Decision | `PK=EVENT#{eventId}`, `SK=DECISION#{createdAt}#{decisionId}` | Append-only explicit plan/repair decision |
| Job | `PK=EVENT#{eventId}`, `SK=JOB#{createdAt}#{jobId}` | Lifecycle, immutable deadline/input/source, result references and fencing epochs |
| Immutable job input | `PK=EVENT#{eventId}`, `SK=INPUT#{jobId}` | Canonical exact solve profile or repair delta and digest; owner-scoped and immutable |
| Idempotency | `PK=ACTOR#{ownerSub}`, `SK=IDEMP#{scopeHash}` | Operation scope and request digest; matching retry maps to original resource/input |
| Outbox | `PK=EVENT#{eventId}`, `SK=OUTBOX#{jobId}#{generation:04d}` | Atomic dispatch state, deterministic execution identity and lease lifecycle |
| Lease claim request | `PK=OWNER#{ownerSub}`, `SK=CLAIM#{requestId}` | Immutable, non-reusable claim grant tombstone bound to job, event, lease kind, generation and epoch |

Use the documented sparse owner-list GSI on `META` records (`GSI1PK=OWNER#{sub}`,
`GSI1SK=EVENT#{eventId}`), due-outbox GSI on outbox records, and deadline GSI
on nonterminal job records. All GSI results only nominate work; authorization
and state changes are rechecked against base records in conditional
transactions. The exact index and transaction contract is in
[CLOUD_DATA_MODEL.md](CLOUD_DATA_MODEL.md).

### Private S3 object layout

Use an environment-specific private bucket with Block Public Access enabled and
TLS-only access. Object keys contain opaque identifiers, never guest names:

```text
events/{eventId}/revisions/{revision:012d}/{sha256}.json
events/{eventId}/candidates/{jobId}/{sha256}.json
events/{eventId}/plans/{planId}/{sha256}.json
```

Write canonical JSON bytes, calculate SHA-256 before upload, set content length
and content type, and verify the stored object metadata/readback digest before
publishing its pointer. DynamoDB stores bucket/key, version ID if versioning is
enabled, byte length and digest. Reads must be authorized by checking the event
head owner before fetching the object. Do not make objects public. Use
service-managed encryption initially; customer-managed KMS is out of scope
unless separately cost-reviewed and explicitly approved.

### Upload-before-pointer ordering and orphan cleanup

S3 and DynamoDB do not share a transaction. Upload the immutable object first,
then execute the DynamoDB conditional transaction that writes the revision or
candidate pointer and advances the event head/accepted-plan state. If upload
fails, publish nothing. If validation or transaction conditions fail, the event
remains unchanged and the object is an orphan. Retry the same immutable content
using the same content digest/key; never mutate an existing revision object.
Cleanup is an asynchronous, bounded process: only consider objects beneath the
managed prefixes older than a conservative grace period; enumerate all
referencing DynamoDB records with pagination/strong base-record checks; delete
only objects proven unreferenced; preserve versions and audit counts as required
by retention policy. Object lifecycle rules must never expire referenced
revision, candidate, or plan data. S3 versioning adds stored copies and cost; if
enabled, include every retained version in cost and export accounting.

### Atomic correctness requirements

- **Revision save:** validate and digest complete problem, upload snapshot if
  using S3, then atomically put immutable next revision pointer and conditionally
  advance `META` from the expected revision. A stale save leaves the visible
  head unchanged.
- **Job creation:** one transaction condition-checks owner, event revision and
  repair accepted base plan, then writes idempotency record, `JOB`, immutable
  `INPUT` and `OUTBOX`. Matching retry returns the original job/input/deadline;
  changed payload conflicts.
- **Plan publication/acceptance:** result is immutable and independently
  verified; only an exact source-revision/current version conditional
  transaction may update the accepted-plan pointer and append a decision.
- **Repair proposal:** candidate is immutable and pending; creation cannot
  change the active event or accepted plan. Accept/reject are mutually exclusive
  pending-state transitions. Acceptance atomically publishes next revision,
  accepted candidate pointer, decision and proposal lifecycle, conditional on
  source revision and currently accepted base plan.
- **Worker/dispatcher:** preserve immutable 600-second absolute job deadline,
  60-second maximum worker lease, 30-second maximum dispatcher lease, monotonic
  independent fencing epochs and opaque repository-issued tokens. Every
  mutation checks token, epoch, status, expiry and applicable execution identity
  atomically. A workflow failure after worker acquisition permits publication
  only within the original unrenewable lease window; deadline/lease recovery
  fences stale workers.
- **Result:** successful plans require a matching canonical digest and PASS
  record. INFEASIBLE is a solver outcome. Workflow failure, timeout, cancellation
  and internal errors remain distinct failures and are never represented as
  INFEASIBLE.

These are required contracts, not proven DynamoDB behavior. Run the repository
contract suite against a real DynamoDB environment before treating atomicity as
verified. DynamoDB transaction actions, item size, index projections, capacity
mode and retries must be measured and included in the approved cost envelope.

## 5. Solver execution decision

The current image is verified locally as Linux ARM64, Python 3.12.16 with
OR-Tools import and handler success. The Docker report records an uncompressed
image size of 1,116,064,532 bytes (1,064 MiB), a local 400-guest handler runtime
of approximately 19.8 seconds, and process peak RSS around 202.1 MiB for the
latest recorded smoke run. Independent verification returned zero violations.
Small solve, late-RSVP repair, proven infeasibility, diagnosis, malformed input,
simulated timeout/UNKNOWN mapping and simulated runtime error were exercised
inside that local container. This is not Lambda cold-start, memory, concurrency,
price or runtime evidence.

Use ARM64 Lambda as the first candidate because the checked-in image already
builds/runs locally for ARM64 and OR-Tools native imports pass. The uncompressed
image is well below Lambda's documented 10-GB container image ceiling, but the
actual pushed artifact size, ECR permissions and Lambda runtime compatibility
remain unverified. Large image pull/cold-start time is a risk; measure it in an
eligible test account. Begin with no provisioned concurrency and a deliberately
low reserved concurrency (proposed 1–2 only if the feature is eligible and does
not incur unauthorized costs), bounded job admission, and the smallest memory
configuration that passes repeated 400-guest, repair, infeasibility and
verification tests. Three GiB and 60 seconds are initial benchmark inputs, not
approved final settings. The worker's maximum lease is 60 seconds and job
deadline is 600 seconds; implementation must leave time for verification and
publication, and retries must not reset the deadline. Do not modify solver
algorithms to meet a cloud budget.

If cold start or memory/timeout tests fail, first optimize image layers,
dependency/image contents and orchestration task split without weakening solver
constraints. Do not switch to Fargate or a paid-only service without a separate
architecture and financial approval.

## 6. Implementation milestones

Each milestone is a reviewable code change. Unit/local tests do not authorize or
prove AWS behavior. No milestone creates AWS resources unless a later explicit
deployment request authorizes the exact resource set and the Free Plan gate has
passed.

### Milestone 1 — Backend authentication and authorization

**Provider-independent portion complete locally in Phases 18.1 and 18.3:**
the service accepts only `VerifiedPrincipal`, and the HTTP handler delegates
credential verification to an injected boundary and enforces owner-scoped
service calls. This does not implement a credential verifier, Cognito, API
Gateway, or live cloud authorization.

**Scope/files:** create cloud HTTP identity middleware/adapter under
`solver/handlers/` or a new `solver/cloud/` package; existing
`solver/service.py` receives only provider-independent `VerifiedPrincipal`
objects minted by a trusted identity boundary; add API Gateway
JWT-authorizer infrastructure definition later in the deployment package.
Update `docs/SECURITY_AND_OPERATIONS.md` only if the implementation changes the
contract.

**Acceptance:** missing/invalid tokens are rejected; caller `sub` is derived
only from a verified token; every event/plan/job/repair/S3 lookup is checked
against its owning event; cross-owner and missing resources have non-disclosing
responses; no client-supplied owner can override identity; no raw claims or PII
are logged.

**Tests:** unit tests for token-claim mapping and authorization; malformed,
expired, wrong-issuer/audience/scope cases; owner isolation; safe 401/403/404;
local mode tests prove it remains unauthenticated loopback-only and does not
initialize cloud auth.

**Dependencies:** API contract, `service.py`, one-owner domain and the account
gate for later live JWT/API Gateway tests.

**Cost risks:** Cognito MAUs, email/SMS, API Gateway and Lambda invocation/log
usage. Do not enable SMS, paid advanced security or paid-only identity features.

**Rollback:** disable cloud route/configuration and return to local mode; never
fall back from a failed cloud request to local data. Remove test auth wiring only
after export/revocation and keep local workflows unaffected.

### Milestone 2 — Durable persistence

**Scope/files:** add a DynamoDB repository implementing `solver/service.py` and
`solver/workflow.py` protocols (proposed `solver/repositories/dynamodb.py`), an
S3 object repository (`solver/repositories/s3_snapshots.py`), schemas/migrations
or IaC under a new deployment directory, and contract tests. Do not change
solver logic or local SQLite behavior.

**Acceptance:** implement exact `CLOUD_DATA_MODEL.md` keys/write sets; verify
owner-scoped queries; immutable snapshot digest and byte-length checks; pointer
publication is conditional and atomic; matching idempotency retries retrieve
original immutable input; repair decision and accepted plan cannot diverge;
transaction cancellation maps to safe conflict; object-orphan cleanup is
conservative and cannot delete referenced data.

**Tests:** repository contract suite; real DynamoDB integration tests for
transaction rollback, stale revision races, repair accept/reject races, plan
ordering, idempotency races, conditional worker/outbox fencing, item/transaction
limits, pagination, owner isolation, S3 checksum and orphan cases. Keep synthetic
fixtures only.

**Dependencies:** milestone 1 identity boundary and completed account/region,
feature, cost and data-retention gate before live resources.

**Cost risks:** DynamoDB request units/capacity, GSI entries, storage and backups;
S3 PUT/GET, versions, storage and transfer. Free Plan availability/credits
cannot be assumed to cover every feature. Set bounded storage and cleanup only
after integrity requirements are satisfied.

**Rollback:** stop writes first; export and checksum all accepted data; retain
last verified plans; disable repository routing; never silently switch to stale
SQLite. Remove nonproduction resources only after export validation.

### Milestone 3 — API handlers

**Scope/files:** implement `/v1` HTTP handler/router and request/response
serialization in `solver/handlers/` or `solver/cloud/`; connect API Gateway
routes to the existing application service and durable repositories. Add only
routes documented in `CLOUD_API_CONTRACT.md`.

**Acceptance:** exact DTOs/statuses/ETags/idempotency semantics; validate complete
problem updates; enforce owner and `If-Match`; map validation, conflict,
not-found, throttling and solver/workflow errors to safe public shapes; no route
accepts arbitrary owner identity; body/request size and pagination limits are
bounded.

**Tests:** adapter contract tests; API Gateway proxy event cases; 400/401/403/404/
409/429/5xx; ETag and pagination; malformed JSON and oversized body; no PII or
exception cause in logs/responses.

**Dependencies:** milestones 1–2 and stable shared API contract.

**Cost risks:** HTTP request count, response bytes, API Lambda GB-seconds and
logs. Rate limits, pagination and poll backoff must cap amplification.

**Rollback:** disable API stage/routes or roll back handler version after
preserving data; maintain local mode separately; do not route cloud users to
local persistence.

### Milestone 4 — Async dispatch and workflow

**Provider-independent local portion complete in Phase 18.4:** the
`DurableWorkflowEngine` scans due outbox records, claims leases, starts or
reconciles deterministic execution identities through an injected protocol,
executes solve/repair requests through the existing application service
contract, independently verifies successful results and recovers expired work
against `SQLiteDurableRepository`. No Step Functions/SQS/Lambda adapter exists.

**Scope/files:** add outbox dispatcher, deterministic execution-name builder,
reconciler, deadline scanner/finalizer and Step Functions Standard state-machine
definition in a new deployment/workflow module. Keep repository transitions
provider-independent in `solver/workflow.py`.

**Acceptance:** job + idempotency + immutable input + outbox are atomically
created; uncertain start reconciles exact execution identity; retries are
bounded; token+epoch fencing applies to dispatcher/worker; cancellation,
deadline and terminal failure behavior match docs; failure catcher preserves
the bounded publication grace window; no PII in execution payloads/logs.

**Tests:** deterministic fake-workflow tests, contract suite with durable
repository, duplicate/uncertain start, stale dispatcher, cancellation races,
deadline recovery, workflow FAILED/TIMED_OUT/ABORTED, active worker publication
grace and retry exhaustion. Live Step Functions tests only after account gate.

**Dependencies:** durable repository and exact confirmation of Standard workflow
and integration features under Free Plan in the selected Region.

**Cost risks:** Step Functions transitions, dispatcher/recovery Lambda
invocations, retries, logs, DynamoDB writes and polling. Count every state and
bound retries. Disable nonessential execution-history logging payloads.

**Rollback:** stop job admission and dispatch; reconcile already-started
execution names; allow leases/deadlines to resolve; retain job and plan history;
never create new execution identities to recover uncertain starts.

### Milestone 5 — Solver worker

**Local worker packaging complete in Phase 18.5:** `solver/handlers/worker.py`
accepts IDs-only invocations and delegates to the provider-independent engine.
The engine loads owner/event/job-scoped immutable input and revision/base-plan
data, uses existing `application.handle_request`, independently verifies
feasible outcomes, and persists through repository transitions. A Linux ARM64
container build and 400-guest worker smoke passed locally. The standard Lambda
worker entry point fails closed until a trusted cloud runtime factory and AWS
repository/object-store adapters are implemented. No AWS worker is deployed.

**Scope/files:** `solver/handlers/worker.py`, `solver/workflow_engine.py`,
`Dockerfile`, `.dockerignore`, `scripts/build_solver.sh`, and
`scripts/smoke_test_worker.sh` / `.py`. No solver algorithm changes. See
[`WORKER_PACKAGING.md`](WORKER_PACKAGING.md) for measured local results and
limits.

**Local acceptance met:** ARM64 Python 3.12 image imports OR-Tools; worker
retrieves exact immutable input/revision by owner/job relationship; runs solve
or repair; independent verifier gates successful publication; infeasible,
UNKNOWN, solver error, workflow failure and internal error remain distinct;
deadline/leases/retries do not allow stale publication. AWS Lambda runtime,
timeout behavior and cloud adapters remain unverified.

**Tests:** local container regression suite, worker smoke and host `make check`
passed. The worker smoke solved the 400-guest fixture in about 20.3 seconds with
zero independent-verifier violations; see `WORKER_PACKAGING.md` for image size
and RSS. After the account gate, actual Lambda smoke tests are still required
for 400-guest solve, repair, infeasible, malformed input, timeout, memory, cold
start, peak concurrent load and verifier failure. Record total and handler
duration, memory, image size, logs, transitions and usage.

**Dependencies:** milestones 2 and 4, private ECR eligibility and Lambda ARM64
container support in selected Region.

**Cost risks:** worker GB-seconds, image storage/pulls, retries, ECR, logs and
concurrency. Start with bounded concurrency; no provisioned concurrency or paid
fallback.

**Rollback:** stop worker admission/dispatch; keep accepted plans; fence active
workers via current state/leases; revert to the last reviewed image digest;
reconcile before retrying any job.

### Milestone 6 — Frontend integration

**Scope/files:** reuse existing `src/api/cloud-api.ts`, `src/CloudWorkspace.tsx`,
shared decoders and `src/auth/`; adjust only concrete contract integration
gaps. Configure cloud mode explicitly; local remains default.

**Acceptance:** live auth, event list/create/update, ETag revision checks, solve
and repair submission, job recovery/polling, plan verification/acceptance and
repair decisions use documented server responses; no fake cloud data or local
fallback; tokens remain memory-managed by auth provider; stale responses cannot
replace current event state.

**Tests:** existing Vitest suite plus mocked cloud handler contract tests; after
backend exists, browser checks against an isolated test event and synthetic
guest data; local Vite/Python/SQLite flows remain unchanged.

**Dependencies:** milestones 1–5 and server API contract compatibility.

**Cost risks:** hosting requests/transfer, API reads and job polling. Use bounded
polling/backoff and avoid PII in frontend telemetry.

**Rollback:** deploy the prior static app version or set local mode in the
approved build; never silently switch an authenticated cloud event to local
state; preserve client recovery IDs only.

### Milestone 7 — Live cloud tests

**Scope/files:** create an isolated test suite and synthetic-only test fixtures;
add no test path that targets user production data. Maintain a test checklist
under `docs/`.

**Acceptance:** verify JWT ownership, revisions, transactional rollback,
idempotency, accepted plan/repair decisions, dispatch uncertainty, result
verification, fencing, cancellation, deadline, export/recovery, privacy and
cost telemetry against actual services.

**Tests:** concurrency and fault injection against real DynamoDB; S3 object
integrity/orphans; actual API Gateway/JWT and Step Functions paths; cold/warm
Lambda; controlled 400-guest/infeasible/repair runs; data export and restore;
cost and log-redaction review. Tests run only after explicit deployment
authorization and eligibility verification.

**Dependencies:** milestones 1–6 and approved Free Plan service/region access.

**Cost risks:** repeated solves, polling, retries, logs, retained versions,
cross-Region transfer and tests can consume credits. Set quotas and stop
thresholds; credits consumed have no out-of-pocket authorization beyond the
verified project balance.

**Rollback:** disable test writes and dispatch, export/checksum results, delete
only test-owned resources after verification, and keep no production guest data
in test fixtures.

### Milestone 8 — Deployment and monitoring

**Scope/files:** pin reviewed infrastructure definitions and parameters in a
new `infra/` or `amplify/` deployment package only after the Free Plan gate;
add deployment, smoke, export and shutdown runbooks. Current Docker packaging is
local only and not a deployment template.

**Acceptance:** exact resources/features are eligible in the verified project
Region; no paid-only features; resource IAM is least privilege; image digest,
alarms, logs, retention, limits, budget notifications, export and shutdown
procedure are reviewed. Cloud launch requires a concrete cost/credit ceiling
and explicit resource-level approval. Confirm clean account state and repeat
cost/usage review before opening user traffic.

**Tests:** template static/security checks; deployment dry-run/plan review where
available without resource creation; post-deploy synthetic smoke, alarm/retention
checks, export and restore exercise; monthly usage/cost review. Budget alerts
are not a spend cap.

**Dependencies:** all prior milestones, private account verification, official
calculator estimate, and explicit approval of the exact resource list. This
phase's current authorization does not permit deployment.

**Cost risks:** any unmodeled service or feature, charge lag, credits exhausted,
retained resources after inactivity, snapshots/logs/registry, DNS, bandwidth or
automatic plan-upgrade trigger. Exclude all unapproved features and keep the
resource inventory minimal.

**Rollback:** use the prewritten shutdown/export runbook; stop writes/job
dispatch first, export/verify data, preserve accepted plans, disable frontend
cloud config and remove only reviewed resources before Free Plan closure. Never
upgrade to preserve access.

## 7. Exact next milestone and decision

The provider-independent portions of Milestones 1, 3, 4 and 5 are implemented.
Milestone 2 has provider-injected DynamoDB/S3 adapter code and deterministic
fake-client tests, but no real AWS verification. Phase 18.7 adds explicit
runtime composition and AWS-shaped API/worker entry points. Those entry points
remain fail-closed until trusted bootstrap supplies a real credential verifier,
an execution starter, validated configuration, and a fully constructed runtime.
No Cognito JWT verifier, cloud execution starter, IAM policy, or deployment is
implemented. The next coding milestone is **Phase 18.8 — integration hardening
and pre-deployment checks**; live AWS integration remains blocked until the
account/Region/cost gate is privately verified and separately authorized.

### Phase 18.7 runtime composition status

`solver/aws_runtime.py` explicitly composes the AWS repository/snapshot
adapters, `TrustedIdentityBoundary`, `CloudApplicationService`,
`CloudHttpApplication`, and `DurableWorkflowEngine`. Separate
`handlers/aws_api.py` and `handlers/aws_worker.py` entry points are tested with
fake AWS-shaped clients and local repositories. The API accepts only HTTP API
payload format `2.0`; the worker accepts only opaque `jobId` and `generation`.
Both use a process-level runtime installed by trusted bootstrap code and return
safe unconfigured responses until installation. Local APIs/server startup are
unchanged.

There is still no concrete Cognito/JWKS credential verifier. The existing
`CredentialVerifier` protocol is the injection boundary; a future verifier must
validate JWT signature, configured issuer, audience/client ID, expiry and
`token_use` before returning claims. API Gateway claims and arbitrary headers
are not substituted for this verifier. A real verifier and the Step Functions
execution starter require account-specific configuration and separately
reviewed dependencies/permissions. The worker can only be secured against
direct invocation by a narrowly scoped Lambda resource policy; no such policy
exists yet. Runtime wrappers only refuse to start when less than one second
remains and cannot replace Lambda timeout configuration or job-lease recovery.
Do not create a Cognito pool, API Gateway, Lambda or any other resource. Keep
local mode unchanged. Before AWS-specific auth tests,
the account owner must privately verify: Free Plan status and remaining credit
expiry; Mumbai project Region (India may map to Sydney for the new Free
experience); Cognito/API Gateway feature eligibility; and that the account has
not enabled advanced features or an auto-upgrade-triggering arrangement.

**Decision: NEEDS ACCOUNT VERIFICATION.** Provider-independent implementation
can begin without upgrading. Actual cloud service integration and any deployment
cannot start until account/Region/feature and cost gates pass. If a required
service is unavailable on Free Plan, keep the Free Plan and stop; do not use a
paid-only substitute. S3 + CloudFront is the static-hosting alternative to
Amplify only if that exact combination is verified eligible.

## 8. Official references

Checked 2026-12-20 UTC; recheck privately before implementation/deployment gates.

- [AWS Free/Paid account plan behavior](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html): eligible service access, credits, plan exhaustion/expiry, account closure, retained-data period and upgrade triggers.
- [Supported services for the new AWS experience](https://docs.aws.amazon.com/accounts/latest/reference/supported-services-sign-up-new.html): Free Plan service-family list and unsupported features.
- [AWS Regions for projects](https://docs.aws.amazon.com/accounts/latest/reference/project-regions.html): project Region mapping; India is listed under Sydney for the new experience.
- [AWS Free Tier terms](https://aws.amazon.com/free/terms/) and [Free Tier FAQs](https://aws.amazon.com/free/free-tier-faqs/).
- [DynamoDB transactions and limits](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html).
- [AWS Lambda container images](https://docs.aws.amazon.com/lambda/latest/dg/images-create.html) and [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html).
- [AWS Pricing Calculator assumptions](https://aws.amazon.com/calculator/calculator-assumptions/); estimates are not a hard cap or account-specific eligibility check.

The public service and region documents are not private account verification.
They do not prove that this account can deploy the proposed features in Mumbai,
that the reported credits are present/eligible, or that the calculated usage
will remain inside them.
