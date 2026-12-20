import type {
  EventDetail, EventRevision, EventSummary, JobDiagnostics, JobResponse, JobResult,
  JobStatus, JobSubmission, JobType, PlanDetail, PlanSummary,
  RepairDecisionResult, RepairHistoryItem, RepairHistoryPage, RepairProposal,
  SafeJobErrorCode,
} from "./domain.js";
import { ApplicationApiError, SAFE_JOB_ERROR_CODES } from "./domain.js";
import type { Delta, RepairResult, SolverProblem, SolverSolution } from "./types.js";
import { decodeRepairResult as decodeRepairResultPayload, decodeSolverProblem, decodeSolverSolution, DomainPayloadError } from "./validation.js";

/** Cloud HTTP wire shapes from docs/CLOUD_API_CONTRACT.md; no HTTP client is implemented here. */

export interface CloudEventSummaryDto {
  eventId: string;
  name: string;
  date: string | null;
  revision: number;
  createdAt: string;
  updatedAt: string;
}

export interface CloudEventDetailDto extends CloudEventSummaryDto {
  problem: SolverProblem;
  acceptedPlanId: string | null;
}

export interface CloudEventRevisionDto {
  eventId: string;
  revision: number;
  createdAt: string;
  problem: SolverProblem;
}

export interface CloudEventWriteDto {
  name: string;
  date: string | null;
  problem: SolverProblem;
}

export interface CloudSolveJobRequestDto {
  variant: "balanced" | "warmth_first" | "affinity_first";
}

export interface CloudRepairJobRequestDto {
  basePlanId: string;
  delta: Delta;
}

export interface CloudJobSubmissionDto {
  jobId: string;
  eventId: string;
  jobType: JobType;
  status: "QUEUED";
  sourceRevision: number;
  statusUrl: string;
}

export interface CloudRepairAcceptanceDto {
  repair: CloudRepairHistoryItemDto;
  candidatePlanId: string;
  resultingRevision: number;
}

export interface CloudJobEnvelopeDto {
  jobId: string;
  eventId: string;
  jobType: JobType;
  status: JobStatus;
  sourceRevision: number;
  createdAt: string;
  result: JobResult | null;
  error: { code: SafeJobErrorCode; message: string } | null;
  diagnostics?: JobDiagnostics | null;
}

export interface CloudPlanSummaryDto {
  planId: string;
  eventId: string;
  version: number;
  solverStatus: SolverSolution["status"];
  sourceRevision: number;
  accepted: boolean;
  createdAt: string;
}

export interface CloudPlanDetailDto extends CloudPlanSummaryDto {
  problem: SolverProblem;
  solution: SolverSolution;
}

export interface CloudRepairHistoryItemDto {
  repairId: string;
  eventId: string;
  jobId: string;
  status: "PROPOSED";
  decisionStatus: "PENDING" | "ACCEPTED" | "REJECTED";
  basePlanId: string;
  sourceRevision: number;
  candidatePlanId: string | null;
  createdAt: string;
  decisionAt: string | null;
}

export interface CloudRepairDetailDto extends CloudRepairHistoryItemDto {
  result: RepairResult | null;
}

export interface CloudRepairHistoryPageDto {
  repairs: CloudRepairHistoryItemDto[];
  nextCursor: string | null;
}

export interface CloudErrorDto {
  error: {
    code: string;
    message: string;
    requestId?: string;
    issues?: Array<{ field: string; code: string; resolutions?: string[] }>;
  };
}

const jobStatuses: readonly JobStatus[] = [
  "QUEUED", "DISPATCHING", "RUNNING", "SUCCEEDED", "INFEASIBLE", "FAILED", "CANCELLED", "STALE",
];
const safeJobErrorCodes: readonly SafeJobErrorCode[] = [
  ...SAFE_JOB_ERROR_CODES,
];

function record(value: unknown, label = "response"): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new ApplicationApiError("invalid_response", `The cloud API returned an invalid ${label}.`);
  }
  return value as Record<string, unknown>;
}

function nonemptyString(value: unknown): value is string {
  return typeof value === "string" && value.length > 0;
}

function positiveInteger(value: unknown): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 1;
}

function timestamp(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && Number.isFinite(Date.parse(value));
}

function invalidResponse(message: string): never {
  throw new ApplicationApiError("invalid_response", message);
}

function decodeProblem(value: unknown): SolverProblem {
  try { return decodeSolverProblem(value); }
  catch (error) {
    if (error instanceof DomainPayloadError) invalidResponse("The cloud API returned an invalid event problem.");
    throw error;
  }
}

