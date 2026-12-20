import type { Delta, RepairResult, SolverProblem, SolverSolution } from "./types.js";
import { ApplicationApiError, type ApiErrorKind, type SolverVariant as SharedSolverVariant } from "./domain.js";

export type SolverVariant = SharedSolverVariant;

export class ApiError extends ApplicationApiError {
  constructor(
    kind: ApiErrorKind,
    message: string,
    status?: number,
    code?: string,
    retryAfterSeconds?: number,
    diagnosticCategory?: string,
  ) {
    super(kind, message, status, code, retryAfterSeconds, diagnosticCategory);
    this.name = "ApiError";
  }
}

export type { ApiErrorKind };

export interface StoredEvent {
  id: string;
  name: string;
  date: string | null;
  revision: number;
  problem: SolverProblem;
  latestAcceptedPlan: StoredPlan | null;
  createdAt: string;
  updatedAt: string;
}

export type StoredEventSummary = Pick<StoredEvent, "id" | "name" | "date" | "revision" | "createdAt" | "updatedAt">;

export interface StoredPlan {
  id: string;
  eventId: string;
  version: number;
  status: SolverSolution["status"];
  accepted: boolean;
  problem: SolverProblem;
  solution: SolverSolution;
  createdAt: string;
}

export interface StoredRepair {
  repairId: string;
  eventId: string;
  planId: string | null;
  resultPlanId: string | null;
  sourceRevision: number | null;
  decision: "PENDING" | "ACCEPTED" | "REJECTED" | "NOT_APPLICABLE" | "LEGACY";
  delta: Delta;
  result: RepairResult;
  createdAt: string;
}

export interface AcceptedRepair {
  event: StoredEvent;
  plan: StoredPlan;
  repair: StoredRepair;
}

type Decoder<T> = (value: unknown) => T;
const object = (value: unknown, label: string): Record<string, unknown> => {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new ApiError("invalid_response", `The service returned an invalid ${label}.`);
  }
  return value as Record<string, unknown>;
};
const string = (value: unknown): value is string => typeof value === "string";
const finiteNumber = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const stringMap = (value: unknown): value is Record<string, string> => {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  return Object.values(value).every(string);
};
const records = (value: unknown): value is Record<string, unknown>[] =>
  Array.isArray(value) && value.every((item) => typeof item === "object" && item !== null && !Array.isArray(item));

function decodeProblem(value: unknown): SolverProblem {
  const problem = object(value, "problem");
  const hall = object(problem.hall, "hall");
  if (!finiteNumber(problem.version) || !finiteNumber(problem.seed)
    || !records(problem.tables) || !records(problem.households) || !records(problem.guests)
    || !records(problem.rules) || !records(hall.sources)
    || typeof problem.weights !== "object" || problem.weights === null || Array.isArray(problem.weights)
    || typeof problem.options !== "object" || problem.options === null || Array.isArray(problem.options)) {
    throw new ApiError("invalid_response", "The service returned an invalid event problem.");
  }
  return problem as unknown as SolverProblem;
}

function decodeSolution(value: unknown): SolverSolution {
  const solution = object(value, "solver result");
  if (!(["optimal", "feasible", "infeasible", "error"] as unknown[]).includes(solution.status)
    || !string(solution.engine) || !finiteNumber(solution.seed) || !stringMap(solution.assignments)
    || !(solution.metrics === null || (typeof solution.metrics === "object" && !Array.isArray(solution.metrics)))
    || !(solution.explanations === null || (typeof solution.explanations === "object" && !Array.isArray(solution.explanations)))
    || !(solution.diagnostics === null || (typeof solution.diagnostics === "object" && !Array.isArray(solution.diagnostics)))) {
    throw new ApiError("invalid_response", "The service returned an invalid solver result.");
  }
  return solution as unknown as SolverSolution;
}

function decodePlan(value: unknown): StoredPlan {
  const plan = object(value, "saved plan");
  const solution = decodeSolution(plan.solution);
  if (!string(plan.id) || !string(plan.eventId) || !Number.isInteger(plan.version)
    || typeof plan.accepted !== "boolean" || plan.status !== solution.status || !string(plan.createdAt)) {
    throw new ApiError("invalid_response", "The service returned an invalid saved plan.");
  }
  return { id: plan.id, eventId: plan.eventId, version: plan.version as number,
    status: solution.status, accepted: plan.accepted, problem: decodeProblem(plan.problem), solution,
    createdAt: plan.createdAt };
}

