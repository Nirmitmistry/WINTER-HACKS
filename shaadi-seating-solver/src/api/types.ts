/**
 * All frontend types from docs/DATA_MODEL.md. No fields invented here.
 */

export interface Point { x: number; y: number }

export type SourceKind = "door" | "window" | "vent" | "heater";

export interface HallSource {
  id: string;
  kind: SourceKind;
  pos: Point;
  strength: number;
  radius: number;
}

export interface Table {
  id: string;
  label: string;
  pos: Point;
  capacity: number;
  wheelchairBays: number;
  accessible: boolean;
  warmthOverride?: number;
  reserved?: boolean;
  warmth?: number;
  draught?: number;
}

export interface SolverProblem {
  version: number;
  seed: number;
  hall: { sources: HallSource[] };
  tables: Table[];
  households: Array<Household & { size: number; seatCost: number }>;
  guests: Guest[];
  rules: Rule[];
  weights: Record<string, unknown>;
  options: Record<string, unknown>;
}

export interface RepairResult {
  status: "PROPOSED" | "INFEASIBLE" | "ERROR";
  problem: SolverProblem;
  solution: SolverSolution;
  diff: Diff;
  previousAssignments: Record<string, string>;
  updatedAssignments: Record<string, string>;
  guestsAffected: number;
  deactivatedRuleIds: string[];
  summary: string;
}

export type Need = "draught_sensitive" | "wheelchair" | "infant" | "child" | "vip" | "medical";

export interface Guest {
  id: string;
  name: string;
  householdId: string;
  age?: number;
  needs: Need[];
}

export type Tier = "critical" | "high" | "normal";

export interface Household {
  id: string;
  name: string;
  guestIds: string[];
  side: "bride" | "groom" | "both";
  tier: Tier;
  pinnedTableId?: string;
  splittable?: boolean;
}

export type Rule =
  | { id: string; kind: "separate"; a: string; b: string; minDistance?: number }
  | { id: string; kind: "together"; a: string; b: string }
  | { id: string; kind: "near"; a: string; b: string; weight: number }
  | { id: string; kind: "avoid_table"; subject: string; tableId: string };

export type PlanStatus = "RUNNING" | "READY" | "INFEASIBLE" | "PROPOSED" | "COMMITTED" | "ERROR";

export interface SolutionMetrics {
  violations: number;
  avgWarmth: number;
  minWarmthNormal: number;
  minWarmthCritical: number;
  freeSeats: number;
  tablesWithSlack: number;
  solveMs: number;
}

export interface SolverSolution {
  status: "optimal" | "feasible" | "infeasible" | "error";
  engine: string;
  seed: number;
  assignments: Record<string, string>;
  metrics: SolutionMetrics | null;
  explanations: Record<string, Explanation> | null;
  diagnostics: { reasons: string[]; suggestions: string[]; relaxedGroups: string[] } | null;
}

export interface WhyNotEntry { table: string; blockedBy: string }

export interface Explanation {
  table: string;
  warmthRank: number;
  whyNotBetter: WhyNotEntry[];
}

export interface DiagnosticSuggestion {
  message: string;
  kind: "add_table" | "relax_rule" | "split_household" | "general";
}

export interface Diagnostics {
  suggestions: DiagnosticSuggestion[];
}

export interface Plan {
  id: string;
  eventId: string;
  version: number;
  status: PlanStatus;
  assignments: Record<string, string>;
  metrics: SolutionMetrics | null;
  explanations: Record<string, Explanation> | null;
  diff: Diff | null;
  executionArn: string | null;
  diagnostics?: Diagnostics | null;
  variant?: "balanced" | "warmth_first" | "affinity_first";
}

export type DeltaKind = "add_household" | "resize" | "cancel" | "add_rule" | "remove_table";

export interface Delta {
  kind: DeltaKind;
  payload: Record<string, unknown>;
  receivedAt: string;
}

export interface DiffMove {
  householdId: string;
  from: string;
  to: string;
  reason: string;
}

export interface MetricsDelta {
  avgWarmth: number;
  minWarmthNormal: number;
}

export interface Diff {
  moved: DiffMove[];
  added: string[];
  removed: string[];
  metricsDelta: MetricsDelta;
  moves: number;
  tier: number;
}

export interface Event {
  id: string;
  name: string;
  date?: string;
  hall: { sources: HallSource[] };
  settings?: {
    draughtThreshold?: number;
    wheelchairSeatCost?: number;
    weights?: Record<string, number>;
  };
  tables: Table[];
  households: Household[];
  guests: Guest[];
  rules: Rule[];
}

export type RunStepId = "normalising" | "solving" | "verifying" | "saving" | "done" | "error";

export interface RunStep {
  id: RunStepId;
  label: string;
}

export interface PlanSubscription {
  unsubscribe: () => void;
}

export interface ApiInterface {
  requestPlan(eventId: string): Promise<{ planId: string }>;
  observePlan(planId: string, onUpdate: (plan: Plan) => void, onError: (err: Error) => void): PlanSubscription;
  requestLateRsvp(planId: string, delta: Delta): Promise<{ planId: string }>;
  verifyPlan(planId: string, assignments: Record<string, string>): Promise<Plan>;
  approvePlan(planId: string): Promise<Plan>;
  loadDemoWedding(): Promise<Event>;
}