function decodeSolution(value: unknown): SolverSolution {
  try { return decodeSolverSolution(value); }
  catch (error) {
    if (error instanceof DomainPayloadError) invalidResponse("The cloud API returned an invalid solver result.");
    throw error;
  }
}

function decodeRepairResult(value: unknown): RepairResult {
  try { return decodeRepairResultPayload(value); }
  catch (error) {
    if (error instanceof DomainPayloadError) invalidResponse("The cloud API returned an invalid repair result.");
    throw error;
  }
}

function decodeJobResult(value: unknown): JobResult {
  const result = record(value, "job result");
  if (result.kind === "plan" && nonemptyString(result.planId)
    && (result.solverStatus === "optimal" || result.solverStatus === "feasible")) {
    return { kind: "plan", planId: result.planId, solverStatus: result.solverStatus };
  }
  if (result.kind === "repair_proposal" && nonemptyString(result.repairId)
    && nonemptyString(result.candidatePlanId)
    && (result.solverStatus === "optimal" || result.solverStatus === "feasible")) {
    return { kind: "repair_proposal", repairId: result.repairId,
      candidatePlanId: result.candidatePlanId, solverStatus: result.solverStatus };
  }
  if (result.kind === "solver_result") {
    const solution = decodeSolution(result.solution);
    if (solution.status === "infeasible") {
      return { kind: "solver_result", solution };
    }
  }
  return invalidResponse("The cloud API returned an invalid job result.");
}

export function decodeCloudJobEnvelope(value: unknown): JobResponse {
  const dto = record(value);
  if (!nonemptyString(dto.jobId) || !nonemptyString(dto.eventId)
    || (dto.jobType !== "solve" && dto.jobType !== "repair")
    || typeof dto.status !== "string" || !jobStatuses.includes(dto.status as JobStatus)
    || !Number.isInteger(dto.sourceRevision) || (dto.sourceRevision as number) < 1
    || !timestamp(dto.createdAt)) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid job envelope.");
  }

  const result = dto.result === null ? null : decodeJobResult(dto.result);
  let error: JobResponse["error"] = null;
  if (dto.error !== null) {
    const errorDto = record(dto.error);
    if (typeof errorDto.code !== "string" || !safeJobErrorCodes.includes(errorDto.code as SafeJobErrorCode)
      || typeof errorDto.message !== "string") {
      throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid job error.");
    }
    error = { code: errorDto.code as SafeJobErrorCode, message: errorDto.message as string };
  }

  let diagnostics: JobDiagnostics | null | undefined;
  if (dto.diagnostics === null) diagnostics = null;
  else if (dto.diagnostics !== undefined) {
    const diagnosticDto = record(dto.diagnostics);
    if (!Array.isArray(diagnosticDto.reasons) || !diagnosticDto.reasons.every((item) => typeof item === "string")
      || !Array.isArray(diagnosticDto.suggestions) || !diagnosticDto.suggestions.every((item) => typeof item === "string")
      || !Array.isArray(diagnosticDto.relaxedGroups) || !diagnosticDto.relaxedGroups.every((item) => typeof item === "string")) {
      throw new ApplicationApiError("invalid_response", "The cloud API returned invalid diagnostics.");
    }
    diagnostics = diagnosticDto as unknown as JobDiagnostics;
  }

  if (result !== null && error !== null) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned a job with both result and error.");
  }
  if (dto.status === "INFEASIBLE" && (result?.kind !== "solver_result" || result.solution.status !== "infeasible")) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an infeasible job without a proven infeasible result.");
  }
  if ((dto.status === "FAILED" || dto.status === "STALE") && (error === null || result !== null)) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid terminal job outcome.");
  }
  if (dto.status === "SUCCEEDED" && result?.kind !== "plan" && result?.kind !== "repair_proposal") {
    throw new ApplicationApiError("invalid_response", "The cloud API returned a successful job without a result reference.");
  }
  if (["QUEUED", "DISPATCHING", "RUNNING"].includes(String(dto.status))
    && (result !== null || error !== null)) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned a nonterminal job with a terminal outcome.");
  }
  if (dto.status === "INFEASIBLE" && error !== null) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an infeasible job with an error.");
  }
  if (dto.status === "SUCCEEDED"
    && ((dto.jobType === "solve" && result?.kind !== "plan")
      || (dto.jobType === "repair" && result?.kind !== "repair_proposal"))) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned a result for the wrong job type.");
  }
  if (result?.kind === "plan" && result.planId === dto.jobId) {
    throw new ApplicationApiError("invalid_response", "The cloud API reused the job ID as a plan ID.");
  }
  if (result?.kind === "repair_proposal"
    && (result.repairId === dto.jobId || result.candidatePlanId === dto.jobId || result.candidatePlanId === result.repairId)) {
    throw new ApplicationApiError("invalid_response", "The cloud API reused a repair, candidate plan, or job ID.");
  }
  if (dto.status === "CANCELLED" && (result !== null || error !== null)) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid cancelled job outcome.");
  }

  return {
    jobId: dto.jobId,
    eventId: dto.eventId,
    jobType: dto.jobType,
    status: dto.status as JobStatus,
    sourceRevision: dto.sourceRevision as number,
    createdAt: dto.createdAt,
    result,
    error,
    ...(diagnostics === undefined ? {} : { diagnostics }),
  };
}