function decodeEvent(value: unknown): StoredEvent {
  const event = object(value, "wedding event");
  if (!string(event.id) || !string(event.name) || !(event.date === null || string(event.date))
    || !Number.isInteger(event.revision) || (event.revision as number) < 1
    || !string(event.createdAt) || !string(event.updatedAt)
    || !(event.latestAcceptedPlan === null || typeof event.latestAcceptedPlan === "object")) {
    throw new ApiError("invalid_response", "The service returned an invalid wedding event.");
  }
  return { id: event.id, name: event.name, date: event.date, revision: event.revision as number,
    problem: decodeProblem(event.problem),
    latestAcceptedPlan: event.latestAcceptedPlan === null ? null : decodePlan(event.latestAcceptedPlan),
    createdAt: event.createdAt, updatedAt: event.updatedAt };
}

function decodeEventSummary(value: unknown): StoredEventSummary {
  const event = object(value, "event summary");
  if (!string(event.id) || !string(event.name) || !(event.date === null || string(event.date))
    || !Number.isInteger(event.revision) || (event.revision as number) < 1
    || !string(event.createdAt) || !string(event.updatedAt)) {
    throw new ApiError("invalid_response", "The service returned an invalid event summary.");
  }
  return { id: event.id, name: event.name, date: event.date, revision: event.revision as number,
    createdAt: event.createdAt, updatedAt: event.updatedAt };
}

function decodeRepair(value: unknown): StoredRepair {
  const repair = object(value, "repair record");
  const result = object(repair.result, "repair result");
  const diff = object(result.diff, "repair diff");
  if (!string(repair.repairId) || !string(repair.eventId)
    || !(repair.planId === null || string(repair.planId))
    || !(repair.resultPlanId === null || string(repair.resultPlanId)) || !string(repair.createdAt)
    || !(repair.sourceRevision === null || (Number.isInteger(repair.sourceRevision) && (repair.sourceRevision as number) >= 1))
    || !["PENDING", "ACCEPTED", "REJECTED", "NOT_APPLICABLE", "LEGACY"].includes(String(repair.decision))
    || !["PROPOSED", "INFEASIBLE", "ERROR"].includes(String(result.status))
    || !stringMap(result.previousAssignments) || !stringMap(result.updatedAssignments)
    || !records(diff.moved) || !Array.isArray(diff.added) || !diff.added.every(string)
    || !Array.isArray(diff.removed) || !diff.removed.every(string) || !string(result.summary)
    || !Array.isArray(result.deactivatedRuleIds) || !result.deactivatedRuleIds.every(string)
    || !finiteNumber(result.guestsAffected)) {
    throw new ApiError("invalid_response", "The service returned an invalid repair record.");
  }
  const delta = object(repair.delta, "repair request");
  if (!string(delta.kind) || !object(delta.payload, "repair payload") || !string(delta.receivedAt)) {
    throw new ApiError("invalid_response", "The service returned an invalid repair request.");
  }
  const problem = decodeProblem(result.problem);
  const solution = decodeSolution(result.solution);
  const decodedResult: RepairResult = {
    status: result.status as RepairResult["status"], problem, solution,
    diff: result.diff as RepairResult["diff"],
    previousAssignments: result.previousAssignments as Record<string, string>,
    updatedAssignments: result.updatedAssignments as Record<string, string>,
    guestsAffected: result.guestsAffected as number,
    deactivatedRuleIds: result.deactivatedRuleIds as string[],
    summary: result.summary,
  };
  return { repairId: repair.repairId, eventId: repair.eventId, planId: repair.planId,
    resultPlanId: repair.resultPlanId, sourceRevision: repair.sourceRevision as number | null,
    decision: repair.decision as StoredRepair["decision"], delta: repair.delta as unknown as Delta,
    result: decodedResult, createdAt: repair.createdAt };
}

function decodeList<T>(value: unknown, key: string, decoder: Decoder<T>): T[] {
  const payload = object(value, "response");
  if (!Array.isArray(payload[key])) throw new ApiError("invalid_response", "The service returned an invalid list.");
  return (payload[key] as unknown[]).map(decoder);
}

