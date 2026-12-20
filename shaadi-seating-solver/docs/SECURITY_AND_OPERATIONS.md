# Security and operations proposal

**Status: approved target security requirements; not implemented or deployed. Available credits are authorized only for eligible Free Plan project usage; out-of-pocket spend is ₹0. Guest names, ages,
household relations, accessibility needs, table assignments and family rules are
personal/sensitive event data. Treat the entire event snapshot and solver result
as confidential.

The service's `service_error_payload` is the public error boundary: serialize only
its stable code, fixed safe message and validation issue codes. For operational
logs, use `safe_service_log_fields` plus an opaque request/job identifier and
counts. Do not log exception messages, `logger.exception` tracebacks, chained
causes, SQL statements, request/response bodies, or guest/event snapshots. The
service suppresses raw causes in displayed exception tracebacks and retains only
the internal exception class name as a diagnostic category; do not add the raw
cause back to client responses or logs. These helpers are implemented. The
provider-independent HTTP handler maps safe service errors but does not add
operational logging or production logging configuration.

## Authentication and authorization

The provider-independent service boundary is implemented in
`solver/identity.py`: a `CredentialVerifier` protocol and
`TrustedIdentityBoundary` convert an untrusted credential into a
`VerifiedPrincipal`. The boundary itself does not parse or verify JWTs; the
injected verifier must establish signature, issuer, audience, expiry, and token
purpose/permission validity. `CloudApplicationService` requires that principal
and derives the event owner from its subject. The provider-independent
`CloudHttpApplication` extracts the bearer credential and invokes the injected
boundary. No verifier implementation or Cognito/API Gateway integration exists,
so no live cloud request is authenticated by this repository today. A deployed
transport must pass only
identity evidence from a trusted authentication component, never claims or
owner IDs from request JSON, query parameters, or ordinary headers.

Local development remains explicitly separate: the local HTTP bridge calls the
solver/local SQLite path and does not construct a cloud principal or require
cloud credentials. Do not treat local requests as authenticated cloud calls.

The cloud-independent application service in `solver/service.py` is implemented:
it requires an injected `VerifiedPrincipal` before repository access and performs
owner-scoped reads and writes through repository interfaces. The identity is only
trusted when supplied by an outer verified-authentication boundary. The service
does not verify JWTs, inspect HTTP headers, or accept an owner from request data.
The local development HTTP/SQLite adapter does not use this service and remains
unauthenticated for local use. The separate cloud HTTP handler is not deployed.

The cloud HTTP handler emits CORS headers only for exact origins supplied by
deployment configuration. It does not use wildcard origins or credentialed
cookies. Preflight permits only JSON, authorization, revision and idempotency
headers; deployment must configure the frontend origin allowlist.

- Cognito User Pool authenticates planners. Use short-lived access tokens with
  TLS-only API access; use the API Gateway HTTP API JWT authorizer to check token
  issuer, audience, expiry and configured scopes.
- API Lambda derives caller identity from the verified JWT `sub`. A JWT proves who
  called; it does not prove ownership of a requested `eventId`.
- Authorize each event, revision, job, plan, repair and S3 export lookup against
  the event head's `ownerSub` on the server. Derive actor only from verified JWT
  `sub`; never authorize from request body, URL owner ID or client state. Resolve
  job/plan ownership through the parent event before returning data.
- Production event/plan/repair repositories remain unimplemented. Their methods
  must use owner-scoped keys or conditional expressions and hide unauthorized
  resources as the same `404` as missing resources. `JobRepository` must provide
  atomic idempotency reservation with the event revision and repair base-plan
  conditions; the checked-in in-memory test double is not durable storage or proof
  of cloud concurrency behavior.
- In API v1, update event content only through the revision-guarded complete-problem
  `PUT /v1/events/{eventId}`. Individual guest, household, table and rule routes
  are deferred. Validate the whole candidate and its references before atomically
  publishing a revision; a stale `If-Match` must not overwrite newer data.
- Approved v1 policy is one owner per event. Collaboration, invitations, shared
  ownership and real-time subscriptions are deferred. A future model needs explicit
  roles, expiring invitations, revocation, ownership-transfer rules, audit
  attribution and authorization tests before enabling it.
- Protect account recovery, require verified email, rate-limit sign-in and API
  attempts, and define a support process for account loss. MFA policy requires a
  product decision.

See [API Gateway JWT authorizers](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html)
and [Cognito access to API Gateway](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-accessing-resources-api-gateway-and-lambda.html).

