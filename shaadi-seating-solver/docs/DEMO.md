# Judge Demo Script and Q&A

Use the local app with the synthetic fixture. The expected 400-guest CP-SAT
solve takes about 20 seconds on the measured local ARM64 Docker host; allow it
to finish instead of presenting a canned plan.

## Two-minute script

| Time | On screen | Say |
|---|---|---|
| 0:00 | Overview, guest/table totals | “This demo seats 400 synthetic guests across 118 households and 45 tables. Warmth is limited, but safety and accessibility rules are hard constraints.” |
| 0:15 | Select Winter wedding · 400 guests; create/open event | “The fixture includes household relationships, hall conditions, accessibility needs and separation rules. Event edits and plans persist locally in SQLite.” |
| 0:30 | Seating plan; start solve | “CP-SAT optimizes a selected profile. It cannot trade a hard constraint for a better warmth score.” |
| 0:50 | Show status, metrics, hall table placements | “The independent verifier checks the returned assignments before they are shown as a valid plan. Here are the seat and warmth metrics and accessible tables.” |
| 1:10 | Select a household explanation | “This shows the assigned table and why a warmer eligible table was unavailable or blocked.” |
| 1:25 | Submit the late-RSVP demo delta | “A late family arrives. Repair searches for a verified proposal while minimizing household movement and preserving protected placements.” |
| 1:45 | Show moves and affected guests; explicitly accept or reject | “The planner sees who moves and why. The proposal does not replace the accepted plan until I confirm it.” |
| 1:55 | Reopen event/history | “The event, plan and decision can be reopened from local persistence. This is a local demo; cloud infrastructure is not deployed.” |

## Backup

- Start both local processes and confirm the Python server is ready before
  presenting.
- Use the checked-in synthetic fixture only. Avoid entering real guest details
  or showing local database contents.
- If the solve reports an error or timeout, show the truthful status and retry;
  do not substitute a mock or saved plan as a solver result.
- If the 400-guest solve cannot finish during the allotted time, show the
  already-tested small fixture workflow and clearly label it. Do not claim the
  400-guest run succeeded in that session.

## Likely questions

| Question | Answer |
|---|---|
| Why use a constraint solver? | The model represents hard seating rules explicitly, and an independent verifier checks feasible assignments. A language model alone would not provide those guarantees. |
| What happens if no plan exists? | A proven infeasible result is shown separately from solver timeout/error, with planner diagnosis where available. The hard rules are not silently relaxed. |
| How is wheelchair access handled? | Guest accessibility needs, accessible-table flags, wheelchair bays and weighted seat costs are validated and enforced by the solver/verifier. |
| How does a late RSVP work? | The repair path applies the supported change, searches for a valid low-disruption proposal, and displays household moves. A planner must explicitly accept or reject it. |
| Is AWS running this demo? | No. The demo uses local Python, CP-SAT and SQLite. AWS adapters and Lambda-shaped handlers are code foundations with local fake tests; cloud resources and live AWS integration are not deployed. |
| What remains? | A production Cognito verifier, deployed API and durable storage, workflow integration, IAM, live AWS tests, and deployment/cost approval. |
