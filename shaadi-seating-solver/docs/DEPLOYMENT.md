# Solver Deployment Assessment

This document separates the Python code that exists from a recommended AWS execution design. It does not deploy resources or claim that the proposed design has passed an AWS packaging or runtime smoke test.

## Current implementation

Implemented today:

- Pure Python solver core in `solver/seating/`, including parsing/validation, hall physics, CP-SAT optimization, independent verification, repair, explanation, and diagnosis.
- OR-Tools is pinned as `ortools==9.15.6755`; `solver/requirements.lock` pins its runtime dependency closure for Python 3.12 on Linux ARM64.
- Local pytest, Ruff, and strict mypy commands through `make check`.
- A Lambda Python 3.12 ARM64 `Dockerfile`, a reproducible image build script, and a fixture smoke-test script are present.

Not implemented today:

- A thin API Gateway proxy compatible entry point exists at `solver/handlers/api.py`; it uses only the Python standard library.
- The image build and smoke-test scripts have not completed successfully in this environment because Docker/Buildx is unavailable. No image artifact or image-size measurement is available.
- No Amplify `backend.ts`, data schema, function resources, IAM policy, or Step Functions definition. `amplify/README.md` documents an intended layout only.
- No React app implementation in `src/`; `src/README.md` describes the intended layout.
- No deployed AWS compatibility test for the OR-Tools wheel, native libraries, cold start, memory, or solve duration.

The AWS architecture in [ARCHITECTURE.md](ARCHITECTURE.md) and [WORKFLOWS.md](WORKFLOWS.md) is therefore a design target, not an existing deployable system. In particular, the docs describe Lambda functions, state machines, API behavior, and a 120-second Lambda setting that have not been provisioned here.

## AWS compatibility assessment

### Compute and timing

CP-SAT is CPU-intensive and the default problem option gives a 20-second time budget per solve. Repair currently uses a shorter bounded budget for repair tiers. AWS Lambda supports up to 10,240 MB memory, allocates CPU in proportion to configured memory, and provides approximately one vCPU at 1,769 MB. Its current maximum function timeout is 1,800 seconds. A synchronous Lambda invocation accepts and returns up to 6 MB each. These service ceilings are not performance guarantees; actual 400-guest latency, memory, and concurrency remain unmeasured in Lambda. See the [Lambda quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html) and [Lambda memory configuration](https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html).

`Options.workers` should be benchmarked together with Lambda memory/CPU. Do not assume that two CP-SAT workers are faster or available on a small memory setting. Record wall time, peak memory, cold-start duration, status, and verifier result in an AWS smoke run. Keep CP-SAT’s `timeLimitSec` below the Lambda timeout with room for import/startup, normalization, verification, and serialization. A timeout/unknown solver result must remain `error`; it must not become infeasible.

### Packaging and native dependencies

OR-Tools includes native code, so deployment must use a compatible Python 3.12 Lambda runtime, Linux ABI, and target architecture. Build the package inside a Lambda-compatible environment and verify it can import `ortools.sat.python.cp_model` in the actual runtime. The dependency is pinned, but the repository does not yet build or size an artifact.