function decodeEventSummary(value: unknown): CloudEventSummaryDto {
  const dto = record(value, "event summary");
  if (!nonemptyString(dto.eventId) || !nonemptyString(dto.name)
    || !(dto.date === null || timestamp(dto.date)) || !positiveInteger(dto.revision)
    || !timestamp(dto.createdAt) || !timestamp(dto.updatedAt)) {
    return invalidResponse("The cloud API returned an invalid event summary.");
  }
  return { eventId: dto.eventId, name: dto.name, date: dto.date,
    revision: dto.revision, createdAt: dto.createdAt, updatedAt: dto.updatedAt };
}

export function cloudEventSummaryToDomain(value: unknown): EventSummary {
  return decodeEventSummary(value);
}

export function cloudEventDetailToDomain(value: unknown): EventDetail {
  const dto = record(value, "event detail");
  const summary = decodeEventSummary(dto);
  if (!(dto.acceptedPlanId === null || nonemptyString(dto.acceptedPlanId))) {
    return invalidResponse("The cloud API returned invalid event plan metadata.");
  }
  return { ...summary, problem: decodeProblem(dto.problem), acceptedPlanId: dto.acceptedPlanId };
}

export function cloudEventRevisionToDomain(value: unknown): EventRevision {
  const dto = record(value, "event revision");
  if (!nonemptyString(dto.eventId) || !positiveInteger(dto.revision) || !timestamp(dto.createdAt)) {
    return invalidResponse("The cloud API returned invalid event revision metadata.");
  }
  return { eventId: dto.eventId, revision: dto.revision, createdAt: dto.createdAt, problem: decodeProblem(dto.problem) };
}

export function cloudJobToDomain(value: unknown): JobResponse {
  return decodeCloudJobEnvelope(value);
}

export function cloudJobSubmissionToDomain(value: unknown): JobSubmission {
  const dto = record(value, "job submission");
  if (!nonemptyString(dto.jobId) || !nonemptyString(dto.eventId)
    || (dto.jobType !== "solve" && dto.jobType !== "repair") || dto.status !== "QUEUED"
    || !positiveInteger(dto.sourceRevision) || typeof dto.statusUrl !== "string"
    || dto.statusUrl.length === 0 || !dto.statusUrl.startsWith("/v1/jobs/")) {
    return invalidResponse("The cloud API returned an invalid job submission.");
  }
  return { jobId: dto.jobId, eventId: dto.eventId, jobType: dto.jobType,
    status: "QUEUED", sourceRevision: dto.sourceRevision, statusUrl: dto.statusUrl };
}

export function cloudPlanSummaryToDomain(value: unknown): PlanSummary {
  const dto = record(value, "plan summary");
  if (!nonemptyString(dto.planId) || !nonemptyString(dto.eventId) || !positiveInteger(dto.version)
    || !["optimal", "feasible", "infeasible", "error"].includes(String(dto.solverStatus))
    || !positiveInteger(dto.sourceRevision) || typeof dto.accepted !== "boolean" || !timestamp(dto.createdAt)) {
    return invalidResponse("The cloud API returned an invalid plan summary.");
  }
  return { planId: dto.planId, eventId: dto.eventId, version: dto.version,
    solverStatus: dto.solverStatus as SolverSolution["status"], sourceRevision: dto.sourceRevision,
    accepted: dto.accepted, createdAt: dto.createdAt };
}

