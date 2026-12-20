import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  EventDetail, EventSummary, JobResponse, JobSubmission, PlanDetail, PlanSummary,
  RepairHistoryItem, RepairProposal, SeatingApi, SubmitRepairJobCommand, SubmitSolveJobCommand,
} from "./api/domain.js";
import type { Delta, Guest, Household, Need, SolverProblem, Tier } from "./api/types.js";
import { apiErrorMessage } from "./api/client.js";
import { ApplicationApiError } from "./api/domain.js";
import { decodeSolverProblem, DomainPayloadError } from "./api/validation.js";
import { useAuthentication } from "./auth/AuthProvider.js";
import wedding from "../fixtures/wedding_400.json";
import tiny from "../fixtures/tiny_feasible.json";

const FIXTURES = {
  wedding: { label: "Winter wedding · 400 guest demo", problem: wedding as SolverProblem },
  tiny: { label: "Intimate gathering · sample", problem: tiny as SolverProblem },
} as const;

type FixtureChoice = keyof typeof FIXTURES;
type AcceptanceReconciliation = "accepted" | "not_accepted" | "unavailable";
type RepairMode = "add_household" | "remove_guest" | "cancel_household";
type SubmissionAttempt =
  | { kind: "solve"; fingerprint: string; command: SubmitSolveJobCommand }
  | { kind: "repair"; fingerprint: string; command: SubmitRepairJobCommand };
type SubmissionFailure = { kind: "ambiguous" | "conflict" | "error"; message: string };
type JobRecoveryReference = { version: 1; jobId: string; eventId: string };
type JobRecoveryRead = { reference: JobRecoveryReference | null; available: boolean };
const JOB_RECOVERY_KEY = "shaadi-seating-solver:cloud-job:v1";

function readJobRecovery(): JobRecoveryRead {
  try {
    const value: unknown = JSON.parse(sessionStorage.getItem(JOB_RECOVERY_KEY) ?? "null");
    if (typeof value !== "object" || value === null || Array.isArray(value)) return { reference: null, available: true };
    const record = value as Record<string, unknown>;
    const reference = record.version === 1 && typeof record.jobId === "string" && record.jobId.length > 0
      && typeof record.eventId === "string" && record.eventId.length > 0
      ? { version: 1 as const, jobId: record.jobId, eventId: record.eventId } : null;
    return { reference, available: true };
  } catch { return { reference: null, available: false }; }
}

function writeJobRecovery(jobId: string, eventId: string): boolean {
  try {
    sessionStorage.setItem(JOB_RECOVERY_KEY, JSON.stringify({ version: 1, jobId, eventId } satisfies JobRecoveryReference));
    return true;
  } catch { return false; }
}

function clearJobRecovery(jobId?: string): void {
  try {
    if (jobId) {
      const current = readJobRecovery().reference;
      if (current?.jobId !== jobId) return;
    }
    sessionStorage.removeItem(JOB_RECOVERY_KEY);
  } catch { /* Storage may be unavailable; recovery remains server-authoritative. */ }
}

function retryablePollError(cause: unknown): boolean {
  return cause instanceof ApplicationApiError
    && ["network", "timeout", "server", "rate_limited"].includes(cause.kind);
}

function isAmbiguousResponseFailure(cause: unknown): boolean {
  return cause instanceof ApplicationApiError
    && ["network", "timeout", "server", "invalid_response"].includes(cause.kind);
}

function dateForInput(date: string | null): string {
  return date?.slice(0, 10) ?? "";
}

function isValidDateInput(date: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(date)
    && !Number.isNaN(Date.parse(`${date}T00:00:00Z`))
    && new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) === date;
}

function eventFingerprint(name: string, date: string | null, problem: SolverProblem): string {
  return JSON.stringify({ name, date, problem });
}

function newIdempotencyKey(): string {
  if (typeof crypto === "undefined" || typeof crypto.randomUUID !== "function") {
    throw new ApplicationApiError("configuration", "This browser cannot create a secure job idempotency key.");
  }
  return crypto.randomUUID();
}

function isAmbiguousSubmissionFailure(cause: unknown): boolean {
  return cause instanceof ApplicationApiError
    && ["network", "timeout", "server", "invalid_response", "rate_limited"].includes(cause.kind);
}

function uniqueGeneratedId(prefix: string, existing: ReadonlySet<string>): string {
  if (typeof crypto === "undefined" || typeof crypto.randomUUID !== "function") {
    throw new ApplicationApiError("configuration", "This browser cannot create secure guest identifiers.");
  }
  for (let attempt = 0; attempt < 8; attempt += 1) {
    const id = `${prefix}_${crypto.randomUUID()}`;
    if (!existing.has(id)) return id;
  }
  throw new ApplicationApiError("configuration", "Could not generate a unique identifier for this repair request.");
}

function isTerminalJob(status: JobResponse["status"]): boolean {
  return ["SUCCEEDED", "INFEASIBLE", "FAILED", "CANCELLED", "STALE"].includes(status);
}

function repairHistoryStatus(item: RepairHistoryItem, event: EventDetail | null): string {
  if (item.decisionStatus === "PENDING" && event
    && (item.sourceRevision !== event.revision || item.basePlanId !== (event.latestAcceptedPlan?.planId ?? event.acceptedPlanId))) {
    return "STALE";
  }
  return item.decisionStatus;
}

function isAcceptableRepair(proposal: RepairProposal, event: EventDetail | null): boolean {
  return event !== null && proposal.status === "PROPOSED" && proposal.decisionStatus === "PENDING"
    && proposal.candidatePlanId !== null && proposal.sourceRevision === event.revision
    && proposal.basePlanId === (event.latestAcceptedPlan?.planId ?? event.acceptedPlanId)
    && proposal.result?.status === "PROPOSED"
    && ["optimal", "feasible"].includes(proposal.result.solution.status)
    && proposal.result.solution.metrics?.violations === 0;
}

function jobStatusLabel(job: JobResponse): string {
  if (job.status !== "FAILED" || !job.error) return job.status;
  if (job.error.code.includes("TIMEOUT") || job.error.code.includes("TIMED_OUT")) return "FAILED · timed out";
  if (job.error.code.includes("ABORTED")) return "FAILED · aborted";
  return `FAILED · ${job.error.code.toLowerCase().replaceAll("_", " ")}`;
}

function normalizeProblemForWrite(value: unknown): SolverProblem {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return decodeSolverProblem(value);
  const source = value as Record<string, unknown>;
  const guests = Array.isArray(source.guests) ? source.guests : [];
  const options = typeof source.options === "object" && source.options !== null && !Array.isArray(source.options)
    ? source.options as Record<string, unknown> : {};
  const configuredWheelchairCost = options.wheelchairSeatCost;
  const wheelchairSeatCost = Number.isSafeInteger(configuredWheelchairCost) && Number(configuredWheelchairCost) > 0
    ? Number(configuredWheelchairCost) : 2;
  const guestsById = new Map<string, Record<string, unknown>>();
  for (const item of guests) {
    if (typeof item === "object" && item !== null && !Array.isArray(item)) {
      const guest = item as Record<string, unknown>;
      if (typeof guest.id === "string") guestsById.set(guest.id, guest);
    }
  }
  const households = Array.isArray(source.households) ? source.households.map((item) => {
    if (typeof item !== "object" || item === null || Array.isArray(item)) return item;
    const household = item as Record<string, unknown>;
    if (!Array.isArray(household.guestIds) || !household.guestIds.every((id) => typeof id === "string")) return item;
    const guestIds = household.guestIds as string[];
    const seatCost = guestIds.reduce((total, guestId) => {
      const guest = guestsById.get(guestId);
      const needs = Array.isArray(guest?.needs) ? guest.needs : [];
      return total + (needs.includes("wheelchair") ? wheelchairSeatCost : 1);
    }, 0);
    return { ...household, size: guestIds.length, seatCost };
  }) : source.households;
  return decodeSolverProblem({ ...source, households });
}

