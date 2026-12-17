# Agent Playbook: driving a coding agent through this repo

## 1. Setup

1. Create the repo and copy this folder's contents into the root.
2. Open your agent (Claude Code, Codex, Cursor) at the repo root. `CLAUDE.md` and `AGENTS.md` load automatically.
3. Work ticket by ticket from `docs/ROADMAP.md`. One branch per ticket.

## 2. The loop (every ticket)

1. **Plan**: agent reads the ticket and relevant docs, proposes a plan, waits for approval.
2. **Test first**: failing tests for new logic.
3. **Implement**: smallest change that passes.
4. **Check**: `make check` green, output pasted.
5. **Review**: you read the diff; for solver code, run the adversarial reviewer prompt below.
6. **Commit**: conventional commit; merge; next ticket.

## 3. Prompt templates

### Kickoff (once)

```
Read AGENTS.md, docs/PROBLEM.md, docs/DATA_MODEL.md and docs/ROADMAP.md. Do not write code.
1. Restate the problem in 10 lines.
2. List the three assumptions in PROBLEM.md you would challenge and why.
3. Propose a plan for ticket P0-1. Wait for my approval.
```

### Ticket

```
Implement ticket <ID> from docs/ROADMAP.md. Follow AGENTS.md.
Read only the docs this ticket needs. Write failing tests first and show them failing.
Implement, run `make check`, paste the tail of the output.
Do not touch files outside this ticket's scope. End with: what changed, what you did not do, open questions.
```

### Spike (P0-3)

```
Goal: prove a Python 3.12 Lambda can import OR-Tools and solve a toy CP-SAT model, invoked from a one-state Step Functions machine in my Amplify sandbox.
Timebox: 90 minutes. First fetch the current docs for Lambda Python packaging and for Amplify Gen 2 custom CDK resources.
Report: bundle size (zipped and unzipped), cold start, warm run time, and whether a zip or a container image is needed.
Recommend: continue with CP-SAT or switch to the heuristic engine. Do not build anything else.
```

### AWS wiring

```
Before writing any CDK or Amplify code, fetch the current official docs for <topic> and list the exact APIs you will use with their URLs.
Then implement ticket <ID>. Use least-privilege IAM. If CloudFormation reports a circular dependency, stop and explain it before changing the structure.
```

### Adversarial review (solver)

```
Act as a hostile reviewer of the verifier and the CP-SAT model.
Try to construct a plan the verifier accepts but that violates the problem statement in docs/PROBLEM.md
(for example an elderly wheelchair user in a draught, uncles at adjacent tables, a household split across tables).
For each gap, write a failing test. Do not fix anything yet; report findings.
```

### Debugging

```
Reproduce first: give me the smallest fixture or event that shows the bug and a failing test. Then explain the root cause in 3 sentences. Then fix it.
Do not change fixtures or weights to make it pass.
```

## 4. Guardrails that save hours

- Make the agent fetch current Amplify Gen 2, CDK and Step Functions docs. These APIs change; model memory is stale.
- Keep the solver pure and local. Do all modelling work before touching AWS; deploys are slow feedback loops.
- Insist on `make check` output in every report. "It should work" is not evidence.
- Reject edits to fixtures or expected values made to turn a test green.
- Keep tickets small. If a session passes about 60% of its context, commit, then start a fresh session with the ticket and `AGENTS.md`.
- When the agent discovers a gotcha, have it append the gotcha to `AGENTS.md` so the next session inherits it.
- Deploy to a personal sandbox only; never point an agent at a shared or production account.

## 5. When to stop the agent and think yourself

- Weights and fairness trade-offs (that is product judgement).
- Anything that changes `DATA_MODEL.md` contracts.
- IAM policy breadth.
- The decision after P0-3 (CP-SAT versus heuristic).
