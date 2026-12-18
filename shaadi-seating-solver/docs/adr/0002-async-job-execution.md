# ADR 0002: Asynchronous solve and repair jobs

- **Status:** Accepted target design; not implemented. Deployment is blocked pending account/Region and ₹0 cost checks.
- **Date:** 2026-12-18

## Context

The current Python API is synchronous. A local Phase 14 browser solve for the
400-guest fixture reported 19.7 seconds, near the current 20-second solver budget.
The cloud API must survive browser disconnects, distinguish infeasible from
timeout/error, reject stale results and require explicit repair approval.

## Decision

Use Step Functions Standard workflows for solve and repair; the frontend polls job status initially. API Gateway returns
`202 Accepted` with a durable job ID. Each workflow state receives identifiers and
revision numbers only. Tasks load guest data from the versioned data store. Standard
workflows provide durable history and are better aligned with auditable, low-volume
jobs than Express's five-minute, at-least-once model.

## Alternatives

- Synchronous API solve: rejected as the default because HTTP integration/client
  timeouts can outlive or obscure an active solve.
- Express workflow: not preferred because at-least-once execution requires stronger
  idempotency and the five-minute ceiling gives less room for multi-step repair.
- Queue plus worker service: revisit if sustained job throughput or long-running
  CPU demand outgrows Lambda; it adds queue/worker lifecycle complexity.

## Consequences

- Request, task writes, finalization and retries all require idempotency.
- Full event data cannot be passed through Step Functions; use data-store references.
- Job status polling is required initially; real-time subscriptions are deferred.
- Infeasible is a successful business outcome; unknown/timeouts are errors.
- Standard includes a published 4,000 state-transition/month always-free allowance; excess transitions and connected services can incur charges. Estimate actual usage and obtain explicit approval before deployment.

## Remaining implementation decisions

- Define the end-to-end job SLO shown to planners.
- Define queued-job behavior if the owner edits the event before execution starts.

See [workflow type guidance](https://docs.aws.amazon.com/step-functions/latest/dg/choosing-workflow-type.html)
and [Step Functions quotas](https://docs.aws.amazon.com/step-functions/latest/dg/service-quotas.html).
