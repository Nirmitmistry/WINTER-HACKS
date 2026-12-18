import type { Diff, Plan } from "../api/types.js";
import { DEMO_ASSIGNMENTS } from "./demoWedding.js";

export const CANNED_LATE_HOUSEHOLD = {
  id: "H88",
  name: "Khanna family (late)",
  guestIds: ["G400", "G401", "G402"],
  side: "bride" as const,
  tier: "normal" as const,
  splittable: false,
};

export const CANNED_DIFF: Diff = {
  moved: [{ householdId: "H10", from: "T10", to: "T09", reason: "Free capacity for new arrival H88 (Khanna family)" }],
  added: ["H88"],
  removed: [],
  metricsDelta: { avgWarmth: -0.4, minWarmthNormal: 0 },
  moves: 1,
  tier: 1,
};

const lateAssignments = { ...DEMO_ASSIGNMENTS, H10: "T09", H88: "T10" };

export const CANNED_PROPOSED_PLAN: Plan = {
  id: "plan-mock-proposed",
  eventId: "demo-event-42",
  version: 2,
  status: "PROPOSED",
  variant: "balanced",
  assignments: lateAssignments,
  metrics: { violations: 0, avgWarmth: 68.0, minWarmthNormal: 44, minWarmthCritical: 76, freeSeats: 29, tablesWithSlack: 10, solveMs: 820 },
  explanations: null,
  diff: CANNED_DIFF,
  executionArn: "arn:aws:states:us-east-1:123456789012:execution:LateRsvp:mock-late",
  diagnostics: null,
};

export const CANNED_COMMITTED_PLAN: Plan = {
  ...CANNED_PROPOSED_PLAN,
  id: "plan-mock-committed",
  status: "COMMITTED",
};