Lambda ZIP packages are limited to 50 MB for direct upload (larger uploads use S3) and 250 MB uncompressed including layers. Lambda container images support up to 10 GB uncompressed. Given OR-Tools native dependencies and the missing package measurement, a Lambda container image is the lower-risk initial packaging candidate; a ZIP/layer bundle remains possible only if a real built artifact fits and imports cleanly. This is a recommendation, not a measured blocker. See [Lambda deployment package quotas](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html) and [Python container image deployment](https://docs.aws.amazon.com/lambda/latest/dg/python-image.html).

The image uses the immutable AWS Lambda Python 3.12 ARM64 base-image tag `public.ecr.aws/lambda/python:3.12.2026.12.15.17-arm64`. Buildx targets `linux/arm64` and disables provenance metadata as required by AWS for Lambda container images. Runtime dependency versions are pinned in `solver/requirements.lock`; development dependencies are excluded from the image. The lock contains the OR-Tools dependency closure, including NumPy, pandas, protobuf, dateutil, and tzdata.

From the repository root, with Docker and Buildx installed:

```bash
./scripts/build_solver.sh
./scripts/smoke_test_solver.sh
```

The build script loads the image locally as `shaadi-seating-solver:py312-arm64` and reports its uncompressed image size. The smoke script runs inside the built Lambda base image, imports the handler and CP-SAT, invokes the handler with the 400-guest fixture, independently verifies the returned assignment, and reports Python/platform, import duration, solve duration, solver time, and peak process RSS where available. Override the image with `SOLVER_IMAGE=...`; override the fixture with `FIXTURE=...`.

For a host-only smoke run (not Linux packaging validation), use:

```bash
cd solver
.venv/bin/python ../scripts/smoke_test_solver.py --fixture ../fixtures/wedding_400.json
```

These commands have **not** completed in the current environment because Docker is not installed. A local macOS Python run is not a substitute for the ARM64 Linux image build and smoke test, and no deployment compatibility claim is made. After the local image smoke passes, still run a deployed Lambda smoke test for AWS cold start, memory, timing, and configuration.

### Synchronous versus asynchronous requests

A direct synchronous call is technically possible for a single solve when measured duration is below the client/API integration deadline and the response remains small. It is a poor default for the product flow: users need a durable job state, repair may invoke multiple solves and diagnostics, API client deadlines are shorter and less predictable than Lambda’s maximum, and a timed-out client would not know whether a plan completed.

Recommended, **proposed** flow:

1. An authenticated application API validates and stores the request and creates a plan/job identifier.
2. It starts an AWS Step Functions **Standard** workflow asynchronously and returns `{planId, status: "RUNNING"}` promptly.
3. The workflow invokes thin Python Lambda tasks for normalization/solve/repair/verification and a persistence task; it stores terminal `READY`/`PROPOSED`, `INFEASIBLE`, or `ERROR` state for the UI to query or subscribe to.
4. The workflow treats proven infeasibility as a successful business outcome and timeouts/technical failures as `ERROR`.

Standard workflows fit variable-duration work better than Express’s five-minute execution ceiling; Standard task/runtime quotas are much longer, although each state input and output remains limited. Step Functions currently limits each task, state, and execution input/output to 256 KiB of UTF-8 data. The measured 400-guest problem plus solution is about 59.2 KiB, so the current fixture fits inline. Retain headroom and pass S3 keys rather than full payloads as data grows or approaches 200 KiB. See [Step Functions service quotas](https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html) and [Step Functions best practices](https://docs.aws.amazon.com/step-functions/latest/dg/sfn-best-practices.html).

The API must be asynchronous at its boundary even if each worker task is a synchronous Lambda invocation. Progress, retries, cancellation, idempotency, ownership checks, and result persistence need explicit contracts before implementation.

## Proposed initial settings to benchmark

The existing architecture document proposes 3,008 MB memory and a 20-second CP-SAT budget. Treat these as initial benchmark settings, not validated production values. Benchmark at least the 400-guest fixture, an infeasible wheelchair/draught case, and a repair case in the selected runtime. Record the configured worker count and architecture with results. Use the lowest memory/worker configuration that meets a documented latency target with margin and always run `verify` before saving an assignment.

## Deployment blockers before frontend integration

1. Build the application adapter and define transport request/result/error envelopes from [API_CONTRACT.md](API_CONTRACT.md), including a JSON serializer for `RepairResult`.
2. Add a reproducible Python 3.12 Lambda package or container image and test native OR-Tools imports in the target architecture.
3. Implement and test the Amplify resources, API authorization, least-privilege IAM, Step Functions workflows, persistence, and terminal status reporting. Do not expose guest names in logs.
4. Run cloud smoke tests for cold starts, 400-guest solve/repair timing, memory, retries, timeout/error reporting, independent verification, and payload sizes.
5. Define frontend-facing status polling/subscription and planner approval for `PROPOSED` repairs before a frontend consumes results.

No AWS resources were created or modified for this assessment.