For cloud mode, the React client is implemented to obtain a Cognito User Pool
access token through Amplify Auth and send it as a bearer token. Amplify session
retrieval performs supported token refresh; after a `401`, the client forces at
most one refresh and retries the original request once. If refresh fails or the
retry also returns `401`, it clears authenticated in-memory state and requires
sign-in. The provider-independent cloud HTTP handler exists, but no cloud API
server or API Gateway authorizer is deployed, so JWT verification and owner
authorization have not been exercised against live cloud infrastructure.
When deployed, API Gateway must validate the JWT and the backend must use only
the verified `sub` claim for ownership. Handle `401` as missing/invalid/expired authentication,
`403` only for a non-resource permission, hidden cross-owner resources as the
same `404` as nonexistent resources, and `429` with the documented `Retry-After`
delay. See [CLOUD_API_CONTRACT.md](CLOUD_API_CONTRACT.md), which is canonical for
these transport rules.

`VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_USER_POOL_CLIENT_ID`, and
`VITE_AWS_REGION` are required only for explicit cloud mode. They are public
configuration identifiers, not credentials; never put passwords, client
secrets, or access/refresh tokens in Vite variables. The pool ID determines its
Region in Amplify's Cognito configuration, and the explicit Region setting is
checked against that pool ID. No real pool is configured in the repository.

Local development remains a separate, unauthenticated loopback-only Python
bridge and SQLite mode. It does not use Cognito, AWS credentials or cloud
resources. Local mode remains the default and does not load or configure the
Amplify Auth module. Cloud mode fails closed if its API URL or Cognito settings
are missing, and cloud errors never fall back to local routes. This frontend
integration does not implement Cognito resources, cloud JWT verification, or a
deployed cloud API. See [PRODUCTION_ARCHITECTURE.md](PRODUCTION_ARCHITECTURE.md).

## IAM and service boundaries

Use separate execution roles for API, worker, dispatcher, verifier/finalizer and
deployment. These are proposed roles, not created or tested. The API role only
serves authenticated application operations and atomically writes job/outbox
records; it does not start workflows or invoke solver functions. A future
dispatcher role may start only the exact approved state machine. The state
machine execution role may invoke only named worker/verifier/finalizer
functions. The solver should not have Cognito administration or broad event
enumeration permissions. Avoid wildcard actions and resources; use IAM
conditions for event partition keys where practical, and keep application
ownership checks regardless.

Phase 18.6–18.7 code issues DynamoDB `GetItem`, `Query` and `TransactWriteItems`
requests, plus S3 `PutObject`, `GetObject` and bounded `ListBucket` requests for
orphan-candidate reporting. DynamoDB transaction IAM authorization is based on
the underlying item actions: `GetItem`, `PutItem`, and `ConditionCheckItem` for
this adapter's current transaction write set. The exact authorization mapping
is described in the [DynamoDB transaction IAM guide](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html).

Future role split (proposed only; no policy is created or tested):

| Runtime role | Minimum actions for current code | Resource scope |
|---|---|---|
| API Lambda execution role | `dynamodb:GetItem`, `dynamodb:Query`, `dynamodb:PutItem`, `dynamodb:ConditionCheckItem`; `s3:GetObject`, `s3:PutObject` | One exact table and its owner-list/event-query index ARNs; object ARNs under the one configured environment snapshot prefix |
| Worker Lambda execution role | `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:ConditionCheckItem`; `s3:GetObject`, `s3:PutObject` | One exact table; same environment snapshot prefix |
| Separate cleanup/recovery role, if later added | Only the exact scan/recovery actions required by its implementation; `s3:ListBucket` with a managed-prefix condition; deletion only after a separately reviewed feature exists | Exact table/index and bucket/prefix; no broad account resources |

