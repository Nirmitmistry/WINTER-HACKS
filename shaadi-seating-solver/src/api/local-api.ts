import type {
  EventDetail, EventRevision, EventSummary, JobResponse, JobSubmission,
  PlanDetail, PlanSummary, RepairHistoryItem, RepairHistoryPage, RepairProposal, SeatingApi,
} from "./domain.js";
import { ApiError, acceptPlan, acceptRepair, createEvent, listEvents, listPlans, listRepairs,
  loadEvent, rejectRepair, repairSeating, savePlan, saveRepair, solveSeating, updateEvent, type StoredEvent,
  type StoredEventSummary, type StoredPlan, type StoredRepair } from "./client.js";

export interface LocalWorkflowOperations {
  listEvents: typeof listEvents;
  createEvent: typeof createEvent;
  loadEvent: typeof loadEvent;
  updateEvent: typeof updateEvent;
  listPlans: typeof listPlans;
  acceptPlan: typeof acceptPlan;
  listRepairs: typeof listRepairs;
  acceptRepair: typeof acceptRepair;
  rejectRepair: typeof rejectRepair;
  solveSeating: typeof solveSeating;
  repairSeating: typeof repairSeating;
  savePlan: typeof savePlan;
  saveRepair: typeof saveRepair;
}

export interface LocalAppApi extends SeatingApi {
  readonly legacy: LocalWorkflowOperations;
}

const unsupported = (operation: string): never => {
  throw new ApiError("unsupported", `${operation} is not available through the local SQLite API.`, undefined, "unsupported_local_operation");
};

function eventSummaryFromLocal(event: StoredEventSummary): EventSummary {
  return { eventId: event.id, name: event.name, date: event.date, revision: event.revision,
    createdAt: event.createdAt, updatedAt: event.updatedAt };
}

function planSummaryFromLocal(plan: StoredPlan): PlanSummary {
  return { planId: plan.id, eventId: plan.eventId, version: plan.version,
    solverStatus: plan.status, accepted: plan.accepted, sourceRevision: null, createdAt: plan.createdAt };
}

function planDetailFromLocal(plan: StoredPlan): PlanDetail {
  return { ...planSummaryFromLocal(plan), problem: plan.problem, solution: plan.solution };
}

function eventDetailFromLocal(event: StoredEvent): EventDetail {
  return {
    eventId: event.id, name: event.name, date: event.date, revision: event.revision,
    createdAt: event.createdAt, updatedAt: event.updatedAt, problem: event.problem,
    acceptedPlanId: event.latestAcceptedPlan?.id ?? null,
    latestAcceptedPlan: event.latestAcceptedPlan ? planSummaryFromLocal(event.latestAcceptedPlan) : null,
  };
}

function repairFromLocal(repair: StoredRepair): RepairProposal {
  return {
    repairId: repair.repairId,
    eventId: repair.eventId,
    jobId: null,
    status: repair.result.status,
    decisionStatus: repair.decision,
    basePlanId: repair.planId,
    sourceRevision: repair.sourceRevision,
    candidatePlanId: repair.resultPlanId,
    createdAt: repair.createdAt,
    decisionAt: null,
    result: repair.result,
  };
}

function repairHistoryItemFromLocal(repair: StoredRepair): RepairHistoryItem {
  const detail = repairFromLocal(repair);
  return {
    repairId: detail.repairId, eventId: detail.eventId, jobId: detail.jobId,
    status: detail.status, decisionStatus: detail.decisionStatus, basePlanId: detail.basePlanId,
    sourceRevision: detail.sourceRevision, candidatePlanId: detail.candidatePlanId,
    createdAt: detail.createdAt, decisionAt: detail.decisionAt,
  };
}

function paginate(items: StoredRepair[], limit: number, cursor?: string): RepairHistoryPage {
  const safeLimit = Number.isInteger(limit) && limit > 0 ? Math.min(limit, 100) : 50;
  const offset = cursor === undefined ? 0 : Number(cursor);
  if (!Number.isInteger(offset) || offset < 0 || offset > items.length) {
    throw new ApiError("validation", "The repair history cursor is invalid.", 400, "invalid_cursor");
  }
  const page = items.slice(offset, offset + safeLimit).map(repairHistoryItemFromLocal);
  const nextOffset = offset + page.length;
  return { items: page, nextCursor: nextOffset < items.length ? String(nextOffset) : null };
}

/**
 * Compatibility adapter for the existing local Python/SQLite routes. Cloud-only
 * job and event-revision operations fail explicitly; the existing synchronous
 * solver and persistence operations remain available through `legacy` and are
 * never represented as fake asynchronous jobs.
 */
export const localApi: LocalAppApi = {
  capabilities: {
    eventRevisionReads: false,
    eventCreateIdempotency: false,
    serverPaginatedRepairHistory: false,
    asynchronousJobs: false,
  },
  events: {
    async list() { return (await listEvents()).map(eventSummaryFromLocal); },
    async create(command) {
      if (command.idempotencyKey !== undefined) return unsupported("Idempotent event creation");
      return eventDetailFromLocal(await createEvent(command.name, command.date, command.problem));
    },
    async get(eventId) { return eventDetailFromLocal(await loadEvent(eventId)); },
    async getRevision(): Promise<EventRevision> {
      return unsupported("Historical event revision reads");
    },
    async update(eventId, command) {
      return eventDetailFromLocal(await updateEvent({ id: eventId, name: command.name,
        date: command.date, revision: command.expectedRevision }, command.problem));
    },
  },
  plans: {
    async list(eventId) { return (await listPlans(eventId)).map(planSummaryFromLocal); },
    async get(eventId, planId) {
      const plan = (await listPlans(eventId)).find((candidate) => candidate.id === planId);
      if (!plan) throw new ApiError("not_found", "The requested plan could not be found.", 404, "not_found");
      return planDetailFromLocal(plan);
    },
    async accept(eventId, planId, precondition) {
      return planDetailFromLocal(await acceptPlan(eventId, planId, precondition.expectedRevision));
    },
  },
  repairs: {
    async list(eventId, query = {}) {
      const repairs = await listRepairs(eventId);
      return paginate(repairs, query.limit ?? 50, query.cursor);
    },
    async get(eventId, repairId) {
      const repair = (await listRepairs(eventId)).find((candidate) => candidate.repairId === repairId);
      if (!repair) throw new ApiError("not_found", "The requested repair could not be found.", 404, "not_found");
      return repairFromLocal(repair);
    },
    async submit(): Promise<JobSubmission> { return unsupported("Asynchronous repair job submission"); },
    async accept(eventId, repairId, precondition) {
      const accepted = await acceptRepair(eventId, repairId, precondition.expectedRevision);
      return { repair: repairHistoryItemFromLocal(accepted.repair), eventRevision: accepted.event.revision,
        acceptedPlanId: accepted.plan.id };
    },
    async reject(eventId, repairId) { return repairHistoryItemFromLocal(await rejectRepair(eventId, repairId)); },
  },
  jobs: {
    async submitSolve(): Promise<JobSubmission> { return unsupported("Asynchronous solve job submission"); },
    async get(): Promise<JobResponse> { return unsupported("Job status retrieval"); },
  },
  legacy: {
    listEvents, createEvent, loadEvent, updateEvent, listPlans, acceptPlan, listRepairs,
    acceptRepair, rejectRepair, solveSeating, repairSeating, savePlan, saveRepair,
  },
};
