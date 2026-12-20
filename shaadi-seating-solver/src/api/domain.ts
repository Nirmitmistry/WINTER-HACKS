import type { Delta, RepairResult, SolverProblem, SolverSolution } from "./types.js";

/** Provider-independent models consumed by application features. */

export interface EventSummary {
  eventId: string;
  name: string;
  date: string | null;
  revision: number;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface EventDetail extends EventSummary {
  problem: SolverProblem;
  acceptedPlanId: string | null;
  latestAcceptedPlan?: PlanSummary | null;
}

export interface EventRevision {
  eventId: string;
  revision: number;
  problem: SolverProblem;
  createdAt: string | null;
}

export interface RevisionPrecondition {
  expectedRevision: number;
}

export interface CreateEventCommand {
  name: string;
  date: string | null;
  problem: SolverProblem;
  /** Required by the cloud contract; local SQLite does not enforce it. */
  idempotencyKey?: string;
}

export interface UpdateEventCommand extends RevisionPrecondition {
  name: string;
  date: string | null;
  problem: SolverProblem;
}

export interface PlanSummary {
  planId: string;
  eventId: string;
  version: number;
  solverStatus: SolverSolution["status"];
  accepted: boolean;
  sourceRevision: number | null;
  createdAt: string;
}

export interface PlanDetail extends PlanSummary {
  problem: SolverProblem;
  solution: SolverSolution;
}

export type RepairDecisionStatus = "PENDING" | "ACCEPTED" | "REJECTED" | "NOT_APPLICABLE" | "LEGACY";

export interface RepairHistoryItem {
  repairId: string;
  eventId: string;
  jobId: string | null;
  status: "PROPOSED" | "INFEASIBLE" | "ERROR";
  decisionStatus: RepairDecisionStatus;
  basePlanId: string | null;
  sourceRevision: number | null;
  candidatePlanId: string | null;
  createdAt: string;
  decisionAt: string | null;
}

export interface RepairProposal extends RepairHistoryItem {
  result: RepairResult | null;
}

export interface RepairHistoryPage {
  items: RepairHistoryItem[];
  nextCursor: string | null;
}

export interface RepairHistoryQuery {
  limit?: number;
  cursor?: string;
}

export interface RepairDecisionResult {
  repair: RepairHistoryItem;
  eventRevision: number;
  acceptedPlanId: string | null;
}

export type SolverVariant = "balanced" | "warmth_first" | "affinity_first";
export type JobType = "solve" | "repair";
export type JobStatus =
  | "QUEUED" | "DISPATCHING" | "RUNNING" | "SUCCEEDED"
  | "INFEASIBLE" | "FAILED" | "CANCELLED" | "STALE";

export interface SubmitSolveJobCommand extends RevisionPrecondition {
  eventId: string;
  variant: SolverVariant;
  idempotencyKey: string;
}

export interface SubmitRepairJobCommand extends RevisionPrecondition {
  eventId: string;
  basePlanId: string;
  delta: Delta;
  idempotencyKey: string;
}

export interface JobSubmission {
  jobId: string;
  eventId: string;
  jobType: JobType;
  status: "QUEUED";
  sourceRevision: number;
  statusUrl: string;
}

export interface JobDiagnostics {
  reasons: string[];
  suggestions: string[];
  relaxedGroups: string[];
}

export interface SafeJobError {
  code: SafeJobErrorCode;
  message: string;
}

export const SAFE_JOB_ERROR_CODES = [
  "SOLVER_TIMEOUT", "SOLVER_UNKNOWN", "SOLVER_FAILURE", "VERIFICATION_FAILED",
  "JOB_DEADLINE_EXCEEDED", "WORKER_INTERRUPTED", "WORKER_LEASE_EXPIRED",
  "WORKFLOW_EXECUTION_FAILED", "WORKFLOW_EXECUTION_TIMED_OUT", "WORKFLOW_EXECUTION_ABORTED",
  "DISPATCH_UNAVAILABLE", "DISPATCH_TIMEOUT", "INVALID_WORKFLOW_INPUT",
  "STALE_REVISION", "STALE_BASE_PLAN",
] as const;

export type SafeJobErrorCode = (typeof SAFE_JOB_ERROR_CODES)[number];

export type JobResult =
  | { kind: "plan"; planId: string; solverStatus: "optimal" | "feasible" }
  | { kind: "repair_proposal"; repairId: string; candidatePlanId: string; solverStatus: "optimal" | "feasible" }
  | { kind: "solver_result"; solution: SolverSolution };

export interface JobResponse {
  jobId: string;
  eventId: string;
  jobType: JobType;
  status: JobStatus;
  sourceRevision: number;
  createdAt: string;
  result: JobResult | null;
  error: SafeJobError | null;
  diagnostics?: JobDiagnostics | null;
  /** Transport metadata parsed from Retry-After; never part of the JSON job envelope. */
  pollAfterSeconds?: number;
}

export interface ApiCapabilities {
  eventRevisionReads: boolean;
  eventCreateIdempotency: boolean;
  serverPaginatedRepairHistory: boolean;
  asynchronousJobs: boolean;
}

export interface SeatingApi {
  readonly capabilities: ApiCapabilities;
  events: {
    list(): Promise<EventSummary[]>;
    create(command: CreateEventCommand): Promise<EventDetail>;
    get(eventId: string): Promise<EventDetail>;
    getRevision(eventId: string, revision: number): Promise<EventRevision>;
    update(eventId: string, command: UpdateEventCommand): Promise<EventDetail>;
  };
  plans: {
    list(eventId: string): Promise<PlanSummary[]>;
    get(eventId: string, planId: string): Promise<PlanDetail>;
    accept(eventId: string, planId: string, precondition: RevisionPrecondition): Promise<PlanDetail>;
  };
  repairs: {
    list(eventId: string, query?: RepairHistoryQuery): Promise<RepairHistoryPage>;
    get(eventId: string, repairId: string): Promise<RepairProposal>;
    submit(command: SubmitRepairJobCommand): Promise<JobSubmission>;
    accept(eventId: string, repairId: string, precondition: RevisionPrecondition): Promise<RepairDecisionResult>;
    reject(eventId: string, repairId: string): Promise<RepairHistoryItem>;
  };
  jobs: {
    submitSolve(command: SubmitSolveJobCommand): Promise<JobSubmission>;
    get(jobId: string): Promise<JobResponse>;
  };
}

export type ApiErrorKind =
  | "validation" | "authentication" | "authorization" | "not_found"
  | "conflict" | "rate_limited" | "network" | "timeout" | "server"
  | "unknown" | "unsupported" | "committed" | "invalid_response" | "aborted" | "configuration";

/** `message` is safe to present; diagnosticCategory never contains raw exception text. */
export class ApplicationApiError extends Error {
  constructor(
    readonly kind: ApiErrorKind,
    message: string,
    readonly status?: number,
    readonly code?: string,
    readonly retryAfterSeconds?: number,
    readonly diagnosticCategory?: string,
  ) {
    super(message);
    this.name = "ApplicationApiError";
  }
}