export function CloudWorkspace({ api }: { api: SeatingApi }) {
  const auth = useAuthentication();
  const [events, setEvents] = useState<EventSummary[]>([]);
  const [event, setEvent] = useState<EventDetail | null>(null);
  const [selectedEventId, setSelectedEventId] = useState("");
  const [plans, setPlans] = useState<PlanSummary[]>([]);
  const [selectedPlanId, setSelectedPlanId] = useState("");
  const [plan, setPlan] = useState<PlanDetail | null>(null);
  const [proposal, setProposal] = useState<RepairProposal | null>(null);
  const [repairHistory, setRepairHistory] = useState<RepairHistoryItem[]>([]);
  const [repairHistoryCursor, setRepairHistoryCursor] = useState<string | null>(null);
  const [selectedRepairId, setSelectedRepairId] = useState("");
  const [repairHistoryLoading, setRepairHistoryLoading] = useState(false);
  const [repairHistoryMoreLoading, setRepairHistoryMoreLoading] = useState(false);
  const [repairHistoryError, setRepairHistoryError] = useState("");
  const [repairDetailLoading, setRepairDetailLoading] = useState(false);
  const [repairDetailError, setRepairDetailError] = useState("");
  const [repairDecisionAction, setRepairDecisionAction] = useState<"accept" | "reject" | null>(null);
  const [repairDecisionError, setRepairDecisionError] = useState("");
  const [repairDecisionSuccess, setRepairDecisionSuccess] = useState("");
  const [repairDecisionNeedsReconcile, setRepairDecisionNeedsReconcile] = useState(false);
  const [submission, setSubmission] = useState<JobSubmission | null>(null);
  const [job, setJob] = useState<JobResponse | null>(null);
  const [jobRefreshError, setJobRefreshError] = useState("");
  const [pollRetryAfter, setPollRetryAfter] = useState<number | undefined>();
  const [pollRetryCount, setPollRetryCount] = useState(0);
  const [pollPaused, setPollPaused] = useState(false);
  const [recoveryNotice, setRecoveryNotice] = useState("");
  const [recoveryBusy, setRecoveryBusy] = useState(false);
  const [recoveryRetry, setRecoveryRetry] = useState(0);
  const [submissionAttempt, setSubmissionAttempt] = useState<SubmissionAttempt | null>(null);
  const [submissionFailure, setSubmissionFailure] = useState<SubmissionFailure | null>(null);
  const [submittingKind, setSubmittingKind] = useState<SubmissionAttempt["kind"] | null>(null);
  const [repairMode, setRepairMode] = useState<RepairMode>("add_household");
  const [lateHouseholdName, setLateHouseholdName] = useState("");
  const [lateGuestNames, setLateGuestNames] = useState("");
  const [lateSide, setLateSide] = useState<Household["side"]>("both");
  const [lateTier, setLateTier] = useState<Tier>("normal");
  const [lateNeeds, setLateNeeds] = useState<Need[]>([]);
  const [repairTargetId, setRepairTargetId] = useState("");

  const [eventsLoading, setEventsLoading] = useState(true);
  const [eventLoading, setEventLoading] = useState(false);
  const [plansLoading, setPlansLoading] = useState(false);
  const [jobLoading, setJobLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [eventListError, setEventListError] = useState("");
  const [success, setSuccess] = useState("");
  const [revisionConflict, setRevisionConflict] = useState(false);
  const [acceptanceUncertain, setAcceptanceUncertain] = useState(false);
  const [acceptanceNeedsConfirmation, setAcceptanceNeedsConfirmation] = useState(false);

  const [newEventName, setNewEventName] = useState("");
  const [newEventDate, setNewEventDate] = useState("");
  const [newEventFixture, setNewEventFixture] = useState<FixtureChoice>("tiny");
  const [creationAttempt, setCreationAttempt] = useState<{ fingerprint: string; key: string } | null>(null);

  const [draftName, setDraftName] = useState("");
  const [draftDate, setDraftDate] = useState("");
  const [draftProblem, setDraftProblem] = useState("");
  const [editOpen, setEditOpen] = useState(false);

  const eventsRequest = useRef(0);
  const eventRequest = useRef(0);
  const planListRequest = useRef(0);
  const planRequest = useRef(0);
  const jobRequest = useRef(0);
  const repairHistoryRequest = useRef(0);
  const repairDetailRequest = useRef(0);
  const repairDecisionInFlight = useRef(false);
  const jobInFlight = useRef(false);
  const recoveryStarted = useRef(false);
  const reconciledResult = useRef("");

  const eventDirty = useMemo(() => event !== null && (
    draftName !== event.name || draftDate !== dateForInput(event.date)
    || draftProblem !== JSON.stringify(event.problem, null, 2)
  ), [draftDate, draftName, draftProblem, event]);
  const acceptedBasePlanId = event?.latestAcceptedPlan?.planId ?? event?.acceptedPlanId
    ?? plans.find((item) => item.accepted)?.planId ?? null;
  const activeJob = submission !== null && (job === null || !isTerminalJob(job.status));
  const unresolvedSubmission = submissionFailure?.kind === "ambiguous" || submissionFailure?.kind === "conflict";
  const jobDiagnostics = job?.diagnostics
    ?? (job?.result?.kind === "solver_result" ? job.result.solution.diagnostics : null);

  const refreshEvents = useCallback(async () => {
    const requestId = ++eventsRequest.current;
    setEventsLoading(true);
    setEventListError("");
    try {
      const available = await api.events.list();
      if (requestId === eventsRequest.current) setEvents(available);
    } catch (cause) {
      if (requestId === eventsRequest.current) {
        setEventListError(apiErrorMessage(cause, "Cloud events could not be loaded."));
      }
    } finally {
      if (requestId === eventsRequest.current) setEventsLoading(false);
    }
  }, [api]);

  useEffect(() => {
    if (auth.status === "authenticated") void refreshEvents();
    else {
      eventsRequest.current += 1;
      eventRequest.current += 1;
      planRequest.current += 1;
      planListRequest.current += 1;
      repairHistoryRequest.current += 1;
      repairDetailRequest.current += 1;
      jobRequest.current += 1;
      setEvents([]); setEvent(null); setSelectedEventId(""); setPlans([]); setPlan(null);
      setSelectedPlanId(""); setProposal(null); setSubmission(null); setJob(null);
      setRepairHistory([]); setRepairHistoryCursor(null); setSelectedRepairId("");
      setRepairHistoryError(""); setRepairDetailError(""); setRepairDecisionError(""); setRepairDecisionSuccess("");
      setRepairHistoryLoading(false); setRepairHistoryMoreLoading(false); setRepairDetailLoading(false);
      setRepairDecisionAction(null); setRepairDecisionNeedsReconcile(false);
      setJobRefreshError(""); setPollRetryAfter(undefined); setPollRetryCount(0); setPollPaused(false);
      setRecoveryNotice(""); setRecoveryBusy(false);
      setSubmissionAttempt(null); setSubmissionFailure(null);
      setSubmittingKind(null);
      setEventsLoading(auth.status === "loading");
      setEventLoading(false); setPlansLoading(false); setJobLoading(false); setBusy(false);
      setAcceptanceUncertain(false); setAcceptanceNeedsConfirmation(false);
      setCreationAttempt(null); setNewEventName(""); setNewEventDate("");
      setDraftName(""); setDraftDate(""); setDraftProblem(""); setError(""); setSuccess("");
    }
  }, [auth.status, refreshEvents]);

  useEffect(() => {
    if (auth.status !== "authenticated" || recoveryStarted.current) return;
    recoveryStarted.current = true;
    const stored = readJobRecovery();
    const reference = stored.reference;
    if (!stored.available) {
      setRecoveryNotice("This browser cannot access session storage. Active cloud jobs cannot be recovered automatically after refresh.");
      return;
    }
    if (!reference) return;
    setRecoveryBusy(true);
    setRecoveryNotice("Checking the previously active cloud job with the server…");
    const requestId = ++jobRequest.current;
    void api.jobs.get(reference.jobId).then((restored) => {
      if (requestId !== jobRequest.current) return;
      if (restored.jobId !== reference.jobId || restored.eventId !== reference.eventId) {
        throw new ApplicationApiError("invalid_response", "The cloud API returned a mismatched job status.");
      }
      const restoredSubmission: JobSubmission = {
        jobId: restored.jobId, eventId: restored.eventId, jobType: restored.jobType,
        status: "QUEUED", sourceRevision: restored.sourceRevision,
        statusUrl: `/v1/jobs/${encodeURIComponent(restored.jobId)}`,
      };
      setSubmission(restoredSubmission);
      setJob(restored);
      setRecoveryNotice("The previous job was checked with the server. Its current status is shown below.");
      setPollRetryCount(0); setPollPaused(false); setJobRefreshError("");
    }).catch((cause: unknown) => {
      if (requestId !== jobRequest.current) return;
      if (cause instanceof ApplicationApiError && ["not_found", "authorization", "authentication"].includes(cause.kind)) {
        setRecoveryNotice("The saved job could not be verified for this session. Check the signed-in account or open the event to review its current state.");
      } else {
        setRecoveryNotice("The previous job could not be verified yet. Retry to check its server status.");
        setJobRefreshError(apiErrorMessage(cause, "Could not verify the previous cloud job."));
      }
    }).finally(() => {
      if (requestId === jobRequest.current) setRecoveryBusy(false);
    });
  }, [api, auth.status, recoveryRetry]);

  useEffect(() => {
    if (auth.status === "authenticated") return;
    recoveryStarted.current = false;
  }, [auth.status]);

  useEffect(() => () => { jobRequest.current += 1; }, []);

  const setEventDraft = useCallback((loaded: EventDetail) => {
    setEvent(loaded);
    setDraftName(loaded.name);
    setDraftDate(dateForInput(loaded.date));
    setDraftProblem(JSON.stringify(loaded.problem, null, 2));
  }, []);

  const loadPlanDetail = useCallback(async (eventId: string, planId: string): Promise<PlanDetail | null> => {
    const requestId = ++planRequest.current;
    if (!planId) {
      setSelectedPlanId(""); setPlan(null); setPlansLoading(false);
      return null;
    }
    setSelectedPlanId(planId);
    setPlan(null);
    setPlansLoading(true);
    try {
      const loaded = await api.plans.get(eventId, planId);
      if (requestId === planRequest.current) setPlan(loaded);
      return requestId === planRequest.current ? loaded : null;
    } catch (cause) {
      if (requestId === planRequest.current) setError(apiErrorMessage(cause, "The seating plan could not be loaded."));
      return null;
    } finally {
      if (requestId === planRequest.current) setPlansLoading(false);
    }
  }, [api]);

  const loadRepairHistory = useCallback(async (
    eventId: string,
    cursor: string | null = null,
    replace = true,
  ): Promise<void> => {
    const requestId = ++repairHistoryRequest.current;
    if (replace) {
      setRepairHistoryLoading(true);
      setRepairHistoryError("");
    } else setRepairHistoryMoreLoading(true);
    try {
      const page = await api.repairs.list(eventId, { limit: 50, ...(cursor === null ? {} : { cursor }) });
      if (requestId !== repairHistoryRequest.current) return;
      if (page.items.some((item) => item.eventId !== eventId)) {
        throw new ApplicationApiError("invalid_response", "The cloud API returned repair history for another event.");
      }
      setRepairHistory((current) => {
        const merged = new Map((replace ? [] : current).map((item) => [item.repairId, item]));
        for (const item of page.items) merged.set(item.repairId, item);
        return [...merged.values()];
      });
      setRepairHistoryCursor(page.nextCursor);
      setRepairHistoryError("");
    } catch (cause) {
      if (requestId === repairHistoryRequest.current) {
        setRepairHistoryError(apiErrorMessage(cause, "Repair history could not be loaded."));
      }
    } finally {
      if (requestId === repairHistoryRequest.current) {
        setRepairHistoryLoading(false);
        setRepairHistoryMoreLoading(false);
      }
    }
  }, [api]);

  const loadRepairDetail = useCallback(async (eventId: string, item: RepairHistoryItem): Promise<void> => {
    const requestId = ++repairDetailRequest.current;
    setSelectedRepairId(item.repairId);
    setProposal(null);
    setRepairDetailError("");
    setRepairDecisionError(""); setRepairDecisionSuccess("");
    setRepairDetailLoading(true);
    try {
      const detail = await api.repairs.get(eventId, item.repairId);
      if (requestId !== repairDetailRequest.current) return;
      if (detail.eventId !== eventId || detail.repairId !== item.repairId
        || detail.jobId !== item.jobId || detail.sourceRevision !== item.sourceRevision
        || detail.basePlanId !== item.basePlanId || detail.candidatePlanId !== item.candidatePlanId) {
        throw new ApplicationApiError("invalid_response", "The cloud API returned mismatched repair details.");
      }
      setProposal(detail);
    } catch (cause) {
      if (requestId === repairDetailRequest.current) {
        setRepairDetailError(apiErrorMessage(cause, "Repair details could not be loaded."));
      }
    } finally {
      if (requestId === repairDetailRequest.current) setRepairDetailLoading(false);
    }
  }, [api]);

  const loadedEventId = event?.eventId;
  useEffect(() => {
    if (loadedEventId && loadedEventId === selectedEventId) void loadRepairHistory(loadedEventId);
  }, [loadedEventId, selectedEventId, loadRepairHistory]);

  const loadEventAndPlans = useCallback(async (eventId: string): Promise<boolean> => {
    const requestId = ++eventRequest.current;
    const planListId = ++planListRequest.current;
    repairHistoryRequest.current += 1;
    repairDetailRequest.current += 1;
    planRequest.current += 1;
    setSelectedEventId(eventId);
    setEvent(null); setPlans([]); setPlan(null); setSelectedPlanId("");
    setProposal(null);
    setRepairHistory([]); setRepairHistoryCursor(null); setSelectedRepairId("");
    setRepairHistoryError(""); setRepairDetailError(""); setRepairDecisionError(""); setRepairDecisionSuccess("");
    setRepairDecisionNeedsReconcile(false);
    setEventLoading(true); setPlansLoading(false); setError(""); setSuccess("");
    setRevisionConflict(false); setAcceptanceUncertain(false);
    try {
      const loaded = await api.events.get(eventId);
      if (requestId !== eventRequest.current) return false;
      setEventDraft(loaded);
      const availablePlans = await api.plans.list(eventId);
      if (requestId !== eventRequest.current || planListId !== planListRequest.current) return false;
      setPlans(availablePlans);
      const acceptedId = loaded.latestAcceptedPlan?.planId ?? loaded.acceptedPlanId
        ?? availablePlans.find((item) => item.accepted)?.planId ?? availablePlans[0]?.planId ?? "";
      if (acceptedId) await loadPlanDetail(eventId, acceptedId);
      return requestId === eventRequest.current;
    } catch (cause) {
      if (requestId === eventRequest.current) setError(apiErrorMessage(cause, "The selected event could not be loaded."));
      return false;
    } finally {
      if (requestId === eventRequest.current) setEventLoading(false);
    }
  }, [api, loadPlanDetail, setEventDraft]);

  const chooseEvent = (eventId: string) => {
    if (busy || eventLoading || eventDirty || acceptanceUncertain || unresolvedSubmission) return;
    if (!eventId) {
      eventRequest.current += 1; planRequest.current += 1;
      planListRequest.current += 1;
      repairHistoryRequest.current += 1; repairDetailRequest.current += 1;
      setSelectedEventId(""); setEvent(null); setPlans([]); setPlan(null); setSelectedPlanId("");
      setProposal(null); setError(""); setSuccess("");
      setRepairHistory([]); setRepairHistoryCursor(null); setSelectedRepairId("");
      setRepairHistoryError(""); setRepairDetailError(""); setRepairDecisionError(""); setRepairDecisionSuccess("");
      setRepairDecisionNeedsReconcile(false);
      return;
    }
    void loadEventAndPlans(eventId);
  };

  const createEvent = async (formEvent: React.FormEvent<HTMLFormElement>) => {
    formEvent.preventDefault();
    if (busy || activeJob || unresolvedSubmission) return;
    const name = newEventName.trim();
    const date = newEventDate || null;
    const problem = structuredClone(FIXTURES[newEventFixture].problem);
    if (eventDirty) { setError("Save or discard the current event draft before creating another event."); return; }
    if (!name) { setError("Enter a wedding event name before creating it."); return; }
    if (date && !isValidDateInput(date)) { setError("Choose a valid event date."); return; }
    const fingerprint = eventFingerprint(name, date, problem);
    let attempt = creationAttempt;
    if (!attempt || attempt.fingerprint !== fingerprint) {
      if (typeof crypto === "undefined" || typeof crypto.randomUUID !== "function") {
        setError("This browser cannot create a secure event idempotency key."); return;
      }
      attempt = { fingerprint, key: crypto.randomUUID() };
      setCreationAttempt(attempt);
    }
    setBusy(true); setError(""); setSuccess("");
    try {
      const created = await api.events.create({ name, date, problem, idempotencyKey: attempt.key });
      planListRequest.current += 1;
      planRequest.current += 1;
      repairHistoryRequest.current += 1; repairDetailRequest.current += 1;
      setCreationAttempt(null);
      setEvents((current) => [created, ...current.filter((item) => item.eventId !== created.eventId)]);
      setSelectedEventId(created.eventId); setEventDraft(created); setPlans([]); setPlan(null);
      setSelectedPlanId(""); setProposal(null);
      setRepairHistory([]); setRepairHistoryCursor(null); setSelectedRepairId("");
      setRepairHistoryError(""); setRepairDetailError(""); setRepairDecisionError(""); setRepairDecisionSuccess("");
      setRepairDecisionNeedsReconcile(false);
      setNewEventName(""); setNewEventDate("");
      setSuccess("Wedding event created.");
      const createdPlanListId = planListRequest.current;
      try {
        const createdPlans = await api.plans.list(created.eventId);
        if (createdPlanListId === planListRequest.current) setPlans(createdPlans);
      }
      catch (cause) { setError(apiErrorMessage(cause, "The event was created, but its seating plans could not be loaded.")); }
      void refreshEvents();
    } catch (cause) {
      // Retain this exact request key so an identical retry can recover an ambiguous create.
      setError(apiErrorMessage(cause, "The event could not be created. Retry the same details to check its status."));
    } finally { setBusy(false); }
  };

  const saveEvent = async (formEvent: React.FormEvent<HTMLFormElement>) => {
    formEvent.preventDefault();
    if (!event || busy || activeJob || unresolvedSubmission) return;
    const name = draftName.trim();
    if (!name) { setError("Enter an event name before saving."); return; }
    const date = draftDate || null;
    if (date && !isValidDateInput(date)) {
      setError("Choose a valid event date."); return;
    }
    let problem: SolverProblem;
    try { problem = normalizeProblemForWrite(JSON.parse(draftProblem) as unknown); }
    catch (cause) {
      setError(cause instanceof DomainPayloadError ? `Correct the seating problem: ${cause.message}` : "The seating problem must be valid JSON.");
      return;
    }
    setBusy(true); setError(""); setSuccess(""); setRevisionConflict(false);
    const eventId = event.eventId;
    const expectedRevision = event.revision;
    try {
      const saved = await api.events.update(event.eventId, {
        name, date, problem, expectedRevision,
      });
      setEventDraft(saved);
      setEvents((current) => current.map((item) => item.eventId === saved.eventId ? saved : item));
      setSuccess(`Event saved as revision ${saved.revision}.`);
      setPlansLoading(true);
      try {
        const latestPlans = await api.plans.list(saved.eventId);
        setPlans(latestPlans);
        if (selectedPlanId) await loadPlanDetail(saved.eventId, selectedPlanId);
      } catch (cause) {
        setError(apiErrorMessage(cause, "The event was saved, but its seating plans could not be refreshed."));
      } finally { setPlansLoading(false); }
    } catch (cause) {
      setError(apiErrorMessage(cause, "The event could not be saved; your draft remains available."));
      setRevisionConflict(cause instanceof ApplicationApiError && cause.kind === "conflict");
      if (isAmbiguousResponseFailure(cause)) {
        try {
          const latest = await api.events.get(eventId);
          setEvent(latest);
          setEvents((current) => current.map((item) => item.eventId === eventId ? latest : item));
          const writeAppearsCommitted = latest.revision > expectedRevision
            && latest.name === name && latest.date === date
            && JSON.stringify(latest.problem) === JSON.stringify(problem);
          if (writeAppearsCommitted) {
            setEventDraft(latest);
            setError("");
            setSuccess(`Event save confirmed at revision ${latest.revision}.`);
          } else {
            setRevisionConflict(true);
            setError("The save response was unclear. The latest server revision is loaded and your draft is preserved; compare before reloading or saving again.");
          }
        } catch {
          setRevisionConflict(true);
          setError("The save response was unclear and current server state could not be loaded. Your draft remains available; reload before trying again.");
        }
      }
    } finally { setBusy(false); setPlansLoading(false); }
  };

  const reloadLatestEvent = async () => {
    if (!event || busy || eventLoading || unresolvedSubmission) return;
    if (eventDirty && !window.confirm("Reload the latest server event and discard your unsaved draft?")) return;
    if (await loadEventAndPlans(event.eventId)) setSuccess("Latest event revision loaded from the server.");
  };

  const refreshPlans = async () => {
    if (!event || busy || plansLoading || eventDirty) return;
    setPlansLoading(true); setError("");
    const listRequestId = ++planListRequest.current;
    const currentEventRequest = eventRequest.current;
    try {
      const latestPlans = await api.plans.list(event.eventId);
      if (listRequestId !== planListRequest.current || currentEventRequest !== eventRequest.current) return;
      setPlans(latestPlans);
      if (selectedPlanId && latestPlans.some((item) => item.planId === selectedPlanId)) {
        await loadPlanDetail(event.eventId, selectedPlanId);
      } else if (selectedPlanId) {
        setSelectedPlanId(""); setPlan(null);
      }
    } catch (cause) {
      if (listRequestId === planListRequest.current && currentEventRequest === eventRequest.current) {
        setError(apiErrorMessage(cause, "The event's seating plans could not be loaded."));
      }
    }
    finally { setPlansLoading(false); }
  };

  const reconcileAcceptance = async (eventId: string, planId: string): Promise<AcceptanceReconciliation> => {
    try {
      const [latestEvent, latestPlans, latestPlan] = await Promise.all([
        api.events.get(eventId), api.plans.list(eventId), api.plans.get(eventId, planId),
      ]);
      setEventDraft(latestEvent); setPlans(latestPlans); setPlan(latestPlan); setSelectedPlanId(planId);
      setEvents((current) => current.map((item) => item.eventId === eventId ? latestEvent : item));
      const acceptedId = latestEvent.latestAcceptedPlan?.planId ?? latestEvent.acceptedPlanId;
      const accepted = latestPlan.accepted && acceptedId === planId;
      setAcceptanceUncertain(false);
      void refreshEvents();
      return accepted ? "accepted" : "not_accepted";
    } catch {
      setAcceptanceUncertain(true);
      return "unavailable";
    }
  };

  const acceptPlan = async () => {
    if (!event || !plan || busy || activeJob || eventDirty || acceptanceUncertain || unresolvedSubmission || !planAcceptable(plan, event)) return;
    if (!window.confirm(`Accept plan ${plan.planId} for ${event.name}? This updates the event's accepted seating plan.`)) return;
    setBusy(true); setError(""); setSuccess(""); setAcceptanceNeedsConfirmation(false);
    const eventId = event.eventId;
    const planId = plan.planId;
    try {
      await api.plans.accept(eventId, planId, { expectedRevision: event.revision });
      const reconciled = await reconcileAcceptance(eventId, planId);
      if (reconciled === "accepted") setSuccess("Plan acceptance confirmed from the server.");
      else if (reconciled === "not_accepted") setError("The server state was reloaded, but this plan is not currently accepted. Review the latest plan before continuing.");
      else {
        setAcceptanceNeedsConfirmation(true);
        setError("The acceptance response was unavailable and current state could not be loaded. Recheck server state before trying again.");
      }
    } catch (cause) {
      if (isAmbiguousResponseFailure(cause)) {
        const reconciled = await reconcileAcceptance(eventId, planId);
        if (reconciled === "accepted") setSuccess("Plan acceptance completed; the latest accepted state was loaded from the server.");
        else if (reconciled === "not_accepted") setError("The latest event and plan state were loaded. This plan is not currently accepted; review before submitting another acceptance.");
        else {
          setAcceptanceNeedsConfirmation(true);
          setError("The acceptance may have completed, but the server could not confirm it. Recheck server state; do not submit acceptance again yet.");
        }
      } else {
        setError(apiErrorMessage(cause, "The plan could not be accepted."));
        if (cause instanceof ApplicationApiError && cause.kind === "conflict") {
          setRevisionConflict(true);
          const reconciled = await reconcileAcceptance(eventId, planId);
          if (reconciled === "unavailable") setError("The event changed and the latest state could not be loaded. Refresh before trying again.");
        }
      }
    } finally { setBusy(false); }
  };

  const recheckAcceptance = async () => {
    if (!event || !plan || busy) return;
    setBusy(true); setError(""); setAcceptanceNeedsConfirmation(false);
    const result = await reconcileAcceptance(event.eventId, plan.planId);
    if (result === "accepted") setSuccess("Plan acceptance confirmed from the current server state.");
    else if (result === "not_accepted") setError("The latest event and plan state were loaded; this plan is not currently accepted.");
    else { setAcceptanceNeedsConfirmation(true); setError("The server state is still unavailable. Acceptance remains blocked until it can be checked."); }
    setBusy(false);
  };

  const submitAttempt = async (attempt: SubmissionAttempt) => {
    if (busy) return;
    const requestId = ++jobRequest.current;
    setBusy(true); setJobLoading(false); setError(""); setSubmissionFailure(null); setSuccess("");
    setSubmittingKind(attempt.kind);
    setSubmissionAttempt(attempt);
    try {
      const submitted = attempt.kind === "solve"
        ? await api.jobs.submitSolve(attempt.command)
        : await api.repairs.submit(attempt.command);
      if (requestId !== jobRequest.current) return;
      if (submitted.eventId !== attempt.command.eventId || submitted.jobType !== attempt.kind
        || submitted.sourceRevision !== attempt.command.expectedRevision) {
        throw new ApplicationApiError("invalid_response", "The cloud API returned a job for a different event revision.");
      }
      setSubmission(submitted); setJob(null); setProposal(null); setSubmissionAttempt(null);
      setJobRefreshError(""); setPollRetryAfter(undefined); setPollRetryCount(0); setPollPaused(false);
      setRecoveryNotice(writeJobRecovery(submitted.jobId, submitted.eventId)
        ? "Job recovery is available for this browser session."
        : "This browser could not save job recovery metadata; keep this page open to follow the job.");
      if (attempt.kind === "solve") { setPlan(null); setSelectedPlanId(""); }
      setSuccess(`${attempt.kind === "solve" ? "Solve" : "Repair"} job accepted.`);
    } catch (cause) {
      if (requestId !== jobRequest.current) return;
      const message = apiErrorMessage(cause, `Could not submit the cloud ${attempt.kind} job.`);
      const failureKind = isAmbiguousSubmissionFailure(cause) ? "ambiguous"
        : cause instanceof ApplicationApiError && cause.kind === "conflict" ? "conflict" : "error";
      setSubmissionFailure({ kind: failureKind, message });
    } finally {
      if (requestId === jobRequest.current) { setBusy(false); setSubmittingKind(null); }
    }
  };

  const submitSolve = async () => {
    if (!event || busy || activeJob || eventDirty || unresolvedSubmission) return;
    const fingerprint = JSON.stringify({ eventId: event.eventId, revision: event.revision, variant: "balanced" });
    let attempt = submissionAttempt;
    if (!attempt || attempt.kind !== "solve" || attempt.fingerprint !== fingerprint) {
      try {
        attempt = { kind: "solve", fingerprint, command: {
          eventId: event.eventId, expectedRevision: event.revision,
          variant: "balanced", idempotencyKey: newIdempotencyKey(),
        } };
      } catch (cause) { setError(apiErrorMessage(cause, "Could not prepare the cloud solve job.")); return; }
    }
    await submitAttempt(attempt);
  };

  const submitRepair = async (formEvent: React.FormEvent<HTMLFormElement>) => {
    formEvent.preventDefault();
    if (!event || busy || eventDirty || unresolvedSubmission) return;
    const acceptedPlanId = event.latestAcceptedPlan?.planId ?? event.acceptedPlanId
      ?? plans.find((item) => item.accepted)?.planId ?? null;
    if (!acceptedPlanId) {
      setError("Accept a seating plan for this event before submitting a repair.");
      return;
    }
    try {
      let kind: Delta["kind"];
      let payload: Record<string, unknown>;
      if (repairMode === "cancel_household") {
        if (!event.problem.households.some((household) => household.id === repairTargetId)) {
          setError("Choose a household from the current event to cancel."); return;
        }
        kind = "cancel"; payload = { householdId: repairTargetId };
      } else if (repairMode === "remove_guest") {
        const guest = event.problem.guests.find((item) => item.id === repairTargetId);
        const household = event.problem.households.find((item) => item.id === guest?.householdId);
        if (!guest || !household) { setError("Choose a guest from the current event to remove."); return; }
        if (household.guestIds.length === 1) {
          kind = "cancel"; payload = { householdId: household.id };
        } else {
          kind = "resize"; payload = { householdId: household.id, removeGuestIds: [guest.id] };
        }
      } else {
        const names = lateGuestNames.split(/[\n,]/).map((name) => name.trim());
        if (!lateHouseholdName.trim() || names.length === 0 || names.some((name) => !name)) {
          setError("Enter a household name and one or more guest names separated by commas or new lines."); return;
        }
        const householdIds = new Set(event.problem.households.map((household) => household.id));
        const guestIds = new Set(event.problem.guests.map((guest) => guest.id));
        const householdId = uniqueGeneratedId("H_LATE", householdIds);
        const newGuestIds = names.map(() => {
          const id = uniqueGeneratedId("G_LATE", guestIds);
          guestIds.add(id);
          return id;
        });
        const needs = [...lateNeeds];
        const wheelchairSeatCost = event.problem.options.wheelchairSeatCost;
        const wheelchairCost = Number.isSafeInteger(wheelchairSeatCost) && Number(wheelchairSeatCost) > 0
          ? Number(wheelchairSeatCost) : 2;
        const seatCost = names.reduce((total) => total + (needs.includes("wheelchair") ? wheelchairCost : 1), 0);
        const household = { id: householdId, name: lateHouseholdName.trim(), guestIds: newGuestIds,
          side: lateSide, tier: lateTier, splittable: false, size: names.length, seatCost };
        const guests: Guest[] = names.map((name, index) => ({ id: newGuestIds[index]!, name,
          householdId, needs }));
        kind = "add_household"; payload = { household, guests };
      }
      const semanticDelta = { kind, payload };
      const fingerprint = JSON.stringify({ eventId: event.eventId, revision: event.revision,
        basePlanId: acceptedPlanId, delta: semanticDelta });
      let attempt = submissionAttempt;
      if (!attempt || attempt.kind !== "repair" || attempt.fingerprint !== fingerprint) {
        const delta: Delta = { ...semanticDelta, receivedAt: new Date().toISOString() };
        attempt = { kind: "repair", fingerprint, command: {
          eventId: event.eventId, expectedRevision: event.revision, basePlanId: acceptedPlanId,
          delta, idempotencyKey: newIdempotencyKey(),
        } };
      }
      await submitAttempt(attempt);
    } catch (cause) {
      setError(apiErrorMessage(cause, "Could not prepare the cloud repair job."));
    }
  };

  const retrySubmission = async () => {
    if (submissionAttempt && submissionFailure?.kind === "ambiguous" && !busy) {
      await submitAttempt(submissionAttempt);
    }
  };

  const reloadAfterSubmissionConflict = async () => {
    if (!event || busy || eventLoading) return;
    const loaded = await loadEventAndPlans(event.eventId);
    if (loaded) void refreshEvents();
    setSubmissionFailure(null);
  };

  const reconcileJobResult = useCallback(async (resultJob: JobResponse, resultSubmission: JobSubmission) => {
    if (resultJob.status === "STALE") {
      if (selectedEventId !== resultSubmission.eventId || event?.eventId !== resultSubmission.eventId || eventDirty) return;
      const staleKey = `${resultJob.jobId}:STALE:${resultJob.sourceRevision}`;
      if (reconciledResult.current === staleKey) return;
      const staleEventRequest = eventRequest.current;
      try {
        const latestEvent = await api.events.get(resultSubmission.eventId);
        if (eventRequest.current === staleEventRequest && selectedEventId === resultSubmission.eventId && !eventDirty) {
          setEventDraft(latestEvent);
          setEvents((current) => current.map((item) => item.eventId === latestEvent.eventId ? latestEvent : item));
          reconciledResult.current = staleKey;
        }
      } catch { setJobRefreshError("The job used an older event revision. Refresh the event to review the latest version."); }
      return;
    }
    if (resultJob.status !== "SUCCEEDED" || !resultJob.result
      || selectedEventId !== resultSubmission.eventId || event?.eventId !== resultSubmission.eventId) return;
    const resultKey = `${resultJob.jobId}:${JSON.stringify(resultJob.result)}`;
    if (reconciledResult.current === resultKey) return;
    if (reconciledResult.current === `pending:${resultKey}`) return;
    reconciledResult.current = `pending:${resultKey}`;
    const eventRequestId = eventRequest.current;
    const jobRequestId = jobRequest.current;
    try {
      if (resultJob.result.kind === "plan") {
        const [latestPlans, loadedPlan] = await Promise.all([
          api.plans.list(resultSubmission.eventId),
          api.plans.get(resultSubmission.eventId, resultJob.result.planId),
        ]);
        if (jobRequestId !== jobRequest.current || eventRequestId !== eventRequest.current
          || selectedEventId !== resultSubmission.eventId) {
          if (reconciledResult.current === `pending:${resultKey}`) reconciledResult.current = "";
          return;
        }
        if (loadedPlan.eventId !== resultSubmission.eventId || loadedPlan.planId !== resultJob.result.planId
          || loadedPlan.sourceRevision !== resultJob.sourceRevision) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned a plan for a different event revision.");
        }
        setPlans(latestPlans); setSelectedPlanId(loadedPlan.planId); setPlan(loadedPlan);
        reconciledResult.current = resultKey;
      } else if (resultJob.result.kind === "repair_proposal") {
        const loadedProposal = await api.repairs.get(resultSubmission.eventId, resultJob.result.repairId);
        if (jobRequestId !== jobRequest.current || eventRequestId !== eventRequest.current
          || selectedEventId !== resultSubmission.eventId) {
          if (reconciledResult.current === `pending:${resultKey}`) reconciledResult.current = "";
          return;
        }
        if (loadedProposal.eventId !== resultSubmission.eventId || loadedProposal.repairId !== resultJob.result.repairId
          || loadedProposal.jobId !== resultJob.jobId || loadedProposal.candidatePlanId !== resultJob.result.candidatePlanId
          || loadedProposal.sourceRevision !== resultJob.sourceRevision) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned a repair proposal for a different job.");
        }
        setSelectedRepairId(loadedProposal.repairId);
        setProposal(loadedProposal);
        void loadRepairHistory(resultSubmission.eventId, null, false);
        reconciledResult.current = resultKey;
      }
      setJobRefreshError("");
    } catch (cause) {
      if (reconciledResult.current === `pending:${resultKey}`) reconciledResult.current = "";
      if (jobRequestId === jobRequest.current && eventRequestId === eventRequest.current) {
        setJobRefreshError(apiErrorMessage(cause, "The job finished, but its result could not be loaded."));
      }
    }
  }, [api, event, eventDirty, loadRepairHistory, selectedEventId, setEventDraft]);

  const refreshJob = useCallback(async (manual = false) => {
    if (!submission || jobInFlight.current || recoveryBusy) return;
    if (manual) { setPollPaused(false); setPollRetryCount(0); setJobRefreshError(""); }
    const requestId = ++jobRequest.current;
    jobInFlight.current = true;
    setJobLoading(true);
    try {
      const latest = await api.jobs.get(submission.jobId);
      if (requestId !== jobRequest.current) return;
      if (latest.eventId !== submission.eventId || latest.jobType !== submission.jobType
        || latest.jobId !== submission.jobId || latest.sourceRevision !== submission.sourceRevision) {
        throw new ApplicationApiError("invalid_response", "The cloud API returned a mismatched job status.");
      }
      setJob(latest);
      setJobRefreshError(""); setPollRetryAfter(undefined); setPollRetryCount(0); setPollPaused(false);
    } catch (cause) {
      if (requestId !== jobRequest.current) return;
      setJobRefreshError(apiErrorMessage(cause, "Could not refresh cloud job status."));
      if (retryablePollError(cause)) {
        setPollRetryAfter(cause instanceof ApplicationApiError ? cause.retryAfterSeconds : undefined);
        setPollRetryCount((count) => count + 1);
      } else setPollPaused(true);
    } finally {
      jobInFlight.current = false;
      if (requestId === jobRequest.current) setJobLoading(false);
    }
  }, [api, recoveryBusy, submission]);

  useEffect(() => {
    if (!submission || jobLoading || recoveryBusy || pollPaused || (job && isTerminalJob(job.status))) return;
    const exponential = Math.min(30, 2 * (2 ** Math.min(pollRetryCount, 4)));
    const jittered = Math.min(30, exponential * (0.8 + Math.random() * 0.4));
    const delaySeconds = Math.max(pollRetryAfter ?? 0, job?.pollAfterSeconds ?? 0, jittered);
    const timer = globalThis.setTimeout(() => { void refreshJob(); }, delaySeconds * 1000);
    return () => globalThis.clearTimeout(timer);
  }, [job, jobLoading, pollPaused, pollRetryAfter, pollRetryCount, recoveryBusy, refreshJob, submission]);

  useEffect(() => {
    if (job && submission && (job.status === "SUCCEEDED" || job.status === "STALE")) {
      void reconcileJobResult(job, submission);
    }
  }, [job, reconcileJobResult, submission]);

  const reconcileRepairDecision = useCallback(async (
    eventId: string,
    repairId: string,
    refreshAcceptedPlan: boolean,
  ): Promise<RepairProposal | null> => {
    const eventRequestId = eventRequest.current;
    const [latestProposal, latestEvent] = await Promise.all([
      api.repairs.get(eventId, repairId), api.events.get(eventId),
    ]);
    if (latestProposal.eventId !== eventId || latestProposal.repairId !== repairId) {
      throw new ApplicationApiError("invalid_response", "The cloud API returned mismatched repair state.");
    }
    if (eventRequestId !== eventRequest.current || selectedEventId !== eventId) return null;
    if (latestEvent.eventId !== eventId) {
      throw new ApplicationApiError("invalid_response", "The cloud API returned an event mismatch.");
    }
    if (!eventDirty) {
      setEventDraft(latestEvent);
      setEvents((current) => current.map((item) => item.eventId === eventId ? latestEvent : item));
    }
    if (selectedRepairId === repairId) setProposal(latestProposal);
    setRepairHistory((current) => {
      const found = current.some((item) => item.repairId === repairId);
      const updated = found
        ? current.map((item) => item.repairId === repairId ? latestProposal : item)
        : [latestProposal, ...current];
      return updated;
    });
    void loadRepairHistory(eventId, null, false);
    if (refreshAcceptedPlan) {
      try {
        const latestPlans = await api.plans.list(eventId);
        if (eventRequestId !== eventRequest.current || selectedEventId !== eventId) return latestProposal;
        setPlans(latestPlans);
        const acceptedPlanId = latestEvent.latestAcceptedPlan?.planId ?? latestEvent.acceptedPlanId
          ?? latestPlans.find((item) => item.accepted)?.planId ?? "";
        if (acceptedPlanId) {
          const acceptedPlan = await api.plans.get(eventId, acceptedPlanId);
          if (eventRequestId !== eventRequest.current || selectedEventId !== eventId) return latestProposal;
          if (acceptedPlan.eventId !== eventId || acceptedPlan.planId !== acceptedPlanId) {
            throw new ApplicationApiError("invalid_response", "The cloud API returned a mismatched accepted plan.");
          }
          setPlan(acceptedPlan); setSelectedPlanId(acceptedPlan.planId);
        } else { setPlan(null); setSelectedPlanId(""); }
      } catch {
        setRepairDecisionError("The decision was recorded, but the current accepted plan could not be refreshed.");
      }
    }
    return latestProposal;
  }, [api, eventDirty, loadRepairHistory, selectedEventId, selectedRepairId, setEventDraft]);

  const performRepairDecision = async (action: "accept" | "reject") => {
    if (!event || !proposal || busy || repairDecisionInFlight.current || repairDecisionAction || repairDecisionNeedsReconcile) return;
    if (action === "accept" && (activeJob || eventDirty)) return;
    const pending = proposal.status === "PROPOSED" && proposal.decisionStatus === "PENDING";
    if (!pending) return;
    if (action === "accept" && !isAcceptableRepair(proposal, event)) {
      setRepairDecisionError("This proposal is stale or does not contain a verified feasible candidate. Refresh event and repair history.");
      return;
    }
    const confirmation = action === "accept"
      ? `Accept repair proposal ${proposal.repairId}? This changes the accepted seating plan.`
      : `Reject repair proposal ${proposal.repairId}? This cannot be undone.`;
    if (!window.confirm(confirmation)) return;
    const expectedStatus = action === "accept" ? "ACCEPTED" : "REJECTED";
    const eventId = event.eventId;
    const repairId = proposal.repairId;
    const expectedRevision = event.revision;
    const candidatePlanId = proposal.candidatePlanId;
    repairDecisionInFlight.current = true;
    setBusy(true); setRepairDecisionAction(action); setRepairDecisionError(""); setRepairDecisionSuccess("");
    setRepairDecisionNeedsReconcile(false);
    let responseConfirmed = false;
    try {
      if (action === "accept") {
        const result = await api.repairs.accept(eventId, repairId, { expectedRevision });
        if (result.repair.eventId !== eventId || result.repair.repairId !== repairId
          || result.repair.decisionStatus !== "ACCEPTED" || result.repair.candidatePlanId !== candidatePlanId
          || result.acceptedPlanId !== candidatePlanId || result.eventRevision !== expectedRevision + 1) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned inconsistent repair acceptance data.");
        }
        responseConfirmed = true;
      } else {
        const result = await api.repairs.reject(eventId, repairId);
        if (result.eventId !== eventId || result.repairId !== repairId || result.decisionStatus !== "REJECTED") {
          throw new ApplicationApiError("invalid_response", "The cloud API returned inconsistent repair rejection data.");
        }
        responseConfirmed = true;
      }
      setRepairHistory((current) => current.map((item) => item.repairId === repairId
        ? { ...item, decisionStatus: expectedStatus } : item));
      const refreshed = await reconcileRepairDecision(eventId, repairId, action === "accept");
      if (refreshed?.decisionStatus === expectedStatus) {
        setRepairDecisionNeedsReconcile(false);
        setRepairDecisionSuccess(action === "accept"
          ? `Repair proposal accepted. Event revision ${expectedRevision + 1} and current plan state were refreshed.`
          : "Repair proposal rejected. Repair history was refreshed; the accepted plan is unchanged.");
      } else {
        setRepairDecisionNeedsReconcile(true);
        setRepairDecisionError("The decision was submitted, but the latest repair state could not be confirmed. Recheck before taking another action.");
      }
    } catch (cause) {
      if (responseConfirmed) {
        setRepairDecisionNeedsReconcile(true);
        setRepairDecisionError(`The server confirmed the ${action === "accept" ? "acceptance" : "rejection"}, but current event or repair details could not be refreshed. Recheck before continuing.`);
      } else if (cause instanceof ApplicationApiError && (cause.kind === "conflict" || isAmbiguousResponseFailure(cause))) {
        try {
          const refreshed = await reconcileRepairDecision(eventId, repairId, action === "accept");
          if (refreshed?.decisionStatus === expectedStatus) {
            setRepairDecisionNeedsReconcile(false);
            setRepairDecisionSuccess(action === "accept"
              ? "Repair acceptance was confirmed from current server state."
              : "Repair rejection was confirmed from current server state.");
          } else if (cause.kind === "conflict") {
            setRepairDecisionError("The repair or event changed before this decision. Current server state was loaded; review eligibility before trying again.");
          } else {
            setRepairDecisionNeedsReconcile(true);
            setRepairDecisionError("The decision response was unclear and server state is still pending or unavailable. Recheck before trying again.");
          }
        } catch {
          setRepairDecisionNeedsReconcile(true);
          setRepairDecisionError("The decision may have completed, but the latest repair and event state could not be loaded. Recheck before trying again.");
        }
      } else {
        setRepairDecisionError(apiErrorMessage(cause, `The repair could not be ${action === "accept" ? "accepted" : "rejected"}.`));
      }
    } finally {
      repairDecisionInFlight.current = false;
      setRepairDecisionAction(null); setBusy(false);
    }
  };

  const recheckRepairDecision = async () => {
    if (!event || !proposal || busy || repairDecisionInFlight.current) return;
    repairDecisionInFlight.current = true;
    setBusy(true); setRepairDecisionAction(null); setRepairDecisionError("");
    try {
      const refreshed = await reconcileRepairDecision(event.eventId, proposal.repairId, false);
      setRepairDecisionNeedsReconcile(false);
      if (refreshed?.decisionStatus === "PENDING") {
        setRepairDecisionError("The server still reports this proposal as pending. Review the refreshed event before deciding again.");
      } else if (refreshed) {
        setRepairDecisionSuccess(`Current repair decision: ${refreshed.decisionStatus}.`);
      }
    } catch (cause) {
      setRepairDecisionNeedsReconcile(true);
      setRepairDecisionError(apiErrorMessage(cause, "Repair state could not be reloaded."));
    } finally { repairDecisionInFlight.current = false; setBusy(false); }
  };

  if (auth.status === "loading") {
    return <main className="app-shell" aria-label="Cloud authentication"><p role="status">Restoring sign-in…</p></main>;
  }

  if (auth.status === "unauthenticated" || auth.status === "challenge") {
    const challenge = auth.status === "challenge";
    return (
      <main className="app-shell" aria-label="Cloud sign-in">
        <section className="panel" aria-labelledby="cloud-sign-in-title">
          <h1 id="cloud-sign-in-title">Sign in to your cloud workspace</h1>
          {auth.error && <p role="alert">{auth.error}</p>}
          {challenge ? <form className="editor-form" onSubmit={(formEvent) => {
            formEvent.preventDefault(); setBusy(true);
            void auth.confirmSignIn(String(new FormData(formEvent.currentTarget).get("response") ?? ""))
              .finally(() => setBusy(false));
          }}>
            <p>Complete the requested verification step: {auth.challenge?.replaceAll("_", " ").toLowerCase() ?? "additional verification"}.</p>
            <label htmlFor="cloud-challenge-response">Verification response</label>
            <input id="cloud-challenge-response" name="response" autoComplete="one-time-code" required />
            <button className="primary-button" type="submit" disabled={busy}>Continue</button>
          </form> : <form className="editor-form" onSubmit={(formEvent) => {
            formEvent.preventDefault(); setBusy(true);
            const form = new FormData(formEvent.currentTarget);
            void auth.signIn(String(form.get("username") ?? ""), String(form.get("password") ?? ""))
              .finally(() => setBusy(false));
          }}>
            <label htmlFor="cloud-username">Email or username<input id="cloud-username" name="username" autoComplete="username" required /></label>
            <label htmlFor="cloud-password">Password<input id="cloud-password" name="password" type="password" autoComplete="current-password" required /></label>
            <button className="primary-button" type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
          </form>}
        </section>
      </main>
    );
  }

  return (
    <main className="app-shell" aria-label="Cloud seating workspace">
      <header className="topbar"><h1>Shaadi Seating Solver</h1><span>Cloud API mode · {auth.user?.username}</span>
      <button type="button" className="secondary-button" onClick={() => {
          const message = unresolvedSubmission
            ? "An unresolved job submission may have been accepted. Sign out and clear this retry state?"
            : "Sign out and discard the unsaved event draft?";
          if ((!eventDirty && !unresolvedSubmission) || window.confirm(message)) {
            clearJobRecovery();
            void auth.signOut();
          }
          }}>Sign out</button></header>
      <div className="page-wrap">
        <header className="page-heading"><div><span className="eyebrow">WEDDING WORKSPACE</span><h2>Events and seating plans</h2></div></header>
        <section className="panel" aria-labelledby="cloud-events-title">
          <div className="section-head"><div><span className="eyebrow">YOUR EVENTS</span><h3 id="cloud-events-title">Wedding events</h3></div>
            <button type="button" className="secondary-button" disabled={eventsLoading || busy} onClick={() => { void refreshEvents(); }}>Refresh events</button>
          </div>
          <div className="toolbar">
            <label htmlFor="cloud-event">Open event</label>
            <select id="cloud-event" disabled={eventsLoading || eventLoading || plansLoading || busy || eventDirty || acceptanceUncertain || unresolvedSubmission}
              value={selectedEventId} onChange={(change) => chooseEvent(change.target.value)}>
              <option value="">Choose an event</option>
              {events.map((item) => <option key={item.eventId} value={item.eventId}>
                {item.name} · {item.date ?? "Date not set"} · revision {item.revision}
              </option>)}
            </select>
          </div>
          {eventsLoading && <p role="status">Loading your events…</p>}
          {!eventsLoading && !eventListError && events.length === 0 && <p className="empty-inline">No wedding events yet. Create one below to get started.</p>}
          {eventListError && <div role="alert"><p>{eventListError}</p><button className="secondary-button" type="button" disabled={busy} onClick={() => { void refreshEvents(); }}>Retry event list</button></div>}
          {eventLoading && <p role="status">Opening event…</p>}
          {!event && selectedEventId && !eventLoading && <button type="button" className="secondary-button" disabled={busy}
            onClick={() => { void loadEventAndPlans(selectedEventId); }}>Retry opening this event</button>}
          {error && <p role="alert">{error}</p>}
          {success && <p role="status">{success}</p>}
          {revisionConflict && <button type="button" className="secondary-button" disabled={busy || eventLoading}
            onClick={() => { void reloadLatestEvent(); }}>Reload latest event and review changes</button>}
          {acceptanceNeedsConfirmation && <button type="button" className="secondary-button" disabled={busy}
            onClick={() => { void recheckAcceptance(); }}>Recheck acceptance state</button>}
        </section>

        <section className="panel" aria-labelledby="cloud-create-event-title">
          <span className="eyebrow">NEW CELEBRATION</span><h3 id="cloud-create-event-title">Create an event</h3>
          <p className="helper-copy">A starter seating problem from a synthetic demo fixture is included. You can edit the complete problem after creation.</p>
          <form className="editor-form" onSubmit={(formEvent) => { void createEvent(formEvent); }}>
            <label>Event name<input value={newEventName} onChange={(change) => setNewEventName(change.target.value)} maxLength={120} required disabled={busy || activeJob || eventDirty || acceptanceUncertain || unresolvedSubmission} /></label>
            <div className="form-row">
              <label>Event date<input type="date" value={newEventDate} onChange={(change) => setNewEventDate(change.target.value)} disabled={busy || activeJob || eventDirty || acceptanceUncertain || unresolvedSubmission} /></label>
              <label>Starter seating data<select value={newEventFixture} onChange={(change) => setNewEventFixture(change.target.value as FixtureChoice)} disabled={busy || activeJob || eventDirty || acceptanceUncertain || unresolvedSubmission}>
                {Object.entries(FIXTURES).map(([id, fixture]) => <option key={id} value={id}>{fixture.label}</option>)}
              </select></label>
            </div>
            <button type="submit" className="primary-button" disabled={busy || activeJob || eventsLoading || eventDirty || acceptanceUncertain || unresolvedSubmission}>{busy ? "Creating…" : "Create wedding event"}</button>
            {creationAttempt && error && <p className="subtle">Retrying unchanged details reuses the same request key. Editing the form starts a new creation attempt.</p>}
          </form>
        </section>

        {event && <section className="panel" aria-label="Selected cloud event">
          <div className="section-head"><div><span className="eyebrow">CURRENT EVENT · REVISION {event.revision}</span><h3>{event.name}</h3></div>
            <button type="button" className="secondary-button" disabled={busy || eventLoading || unresolvedSubmission} onClick={() => { void reloadLatestEvent(); }}>Reload event</button>
          </div>
          <p>{event.date ?? "Date not set"} · {event.problem.guests.length} guests · {event.problem.households.length} households · {event.problem.tables.length} tables · {event.problem.rules.length} rules</p>
          {event.latestAcceptedPlan && <p>Accepted plan: {event.latestAcceptedPlan.planId} (version {event.latestAcceptedPlan.version})</p>}
          <button type="button" className="text-button" aria-expanded={editOpen} disabled={busy || activeJob} onClick={() => setEditOpen((open) => !open)}>
            {editOpen ? "Close event editor" : "Edit event details"}
          </button>
          {editOpen && <form className="editor-form" onSubmit={(formEvent) => { void saveEvent(formEvent); }}>
            <label>Event name<input value={draftName} onChange={(change) => setDraftName(change.target.value)} maxLength={120} required disabled={busy || activeJob} /></label>
            <label>Event date<input type="date" value={draftDate} onChange={(change) => setDraftDate(change.target.value)} disabled={busy || activeJob} /></label>
            <details><summary>Complete seating problem (JSON)</summary>
              <p className="subtle">The cloud contract saves this complete problem as one revision. Guest and household routes are not used.</p>
              <textarea aria-label="Complete seating problem JSON" rows={16} spellCheck={false}
                value={draftProblem} onChange={(change) => setDraftProblem(change.target.value)} disabled={busy || activeJob} />
            </details>
            {eventDirty && <p role="status">Unsaved event changes</p>}
            <div className="form-footer">
            <button type="submit" className="primary-button" disabled={busy || activeJob || eventLoading || !eventDirty}>{busy ? "Saving…" : "Save event revision"}</button>
              {eventDirty && <button type="button" className="secondary-button" disabled={busy || activeJob} onClick={() => {
                setDraftName(event.name); setDraftDate(dateForInput(event.date)); setDraftProblem(JSON.stringify(event.problem, null, 2));
              }}>Discard draft</button>}
            </div>
          </form>}
          <button type="button" className="secondary-button" disabled={busy || eventDirty || activeJob || unresolvedSubmission || !api.capabilities.asynchronousJobs}
            onClick={() => { void submitSolve(); }}>Start solve</button>
        </section>}

        {event && <section className="panel" aria-label="Cloud repair submission">
          <div className="section-head"><div><span className="eyebrow">LATE RSVP · ASYNC REPAIR</span><h3>Submit a repair job</h3></div></div>
          <p className="helper-copy">A repair starts from the event’s currently accepted plan. The solver will prepare a proposal; it will not change the accepted plan until you explicitly accept it.</p>
          {acceptedBasePlanId
            ? <p>Base plan: <code>{acceptedBasePlanId}</code> · event revision {event.revision}</p>
            : <p role="status">Accept a seating plan before submitting a repair.</p>}
          {!api.capabilities.asynchronousJobs && <p role="alert">Asynchronous cloud jobs are not supported by this API adapter.</p>}
          <form className="editor-form" onSubmit={(formEvent) => { void submitRepair(formEvent); }}>
            <label>Repair operation<select value={repairMode} onChange={(change) => {
              setRepairMode(change.target.value as RepairMode); setRepairTargetId(""); setError("");
            }} disabled={busy || eventDirty || activeJob || unresolvedSubmission}>
              <option value="add_household">Add late household</option>
              <option value="remove_guest">Remove cancelled guest</option>
              <option value="cancel_household">Cancel household</option>
            </select></label>
            {repairMode === "add_household" ? <>
              <label>Household name<input value={lateHouseholdName} onChange={(change) => setLateHouseholdName(change.target.value)} required disabled={busy || eventDirty || activeJob || unresolvedSubmission} /></label>
              <label>Guest names <small>Separate names with commas or new lines</small><textarea value={lateGuestNames}
                onChange={(change) => setLateGuestNames(change.target.value)} required disabled={busy || eventDirty || activeJob || unresolvedSubmission} /></label>
              <div className="form-row">
                <label>Side<select value={lateSide} onChange={(change) => setLateSide(change.target.value as Household["side"])} disabled={busy || eventDirty || activeJob || unresolvedSubmission}>
                  <option value="bride">Bride</option><option value="groom">Groom</option><option value="both">Both</option>
                </select></label>
                <label>Priority<select value={lateTier} onChange={(change) => setLateTier(change.target.value as Tier)} disabled={busy || eventDirty || activeJob || unresolvedSubmission}>
                  <option value="critical">Critical</option><option value="high">High</option><option value="normal">Normal</option>
                </select></label>
              </div>
              <fieldset className="need-picker"><legend>Guest needs</legend>{(["draught_sensitive", "wheelchair", "infant", "child", "vip", "medical"] as const).map((need) =>
                <label key={need}><input type="checkbox" checked={lateNeeds.includes(need)} disabled={busy || eventDirty || activeJob || unresolvedSubmission}
                  onChange={(change) => setLateNeeds(change.target.checked ? [...lateNeeds, need] : lateNeeds.filter((item) => item !== need))} />
                  {need.replaceAll("_", " ")}</label>)}</fieldset>
            </> : <label>{repairMode === "remove_guest" ? "Guest to remove" : "Household to cancel"}
              <select value={repairTargetId} onChange={(change) => setRepairTargetId(change.target.value)} required disabled={busy || eventDirty || activeJob || unresolvedSubmission}>
                <option value="">Choose {repairMode === "remove_guest" ? "a guest" : "a household"}</option>
                {repairMode === "remove_guest" ? event.problem.guests.map((guest) => <option key={guest.id} value={guest.id}>
                  {guest.name} · {event.problem.households.find((household) => household.id === guest.householdId)?.name ?? guest.householdId}
                </option>) : event.problem.households.map((household) => <option key={household.id} value={household.id}>
                  {household.name} · {household.guestIds.length} guests
                </option>)}
              </select>
            </label>}
            <button type="submit" className="primary-button" disabled={busy || eventDirty || activeJob || unresolvedSubmission
              || !acceptedBasePlanId || !api.capabilities.asynchronousJobs}>
              {busy ? "Submitting repair…" : "Submit repair job"}
            </button>
          </form>
        </section>}

        {event && <section className="panel" aria-label="Cloud repair history">
          <div className="section-head">
            <div><span className="eyebrow">PROPOSALS · DECISIONS</span><h3>Repair history</h3></div>
            <button type="button" className="secondary-button" disabled={busy || repairHistoryLoading}
              onClick={() => { void loadRepairHistory(event.eventId); }}>Refresh history</button>
          </div>
          <p className="helper-copy">Review proposals created for this event. A proposal changes the accepted plan only after explicit acceptance.</p>
          {repairHistoryLoading && <p role="status">Loading repair history…</p>}
          {repairHistoryError && <div role="alert"><p>{repairHistoryError}</p>
            <button type="button" className="secondary-button" disabled={repairHistoryLoading}
              onClick={() => { void loadRepairHistory(event.eventId); }}>Retry repair history</button>
          </div>}
          {!repairHistoryLoading && !repairHistoryError && repairHistory.length === 0
            && <p className="empty-inline">No repair proposals have been recorded for this event.</p>}
          {repairHistory.length > 0 && <div className="guest-table-wrap">
            <table className="guest-table">
              <caption>Repair proposals for {event.name}</caption>
              <thead><tr><th scope="col">Repair</th><th scope="col">Created</th><th scope="col">Source revision</th><th scope="col">Outcome</th><th scope="col">Decision</th></tr></thead>
              <tbody>{repairHistory.map((item) => <tr key={item.repairId}>
                <td><button type="button" className="text-button" disabled={busy || repairDecisionAction !== null || repairDecisionNeedsReconcile}
                  aria-current={selectedRepairId === item.repairId ? "true" : undefined}
                  onClick={() => { void loadRepairDetail(event.eventId, item); }}>{item.repairId}</button></td>
                <td>{new Date(item.createdAt).toLocaleString()}</td>
                <td>{item.sourceRevision ?? "Unavailable"}</td>
                <td>{item.status}</td>
                <td>{repairHistoryStatus(item, event)}</td>
              </tr>)}</tbody>
            </table>
          </div>}
          {repairHistoryCursor && <button type="button" className="secondary-button" disabled={busy || repairHistoryMoreLoading}
            onClick={() => { void loadRepairHistory(event.eventId, repairHistoryCursor, false); }}>
            {repairHistoryMoreLoading ? "Loading more…" : "Load more repair history"}
          </button>}
          {selectedRepairId && <section aria-label="Selected repair details">
            <h4>Repair proposal {selectedRepairId}</h4>
            {repairDetailLoading && <p role="status">Loading repair details…</p>}
            {repairDetailError && <div role="alert"><p>{repairDetailError}</p>
              <button type="button" className="secondary-button" disabled={repairDetailLoading}
                onClick={() => {
                  const item = repairHistory.find((entry) => entry.repairId === selectedRepairId);
                  if (item) void loadRepairDetail(event.eventId, item);
                }}>Retry repair details</button>
            </div>}
            {proposal?.repairId === selectedRepairId && <>
              <p>Status: {proposal.status} · decision: {repairHistoryStatus(proposal, event)}</p>
              <dl className="metrics-grid">
                <Metric label="Job" value={proposal.jobId ?? "Unavailable"} />
                <Metric label="Base plan" value={proposal.basePlanId ?? "Unavailable"} />
                <Metric label="Candidate plan" value={proposal.candidatePlanId ?? "Unavailable"} />
                <Metric label="Source revision" value={proposal.sourceRevision ?? "Unavailable"} />
                <Metric label="Created" value={new Date(proposal.createdAt).toLocaleString()} />
                <Metric label="Decision date" value={proposal.decisionAt ? new Date(proposal.decisionAt).toLocaleString() : "Not decided"} />
              </dl>
              {proposal.result ? <>
                <p>{proposal.result.summary}</p>
                <p>Outcome: {proposal.result.status} · {proposal.result.guestsAffected} guests affected · {proposal.result.diff.moves} households moved.</p>
                {proposal.result.diff.moved.length > 0 && <details><summary>Household movements</summary><ul>
                  {proposal.result.diff.moved.map((move) => <li key={move.householdId}>{move.householdId}: {move.from} → {move.to} · {move.reason}</li>)}
                </ul></details>}
                {proposal.result.solution.diagnostics && <div aria-label="Repair diagnostics">
                  <h5>Diagnostics</h5>
                  <ul>{proposal.result.solution.diagnostics.reasons.map((reason, index) => <li key={`reason-${index}`}>{reason}</li>)}</ul>
                  {proposal.result.solution.diagnostics.suggestions.length > 0 && <><h6>Planner suggestions</h6><ul>
                    {proposal.result.solution.diagnostics.suggestions.map((suggestion, index) => <li key={`suggestion-${index}`}>{suggestion}</li>)}
                  </ul></>}
                </div>}
                {proposal.result.solution.explanations && <details><summary>Placement explanations</summary><ul>
                  {Object.entries(proposal.result.solution.explanations).map(([householdId, explanation]) => <li key={householdId}>
                    {householdId}: table {explanation.table}, warmth rank {explanation.warmthRank}.
                    {explanation.whyNotBetter.length > 0 && <ul>{explanation.whyNotBetter.map((item, index) => <li key={index}>{item.table}: {item.blockedBy}</li>)}</ul>}
                  </li>)}
                </ul></details>}
              </> : <p className="empty-inline">Detailed solver results are unavailable for this proposal.</p>}
              {proposal.decisionStatus === "PENDING" && repairHistoryStatus(proposal, event) === "STALE"
                && <p role="status">This proposal is stale because the event revision or accepted base plan has changed. It cannot be accepted.</p>}
              {proposal.decisionStatus === "PENDING" && <div className="form-footer">
                <button type="button" className="primary-button" disabled={busy || activeJob || eventDirty
                  || repairDecisionAction !== null || repairDecisionNeedsReconcile || !isAcceptableRepair(proposal, event)}
                  onClick={() => { void performRepairDecision("accept"); }}>
                  {repairDecisionAction === "accept" ? "Accepting…" : "Accept repair proposal"}
                </button>
                <button type="button" className="secondary-button" disabled={busy || repairDecisionAction !== null || repairDecisionNeedsReconcile}
                  onClick={() => { void performRepairDecision("reject"); }}>
                  {repairDecisionAction === "reject" ? "Rejecting…" : "Reject repair proposal"}
                </button>
              </div>}
              {proposal.decisionStatus === "ACCEPTED" && <p role="status">This repair was accepted. Current accepted plan: {event.latestAcceptedPlan?.planId ?? event.acceptedPlanId ?? "no current accepted plan"}.</p>}
              {proposal.decisionStatus === "REJECTED" && <p role="status">This repair was rejected. The accepted plan was not changed by rejection.</p>}
            </>}
            {repairDecisionError && <p role="alert">{repairDecisionError}</p>}
            {repairDecisionSuccess && <p role="status">{repairDecisionSuccess}</p>}
            {repairDecisionNeedsReconcile && <button type="button" className="secondary-button" disabled={busy}
              onClick={() => { void recheckRepairDecision(); }}>Recheck repair and event state</button>}
          </section>}
        </section>}

        {event && <section className="panel" aria-label="Cloud seating plans">
          <div className="section-head"><div><span className="eyebrow">SEATING PLANS</span><h3>Plans for this event</h3></div>
            <button type="button" className="secondary-button" disabled={busy || plansLoading || eventDirty || acceptanceUncertain}
              onClick={() => { void refreshPlans(); }}>Refresh plans</button>
          </div>
          {plansLoading && <p role="status">Loading seating plan…</p>}
          {!plansLoading && plans.length === 0 && <p className="empty-inline">No seating plans have been saved for this event.</p>}
          {plans.length > 0 && <label>Choose a plan<select aria-label="Choose a seating plan" disabled={plansLoading || busy} value={selectedPlanId}
            onChange={(change) => { setError(""); if (change.target.value) void loadPlanDetail(event.eventId, change.target.value); }}>
            <option value="">Select a seating plan</option>
            {plans.map((item) => <option key={item.planId} value={item.planId}>
              {item.planId} · {item.solverStatus} · v{item.version}{item.accepted ? " · accepted" : ""}
            </option>)}
          </select></label>}
          {plan && <PlanView plan={plan} event={event} busy={busy || activeJob || eventDirty || acceptanceUncertain || unresolvedSubmission}
            onAccept={() => { void acceptPlan(); }} />}
          {plan && <button type="button" className="secondary-button" disabled={busy} onClick={() => { void loadPlanDetail(event.eventId, plan.planId); }}>Reload plan details</button>}
        </section>}

        {(submission || submissionFailure || submittingKind || recoveryNotice) && <section className="panel" aria-label="Cloud job status">
          <h3>{submission ? `${submission.jobType === "solve" ? "Solve" : "Repair"} job ${submission.jobId}`
            : submittingKind ? `Submitting ${submittingKind} job…` : "Job submission"}</h3>
          {submittingKind && <p role="status">Submitting request…</p>}
          {submission && <>
          <p role="status">{job ? jobStatusLabel(job) : submission.status}</p>
          <p className="subtle">Source revision {submission.sourceRevision} · <code>{submission.statusUrl}</code></p>
          {recoveryNotice && <p className="subtle">{recoveryNotice}</p>}
          {job?.status === "SUCCEEDED" && job.result?.kind === "plan" && <p>Verified solve result: plan {job.result.planId} ({job.result.solverStatus}). Review the plan below before accepting it.</p>}
          {job?.status === "SUCCEEDED" && job.result?.kind === "repair_proposal" && <p>Repair proposal {job.result.repairId} is ready for review. Candidate plan {job.result.candidatePlanId} remains unaccepted.</p>}
          {job?.status === "INFEASIBLE" && <p>The solver proved that this request is infeasible under the current hard constraints.</p>}
          {job?.status === "FAILED" && job.error && <p>{job.error.code}: {job.error.message}</p>}
          {job?.status === "STALE" && job.error && <p>{job.error.message}</p>}
          {jobDiagnostics && <ul>{jobDiagnostics.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
          {jobRefreshError && <p role="alert">{jobRefreshError}</p>}
          {(!job || !isTerminalJob(job.status)) && <button type="button" disabled={jobLoading || recoveryBusy}
            onClick={() => { void refreshJob(true); }}>{jobLoading ? "Refreshing job…" : "Refresh job status"}</button>}
          {job && isTerminalJob(job.status) && jobRefreshError && <button type="button" className="secondary-button"
            disabled={jobLoading} onClick={() => { void reconcileJobResult(job, submission); }}>Retry result reconciliation</button>}
          </>}
          {!submission && recoveryNotice && <>
            <p role="status">{recoveryNotice}</p>
            {jobRefreshError && <p role="alert">{jobRefreshError}</p>}
            {jobRefreshError && <button type="button" className="secondary-button" disabled={recoveryBusy}
              onClick={() => { recoveryStarted.current = false; setRecoveryRetry((count) => count + 1); }}>Retry job recovery</button>}
          </>}
          {submissionFailure && <div role="alert"><p>{submissionFailure.message}</p>
            {submissionFailure.kind === "ambiguous" && <>
              <p>The server may have accepted this request. Retrying will use the same idempotency key and unchanged request.</p>
              <button type="button" className="secondary-button" disabled={busy} onClick={() => { void retrySubmission(); }}>Retry same submission</button>
            </>}
            {submissionFailure.kind === "conflict" && <button type="button" className="secondary-button" disabled={busy || eventLoading}
              onClick={() => { void reloadAfterSubmissionConflict(); }}>Reload event and accepted plan</button>}
          </div>}
        </section>}
      </div>
    </main>
  );
}

function planAcceptable(plan: PlanDetail, event: EventDetail): boolean {
  return !plan.accepted && plan.sourceRevision === event.revision
    && ["optimal", "feasible"].includes(plan.solverStatus);
}

function PlanView({ plan, event, busy, onAccept }: {
  plan: PlanDetail;
  event: EventDetail;
  busy: boolean;
  onAccept(): void;
}) {
  const householdNames = new Map(event.problem.households.map((household) => [household.id, household.name]));
  const tableLabels = new Map(event.problem.tables.map((table) => [table.id, table.label]));
  const assignments = Object.entries(plan.solution.assignments).sort(([left], [right]) => left.localeCompare(right));
  const metrics = plan.solution.metrics;
  const diagnostic = plan.solution.diagnostics;
  return <section aria-label="Selected seating plan">
    <h4>Plan {plan.planId}</h4>
    <p>Status: {plan.solverStatus} · version {plan.version} · source revision {plan.sourceRevision ?? "unknown"}
      {plan.accepted ? " · accepted" : ""}</p>
    <p>{assignments.length} household assignments from {plan.solution.engine} solver (seed {plan.solution.seed}).</p>
    {metrics && <dl className="metrics-grid">
      <Metric label="Average warmth" value={`${Math.round(metrics.avgWarmth)}°`} />
      <Metric label="Coolest regular table" value={`${metrics.minWarmthNormal}°`} />
      <Metric label="Critical guests" value={`${metrics.minWarmthCritical}°`} />
      <Metric label="Open seats" value={metrics.freeSeats} />
      <Metric label="Tables with room" value={metrics.tablesWithSlack} />
      <Metric label="Solve time" value={`${(metrics.solveMs / 1000).toFixed(1)}s`} />
    </dl>}
    {diagnostic && <div aria-label="Solver diagnostics"><h5>Solver diagnostics</h5>
      <ul>{diagnostic.reasons.map((reason, index) => <li key={`r-${index}`}>{reason}</li>)}</ul>
      {diagnostic.suggestions.length > 0 && <><h6>Planner suggestions</h6><ul>{diagnostic.suggestions.map((item, index) => <li key={`s-${index}`}>{item}</li>)}</ul></>}
    </div>}
    {plan.solution.explanations && <details><summary>Household placement explanations</summary><ul>
      {Object.entries(plan.solution.explanations).map(([householdId, explanation]) => <li key={householdId}>
        {householdNames.get(householdId) ?? householdId}: {tableLabels.get(explanation.table) ?? explanation.table}, warmth rank {explanation.warmthRank}.
        {explanation.whyNotBetter.length > 0 && <ul>{explanation.whyNotBetter.map((item, index) =>
          <li key={index}>{item.table}: {item.blockedBy}</li>)}</ul>}
      </li>)}
    </ul></details>}
    {assignments.length > 0 && <div className="guest-table-wrap"><table className="guest-table">
      <caption>Household seating assignments for plan {plan.planId}</caption>
      <thead><tr><th scope="col">Household</th><th scope="col">Table</th></tr></thead>
      <tbody>{assignments.map(([householdId, tableId]) => <tr key={householdId}>
        <td>{householdNames.get(householdId) ?? householdId}</td><td>{tableLabels.get(tableId) ?? tableId}</td>
      </tr>)}</tbody>
    </table></div>}
    {!assignments.length && <p className="empty-inline">This plan contains no household assignments.</p>}
    {plan.solverStatus === "infeasible" && <p role="status">The solver reported infeasibility; this plan cannot be accepted.</p>}
    {planAcceptable(plan, event) && <button type="button" className="primary-button" disabled={busy} onClick={onAccept}>
      Accept verified plan
    </button>}
    {!plan.accepted && plan.sourceRevision !== event.revision && <p role="status">This plan is from an older event revision and cannot be accepted.</p>}
  </section>;
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return <div className="stat-card"><span className="stat-label">{label}</span><strong>{value}</strong></div>;
}