Do not grant either API or worker role `s3:DeleteObject`, `s3:ListAllMyBuckets`,
Cognito administration, or broad table access. Any Step Functions execution role
is separate and may invoke only named functions. The worker Lambda resource-based
policy must allow invocation only from the exact approved Step Functions state
machine ARN; do not attach a public function URL or API route. API Gateway's
resource-based invoke permission must likewise be scoped to the exact API/stage
and route. AWS documents that service invocation requires a Lambda resource-based
permission for `lambda:InvokeFunction` ([Lambda permissions](https://docs.aws.amazon.com/lambda/latest/dg/concepts-basics.html#permissions)).

`AWS_REGION`, `SEATING_DDB_TABLE`, `SEATING_SNAPSHOT_BUCKET`, and optional
`SEATING_SNAPSHOT_PREFIX` are configuration only, never credential inputs. The
factory lazily uses the standard AWS credential-provider chain when explicitly
called. Phase 18.7 adds provider-specific composition and fail-closed Lambda
entrypoint modules, but not Cognito verification, any IAM policy, account
bootstrap, deployment, or live invocation test.

The S3 adapter requests server-side encryption `AES256` and conditional create
(`If-None-Match: *`) and validates read-back SHA-256 and length. AWS bucket
configuration must separately enforce Block Public Access, disabled ACLs,
service-managed encryption, retention/versioning choices and ownership policy.
The current code does not set lifecycle, versioning, bucket policy, KMS, or
object deletion. It reports bounded orphan candidates only; cleanup is a
separate reviewed operation after an authoritative reference scan.

For workflow failure recovery, the worker repository must reject heartbeat
updates once the matching terminal execution failure is recorded. Preserve the
original worker token and expiry only as a bounded verified-result publication
window; allow publication only with that token before expiry, then clear/fence it
atomically during recovery. Publication must also be before the absolute job
deadline. Phase 18.6 implements the conditional transitions in injected
DynamoDB-adapter code and tests their request construction with a local fake;
these are not deployed or verified cloud controls.

The API and worker Lambda wrappers refuse to begin work if the Lambda context
reports less than one second remaining. This is only an entry guard: Lambda's
configured hard timeout can still interrupt an in-progress operation. Configure
timeouts and reserved concurrency at deployment, then verify that worker
timeouts leave enough lease/deadline recovery margin. No Lambda timeout or
resource policy is currently configured.

The provider-independent workflow policy sets a 60-second maximum worker lease,
a 30-second maximum dispatcher lease, and an immutable 10-minute job deadline
from creation. These values are initial operational defaults, not measured AWS
limits. A short lease alone is not a total runtime bound because repeated
heartbeats can renew it; the persisted deadline must be preserved across retries.
Heartbeat and result-publication transactions require the job deadline to remain
in the future. A deadline recovery transaction must atomically mark an overdue
nonterminal job `FAILED`, fence its worker/dispatcher tokens, close pending or
claimed outbox work, and preserve an existing workflow-failure code. A scheduled
recovery scan/index is proposed, not implemented. The deadline is a correctness
and cost-control bound, not a substitute for AWS billing controls.

Lease ownership is fenced with separate monotonic worker and dispatcher epochs.
The trusted repository must generate cryptographically secure opaque tokens
independently of caller-controlled fields. It binds each token to a unique
authenticated claim request ID and owner/event/job/lease-type/generation scope,
then atomically increments the matching epoch and stores the lease and claim
record. Only an exact authenticated retry may retrieve its token while the lease
is active; another request cannot retrieve it, and expired requests cannot
restore it. Never reuse request IDs across scopes or attempts, and never reset
epochs across retries or generations. Every worker or dispatcher mutation must
condition on both current token and epoch, plus current state and expiry, in the
same repository transaction. A stale token/epoch pair must make no changes.
Deadline recovery must compare the current epochs and any active token/expiry
pairs while closing outbox work; a trusted finalizer for an already-confirmed
execution checks its exact execution identity and confirmed epoch. These are
provider-independent requirements implemented by the adapter code, not deployed
AWS controls. The adapter calls Python's cryptographically secure token issuer
inside the repository process; fake tests do not prove an AWS deployment's
runtime entropy source. The local transition test issuer is deterministic and is
not a cryptographic token implementation. Do not log request IDs, lease tokens,
or guest data.

GitHub Actions should assume a short-lived deployment role through OIDC restricted
to the expected repository and branch/environment. Do not store AWS access keys in
GitHub secrets. Separate preview and production deployment roles. Protect the
production environment with review and restrict who can approve deployment.

## Encryption and data handling

- Require HTTPS/TLS for browser-to-API and service calls. Use DynamoDB service-
  managed encryption at rest. Do not add a separately chargeable customer-managed
  KMS key under the ₹0 approval without explicit cost review and approval.
- If S3 is used, block public access, disable ACLs, use service-managed encryption,
  restrict access to required roles, and issue short-lived pre-signed URLs only
  after ownership checks. Review any potentially paid feature first.
- Immutable cloud job-input records may contain late guest names, accessibility
  needs and repair deltas. Keep them in the event partition (or a private,
  service-managed-encrypted object referenced from it), authorize reads through
  the event owner and matching job, and pass only opaque input IDs to Step
  Functions. Do not put the input payload in execution state, logs, errors or
  metrics. Retain the input with its job/event according to the approved retention
  schedule, and purge it with that job when event deletion/retention policy allows;
  backup expiry must be included. Retention periods are still undecided.
- Keep credentials in IAM roles, not source files or frontend build variables.
  Keep non-secret environment configuration separate from secrets; rotate any
  unavoidable external credentials with a managed secret store.
- Do not include guest records in Step Functions input, Lambda environment
  variables, execution names, exception text, API Gateway body logs, alarms or
  metric dimensions.

## Logging and monitoring

Log structured operational metadata only: request/job/plan opaque IDs, event
revision, action, status, solver/verification duration, counts and sanitized error
codes. Workflow execution failures use only the fixed codes
`WORKFLOW_EXECUTION_FAILED`, `WORKFLOW_EXECUTION_TIMED_OUT`, and
`WORKFLOW_EXECUTION_ABORTED`; never log Step Functions error names, causes,
provider response bodies or raw exception strings. Do not log guest names, age, need/accessibility flags, household names,
rules, raw payloads or full solver explanations. Avoid raw stack/error strings if
they may contain input. Keep trace attributes redacted too.

Configure explicit CloudWatch log retention and restricted log-reader roles.
CloudWatch ingestion, retention and optional features can incur charges; estimate
and approve costs before enabling production logging. API Gateway access logs should include route, status,
the API Gateway-generated request ID and latency, not a lease claim request ID,
request/response body or authorization header. Use
CloudTrail for AWS control-plane activity; it is not a substitute for application
event audit records.

Recommended metrics and alarms:

| Signal | Alarm/response |
|---|---|
| Queued/running jobs older than the approved SLO | Investigate stuck workflow; reconcile job and execution state |
| Solver error/timeout/UNKNOWN rate | Check memory, workers, time budget, runtime/image health |
| Independent verifier rejection | High-severity correctness alarm; halt plan publication pending investigation |
| Stale revision completion/conflict rate | Check concurrent editing and UI conflict UX |
| Step Functions failed/timed-out execution rate | Inspect sanitized execution metadata and task failure codes |
| API 5xx/throttling/authorization denial changes | Check deployment, capacity, abuse and auth configuration |
| DynamoDB throttling, system errors or item-size rejection | Adjust capacity/model; never drop validation |
| KMS, S3, ECR image pull failures | Check key policy, object policy and image availability |

Set alarms after measuring baseline and agree on notification ownership and
on-call expectations.

## Backup, recovery and retention

DynamoDB point-in-time recovery (PITR) is a paid feature and is not authorized
under the current ₹0 budget unless current account terms explicitly include it
and the user approves after cost review. Select recovery retention with the data
owner; this is not a product retention decision. Test restoring into a
separate table and verifying event revisions, plans, and accepted pointers.
Version S3 snapshots and exports if used; lifecycle and delete rules must respect
revision/plan references. The initial ₹0 architecture uses service-managed
encryption and does not include a customer-managed KMS key. If one is introduced
in the future after separate explicit cost approval, keep its deletion pending
and protected by change review. See [DynamoDB PITR](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/PointInTimeRecovery_Howitworks.html).

Define separately:

- Maximum lifetime for active event data.
- How long cancelled/completed events and repair history remain available.
- User export and deletion request behavior, including backups and S3 objects.
- Legal hold, incident response and support access rules.
- Whether deletion is immediate or follows a grace period and backup expiry.

Do not choose retention by copying a DynamoDB TTL value; TTL deletion is not an
immediate erasure guarantee. Access removal and data erasure are separate
operations.

## Incident and recovery procedures

Document runbooks before launch for: invalid/compromised user account, accidental
event deletion, job stuck or duplicate, verifier disagreement, stale plan approval,
data export/deletion request, KMS key access loss, and region/service outage.
Recovery procedures must preserve the last accepted verified plan and must not
replay an old repair proposal into a newer event revision.

## Mandatory pre-deployment checklist

- [ ] Verify AWS account eligibility and account plan; do not assume new-customer credits.
- [ ] Verify each required service and feature in proposed `ap-south-1` for the actual account plan; resolve India Free account/Sydney mapping.
- [ ] Estimate costs for the 400-guest workload, solver image, DynamoDB writes, polling, logs, backups and retention.
- [ ] Configure billing alerts and budget controls, understanding alerts are not a real-time hard spend cap.
- [ ] Obtain explicit approval before creating resources or enabling features that may incur charges or require a paid/advanced account plan.

## Required pre-production checks

1. Threat model the API, ownership checks, sharing model, S3 links and export flow.
2. Test authorization bypass attempts against every event/job/plan route.
3. Scan dependencies and container image; pin and update them through review.
4. Test log output using synthetic guests and confirm no guest-sensitive fields
   appear in API, Lambda, Step Functions or tracing logs.
5. Run restore and deletion drills with synthetic data.
6. Load test simultaneous requests, revision conflicts, job retries and solver
   concurrency; set Lambda reserved concurrency to protect cost and downstream
   capacity.
7. Review IAM policies and KMS key policy before production deployment.
