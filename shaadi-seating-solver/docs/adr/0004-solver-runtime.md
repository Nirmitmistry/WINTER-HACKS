# ADR 0004: Python solver runtime and deployment package

- **Status:** Accepted target design; target build/runtime validation still required; deployment blocked by account/Region and cost checks.
- **Date:** 2026-12-18

## Context

The solver uses OR-Tools native binaries and is intentionally independent of AWS.
It must support a roughly 400-guest problem, hard constraint verification, and
repair. A successful local solve does not prove Linux ARM64 image compatibility,
cloud memory needs or cold-start performance.

## Decision

Reuse the Python 3.12 solver in an ARM64 AWS Lambda container image stored in ECR. This is an approved target, not evidence of successful AWS runtime or zero-cost operation.
Keep AWS event translation in thin handlers. Use a solver task and a separate
independent-verifier task. Start performance tests at the repository's proposed
3,008 MB/two-worker point, but do not freeze this setting until image and cloud
benchmarks validate it.

## Alternatives

- ZIP package/layers: consider only after a built dependency closure fits Lambda
  package limits and imports successfully in the target runtime.
- x86_64 container: valid alternative if ARM64 OR-Tools wheel, speed or cost testing
  favors it. Compare both before finalizing architecture.
- EC2/ECS worker: revisit if Lambda cold-start, execution duration or CPU
  requirements cannot meet the approved SLO.
- Heuristic fallback: not introduced by this decision; no fallback may silently
  change the solver's guarantees or hard constraints.

## Consequences

- Build with the Lambda-compatible Python 3.12 base image for `linux/arm64` and
  pinned runtime dependencies.
- Benchmark cold start, peak memory, duration and verifier result using the same
  image that is deployed.
- ECR image scan, digest pinning, staged rollout and rollback are required. Private ECR storage beyond any eligible temporary allowance is chargeable; estimate image size/retention and obtain approval before publishing.
- The current deployment documentation reports that AWS image/runtime validation
  has not completed; no production-readiness claim is made.

## Remaining implementation decisions

- Validate ARM64 native OR-Tools imports and performance in the target AWS runtime; compare x86_64 only if evidence requires it.
- Set the target SLO after measuring the 20-second CP-SAT budget plus startup, validation and verification.

See [Lambda Python container images](https://docs.aws.amazon.com/lambda/latest/dg/python-image.html)
and [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html).