function errorFromResponse(value: unknown, status: number, headers?: Headers): ApiError {
  let code = "http_error";
  let message = `The service returned HTTP ${status}.`;
  if (typeof value === "object" && value !== null && "error" in value) {
    const details = (value as { error?: unknown }).error;
    if (typeof details === "object" && details !== null) {
      const error = details as { code?: unknown; message?: unknown; issues?: unknown };
      if (string(error.code)) code = error.code;
      if (Array.isArray(error.issues)) {
        const issue = error.issues.find((item: unknown) => typeof item === "object" && item !== null && "message" in item) as { message?: unknown } | undefined;
        if (issue && string(issue.message)) message = issue.message;
      } else if (string(error.message)) message = error.message;
    }
  }
  if (status === 409 || code === "revision_conflict" || code === "invalid_operation" || code === "idempotency_key_reused") {
    const conflictMessage = code === "revision_conflict"
      ? "This event changed since you loaded it. Refresh the event before continuing."
      : code === "idempotency_key_reused"
        ? "This idempotency key was already used for a different request. Start a new operation with a new key."
        : code === "invalid_operation"
          ? "This operation is not valid in the current state. Refresh the event or repair history before continuing."
          : "The request conflicts with the current state. Refresh and try again.";
    return new ApiError("conflict", conflictMessage, status, code);
  }
  if (code === "acceptance_committed_response_unavailable") {
    return new ApiError("committed", "The operation may have completed, but its confirmation could not be retrieved.", status, code);
  }
  if (status === 401) return new ApiError("authentication", "Sign in is required to continue.", status, code);
  if (status === 403) return new ApiError("authorization", "You do not have permission to perform this action.", status, code);
  if (status === 404) return new ApiError("not_found", "The requested event or record could not be found.", status, code);
  if (status === 429) {
    const rawRetryAfter = headers?.get("Retry-After") ?? null;
    const parsedSeconds = rawRetryAfter === null ? undefined : Number(rawRetryAfter);
    const retryDate = rawRetryAfter === null ? Number.NaN : Date.parse(rawRetryAfter);
    const retryAfterSeconds = parsedSeconds !== undefined && Number.isFinite(parsedSeconds) && parsedSeconds >= 0
      ? Math.ceil(parsedSeconds)
      : Number.isFinite(retryDate) ? Math.max(0, Math.ceil((retryDate - Date.now()) / 1000)) : undefined;
    return new ApiError("rate_limited", "The service is receiving too many requests. Try again after the indicated delay.", status, code, retryAfterSeconds);
  }
  if (status === 400 || code === "validation_error" || code === "invalid_request") {
    return new ApiError("validation", message, status, code);
  }
  if (status >= 500) return new ApiError("server", "The service could not complete the request.", status,
    "server_error", undefined, "http_server_error");
  return new ApiError("unknown", "The service returned an unclassified error.", status, "http_error", undefined, "unclassified_http_error");
}

async function requestJSON<T>(url: string, decoder: Decoder<T>, init?: RequestInit, timeoutMs = 15_000): Promise<T> {
  const controller = new AbortController();
  const originalSignal = init?.signal;
  let rejectTimeout: (reason: ApiError) => void = () => undefined;
  let rejectAbort: (reason: ApiError) => void = () => undefined;
  const timeout = new Promise<never>((_resolve, reject) => { rejectTimeout = reject; });
  const aborted = new Promise<never>((_resolve, reject) => { rejectAbort = reject; });
  const onAbort = () => {
    controller.abort();
    rejectAbort(new ApiError("aborted", "The request was cancelled."));
  };
  if (originalSignal?.aborted) onAbort();
  else originalSignal?.addEventListener("abort", onAbort, { once: true });
  const timeoutId = globalThis.setTimeout(() => {
    controller.abort();
    rejectTimeout(new ApiError("timeout", "The request timed out. Retry when the service is available."));
  }, timeoutMs);
  const request = (async () => {
    let response: Response;
    try {
      response = await fetch(url, { ...init, signal: controller.signal });
    } catch {
      if (originalSignal?.aborted) throw new ApiError("aborted", "The request was cancelled.");
      throw new ApiError("network", "Could not reach the local application service.");
    }
    const text = await response.text();
    let payload: unknown;
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      if (!response.ok) throw errorFromResponse(null, response.status, response.headers);
      throw new ApiError("invalid_response", "The service returned data that was not valid JSON.", response.status);
    }
    if (!response.ok) throw errorFromResponse(payload, response.status, response.headers);
    return decoder(payload);
  })();
  try {
    return await Promise.race([request, timeout, aborted]);
  } catch (cause) {
    if (cause instanceof ApiError) throw cause;
    if (originalSignal?.aborted) throw new ApiError("aborted", "The request was cancelled.");
    throw new ApiError("network", "The response could not be read from the local application service.");
  } finally {
    globalThis.clearTimeout(timeoutId);
    originalSignal?.removeEventListener("abort", onAbort);
  }
}

function jsonBody(body: object, method = "POST"): RequestInit {
  return { method, headers: { "content-type": "application/json" }, body: JSON.stringify(body) };
}

const eventFromEnvelope: Decoder<StoredEvent> = (value) => decodeEvent(object(value, "response").event);
const planFromEnvelope: Decoder<StoredPlan> = (value) => decodePlan(object(value, "response").plan);
const repairFromEnvelope: Decoder<StoredRepair> = (value) => decodeRepair(object(value, "response").repair);

export async function listEvents(): Promise<StoredEventSummary[]> {
  return requestJSON("/events", (value) => decodeList(value, "events", decodeEventSummary));
}

