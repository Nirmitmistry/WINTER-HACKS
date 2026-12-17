# Demo Script and Judge Q&A

Target length: 3 minutes. Rehearse three times. Adapt to the real judging rubric.

## 1. Script

| Time | Beat | On screen | Say |
|---|---|---|---|
| 0:00 | Hook | Title, one photo-free slide | "Every family wedding has the same 1 a.m. problem: 400 guests, six warm tables, and two uncles who cannot share one." |
| 0:20 | The hall | Hall editor with heat map, draught arrows | "We model the hall: doors and windows pull warmth down, heaters push it up. Warmth is a scarce resource." |
| 0:40 | Generate | Click Generate; stepper shows Normalising, Solving 3 variants, Verifying | "Step Functions runs three weight profiles in parallel, verifies each with an independent checker, and picks the best." |
| 1:00 | Proof | Plan view, all checklist rows green; click grandparents' household | "Grandparents all at draught-safe tables. Wheelchair bays honoured. Uncles apart. And every placement can explain itself." |
| 1:30 | Late RSVP | Add "Verma family, 6"; open the Step Functions graph | "A family RSVPs at the last minute. Tier 0 had no room, tier 1 moved one household. Two moves, nobody critical touched." |
| 2:10 | Diff and approve | Diff view animation, Approve | "The planner sees exactly who moved and why, then approves." |
| 2:30 | Architecture | Diagram | "Amplify for the app, Step Functions for orchestration, Lambda for the solver. Serverless, pennies to run." |
| 2:50 | Close | Metrics bar | "Zero violations, fairness measured, minimal disruption. That is the hard part, solved." |

## 2. Backup plan

- Pre-computed demo plan loaded if the solve is slow.
- 2-minute screen recording ready.
- Local CLI output (`make solve`) screenshots as the last resort.
- Test conference wifi first; a Lambda cold start can add seconds, so run one warm-up solve before presenting.

## 3. Likely questions

| Question | Answer |
|---|---|
| Why not just ask an LLM? | LLMs cannot guarantee constraints or prove infeasibility. We use a constraint solver for correctness and an independent verifier for trust. LLMs only help parse rules, and a human confirms them. |
| How do you know the plan is correct? | A separate verifier checks every hard rule, and it is itself tested by planting violations. |
| What if it is impossible? | We say so and suggest fixes: add a wheelchair bay, move a heater, split a household. |
| Why Step Functions? | Parallel variants, explicit retry and catch, a visible tier-by-tier repair path, and an optional human approval step. |
| Does it scale? | Households shrink the problem. 2,000 guests is still a few hundred households; CP-SAT scales to that with a longer time budget. |
| What about fairness? | Max-min inside each priority tier, reported in the metrics. |
| Cost? | Serverless; cents for the whole event. |
| What would you build next? | Natural-language rule intake, guest "find my table", printable cards, WhatsApp RSVP intake. |
