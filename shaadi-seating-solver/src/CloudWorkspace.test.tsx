import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { CloudWorkspace } from "./CloudWorkspace.js";
import type { EventDetail, EventSummary, JobResponse, PlanDetail, PlanSummary, RepairHistoryItem, RepairProposal, SeatingApi } from "./api/domain.js";
import { ApplicationApiError } from "./api/domain.js";
import type { AuthClient } from "./auth/types.js";
import { AuthProvider } from "./auth/AuthProvider.js";
import type { SolverProblem } from "./api/types.js";
import tiny from "../fixtures/tiny_feasible.json";

afterEach(() => {
  cleanup();
  sessionStorage.removeItem("shaadi-seating-solver:cloud-job:v1");
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const problem = tiny as SolverProblem;
const event: EventDetail = {
  eventId: "event-1", name: "Winter reception", date: "2027-02-14", revision: 3,
  createdAt: "2026-12-20T09:31:00Z", updatedAt: "2026-12-21T09:31:00Z",
  problem, acceptedPlanId: null, latestAcceptedPlan: null,
};
const summary: EventDetail = { ...event };
const planSummary: PlanSummary = {
  planId: "plan-1", eventId: event.eventId, version: 1, solverStatus: "feasible",
  accepted: false, sourceRevision: event.revision, createdAt: "2026-12-21T09:31:00Z",
};
const plan: PlanDetail = {
  ...planSummary, problem,
  solution: {
    status: "feasible", engine: "cpsat", seed: 42,
    assignments: { H1: "T1", H2: "T2" },
    metrics: { violations: 0, avgWarmth: 74, minWarmthNormal: 42, minWarmthCritical: 80,
      freeSeats: 8, tablesWithSlack: 2, solveMs: 920 },
    explanations: { H1: { table: "T1", warmthRank: 1, whyNotBetter: [] } },
    diagnostics: { reasons: ["All hard constraints passed."], suggestions: ["Review the family table."], relaxedGroups: [] },
  },
};

function makeApi(overrides: Partial<{
  events: Partial<SeatingApi["events"]>;
  plans: Partial<SeatingApi["plans"]>;
  repairs: Partial<SeatingApi["repairs"]>;
  jobs: Partial<SeatingApi["jobs"]>;
}> = {}): SeatingApi {
  return {
    capabilities: { eventRevisionReads: true, eventCreateIdempotency: true,
      serverPaginatedRepairHistory: true, asynchronousJobs: true },
    events: {
      list: vi.fn().mockResolvedValue([]),
      create: vi.fn().mockResolvedValue(event),
      get: vi.fn().mockResolvedValue(event),
      getRevision: vi.fn(),
      update: vi.fn().mockResolvedValue({ ...event, revision: 4 }),
      ...overrides.events,
    },
    plans: {
      list: vi.fn().mockResolvedValue([planSummary]),
      get: vi.fn().mockResolvedValue(plan),
      accept: vi.fn().mockResolvedValue({ ...plan, accepted: true }),
      ...overrides.plans,
    },
    repairs: { list: vi.fn().mockResolvedValue({ items: [], nextCursor: null }), get: vi.fn(), submit: vi.fn(), accept: vi.fn(), reject: vi.fn(), ...overrides.repairs },
    jobs: { submitSolve: vi.fn(), get: vi.fn(), ...overrides.jobs },
  } as unknown as SeatingApi;
}

function makeAuth(): AuthClient {
  return {
    getAccessToken: vi.fn().mockResolvedValue("token"),
    refreshAccessToken: vi.fn().mockResolvedValue("token"),
    restoreSession: vi.fn().mockResolvedValue({ username: "planner" }),
    signIn: vi.fn(), confirmSignIn: vi.fn(), signOut: vi.fn(), handleUnauthorized: vi.fn(),
  };
}

function renderCloud(api: SeatingApi) {
  return render(<AuthProvider client={makeAuth()}><CloudWorkspace api={api} /></AuthProvider>);
}

async function openEvent(): Promise<void> {
  await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
  fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
  await screen.findByRole("heading", { name: event.name });
}

const queuedSolve: JobResponse = {
  jobId: "job-1", eventId: event.eventId, jobType: "solve", status: "QUEUED",
  sourceRevision: event.revision, createdAt: "2026-12-21T09:31:00Z", result: null, error: null,
};

const repairHistoryItem: RepairHistoryItem = {
  repairId: "repair-1", eventId: event.eventId, jobId: "repair-job-1", status: "PROPOSED",
  decisionStatus: "PENDING", basePlanId: "base-plan-1", sourceRevision: event.revision,
  candidatePlanId: "candidate-plan-1", createdAt: "2026-12-22T10:00:00Z", decisionAt: null,
};
const repairProposal: RepairProposal = {
  ...repairHistoryItem,
  result: {
    status: "PROPOSED", problem, solution: plan.solution,
    diff: { moved: [{ householdId: "H1", from: "T1", to: "T2", reason: "Keep the household together." }],
      added: [], removed: [], metricsDelta: { avgWarmth: 0, minWarmthNormal: 0 }, moves: 1, tier: 1 },
    previousAssignments: { H1: "T1" }, updatedAssignments: { H1: "T2" }, guestsAffected: 2,
    deactivatedRuleIds: [], summary: "Moved one household to fit the late RSVP.",
  },
};
const secondRepairItem: RepairHistoryItem = { ...repairHistoryItem, repairId: "repair-2", jobId: "repair-job-2",
  candidatePlanId: "candidate-plan-2", createdAt: "2026-12-23T10:00:00Z" };
const secondRepairProposal: RepairProposal = { ...repairProposal, ...secondRepairItem,
  result: { ...repairProposal.result!, summary: "A second repair proposal." } };
const eventWithRepairBase: EventDetail = { ...event, acceptedPlanId: "base-plan-1",
  latestAcceptedPlan: { ...planSummary, planId: "base-plan-1", accepted: true } };

describe("authenticated cloud event and plan workflows", () => {
  it("lists event metadata, opens an event, and loads its plan summary and detail", async () => {
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([summary]) } });
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    expect(await screen.findByRole("heading", { name: event.name })).toBeTruthy();
    expect(api.events.get).toHaveBeenCalledWith(event.eventId);
    expect(api.plans.list).toHaveBeenCalledWith(event.eventId);
    expect(api.plans.get).toHaveBeenCalledWith(event.eventId, plan.planId);
    expect(await screen.findByText(/2 household assignments/)).toBeTruthy();
    expect(screen.getByText(/Average warmth/)).toBeTruthy();
    expect(screen.getByText("All hard constraints passed.")).toBeTruthy();
    expect(screen.getByRole("table", { name: /Household seating assignments/ })).toBeTruthy();
  });

  it("shows event-list loading, empty, and retryable error states", async () => {
    let resolveList!: (value: EventSummary[]) => void;
    const pending = new Promise<EventSummary[]>((resolve) => { resolveList = resolve; });
    const api = makeApi({ events: { list: vi.fn().mockReturnValueOnce(pending).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce([]) } });
    renderCloud(api);
    await screen.findByRole("heading", { name: "Events and seating plans" });
    expect(screen.getByText("Loading your events…")).toBeTruthy();
    act(() => { resolveList([]); });
    expect(await screen.findByText("No wedding events yet. Create one below to get started.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Refresh events" }));
    expect(await screen.findByText(/Cloud events could not be loaded/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry event list" }));
    await screen.findByText("No wedding events yet. Create one below to get started.");
  });

  it("reuses the idempotency key for an identical ambiguous create retry", async () => {
    const create = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("network", "network unavailable", undefined, undefined, undefined, "cloud_network_error"))
      .mockResolvedValueOnce(event);
    const api = makeApi({ events: { create } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("attempt-key-1") });
    renderCloud(api);
    await screen.findByText("No wedding events yet. Create one below to get started.");
    fireEvent.change(screen.getByLabelText("Event name"), { target: { value: "Winter reception" } });
    fireEvent.click(screen.getByRole("button", { name: "Create wedding event" }));
    await screen.findByText(/cloud service is unreachable/i);
    fireEvent.click(screen.getByRole("button", { name: "Create wedding event" }));
    await screen.findByRole("heading", { name: "Winter reception" });
    expect(create).toHaveBeenCalledTimes(2);
    expect(create.mock.calls[0]?.[0]).toEqual(create.mock.calls[1]?.[0]);
    expect(create.mock.calls[0]?.[0].idempotencyKey).toBe("attempt-key-1");
  });

  it("disables duplicate create submission while the request is pending", async () => {
    let resolveCreate!: (value: EventDetail) => void;
    const pending = new Promise<EventDetail>((resolve) => { resolveCreate = resolve; });
    const create = vi.fn().mockReturnValue(pending);
    const api = makeApi({ events: { create } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("pending-key") });
    renderCloud(api);
    await screen.findByText("No wedding events yet. Create one below to get started.");
    fireEvent.change(screen.getByLabelText("Event name"), { target: { value: "Pending reception" } });
    const button = screen.getByRole("button", { name: "Create wedding event" });
    fireEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    fireEvent.click(button);
    expect(create).toHaveBeenCalledOnce();
    act(() => { resolveCreate({ ...event, name: "Pending reception" }); });
    await screen.findByRole("heading", { name: "Pending reception" });
  });

  it("generates a new idempotency key when a failed creation payload changes", async () => {
    const create = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("network", "offline", undefined, undefined, undefined, "cloud_network_error"))
      .mockRejectedValueOnce(new ApplicationApiError("validation", "invalid"));
    const api = makeApi({ events: { create } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValueOnce("attempt-1").mockReturnValueOnce("attempt-2") });
    renderCloud(api);
    await screen.findByText("No wedding events yet. Create one below to get started.");
    fireEvent.change(screen.getByLabelText("Event name"), { target: { value: "Reception one" } });
    fireEvent.click(screen.getByRole("button", { name: "Create wedding event" }));
    await screen.findByText(/cloud service is unreachable/i);
    fireEvent.change(screen.getByLabelText("Event name"), { target: { value: "Reception two" } });
    fireEvent.click(screen.getByRole("button", { name: "Create wedding event" }));
    await screen.findByText(/request needs correction/i);
    expect(create.mock.calls.map(([command]) => command.idempotencyKey)).toEqual(["attempt-1", "attempt-2"]);
  });

  it("saves complete event data with the loaded revision and preserves the draft on conflict", async () => {
    const update = vi.fn().mockRejectedValue(new ApplicationApiError("conflict", "This event changed since you loaded it. Refresh the event before continuing.", 409, "revision_conflict"));
    const get = vi.fn().mockResolvedValue(event);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]), get, update } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Edit event details" }));
    fireEvent.change(screen.getAllByLabelText("Event name")[1], { target: { value: "Edited reception" } });
    fireEvent.click(screen.getByRole("button", { name: "Save event revision" }));
    expect(await screen.findByText(/event changed since you loaded it/i)).toBeTruthy();
    expect(update).toHaveBeenCalledWith(event.eventId, expect.objectContaining({
      name: "Edited reception", expectedRevision: 3, problem,
    }));
    expect(screen.getAllByLabelText("Event name")[1]).toHaveValue("Edited reception");
    fireEvent.click(screen.getByRole("button", { name: "Reload latest event and review changes" }));
    await waitFor(() => expect(screen.getAllByLabelText("Event name")[1]).toHaveValue(event.name));
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("saves a complete seating-problem edit through the revision-conditional event update", async () => {
    const changedProblem = { ...problem, seed: problem.seed + 1 };
    const update = vi.fn().mockResolvedValue({ ...event, revision: 4, problem: changedProblem });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]), update } });
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Edit event details" }));
    const editor = screen.getByLabelText("Complete seating problem JSON");
    fireEvent.change(editor, { target: { value: JSON.stringify(changedProblem, null, 2) } });
    fireEvent.click(screen.getByRole("button", { name: "Save event revision" }));
    expect(await screen.findByText("Event saved as revision 4.")).toBeTruthy();
    expect(update).toHaveBeenCalledWith(event.eventId, expect.objectContaining({
      expectedRevision: 3, problem: changedProblem,
    }));
  });

  it("reconciles an ambiguous event save by reading current state instead of blindly retrying", async () => {
    const changedProblem = { ...problem, seed: problem.seed + 1 };
    const saved = { ...event, name: "Edited reception", revision: 4, problem: changedProblem };
    const update = vi.fn().mockRejectedValue(new ApplicationApiError("network", "request response lost", undefined, undefined, undefined, "cloud_network_error"));
    const get = vi.fn().mockResolvedValueOnce(event).mockResolvedValue(saved);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]), get, update } });
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Edit event details" }));
    fireEvent.change(screen.getAllByLabelText("Event name")[1], { target: { value: "Edited reception" } });
    fireEvent.change(screen.getByLabelText("Complete seating problem JSON"), { target: { value: JSON.stringify(changedProblem, null, 2) } });
    fireEvent.click(screen.getByRole("button", { name: "Save event revision" }));
    expect(await screen.findByText("Event save confirmed at revision 4.")).toBeTruthy();
    expect(update).toHaveBeenCalledOnce();
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("confirms plan acceptance and reloads the accepted event and plan", async () => {
    const acceptedEvent = { ...event, revision: 4, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const acceptedPlan = { ...plan, accepted: true };
    const api = makeApi({
      events: { list: vi.fn().mockResolvedValue([event]), get: vi.fn().mockResolvedValueOnce(event).mockResolvedValue(acceptedEvent) },
      plans: { get: vi.fn().mockResolvedValueOnce(plan).mockResolvedValue(acceptedPlan), accept: vi.fn().mockResolvedValue(acceptedPlan), list: vi.fn().mockResolvedValue([planSummary]) },
    });
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Accept verified plan" }));
    expect(await screen.findByText("Plan acceptance confirmed from the server.")).toBeTruthy();
    expect(confirm).toHaveBeenCalledOnce();
    expect(api.plans.accept).toHaveBeenCalledOnce();
    expect(api.plans.accept).toHaveBeenCalledWith(event.eventId, plan.planId, { expectedRevision: 3 });
    expect(await screen.findByText(/Accepted plan: plan-1/)).toBeTruthy();
  });

  it("reconciles a network-ambiguous acceptance with reads and never resubmits it", async () => {
    const acceptedEvent = { ...event, revision: 4, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const api = makeApi({
      events: { list: vi.fn().mockResolvedValue([event]), get: vi.fn().mockResolvedValueOnce(event).mockResolvedValue(acceptedEvent) },
      plans: { get: vi.fn().mockResolvedValueOnce(plan).mockResolvedValue({ ...plan, accepted: true }),
        accept: vi.fn().mockRejectedValue(new ApplicationApiError("network", "connection lost after request")),
        list: vi.fn().mockResolvedValue([{ ...planSummary, accepted: true }]) },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Accept verified plan" }));
    expect(await screen.findByText(/acceptance completed; the latest accepted state was loaded/i)).toBeTruthy();
    expect(api.plans.accept).toHaveBeenCalledOnce();
    expect(api.events.get).toHaveBeenCalledTimes(2);
  });

  it("reconciles an acceptance conflict without retrying acceptance", async () => {
    const latestEvent = { ...event, revision: 4 };
    const api = makeApi({
      events: { list: vi.fn().mockResolvedValue([event]), get: vi.fn().mockResolvedValueOnce(event).mockResolvedValue(latestEvent) },
      plans: { accept: vi.fn().mockRejectedValue(new ApplicationApiError("conflict", "This event changed since you loaded it. Refresh the event before continuing.", 409, "revision_conflict")),
        get: vi.fn().mockResolvedValue({ ...plan, sourceRevision: 3 }), list: vi.fn().mockResolvedValue([planSummary]) },
    });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await screen.findByRole("option", { name: /Winter reception.*revision 3/ });
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: event.eventId } });
    await screen.findByRole("heading", { name: event.name });
    fireEvent.click(screen.getByRole("button", { name: "Accept verified plan" }));
    expect(await screen.findByText(/event changed since you loaded it/i)).toBeTruthy();
    expect(api.plans.accept).toHaveBeenCalledOnce();
    expect(api.events.get).toHaveBeenCalledTimes(2);
  });

  it("submits a solve job with the current revision and a stable idempotency key, then refreshes manually", async () => {
    const submitSolve = vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" });
    const running: JobResponse = { ...queuedSolve, status: "RUNNING" };
    const getJob = vi.fn().mockResolvedValue(running);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { submitSolve, get: getJob } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("solve-key-1") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    expect(await screen.findByText("Solve job accepted.")).toBeTruthy();
    expect(submitSolve).toHaveBeenCalledWith({ eventId: event.eventId, expectedRevision: 3,
      variant: "balanced", idempotencyKey: "solve-key-1" });
    expect(await screen.findByText("QUEUED")).toBeTruthy();
    expect(getJob).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));
    expect(await screen.findByText("RUNNING")).toBeTruthy();
    expect(getJob).toHaveBeenCalledWith("job-1");
  });

  it("prevents duplicate solve submissions while the request is pending", async () => {
    let resolveSubmit!: (value: typeof queuedSolve & { statusUrl: string }) => void;
    const pending = new Promise<typeof queuedSolve & { statusUrl: string }>((resolve) => { resolveSubmit = resolve; });
    const submitSolve = vi.fn().mockReturnValue(pending);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) }, jobs: { submitSolve } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("solve-pending-key") });
    renderCloud(api);
    await openEvent();
    const button = screen.getByRole("button", { name: "Start solve" });
    fireEvent.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    fireEvent.click(button);
    expect(submitSolve).toHaveBeenCalledOnce();
    act(() => { resolveSubmit({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }); });
    await screen.findByText("Solve job accepted.");
  });

  it("retries an ambiguous solve response with the identical command and key", async () => {
    const submitSolve = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("timeout", "Timed out"))
      .mockResolvedValueOnce({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) }, jobs: { submitSolve } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("same-solve-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    expect(await screen.findByText(/server may have accepted this request/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry same submission" }));
    await screen.findByText("Solve job accepted.");
    expect(submitSolve).toHaveBeenCalledTimes(2);
    expect(submitSolve.mock.calls[0]?.[0]).toEqual(submitSolve.mock.calls[1]?.[0]);
    expect(submitSolve.mock.calls[0]?.[0].idempotencyKey).toBe("same-solve-key");
    expect(screen.getByRole("button", { name: "Start solve" })).toBeDisabled();
  });

  it("submits a repair against the current accepted plan and does not invent a proposal", async () => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const acceptedSummary = { ...planSummary, accepted: true };
    const submitRepair = vi.fn().mockResolvedValue({ jobId: "repair-job-1", eventId: event.eventId,
      jobType: "repair", status: "QUEUED", sourceRevision: 3, statusUrl: "/v1/jobs/repair-job-1" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get: vi.fn().mockResolvedValue(acceptedEvent) },
      plans: { list: vi.fn().mockResolvedValue([acceptedSummary]) }, repairs: { submit: submitRepair } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn()
      .mockReturnValueOnce("new-household-id").mockReturnValueOnce("new-guest-id-1")
      .mockReturnValueOnce("new-guest-id-2").mockReturnValueOnce("repair-key-1") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "Late arrivals" } });
    fireEvent.change(screen.getByLabelText(/Guest names/), { target: { value: "A Guest, B Guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    expect(await screen.findByText("Repair job accepted.")).toBeTruthy();
    const [command] = submitRepair.mock.calls[0] ?? [];
    expect(command).toMatchObject({ eventId: event.eventId, expectedRevision: 3,
      basePlanId: plan.planId, idempotencyKey: "repair-key-1", delta: { kind: "add_household" } });
    expect(command.delta.payload.household).toMatchObject({ name: "Late arrivals", guestIds: expect.any(Array) });
    expect(command.delta.payload.guests).toHaveLength(2);
    expect(await screen.findByText("QUEUED")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: /Repair proposal/ })).toBeNull();
  });

  it("retries a repair with the original delta, base plan, revision, and idempotency key", async () => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const submit = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("network", "No response"))
      .mockResolvedValueOnce({ jobId: "repair-job-1", eventId: event.eventId, jobType: "repair",
        status: "QUEUED", sourceRevision: 3, statusUrl: "/v1/jobs/repair-job-1" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get: vi.fn().mockResolvedValue(acceptedEvent) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, accepted: true }]) }, repairs: { submit } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValueOnce("household-id").mockReturnValueOnce("guest-id").mockReturnValueOnce("repair-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "Late arrivals" } });
    fireEvent.change(screen.getByLabelText(/Guest names/), { target: { value: "A Guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    expect(await screen.findByText(/same idempotency key and unchanged request/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry same submission" }));
    await screen.findByText("Repair job accepted.");
    expect(submit).toHaveBeenCalledTimes(2);
    expect(submit.mock.calls[0]?.[0]).toEqual(submit.mock.calls[1]?.[0]);
    expect(submit.mock.calls[0]?.[0].idempotencyKey).toBe("repair-key");
  });

  it("uses a new idempotency key when a repair payload changes", async () => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const submit = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("validation", "The request needs correction.", 400))
      .mockResolvedValueOnce({ jobId: "repair-job-1", eventId: event.eventId, jobType: "repair",
        status: "QUEUED", sourceRevision: 3, statusUrl: "/v1/jobs/repair-job-1" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get: vi.fn().mockResolvedValue(acceptedEvent) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, accepted: true }]) }, repairs: { submit } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn()
      .mockReturnValueOnce("household-one").mockReturnValueOnce("guest-one").mockReturnValueOnce("request-key-one")
      .mockReturnValueOnce("household-two").mockReturnValueOnce("guest-two").mockReturnValueOnce("request-key-two") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "First draft" } });
    fireEvent.change(screen.getByLabelText(/Guest names/), { target: { value: "A Guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    expect(await screen.findByText(/request needs correction/i)).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "Changed draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    await screen.findByText("Repair job accepted.");
    expect(submit).toHaveBeenCalledTimes(2);
    expect(submit.mock.calls[0]?.[0].idempotencyKey).toBe("request-key-one");
    expect(submit.mock.calls[1]?.[0].idempotencyKey).toBe("request-key-two");
    expect(submit.mock.calls[0]?.[0].delta.payload.household.name).toBe("First draft");
    expect(submit.mock.calls[1]?.[0].delta.payload.household.name).toBe("Changed draft");
  });

  it("submits guest cancellation as the documented resize delta", async () => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const submit = vi.fn().mockResolvedValue({ jobId: "repair-job-1", eventId: event.eventId, jobType: "repair",
      status: "QUEUED", sourceRevision: 3, statusUrl: "/v1/jobs/repair-job-1" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get: vi.fn().mockResolvedValue(acceptedEvent) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, accepted: true }]) }, repairs: { submit } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("cancel-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Repair operation"), { target: { value: "remove_guest" } });
    fireEvent.change(screen.getByLabelText("Guest to remove"), { target: { value: "G1" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    await screen.findByText("Repair job accepted.");
    expect(submit.mock.calls[0]?.[0].delta).toMatchObject({ kind: "resize",
      payload: { householdId: "H1", removeGuestIds: ["G1"] } });
  });

  it("loads a repair proposal only after a successful job result references it", async () => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const proposal: RepairProposal = { repairId: "repair-1", eventId: event.eventId, jobId: "repair-job-1",
      status: "PROPOSED", decisionStatus: "PENDING", basePlanId: plan.planId, sourceRevision: 3,
      candidatePlanId: "candidate-plan-1", createdAt: "2026-12-21T09:31:00Z", decisionAt: null, result: null };
    const succeeded: JobResponse = { ...queuedSolve, jobId: "repair-job-1", jobType: "repair", status: "SUCCEEDED",
      result: { kind: "repair_proposal", repairId: proposal.repairId, candidatePlanId: proposal.candidatePlanId!, solverStatus: "feasible" } };
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get: vi.fn().mockResolvedValue(acceptedEvent) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, accepted: true }]) },
      repairs: { submit: vi.fn().mockResolvedValue({ jobId: "repair-job-1", eventId: event.eventId, jobType: "repair",
        status: "QUEUED", sourceRevision: 3, statusUrl: "/v1/jobs/repair-job-1" }), get: vi.fn().mockResolvedValue(proposal) },
      jobs: { get: vi.fn().mockResolvedValue(succeeded) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn()
      .mockReturnValueOnce("household-id").mockReturnValueOnce("guest-id").mockReturnValueOnce("repair-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "Late arrivals" } });
    fireEvent.change(screen.getByLabelText(/Guest names/), { target: { value: "A Guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    await screen.findByText("Repair job accepted.");
    expect(screen.queryByRole("heading", { name: "Repair proposal repair-1" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));
    expect(await screen.findByRole("heading", { name: "Repair proposal repair-1" })).toBeTruthy();
    expect(screen.getByText(/remains unaccepted/i)).toBeTruthy();
  });

  it("requires an accepted base plan before enabling repair submission", async () => {
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) } });
    renderCloud(api);
    await openEvent();
    expect(screen.getByText("Accept a seating plan before submitting a repair.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Submit repair job" })).toBeDisabled();
    expect(api.repairs.submit).not.toHaveBeenCalled();
  });

  it("refreshes the event after solve submission reports a stale revision", async () => {
    const submitSolve = vi.fn().mockRejectedValue(new ApplicationApiError("conflict",
      "This event changed since you loaded it. Refresh the event before continuing.", 409, "revision_conflict"));
    const get = vi.fn().mockResolvedValue(event);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]), get }, jobs: { submitSolve } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("stale-solve-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    expect(await screen.findByText(/event changed since you loaded it/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reload event and accepted plan" }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  });

  it.each([
    ["revision_conflict", "The event changed since you loaded it. Refresh the event before continuing."],
    ["revision_conflict", "The accepted base plan changed; refresh before retrying."],
  ])("requires event refresh after a stale repair submission (%s)", async (code, message) => {
    const acceptedEvent = { ...event, acceptedPlanId: plan.planId,
      latestAcceptedPlan: { ...planSummary, accepted: true } };
    const submit = vi.fn().mockRejectedValue(new ApplicationApiError("conflict", message, 409, code));
    const get = vi.fn().mockResolvedValue(acceptedEvent);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([acceptedEvent]), get },
      repairs: { submit } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("conflicted-repair-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "Late arrivals" } });
    fireEvent.change(screen.getByLabelText(/Guest names/), { target: { value: "A Guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair job" }));
    expect(await screen.findByText(message)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reload event and accepted plan" }));
    await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  });

  it.each([
    { status: "DISPATCHING", label: "DISPATCHING", result: null, error: null },
    { status: "INFEASIBLE", label: "INFEASIBLE", result: { kind: "solver_result", solution: {
      status: "infeasible", engine: "cpsat", seed: 42, assignments: {}, metrics: null,
      explanations: null, diagnostics: { reasons: ["Seat capacity is insufficient."], suggestions: ["Add tables."], relaxedGroups: [] },
    } }, error: null },
    { status: "FAILED", label: "FAILED · dispatch unavailable", result: null,
      error: { code: "DISPATCH_UNAVAILABLE", message: "The workflow could not be started." } },
    { status: "FAILED", label: "FAILED · timed out", result: null,
      error: { code: "WORKFLOW_EXECUTION_TIMED_OUT", message: "The solver job timed out." } },
    { status: "FAILED", label: "FAILED · aborted", result: null,
      error: { code: "WORKFLOW_EXECUTION_ABORTED", message: "The solver job was aborted." } },
    { status: "STALE", label: "STALE", result: null,
      error: { code: "STALE_REVISION", message: "The event changed during this solve." } },
    { status: "CANCELLED", label: "CANCELLED", result: null, error: null },
  ] as const)("presents documented job outcome $status safely", async ({ status, label, result, error }) => {
    const terminal: JobResponse = { ...queuedSolve, status: status as JobResponse["status"],
      result: result as JobResponse["result"], error: error as JobResponse["error"] };
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }),
        get: vi.fn().mockResolvedValue(terminal) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("outcome-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await screen.findByText("Solve job accepted.");
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));
    expect(await screen.findByText(label)).toBeTruthy();
    if (status === "INFEASIBLE") {
      expect(screen.getByText(/solver proved that this request is infeasible/i)).toBeTruthy();
      expect(screen.getByText("Seat capacity is insufficient.")).toBeTruthy();
    }
    if (error) expect(screen.getByText(new RegExp(error.message))).toBeTruthy();
  });

  it("shows successful solve results only after the job reports a plan reference", async () => {
    const succeeded: JobResponse = { ...queuedSolve, status: "SUCCEEDED",
      result: { kind: "plan", planId: plan.planId, solverStatus: "feasible" } };
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }), get: vi.fn().mockResolvedValue(succeeded) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("success-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await screen.findByText("Solve job accepted.");
    expect(screen.queryByText(/Verified solve result/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Refresh job status" }));
    expect(await screen.findByText(/Verified solve result: plan plan-1/)).toBeTruthy();
    expect(await screen.findByRole("heading", { name: "Plan plan-1" })).toBeTruthy();
  });

  it("shows safe authentication errors for job submission", async () => {
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { submitSolve: vi.fn().mockRejectedValue(new ApplicationApiError("authentication", "Sign in is required to continue.")) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("auth-key") });
    renderCloud(api);
    await openEvent();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    expect(await screen.findByText("Your session has expired. Sign in again to continue.")).toBeTruthy();
  });

  it("automatically polls queued and running jobs, then reconciles a successful plan", async () => {
    const succeeded: JobResponse = { ...queuedSolve, status: "SUCCEEDED",
      result: { kind: "plan", planId: plan.planId, solverStatus: "feasible" } };
    const getJob = vi.fn().mockResolvedValueOnce({ ...queuedSolve, status: "RUNNING" }).mockResolvedValueOnce(succeeded);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("poll-key") });
    renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("Solve job accepted.")).toBeTruthy();
    expect(sessionStorage.getItem("shaadi-seating-solver:cloud-job:v1")).toBe(JSON.stringify({
      version: 1, jobId: "job-1", eventId: event.eventId,
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText("RUNNING")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText(/Verified solve result: plan plan-1/)).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Plan plan-1" })).toBeTruthy();
    expect(getJob).toHaveBeenCalledTimes(2);
  });

  it("stops polling after a terminal failure and keeps failure distinct from infeasibility", async () => {
    const failed: JobResponse = { ...queuedSolve, status: "FAILED",
      error: { code: "WORKFLOW_EXECUTION_TIMED_OUT", message: "The workflow timed out." } };
    const getJob = vi.fn().mockResolvedValueOnce({ ...queuedSolve, status: "DISPATCHING" })
      .mockResolvedValueOnce({ ...queuedSolve, status: "RUNNING" }).mockResolvedValueOnce(failed);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("terminal-key") });
    renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("Solve job accepted.")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText("DISPATCHING")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText("RUNNING")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText("FAILED · timed out")).toBeTruthy();
    expect(screen.queryByText(/solver proved that this request is infeasible/i)).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(getJob).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole("button", { name: "Refresh job status" })).toBeNull();
  });

  it("does not overlap status requests while a poll is still in flight", async () => {
    let resolvePoll!: (value: JobResponse) => void;
    const pendingPoll = new Promise<JobResponse>((resolve) => { resolvePoll = resolve; });
    const getJob = vi.fn().mockReturnValue(pendingPoll);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("overlap-key") });
    renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("Solve job accepted.")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(getJob).toHaveBeenCalledOnce();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(getJob).toHaveBeenCalledOnce();
    act(() => { resolvePoll({ ...queuedSolve, status: "RUNNING" }); });
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByText("RUNNING")).toBeTruthy();
  });

  it("cleans up the scheduled poll when the cloud workspace unmounts", async () => {
    const getJob = vi.fn();
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("unmount-key") });
    const view = renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText("Solve job accepted.")).toBeTruthy();
    view.unmount();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(getJob).not.toHaveBeenCalled();
  });

  it("recovers a prior job after refresh using only stored IDs and server status", async () => {
    sessionStorage.setItem("shaadi-seating-solver:cloud-job:v1", JSON.stringify({
      version: 1, jobId: "job-1", eventId: event.eventId,
    }));
    const running = { ...queuedSolve, status: "RUNNING" as const };
    const getJob = vi.fn().mockResolvedValue(running);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) }, jobs: { get: getJob } });
    renderCloud(api);
    expect(await screen.findByText("RUNNING")).toBeTruthy();
    expect(getJob).toHaveBeenCalledWith("job-1");
    expect(sessionStorage.getItem("shaadi-seating-solver:cloud-job:v1")).toBe(JSON.stringify({
      version: 1, jobId: "job-1", eventId: event.eventId,
    }));
    expect(screen.getByText(/previous job was checked with the server/i)).toBeTruthy();
  });

  it("keeps polling after a transient failure and honors Retry-After as a minimum", async () => {
    const getJob = vi.fn()
      .mockRejectedValueOnce(new ApplicationApiError("rate_limited", "Wait before retrying.", 429, "throttled", 6))
      .mockResolvedValueOnce({ ...queuedSolve, status: "RUNNING" });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("retry-after-key") });
    renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(screen.getByText("The service is busy. Try again in 6 seconds.")).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(5_900); });
    expect(getJob).toHaveBeenCalledOnce();
    await act(async () => { await vi.advanceTimersByTimeAsync(200); });
    expect(screen.getByText("RUNNING")).toBeTruthy();
    expect(getJob).toHaveBeenCalledTimes(2);
  });

  it("keeps tracking a job while switching events and does not load its result into the other event", async () => {
    const otherEvent: EventDetail = { ...event, eventId: "event-2", name: "Garden reception", acceptedPlanId: null };
    const succeeded: JobResponse = { ...queuedSolve, status: "SUCCEEDED",
      result: { kind: "plan", planId: plan.planId, solverStatus: "feasible" } };
    let resolveJob!: (value: JobResponse) => void;
    const pendingJob = new Promise<JobResponse>((resolve) => { resolveJob = resolve; });
    const getEvent = vi.fn().mockImplementation(async (eventId: string) => eventId === event.eventId ? event : otherEvent);
    const getJob = vi.fn().mockReturnValue(pendingJob);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event, otherEvent]), get: getEvent },
      plans: { list: vi.fn().mockImplementation(async (eventId: string) => eventId === event.eventId ? [planSummary] : []) },
      jobs: { get: getJob, submitSolve: vi.fn().mockResolvedValue({ ...queuedSolve, statusUrl: "/v1/jobs/job-1" }) } });
    vi.stubGlobal("crypto", { randomUUID: vi.fn().mockReturnValue("switch-job-key") });
    renderCloud(api);
    await openEvent();
    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: "Start solve" }));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    await act(async () => { await vi.advanceTimersByTimeAsync(2_600); });
    expect(getJob).toHaveBeenCalledOnce();
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: otherEvent.eventId } });
    await act(async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByRole("heading", { name: otherEvent.name })).toBeTruthy();
    act(() => { resolveJob(succeeded); });
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.getByText(/Solve job job-1/)).toBeTruthy();
    expect(screen.getByText(otherEvent.name)).toBeTruthy();
    expect(api.plans.get).not.toHaveBeenCalledWith(otherEvent.eventId, plan.planId);
    expect(screen.queryByRole("heading", { name: "Plan plan-1" })).toBeNull();
  });

  it("reports a job that cannot be verified without trusting or discarding its saved reference", async () => {
    sessionStorage.setItem("shaadi-seating-solver:cloud-job:v1", JSON.stringify({
      version: 1, jobId: "deleted-job", eventId: event.eventId,
    }));
    const api = makeApi({ jobs: { get: vi.fn().mockRejectedValue(new ApplicationApiError("not_found", "Not found", 404)) } });
    renderCloud(api);
    expect(await screen.findByText(/saved job could not be verified/i)).toBeTruthy();
    expect(sessionStorage.getItem("shaadi-seating-solver:cloud-job:v1")).toContain("deleted-job");
  });

  it("loads paginated repair history and deduplicates repeated records", async () => {
    const list = vi.fn().mockImplementation((_eventId: string, query: { cursor?: string }) => Promise.resolve(
      query.cursor
        ? { items: [secondRepairItem, repairHistoryItem], nextCursor: null }
        : { items: [repairHistoryItem], nextCursor: "next-page" },
    ));
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) }, repairs: { list } });
    renderCloud(api);
    await openEvent();
    expect(await screen.findByRole("button", { name: "repair-1" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Load more repair history" }));
    expect(await screen.findByRole("button", { name: "repair-2" })).toBeTruthy();
    expect(screen.getAllByRole("button", { name: "repair-1" })).toHaveLength(1);
    expect(list).toHaveBeenLastCalledWith(event.eventId, { limit: 50, cursor: "next-page" });
  });

  it("shows empty and retryable repair-history error states", async () => {
    const list = vi.fn().mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ items: [], nextCursor: null });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) }, repairs: { list } });
    renderCloud(api);
    await openEvent();
    expect(await screen.findByText(/Repair history could not be loaded/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Retry repair history" }));
    expect(await screen.findByText("No repair proposals have been recorded for this event.")).toBeTruthy();
  });

  it("loads and validates selected repair details before displaying the proposal", async () => {
    const get = vi.fn().mockResolvedValue(repairProposal);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      repairs: { list: vi.fn().mockResolvedValue({ items: [repairHistoryItem], nextCursor: null }), get } });
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    expect(await screen.findByText("Moved one household to fit the late RSVP.")).toBeTruthy();
    expect(screen.getByText(/1 households moved/)).toBeTruthy();
    expect(get).toHaveBeenCalledWith(event.eventId, repairHistoryItem.repairId);
  });

  it.each([
    ["event ID", { eventId: "another-event" }],
    ["repair ID", { repairId: "another-repair" }],
    ["source revision", { sourceRevision: 99 }],
    ["base plan", { basePlanId: "another-base-plan" }],
    ["candidate plan", { candidatePlanId: "another-candidate-plan" }],
  ] as const)("rejects mismatched repair detail %s and never displays it as the selected proposal", async (_field, overrides) => {
    const get = vi.fn().mockResolvedValue({ ...repairProposal, ...overrides });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      repairs: { list: vi.fn().mockResolvedValue({ items: [repairHistoryItem], nextCursor: null }), get } });
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    expect(await screen.findByText(/service returned an invalid response/i)).toBeTruthy();
    expect(screen.queryByText("Moved one household to fit the late RSVP.")).toBeNull();
  });

  it("accepts a current verified proposal with If-Match revision and reloads accepted state", async () => {
    let currentEvent = eventWithRepairBase;
    let currentRepair = repairProposal;
    const acceptedPlan: PlanDetail = { ...plan, planId: "candidate-plan-1", eventId: event.eventId,
      accepted: true, version: 2, sourceRevision: event.revision };
    const accept = vi.fn().mockImplementation(async () => {
      currentRepair = { ...currentRepair, decisionStatus: "ACCEPTED", decisionAt: "2026-12-24T11:00:00Z" };
      currentEvent = { ...currentEvent, revision: 4, acceptedPlanId: "candidate-plan-1",
        latestAcceptedPlan: { ...planSummary, planId: "candidate-plan-1", version: 2, accepted: true } };
      return { repair: currentRepair, eventRevision: 4, acceptedPlanId: "candidate-plan-1" };
    });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]),
      get: vi.fn().mockImplementation(async () => currentEvent) },
      plans: { list: vi.fn().mockImplementation(async () => currentEvent.revision === 3
        ? [{ ...planSummary, planId: "base-plan-1", accepted: true }]
        : [{ ...planSummary, planId: "candidate-plan-1", version: 2, accepted: true }]),
        get: vi.fn().mockImplementation(async (_eventId: string, planId: string) => planId === "candidate-plan-1" ? acceptedPlan : plan) },
      repairs: { list: vi.fn().mockImplementation(async () => ({ items: [currentRepair], nextCursor: null })),
        get: vi.fn().mockImplementation(async () => currentRepair), accept } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    expect(await screen.findByText("Moved one household to fit the late RSVP.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Accept repair proposal" }));
    expect(await screen.findByText(/Repair proposal accepted/)).toBeTruthy();
    expect(accept).toHaveBeenCalledWith(event.eventId, "repair-1", { expectedRevision: 3 });
    expect(screen.getByText(/This repair was accepted/)).toBeTruthy();
    expect(screen.getByText(/CURRENT EVENT · REVISION 4/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Accept repair proposal" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject repair proposal" })).toBeNull();
  });

  it("rejects a pending proposal explicitly without sending an event revision precondition", async () => {
    let currentRepair = repairProposal;
    const reject = vi.fn().mockImplementation(async () => {
      currentRepair = { ...currentRepair, decisionStatus: "REJECTED", decisionAt: "2026-12-24T11:00:00Z" };
      return currentRepair;
    });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]), get: vi.fn().mockResolvedValue(eventWithRepairBase) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, planId: "base-plan-1", accepted: true }]) },
      repairs: { list: vi.fn().mockImplementation(async () => ({ items: [currentRepair], nextCursor: null })),
        get: vi.fn().mockImplementation(async () => currentRepair), reject } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    await screen.findByText("Moved one household to fit the late RSVP.");
    fireEvent.click(screen.getByRole("button", { name: "Reject repair proposal" }));
    expect(await screen.findByText(/Repair proposal rejected/)).toBeTruthy();
    expect(reject).toHaveBeenCalledOnce();
    expect(reject).toHaveBeenCalledWith(event.eventId, "repair-1");
    expect(screen.getByText(/This repair was rejected/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Accept repair proposal" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Reject repair proposal" })).toBeNull();
  });

  it("prevents duplicate accept requests while a repair decision is pending", async () => {
    let resolveAccept!: (value: { repair: RepairHistoryItem; eventRevision: number; acceptedPlanId: string }) => void;
    let currentRepair = repairProposal;
    let currentEvent = eventWithRepairBase;
    const pending = new Promise<{ repair: RepairHistoryItem; eventRevision: number; acceptedPlanId: string }>((resolve) => { resolveAccept = resolve; });
    const accept = vi.fn().mockReturnValue(pending);
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]), get: vi.fn().mockImplementation(async () => currentEvent) },
      plans: { list: vi.fn().mockResolvedValue([]) },
      repairs: { list: vi.fn().mockImplementation(async () => ({ items: [currentRepair], nextCursor: null })),
        get: vi.fn().mockImplementation(async () => currentRepair), accept } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    await screen.findByText("Moved one household to fit the late RSVP.");
    const button = screen.getByRole("button", { name: "Accept repair proposal" });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    fireEvent.click(button);
    expect(accept).toHaveBeenCalledOnce();
    currentRepair = { ...currentRepair, decisionStatus: "ACCEPTED" };
    currentEvent = { ...currentEvent, revision: 4, acceptedPlanId: "candidate-plan-1" };
    await act(async () => { resolveAccept({ repair: { ...repairHistoryItem, decisionStatus: "ACCEPTED" },
      eventRevision: 4, acceptedPlanId: "candidate-plan-1" }); });
    expect(await screen.findByText(/Repair proposal accepted/)).toBeTruthy();
  });

  it("reconciles an ambiguous acceptance by reloading repair and event state without resubmitting", async () => {
    let currentRepair = repairProposal;
    let currentEvent = eventWithRepairBase;
    const accept = vi.fn().mockImplementation(async () => {
      currentRepair = { ...currentRepair, decisionStatus: "ACCEPTED" };
      currentEvent = { ...currentEvent, revision: 4, acceptedPlanId: "candidate-plan-1" };
      throw new ApplicationApiError("timeout", "The response timed out.");
    });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]), get: vi.fn().mockImplementation(async () => currentEvent) },
      plans: { list: vi.fn().mockResolvedValue([]) },
      repairs: { list: vi.fn().mockImplementation(async () => ({ items: [currentRepair], nextCursor: null })),
        get: vi.fn().mockImplementation(async () => currentRepair), accept } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    await screen.findByText("Moved one household to fit the late RSVP.");
    fireEvent.click(screen.getByRole("button", { name: "Accept repair proposal" }));
    expect(await screen.findByText(/acceptance was confirmed from current server state/i)).toBeTruthy();
    expect(accept).toHaveBeenCalledOnce();
    expect(screen.getByText(/This repair was accepted/)).toBeTruthy();
  });

  it("reconciles an ambiguous rejection and does not blindly repeat it", async () => {
    let currentRepair = repairProposal;
    const reject = vi.fn().mockImplementation(async () => {
      currentRepair = { ...currentRepair, decisionStatus: "REJECTED" };
      throw new ApplicationApiError("network", "No response.");
    });
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]), get: vi.fn().mockResolvedValue(eventWithRepairBase) },
      plans: { list: vi.fn().mockResolvedValue([{ ...planSummary, planId: "base-plan-1", accepted: true }]) },
      repairs: { list: vi.fn().mockImplementation(async () => ({ items: [currentRepair], nextCursor: null })),
        get: vi.fn().mockImplementation(async () => currentRepair), reject } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    await screen.findByText("Moved one household to fit the late RSVP.");
    fireEvent.click(screen.getByRole("button", { name: "Reject repair proposal" }));
    expect(await screen.findByText(/rejection was confirmed from current server state/i)).toBeTruthy();
    expect(reject).toHaveBeenCalledOnce();
    expect(screen.getByText(/This repair was rejected/)).toBeTruthy();
  });

  it("marks a pending proposal stale after revision conflict and disables acceptance", async () => {
    let currentEvent = eventWithRepairBase;
    const accept = vi.fn().mockRejectedValue(new ApplicationApiError("conflict",
      "This event changed since you loaded it. Refresh the event before continuing.", 409, "revision_conflict"));
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([eventWithRepairBase]), get: vi.fn().mockImplementation(async () => currentEvent) },
      repairs: { list: vi.fn().mockResolvedValue({ items: [repairHistoryItem], nextCursor: null }),
        get: vi.fn().mockResolvedValue(repairProposal), accept } });
    vi.spyOn(window, "confirm").mockReturnValue(true);
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    await screen.findByText("Moved one household to fit the late RSVP.");
    fireEvent.click(screen.getByRole("button", { name: "Accept repair proposal" }));
    // The API conflict is reconciled against an advanced event and a still-pending proposal.
    currentEvent = { ...currentEvent, revision: 4, acceptedPlanId: "another-plan" };
    expect(await screen.findByText(/event changed before this decision/i)).toBeTruthy();
    expect(screen.getByText(/This proposal is stale/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Accept repair proposal" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject repair proposal" })).toBeEnabled();
  });

  it("ignores a stale repair-detail response after another history item is selected", async () => {
    let resolveFirst!: (value: RepairProposal) => void;
    const firstPending = new Promise<RepairProposal>((resolve) => { resolveFirst = resolve; });
    const get = vi.fn().mockImplementation((_eventId: string, repairId: string) => repairId === "repair-1"
      ? firstPending : Promise.resolve(secondRepairProposal));
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event]) },
      repairs: { list: vi.fn().mockResolvedValue({ items: [repairHistoryItem, secondRepairItem], nextCursor: null }), get } });
    renderCloud(api);
    await openEvent();
    fireEvent.click(await screen.findByRole("button", { name: "repair-1" }));
    fireEvent.click(screen.getByRole("button", { name: "repair-2" }));
    expect(await screen.findByText("A second repair proposal.")).toBeTruthy();
    act(() => { resolveFirst(repairProposal); });
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByText("A second repair proposal.")).toBeTruthy();
    expect(screen.queryByText("Moved one household to fit the late RSVP.")).toBeNull();
  });

  it("clears and fences repair history when switching events", async () => {
    const otherEvent: EventDetail = { ...event, eventId: "event-2", name: "Garden reception" };
    let resolveFirst!: (value: { items: RepairHistoryItem[]; nextCursor: null }) => void;
    const pendingFirst = new Promise<{ items: RepairHistoryItem[]; nextCursor: null }>((resolve) => { resolveFirst = resolve; });
    const otherRepair: RepairHistoryItem = { ...repairHistoryItem, eventId: otherEvent.eventId, repairId: "repair-2" };
    const list = vi.fn().mockImplementation((eventId: string) => eventId === event.eventId
      ? pendingFirst : Promise.resolve({ items: [otherRepair], nextCursor: null }));
    const api = makeApi({ events: { list: vi.fn().mockResolvedValue([event, otherEvent]),
      get: vi.fn().mockImplementation(async (eventId: string) => eventId === event.eventId ? event : otherEvent) },
      repairs: { list } });
    renderCloud(api);
    await openEvent();
    fireEvent.change(screen.getByLabelText("Open event"), { target: { value: otherEvent.eventId } });
    expect(await screen.findByRole("heading", { name: otherEvent.name })).toBeTruthy();
    expect(await screen.findByRole("button", { name: "repair-2" })).toBeTruthy();
    act(() => { resolveFirst({ items: [repairHistoryItem], nextCursor: null }); });
    await act(async () => { await Promise.resolve(); });
    expect(screen.queryByRole("button", { name: "repair-1" })).toBeNull();
    expect(list).toHaveBeenCalledWith(otherEvent.eventId, { limit: 50 });
  });
});
