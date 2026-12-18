# AGENTS.md: Shaadi Seating Solver

Instructions for any AI coding agent in this repo. Read this file first, then only the docs your ticket needs.

## Mission

Seat 400 wedding guests under hard rules (draught-safe grandparents, wheelchair space, two uncles apart), allocate scarce warm tables fairly, and repair the plan with minimum disruption when a late RSVP arrives.
Stack: AWS Amplify Gen 2, Step Functions, Lambda. Python solver, TypeScript glue, React UI.

## Source-of-truth order

1. `docs/PROBLEM.md`: what we solve, assumptions
2. `docs/DATA_MODEL.md`: types and JSON contracts (change the doc first, then the code)
3. `docs/SOLVER.md`: math and algorithms
4. `docs/ARCHITECTURE.md`, `docs/WORKFLOWS.md`: AWS design
5. `docs/ROADMAP.md`: tickets; work on exactly one at a time

If code and docs disagree, stop and ask. Do not silently pick one.

## Commands

Created in ticket P0-1. If one is missing, create it instead of inventing an alternative.

```
make setup          # install everything
make test           # fast tests (target: under 60 s)
make lint           # ruff + mypy (Python), eslint + tsc (TS)
make check          # lint + test; must pass before you say "done"
make solve FIXTURE=fixtures/wedding_400.json
make build-solver   # builds the Lambda bundle into solver/dist
make sandbox        # npx ampx sandbox
```

## Hard rules

1. **Pure core.** `solver/seating/` has no AWS or network imports. Handlers in `solver/handlers/` stay under about 30 lines and only translate events.
2. **Verify everything.** No plan is saved or shown unless `verify.py` accepts it. The verifier must not import solver code, only the data model.
3. **Hard vs soft.** Never trade a hard constraint for score. Soft terms live only in the objective.
4. **Properties over snapshots.** Solver output is not bit-identical across runs with multiple workers. Assert properties (verifier passes, metrics above threshold), not exact assignments.
5. **Never edit fixtures or expected values to make a test pass.** Ask first.
6. **Do not invent AWS APIs.** Before writing Amplify Gen 2, CDK or Step Functions code, read the current official docs and note the URL in the commit message. Pin versions.
7. **Step Functions payloads are limited to 256 KiB.** Keep state small; pass S3 keys if a payload grows past about 200 KB.
8. **Least privilege IAM.** No `*` actions or resources. No hard-coded account IDs, regions or secrets.
9. **No PII in logs.** Log IDs and counts, never guest names.
10. **Determinism where cheap.** Seed every RNG. Put the seed in the output.

## Code style

- Python 3.12, full type hints, stdlib `dataclasses` (no pydantic; it bloats the Lambda bundle). `ruff` and `mypy --strict` on `solver/seating`.
- TypeScript strict mode. No `any` without a comment explaining why.
- Small pure functions, explicit names (`household`, `table`, `tier`), no clever one-liners in solver code.
- Conventional commits (`feat:`, `fix:`, `test:`, `docs:`), one ticket per branch, small commits.

## Definition of done (every ticket)

- [ ] Acceptance criteria in `docs/ROADMAP.md` are met
- [ ] Tests written first for new logic; `make check` passes
- [ ] Docs updated if a contract or assumption changed
- [ ] Short summary: what changed, what you did not do, open questions

## Ask before you

- add a dependency (size matters in Lambda)
- change `docs/DATA_MODEL.md` contracts
- touch IAM broadly, delete files or resources, or create anything that costs money while idle
- change solver weights defaults

## Gotchas (append new ones here as you learn them)

- OR-Tools pulls in numpy and pandas; a zip bundle can approach Lambda's 250 MB unzipped limit. Check size in the P0-3 spike. Container image is the escape hatch; the heuristic engine is the second one.
- Lambda vCPU scales with memory (about 1,769 MB per vCPU). Set CP-SAT workers to match.
- Amplify Gen 2 functions and data can produce CloudFormation circular dependencies. Check the current docs for `resourceGroupName` or pass ARNs at runtime.
- A solved "infeasible" plan is a business result, not a failed execution. Return it as data and let the workflow succeed.
- CP-SAT needs integer coefficients. Scale warmth to 0..100 and weights to integers.
- Docker ≥ v29 adds OCI provenance attestations by default; Lambda rejects them with `InvalidParameterValueException`. Always build with `--provenance=false`: `docker buildx build --platform linux/arm64 --provenance=false --load`. Source: https://docs.aws.amazon.com/lambda/latest/dg/python-image.html
- Verify that OR-Tools publishes a pre-built `aarch64` wheel for the pinned version before writing the Dockerfile. A source build under QEMU on an x86 host takes 30+ minutes and bloats the layer. Check https://pypi.org/project/ortools/#files before pinning a version.
- The CDK Lambda construct for every solver function must include `architecture: lambda.Architecture.ARM_64`. The WORKFLOWS.md sketch omits it; add it in P2-3 or the deployed function will run x86_64 regardless of the container image platform.
