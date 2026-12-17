# Frontend Spec

React + TypeScript + Vite, Amplify UI for auth and primitives. The floor plan is a hand-written SVG (45 tables is trivial for SVG).

## 1. Screens

| Screen | Purpose | Key elements |
|---|---|---|
| Event setup | Define the hall | Table placement (drag on a grid), sources (doors, windows, vents, heaters), capacities, accessible flags, live warmth heat map |
| Guests | Manage households | Table of households with need chips (draught-sensitive, wheelchair, infant, VIP), CSV import, "Load demo wedding" |
| Rules | Constraints | Rule list (separate, together, near), guest pickers, validation errors inline |
| Plan | The result | Floor plan with assignments, heat overlay toggle, constraint checklist, variant tabs, explain popover |
| Late RSVP | Change handling | "Add late RSVP" drawer, run progress, diff view (moved, added), Approve / Reject |
| Run status | Workflow feedback | Stepper mapped from Step Functions state: Normalising, Solving (3 variants), Verifying, Saving |

## 2. Plan screen behaviour

- Each table: circle with label, `used/capacity`, warmth colour from the heat scale, icons for wheelchair bay and lock.
- Click a household: highlight its table and show the explain popover (why this table, which better tables were blocked and why).
- Constraint checklist (live): draught-safe grandparents, wheelchair access, uncles apart, capacity. Each row shows green with a count, or red with the offending households.
- Drag a household to another table: call `verifyPlan`, show violations immediately; "Lock here" pins it.
- Variant tabs: balanced, warmth-first, affinity-first, with a metrics summary on each tab.
- Diff view after a late RSVP: moved households animate from old to new table; unchanged tables dim.

## 3. Components

`HallCanvas`, `TableNode`, `SourceMarker`, `HeatLayer`, `HouseholdList`, `HouseholdCard`, `NeedChips`, `RuleEditor`, `ConstraintChecklist`, `ExplainPopover`, `VariantTabs`, `RsvpDrawer`, `DiffView`, `RunStepper`, `MetricsBar`.

State: Amplify Data client with `observeQuery` for plan status; local component state for drag preview. No global store needed.

## 4. Visual language

- Winter wedding: deep indigo background surfaces, marigold accent for actions, frost-blue to ember-orange for the warmth scale.
- Warmth must not rely on colour alone: add a pattern or numeric label (colour-blind safe).
- Plain, generous spacing; this is a tool for stressed people.

## 5. Accessibility (non-negotiable for a wheelchair-aware product)

- Everything keyboard operable, including moving a household (select, choose destination table from a list, confirm).
- Visible focus, ARIA labels on tables ("Table 7, 8 of 10 seats used, warm, wheelchair bay").
- Contrast at least WCAG AA; respect reduced motion for the diff animation.
- Screen-reader summary of the constraint checklist.

## 6. States to design explicitly

Empty event, validation errors, running, infeasible (show diagnosis suggestions, not just "failed"), error, offline.

## 7. Performance

SVG with memoised `TableNode`; avoid re-rendering all tables on drag; debounce verify calls (150 ms).
