# Step Functions Workflows

Both are **Standard** workflows. All inputs and outputs stay under 256 KiB.

## 1. PlanSeating

```mermaid
stateDiagram-v2
  [*] --> Normalize
  Normalize --> ReportInvalid: validation error
  Normalize --> SolveVariants
  SolveVariants --> SelectBest
  SelectBest --> HasFeasible
  HasFeasible --> SavePlan: feasible plan found
  HasFeasible --> Diagnose: none feasible
  Diagnose --> SavePlan
  SavePlan --> [*]
  ReportInvalid --> SavePlan
```

| State | Type | Does |
|---|---|---|
| Normalize | Task (Python) | Validates input, groups households, maps rules to households, computes warmth, draught and eligibility. Returns `problem` or raises `ValidationError` |
| ReportInvalid | Pass | Builds a plan result with `status: ERROR` and the validation messages |
| SolveVariants | Map (MaxConcurrency 3) | Runs `solve` once per weight profile; each branch has Retry and a Catch returning `{status:"error"}` |
| SelectBest | Task (Python) | Verifies each candidate with the independent verifier, drops violators, ranks by score, attaches explanations |
| HasFeasible | Choice | Branches on `$.best.status` |
| Diagnose | Task (Python) | Relaxation analysis and suggestions |
| SavePlan | Task (TS) | Writes the `Plan` row: `READY`, `INFEASIBLE` or `ERROR` |

Rule: a solved-but-infeasible result ends in `Succeed` with the plan saved as `INFEASIBLE`.

## 2. LateRsvp

```mermaid
stateDiagram-v2
  [*] --> ApplyDelta
  ApplyDelta --> TryInsert
  TryInsert --> Verify: inserted
  TryInsert --> TryLocalRepair: no room
  TryLocalRepair --> Verify: repaired
  TryLocalRepair --> StableResolve: still blocked
  StableResolve --> Verify: solved
  StableResolve --> Diagnose: infeasible
  Verify --> BuildDiff
  Diagnose --> SavePlan
  BuildDiff --> SavePlan
  SavePlan --> [*]
```

| State | Does |
|---|---|
| ApplyDelta | Applies the delta to the problem; returns `problem'`, `prevAssignments`, new household IDs |
| TryInsert | Tier 0: place new households in free seats, nobody else moves |
| TryLocalRepair | Tier 1: bounded moves K = 2, 4, 8 with a solver hint from the previous plan |
| StableResolve | Tier 2: full solve with a high move penalty, critical and pinned fixed |
| Verify | Independent verifier; must return zero violations |
| BuildDiff | `moved`, `added`, `removed`, `metricsDelta`, `tier` |
| SavePlan | Saves a `PROPOSED` plan version n+1 with the diff |

Keeping the tiers as separate states is deliberate: the execution graph shows which tier solved the RSVP, which is a strong demo visual.

### Optional approval step (stretch)

After `SavePlan(PROPOSED)` add a `waitForTaskToken` task. The UI "Approve" button calls a mutation that sends `SendTaskSuccess`; "Reject" sends `SendTaskFailure`. On success the plan becomes `COMMITTED`.

## 3. Retry and catch policy

```
Retry: Lambda.ServiceException, Lambda.AWSLambdaException, Lambda.SdkClientException,
       Lambda.TooManyRequestsException  -> interval 2 s, backoff 2.0, max 3 attempts
Catch: States.ALL on solve branches -> {status: "error", reason: "<error>"}
Catch: States.ALL on the rest        -> SaveError task writing Plan.status = ERROR
```

## 4. CDK sketch

Sketch only. Verify against the current CDK and Amplify Gen 2 docs before using.

```ts
// amplify/backend.ts (excerpt)
import { Duration } from 'aws-cdk-lib';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as sfn from 'aws-cdk-lib/aws-stepfunctions';
import * as tasks from 'aws-cdk-lib/aws-stepfunctions-tasks';

const stack = backend.createStack('seating-workflows');

const py = (id: string, handler: string, memoryMB = 1024) =>
  new lambda.Function(stack, id, {
    runtime: lambda.Runtime.PYTHON_3_12,
    handler,                                    // e.g. 'handlers.solve.handler'
    code: lambda.Code.fromAsset('solver/dist'), // built by scripts/build_solver.sh
    memorySize: memoryMB,
    timeout: Duration.minutes(2),
  });

const normalize = new tasks.LambdaInvoke(stack, 'Normalize', { lambdaFunction: py('Normalize', 'handlers.normalize.handler'), payloadResponseOnly: true });
const solve     = new tasks.LambdaInvoke(stack, 'Solve',     { lambdaFunction: py('Solve', 'handlers.solve.handler', 3008), payloadResponseOnly: true });
// ... Map, Choice, Retry, Catch, then:
const planSeating = new sfn.StateMachine(stack, 'PlanSeating', { definitionBody: sfn.DefinitionBody.fromChainable(chain) });

backend.startPlanning.resources.lambda.addToRolePolicy(/* states:StartExecution on planSeating + lateRsvp only */);
backend.startPlanning.addEnvironment('PLAN_SEATING_ARN', planSeating.stateMachineArn);
```

Watch for circular stack dependencies between functions, data and the workflow stack. `start-planning` needs the state machine ARN; the state machine needs `save-plan`; `save-plan` needs Data. Keep `start-planning` and `save-plan` as separate functions and check the current docs for `resourceGroupName` if CloudFormation reports a cycle.
