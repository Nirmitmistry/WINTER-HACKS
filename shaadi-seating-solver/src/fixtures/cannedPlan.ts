import type { Plan } from "../api/types.js";
import { DEMO_ASSIGNMENTS } from "./demoWedding.js";

export const CANNED_PLANS: Plan[] = [
  {
    id: "plan-mock-balanced",
    eventId: "demo-event-42",
    version: 1,
    status: "READY",
    variant: "balanced",
    assignments: DEMO_ASSIGNMENTS,
    metrics: { violations: 0, avgWarmth: 68.4, minWarmthNormal: 44, minWarmthCritical: 76, freeSeats: 32, tablesWithSlack: 11, solveMs: 3820 },
    explanations: {
      H01: { table: "T12", warmthRank: 2, whyNotBetter: [{ table: "T07", blockedBy: "wheelchair bay occupied" }] },
      H03: { table: "T07", warmthRank: 5, whyNotBetter: [{ table: "T12", blockedBy: "capacity" }] },
      H21: { table: "T01", warmthRank: 15, whyNotBetter: [{ table: "T09", blockedBy: "separate rule R01" }] },
      H22: { table: "T05", warmthRank: 16, whyNotBetter: [{ table: "T09", blockedBy: "separate rule R01" }] },
    },
    diff: null,
    executionArn: "arn:aws:states:us-east-1:123456789012:execution:PlanSeating:mock-42",
    diagnostics: null,
  },
  {
    id: "plan-mock-warmth",
    eventId: "demo-event-42",
    version: 1,
    status: "READY",
    variant: "warmth_first",
    assignments: { ...DEMO_ASSIGNMENTS, H10: "T12", H17: "T16" },
    metrics: { violations: 0, avgWarmth: 74.1, minWarmthNormal: 61, minWarmthCritical: 78, freeSeats: 28, tablesWithSlack: 9, solveMs: 4210 },
    explanations: {},
    diff: null,
    executionArn: "arn:aws:states:us-east-1:123456789012:execution:PlanSeating:mock-42",
    diagnostics: null,
  },
  {
    id: "plan-mock-affinity",
    eventId: "demo-event-42",
    version: 1,
    status: "READY",
    variant: "affinity_first",
    assignments: { ...DEMO_ASSIGNMENTS, H05: "T08", H09: "T08" },
    metrics: { violations: 0, avgWarmth: 65.2, minWarmthNormal: 44, minWarmthCritical: 74, freeSeats: 30, tablesWithSlack: 10, solveMs: 3650 },
    explanations: {},
    diff: null,
    executionArn: "arn:aws:states:us-east-1:123456789012:execution:PlanSeating:mock-42",
    diagnostics: null,
  },
];

export const CANNED_INFEASIBLE_PLAN: Plan = {
  id: "plan-mock-infeasible",
  eventId: "demo-event-42",
  version: 1,
  status: "INFEASIBLE",
  variant: "balanced",
  assignments: {},
  metrics: null,
  explanations: null,
  diff: null,
  executionArn: "arn:aws:states:us-east-1:123456789012:execution:PlanSeating:mock-infeasible",
  diagnostics: {
    suggestions: [
      { kind: "add_table",        message: "Add 1 accessible table with at least 1 wheelchair bay — no eligible table found for H03 (wheelchair need)." },
      { kind: "relax_rule",       message: "Rule R01 (Raju / Suresh separation) cannot be satisfied at the current min-distance of 4 m. Try reducing to 2 m." },
      { kind: "general",          message: "Total seat demand (408 weighted seats) exceeds available capacity (400). Remove 1 household or increase a table capacity." },
    ],
  },
};