export async function loadEvent(eventId: string): Promise<StoredEvent> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}`, eventFromEnvelope);
}

export async function createEvent(name: string, date: string | null, problem: SolverProblem): Promise<StoredEvent> {
  return requestJSON("/events", eventFromEnvelope, jsonBody({ id: crypto.randomUUID(), name, date, problem }));
}

export async function updateEvent(
  event: Pick<StoredEvent, "id" | "name" | "date" | "revision">,
  problem: SolverProblem,
): Promise<StoredEvent> {
  return requestJSON(`/events/${encodeURIComponent(event.id)}`, eventFromEnvelope,
    jsonBody({ name: event.name, date: event.date, problem, revision: event.revision }, "PUT"));
}

export async function savePlan(eventId: string, problem: SolverProblem, solution: SolverSolution): Promise<StoredPlan> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/plans`, planFromEnvelope,
    jsonBody({ problem, solution }));
}

export async function acceptPlan(eventId: string, planId: string, revision: number): Promise<StoredPlan> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(planId)}/accept`, planFromEnvelope, jsonBody({ revision }));
}

export async function listPlans(eventId: string): Promise<StoredPlan[]> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/plans`, (value) => decodeList(value, "plans", decodePlan));
}

export async function saveRepair(
  eventId: string,
  delta: Delta,
  result: RepairResult,
  planId: string | undefined,
  sourceRevision: number,
): Promise<StoredRepair> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/repairs`, repairFromEnvelope,
    jsonBody({ delta, result, planId, sourceRevision }));
}

export async function listRepairs(eventId: string): Promise<StoredRepair[]> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/repairs`, (value) => decodeList(value, "repairs", decodeRepair));
}

export async function acceptRepair(
  eventId: string,
  repairId: string,
  revision: number,
): Promise<AcceptedRepair> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(repairId)}/accept`, (value) => {
    const response = object(value, "accepted repair");
    return {
      event: decodeEvent(response.event),
      plan: decodePlan(response.plan),
      repair: decodeRepair(response.repair),
    };
  }, jsonBody({ revision }));
}

export async function rejectRepair(eventId: string, repairId: string): Promise<StoredRepair> {
  return requestJSON(`/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(repairId)}/reject`, repairFromEnvelope, jsonBody({}));
}

export async function solveSeating(problem: SolverProblem, variant: SolverVariant, signal?: AbortSignal): Promise<SolverSolution> {
  return requestJSON("/api", decodeSolution,
    { ...jsonBody({ operation: "solve", problem, variant }), signal }, 120_000);
}

export async function repairSeating(
  problem: SolverProblem,
  previousSolution: SolverSolution,
  delta: Delta,
  signal?: AbortSignal,
): Promise<RepairResult> {
  return requestJSON("/api", (value) => {
    const result = object(value, "repair result");
    if (!["PROPOSED", "INFEASIBLE", "ERROR"].includes(String(result.status))
      || !stringMap(result.previousAssignments) || !stringMap(result.updatedAssignments)
      || !finiteNumber(result.guestsAffected) || !string(result.summary)) {
      throw new ApiError("invalid_response", "The service returned an invalid repair result.");
    }
    decodeProblem(result.problem);
    decodeSolution(result.solution);
    object(result.diff, "repair diff");
    return result as unknown as RepairResult;
  }, { ...jsonBody({ operation: "repair", problem, previousSolution, delta }), signal }, 120_000);
}

export function apiErrorMessage(cause: unknown, fallback: string): string {
  if (!(cause instanceof ApplicationApiError)) return fallback;
  if (cause.kind === "network") return cause.diagnosticCategory === "cloud_network_error"
    ? "The cloud service is unreachable. Check the configured API endpoint and try again."
    : "The local service is unreachable. Check that the Python adapter is running.";
  if (cause.kind === "timeout") return cause.diagnosticCategory === "cloud_timeout"
    ? "The cloud request timed out. Refresh its status before submitting it again."
    : "The request timed out. The result was not confirmed; retry to check again.";
  if (cause.kind === "validation") return `The request needs correction: ${cause.message}`;
  if (cause.kind === "conflict") return cause.message;
  if (cause.kind === "authentication") return "Your session has expired. Sign in again to continue.";
  if (cause.kind === "authorization") return "You do not have permission to perform this action.";
  if (cause.kind === "not_found") return "The requested event or record could not be found.";
  if (cause.kind === "rate_limited") return cause.retryAfterSeconds === undefined
    ? "The service is busy. Wait briefly and try again."
    : `The service is busy. Try again in ${cause.retryAfterSeconds} seconds.`;
  if (cause.kind === "unsupported") return cause.message;
  if (cause.kind === "unknown") return fallback;
  if (cause.kind === "committed") return "Acceptance committed, but confirmation could not be loaded. Reload the event and repair history before retrying.";
  if (cause.kind === "invalid_response") return "The service returned an invalid response. Your current edits are still in memory.";
  if (cause.kind === "aborted") return "The request was cancelled.";
  return cause.message || fallback;
}
