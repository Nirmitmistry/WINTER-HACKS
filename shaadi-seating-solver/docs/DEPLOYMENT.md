# Deployment status

This document is a concise index to the current local verification and proposed
cloud deployment work. **No AWS resources have been created and no AWS deployment
has been tested.** A local Linux ARM64 container pass does not prove Lambda
runtime compatibility or satisfy the project's ₹0 budget.

## Verified locally

- The React/Vite application has local and cloud API adapters. Local mode is the
  default and uses the Python HTTP bridge and SQLite. Cloud mode and Cognito
  initialization are client-side integrations only; there is no configured
  Cognito pool or cloud API server.
- A Python 3.12 ARM64 Lambda base image is built with pinned OR-Tools dependencies.
  The local Docker smoke suite imports the handler and CP-SAT, solves the 400
  guest fixture, checks repair/infeasibility/error mappings, and independently
  verifies assignments. The documented image is 1,116,064,532 bytes uncompressed;
  the 400-guest handler run was 19,774.1 ms with 202.1 MiB process RSS.
- These results were measured on local Docker Desktop for Linux ARM64, not in
  Lambda. See [Docker verification](DOCKER_VERIFICATION.md).

## Not implemented or verified in AWS

- No authenticated cloud API routes or durable repository are deployed or live.
  Provider-independent ownership checks and safe HTTP errors are implemented;
  the AWS-shaped handlers are fake/local tested. JWT verification remains an
  injected boundary without a production Cognito/JWKS implementation.
- DynamoDB/S3 adapters now exist as provider-injected code with deterministic
  fake-client tests. No AWS call, table/index/bucket creation, real transaction,
  or cloud persistence integration has been tested. Cloud dispatch, deadline
  scheduling and deployed job-result publication remain unimplemented.
- Phase 18.7 adds `aws_runtime.py` composition plus separate API Gateway HTTP
  API v2 and IDs-only worker Lambda entry points. Runtime construction requires
  explicit storage configuration, an injected credential verifier, and an
  injected execution starter. The entry points return a safe unconfigured
  response until trusted bootstrap installs a complete runtime. They apply the
  existing 1 MiB request limit and refuse to start when Lambda reports less
  than one second remaining; Lambda's configured hard timeout and recovery
  behavior still require deployment-level verification.
- No Cognito/JWKS verifier or Step Functions starter is implemented. API and
  worker handlers are mock-tested with local dependencies, not live AWS. The
  worker must not be publicly routable; its Lambda resource policy must restrict
  invocation to the exact approved workflow service/state machine before use.
- Step Functions, cloud worker/verifier/failure-finalizer resources, IAM, ECR
  repository, Amplify Hosting deployment, monitoring, and backups.
- Actual account-plan eligibility, Free Plan credits, feature access, Mumbai
  quotas/prices, cold starts, Lambda performance, concurrency, or end-to-end
  cloud behavior.

The provider-independent workflow/service contracts are implemented by the
separate local SQLite repository and by new DynamoDB/S3 adapter modules. Local
fake-client tests exercise request construction and selected adapter behavior;
they are not evidence of real DynamoDB atomicity, S3 policy, or AWS runtime
compatibility. The normal Python development server still uses the local
SQLite adapter and never selects the cloud adapter.

The explicit composition module is `solver/aws_runtime.py`; it does not read
environment variables or create clients during import. `create_aws_runtime_from_environment`
validates only the required non-secret names and then delegates to the existing
standard-credential-chain factory. Trusted bootstrap code must call
`configure_lambda_runtime` with the complete composition. Missing bootstrap,
credentials, verifier, or execution starter fails closed; there is no SQLite
fallback. API events must use HTTP API payload format `2.0`; the adapter carries
`rawQueryString` into the shared route parser. The worker accepts only
`jobId` and `generation`, and durable inputs are loaded by the fenced workflow
engine. The handlers are not deployment-ready without the account-specific
JWT verifier, invocation policies, timeout settings, and workflow integration.

## Required review before any AWS work

Read [deployment readiness](DEPLOYMENT_READINESS_REPORT.md), [cost estimate](AWS_COST_ESTIMATE.md), and [deployment plan](DEPLOYMENT_PLAN.md). The proposed initial region is Mumbai (`ap-south-1`) but is not confirmed for this account or all required features. The user authorizes available credits only for eligible Free Plan usage; out-of-pocket spend is ₹0. Private account/feature verification and approval of the exact resource list remain mandatory. No Paid Plan upgrade or paid-only feature is authorized.

To reproduce the existing local image check, with Docker Desktop running:

```bash
./scripts/build_solver.sh
./scripts/smoke_test_solver.sh
```

No command in this document deploys infrastructure.
