# Solver worker packaging and local verification

**Status:** The provider-independent worker entry point and local Linux ARM64
container path are implemented and tested. AWS repository wiring, Lambda
deployment, Step Functions, Cognito and cloud dispatch are not implemented or
verified. This document records local container evidence; it is not a claim of
AWS Lambda compatibility.

## Worker invocation boundary

The worker accepts an opaque `jobId` and positive integer `generation` only:

```json
{"jobId":"job_…","generation":1}
```

Guest records, event problems, repair deltas, owner IDs and snapshot content are
rejected as invocation fields. `solver/handlers/worker.py` delegates to an
injected `WorkerRunner`; its standard two-argument `lambda_handler` fails closed
with `worker_runtime_unconfigured` until a trusted runtime configures a runner.
No credential verifier, cloud repository or AWS client is supplied by this
package. The injected `DurableWorkflowEngine` checks the generation, acquires a
repository-issued fenced worker lease, loads the immutable owner/event/job input
and source revision, invokes the existing `application.handle_request`, and
independently verifies a feasible candidate before conditionally publishing it.
Repair jobs use the stored immutable repair input and base plan. Stale claims,
revision changes and expired leases cannot publish. Solver infeasibility,
UNKNOWN, solver errors, workflow failures and infrastructure failures remain
separate outcomes. Worker interruption leaves the leased job for bounded
recovery; the entry point does not blindly retry a committed result.

The engine emits allowlisted structured workflow events containing job ID,
generation, status, attempt, epoch and safe error code only. It does not log
guest data, problem payloads, snapshot contents, lease tokens or raw exception
text.

## Build and run locally

From the repository root:

```sh
./scripts/build_solver.sh
bash scripts/smoke_test_solver.sh
bash scripts/smoke_test_worker.sh
```

The build uses the pinned Python 3.12 ARM64 Lambda base image and
`solver/requirements.lock`, disables OCI provenance, and checks the built
image's architecture, Python runtime and OR-Tools import. The existing default
container command remains the API handler for local packaging regression. The
worker smoke script starts that same image with an explicit Python command and
temporary filesystem-backed SQLite/snapshot storage; it invokes the worker
handler using IDs only. This local bootstrap is a test harness, not the future
Lambda runtime/repository factory.

## Verified local results

Environment: MacBook Air M1, Docker Desktop Engine 29.10.2, Buildx 0.39.0,
container `linux/arm64`, Python 3.12.16, OR-Tools 9.15.6755. The local build
completed successfully. Docker reports an uncompressed image size of
1,116,570,018 bytes (1,064 MiB); this is not the compressed registry transfer
size.

The expanded worker smoke ran the actual 400-guest fixture (400 guests, 118
households, 45 tables) inside the ARM64 container. It returned `SUCCEEDED`, and
the independent verifier reported zero violations. Worker duration was
20,009.3 ms; total harness process duration was 20,016.5 ms; peak process RSS
was 229,036,032 bytes (about 218.3 MiB). RSS is a process high-water mark, not
a container/cgroup peak. The existing solver container smoke also passed: its
400-guest solve was feasible with zero verifier violations, handler duration
about 19.8 seconds and measured process RSS about 191 MiB. Its small solve,
repair, infeasibility diagnosis, malformed/missing request and simulated
UNKNOWN/runtime-error cases passed. The simulated UNKNOWN and runtime-error
cases are not actual timeout or process-crash tests.

These measurements were made in local Docker on ARM64. They do not measure
Lambda cold starts, Lambda memory accounting, throttling, signal delivery,
temporary storage limits, concurrency or service integration.

## Initial Lambda sizing recommendation

For a future controlled Lambda test, start with 3,008 MiB memory and a 120
second function timeout, with reserved concurrency of 1 until measured load and
cost review. This provides substantial headroom over the approximately 190 MiB
local process RSS and approximately 20.3 second worker duration, including
startup, verification and environment variance. The values are a conservative
test starting point, not measured or validated Lambda settings. The workflow's
immutable 600 second job deadline and bounded worker lease/heartbeat contract
still apply; Lambda timeout must be shorter than the overall job deadline, and
the runtime must stop or safely yield before it can publish outside its lease.
Do not enable provisioned concurrency or a paid fallback without separate
authorization.

## Remaining deployment checks

Before any deployment, implement and review a trusted runtime factory that
provides the durable repository, snapshot/object store, identity and event
configuration. Then test the exact Lambda base image and handler bootstrap in
the authorized account and Region. Verify ECR/Lambda eligibility and cost,
cold-start and peak memory behavior, timeout and termination handling,
`/tmp` sizing, IAM permissions, logging retention, concurrency, retry/recovery,
and end-to-end verification. Local SQLite and filesystem tests do not prove
DynamoDB conditional transactions, S3 behavior, Step Functions execution
semantics or Lambda performance.

See [the async workflow contract](ASYNC_SOLVER_WORKFLOW.md) and [the cloud
implementation plan](CLOUD_IMPLEMENTATION_PLAN.md) for the target workflow and
implementation gates.
