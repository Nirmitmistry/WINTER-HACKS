# Linux ARM64 container verification

**Status: local Linux ARM64 build and smoke tests passed on 2026-12-18. This is not an AWS Lambda deployment or a claim of AWS runtime compatibility.**

## Environment and image

- Host: MacBook Air Apple Silicon, macOS 26.5.2, `darwin/arm64`.
- Docker Desktop: 4.103.0; Docker Engine: 29.10.2.
- Buildx: v0.39.0.
- Docker engine: `linux/arm64`.
- Image: `shaadi-seating-solver:py312-arm64`.
- Image ID: `sha256:a17ef286286184ad6497f46c0f6b1010a2ea0e40f60ba7c21957a95af3e90029`.
- Image size: 1,116,064,532 bytes (1,064 MiB, Docker's uncompressed image size).
- Runtime: Python 3.12.16, Linux `aarch64` (`Linux-7.0.14-linuxkit-aarch64-with-glibc2.34`).
- OR-Tools CP-SAT and the Lambda handler imported successfully.

The image uses the pinned dependency set in `solver/requirements.lock`, including
`ortools==9.15.6755`, and the AWS Lambda Python 3.12 ARM64 base image pinned in
`Dockerfile`. Buildx emitted a non-fatal `FromPlatformFlagConstDisallowed` warning
because `FROM --platform=linux/arm64` is fixed in the Dockerfile. The build itself
completed successfully and the image metadata confirmed `linux/arm64`.

## Reproduction commands

From the repository root, with Docker Desktop running:

```bash
./scripts/build_solver.sh
./scripts/smoke_test_solver.sh
```

The smoke script runs `scripts/smoke_test_solver.py` inside the built image. It
bind-mounts the 400-guest fixture, small fixture, infeasible fixture, and the
existing late-RSVP delta fixture read-only. Optional inputs can be changed with
`SOLVER_IMAGE`, `FIXTURE`, `SMALL_FIXTURE`, `INFEASIBLE_FIXTURE`, and
`REPAIR_DELTA`.

## Scenarios executed inside Docker

All requests below went through the API Gateway proxy event shape and the actual
`handlers.api.lambda_handler` from the image. This smoke harness uses existing
fixtures and runtime code; it does not change solver behavior.

| Scenario | Result | Assertion |
|---|---|---|
| 400-guest solve | PASS | 400 guests, 118 households, 45 tables; `feasible`; independent verifier returned zero violations |
| Small fixture solve | PASS | `optimal`; independent verifier returned zero violations |
| Late-RSVP repair | PASS | Existing `late_small_family.json` delta returned `PROPOSED`; all 3 late guest IDs were present, the new household was assigned, and independent verification returned zero violations |
| Proven infeasibility | PASS | `no_accessible_table.json` returned `infeasible` with no assignments and a diagnosis |
| Diagnosis operation | PASS | API returned one nonempty reason and one nonempty planner suggestion; the harness verifies both fields are nonempty lists of nonempty strings and reports counts from this response |
| Malformed JSON | PASS | HTTP 400, `malformed_json` |
| Missing required problem | PASS | HTTP 400, structured `validation_error` |
| Timeout/UNKNOWN status mapping | PASS, simulated | Injected solver `error`/`UNKNOWN` remained `error`; diagnosis returned HTTP 503 `solver_unknown`, not infeasible |
| Unexpected solver exception | PASS, simulated | Injected exception returned sanitized HTTP 500 `solver_runtime_error`; exception text was not exposed |

The UNKNOWN and exception scenarios inject results at the application solver
boundary to test stable API mapping. They do not force an actual CP-SAT time limit
or native solver crash. A real wall-clock timeout is not asserted because CP-SAT's
time-based cutoff is machine/load dependent; making that test reliable would need a
controlled solver test seam or dedicated timeout-capable fixture, not a production
behavior change.

## Measurements from the final container run

- 400-guest handler duration: **19,774.1 ms**.
- CP-SAT reported solve duration: **19,654 ms**.
- Import duration: **466.2 ms**.
- Full smoke process runtime, including all scenarios and diagnosis: **20,254.8 ms**.
- Peak process RSS: **211,968,000 bytes (202.1 MiB)**.
- Container command exit code: **0**.

The earlier Phase 14 local browser measurement was 19.7 seconds for a 400-guest
solve. The current container handler time is in the same range, but hardware,
solver workers, process scope and timing method differ; this is not a controlled
performance comparison or an AWS latency guarantee.

## Checks run on the host

- `make check` — PASS: Ruff clean, strict mypy clean for 12 source files, frontend ESLint clean, **109 backend tests passed**.
- `npm run build` — PASS: TypeScript compilation and Vite production build succeeded.
- `npm test` — PASS: **18 Vitest tests passed**; the Vite proxy integration passed event create/save/reopen, real solve, plan-history retrieval and stale-write conflict. The first sandboxed attempt was blocked from binding `127.0.0.1` (`EPERM`); the same command passed when rerun with local socket access.
- `git diff --check` — PASS. New untracked documentation was also checked for trailing whitespace.

These host checks are separate from the Docker scenarios above. The frontend was
not changed by this work; its build and tests were run as requested.

## Remaining limitations

1. No AWS resources were created and no deployment was attempted. Verify the image
   in the actual Lambda runtime/account before claiming deployment compatibility.
2. This local run does not establish AWS cold-start time, memory allocation,
   configured vCPU, concurrency, service timeouts, IAM, ECR pull behavior, logging,
   API Gateway integration behavior, or cloud cost.
3. Wall-clock CP-SAT timeout and native OR-Tools failure were not forced inside the
   container; only their API status/error mapping was tested deterministically.
4. Peak RSS is process-level `getrusage`, not a Docker cgroup peak-memory measure.
5. The image size reported is uncompressed local image size, not compressed ECR
   transfer/storage size.