export function cloudPlanDetailToDomain(value: unknown): PlanDetail {
  const dto = record(value, "plan detail");
  const summary = cloudPlanSummaryToDomain(dto);
  const problem = decodeProblem(dto.problem);
  const solution = decodeSolution(dto.solution);
  if (summary.solverStatus !== solution.status) {
    return invalidResponse("The cloud API returned inconsistent plan solution metadata.");
  }
  return { ...summary, problem, solution };
}

export function cloudRepairToDomain(value: unknown): RepairProposal {
  const dto = decodeCloudRepairDetail(value);
  return {
    repairId: dto.repairId,
    eventId: dto.eventId,
    jobId: dto.jobId,
    status: dto.status,
    decisionStatus: dto.decisionStatus,
    basePlanId: dto.basePlanId,
    sourceRevision: dto.sourceRevision,
    candidatePlanId: dto.candidatePlanId,
    createdAt: dto.createdAt,
    decisionAt: dto.decisionAt,
    result: dto.result,
  };
}

export function cloudRepairHistoryItemToDomain(value: unknown): RepairHistoryItem {
  const dto = decodeCloudRepairHistoryItem(value);
  return {
    repairId: dto.repairId,
    eventId: dto.eventId,
    jobId: dto.jobId,
    status: dto.status,
    decisionStatus: dto.decisionStatus,
    basePlanId: dto.basePlanId,
    sourceRevision: dto.sourceRevision,
    candidatePlanId: dto.candidatePlanId,
    createdAt: dto.createdAt,
    decisionAt: dto.decisionAt,
  };
}

export function decodeCloudRepairHistoryItem(value: unknown): CloudRepairHistoryItemDto {
  const dto = record(value, "repair history item");
  const decisions = ["PENDING", "ACCEPTED", "REJECTED"];
  const stringFields = [dto.repairId, dto.eventId, dto.jobId, dto.basePlanId];
  if (!stringFields.every(nonemptyString) || !timestamp(dto.createdAt)
    || dto.status !== "PROPOSED" || typeof dto.decisionStatus !== "string"
    || !decisions.includes(dto.decisionStatus)
    || !Number.isInteger(dto.sourceRevision) || (dto.sourceRevision as number) < 1
    || !(dto.candidatePlanId === null || (typeof dto.candidatePlanId === "string" && dto.candidatePlanId.length > 0))
    || !(dto.decisionAt === null || timestamp(dto.decisionAt))) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid repair history item.");
  }
  if (dto.repairId === dto.jobId || dto.candidatePlanId === dto.jobId || dto.candidatePlanId === dto.repairId) {
    throw new ApplicationApiError("invalid_response", "The cloud API reused a repair, candidate plan, or job ID.");
  }
  return dto as unknown as CloudRepairHistoryItemDto;
}

function decodeCloudRepairDetail(value: unknown): CloudRepairDetailDto {
  const dto = record(value, "repair detail");
  const history = decodeCloudRepairHistoryItem(dto);
  const result = dto.result === null ? null : decodeRepairResult(dto.result);
  if (result !== null && result.status !== "PROPOSED") {
    return invalidResponse("The cloud API returned an invalid repair proposal result.");
  }
  return { ...history, result };
}

export function cloudRepairHistoryPageToDomain(value: unknown): RepairHistoryPage {
  const dto = record(value, "repair history page");
  if (!Array.isArray(dto.repairs)
    || !(dto.nextCursor === null || (typeof dto.nextCursor === "string" && dto.nextCursor.length > 0))) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid repair history page.");
  }
  return {
    items: dto.repairs.map((item) => cloudRepairHistoryItemToDomain(decodeCloudRepairHistoryItem(item))),
    nextCursor: dto.nextCursor,
  };
}

export function cloudRepairAcceptanceToDomain(value: unknown, expectedRevision: number): RepairDecisionResult {
  const dto = record(value, "repair acceptance");
  const repair = decodeCloudRepairHistoryItem(dto.repair);
  if (!positiveInteger(expectedRevision) || repair.decisionStatus !== "ACCEPTED"
    || repair.candidatePlanId !== dto.candidatePlanId || repair.sourceRevision !== expectedRevision
    || !positiveInteger(dto.resultingRevision) || dto.resultingRevision !== expectedRevision + 1) {
    return invalidResponse("The cloud API returned inconsistent repair acceptance data.");
  }
  if (!nonemptyString(dto.candidatePlanId)) {
    return invalidResponse("The cloud API returned an invalid accepted plan reference.");
  }
  return {
    repair: cloudRepairHistoryItemToDomain(repair),
    eventRevision: dto.resultingRevision as number,
    acceptedPlanId: dto.candidatePlanId,
  };
}
