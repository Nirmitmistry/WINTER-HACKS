import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "./App.js";
import type { SeatingApi } from "./api/domain.js";
import { AuthProvider } from "./auth/AuthProvider.js";
import type { AuthClient } from "./auth/types.js";

const optimalResponse = {
  status: "optimal",
  engine: "cpsat",
  seed: 42,
  assignments: { H001: "T01" },
  metrics: { violations: 0, avgWarmth: 73, minWarmthNormal: 42, minWarmthCritical: 80, freeSeats: 12, tablesWithSlack: 6, solveMs: 1200 },
  explanations: { H001: { table: "T01", warmthRank: 1, whyNotBetter: [] } },
  diagnostics: null,
};

let delayedEventId = "";
let releaseDelayedEventLoad: (() => void) | undefined;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  delayedEventId = "";
  releaseDelayedEventLoad = undefined;
});

function installFetchMock(solverResponses: unknown[] = []) {
  const events = new Map<string, Record<string, unknown>>();
  const plans = new Map<string, Record<string, unknown>>();
  const repairs = new Map<string, Record<string, unknown>[]>();
  const reply = (payload: unknown, ok = true) => Promise.resolve({ ok, status: ok ? 200 : 400, json: async () => payload, text: async () => JSON.stringify(payload) });
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    if (url === "/api") {
      const body = JSON.parse(String(init?.body)) as { operation?: string };
      const response = solverResponses.shift();
      if (response instanceof Error) return Promise.reject(response);
      if (body.operation === "repair") {
        const problem = [...events.values()][0]?.problem;
        if (response === "proposal" && problem && typeof problem === "object") {
          const candidate = structuredClone(problem) as {
            households: Array<{ id: string; name: string; guestIds: string[]; side: string; tier: string; size: number; seatCost: number }>;
            guests: Array<{ id: string; name: string; householdId: string; needs: string[] }>;
            tables: Array<{ id: string }>;
          };
          const householdId = "H_PROPOSAL_TEST";
          const guestId = "G_PROPOSAL_TEST";
          candidate.households.push({ id: householdId, name: "Late family", guestIds: [guestId], side: "both", tier: "normal", size: 1, seatCost: 1 });
          candidate.guests.push({ id: guestId, name: "Late guest", householdId, needs: [] });
          const tableId = candidate.tables[0]?.id ?? "T01";
          return reply({
            status: "PROPOSED", problem: candidate,
            solution: { ...optimalResponse, assignments: { [householdId]: tableId }, explanations: { [householdId]: { table: tableId, warmthRank: 1, whyNotBetter: [] } } },
            diff: { moved: [], added: [householdId], removed: [], metricsDelta: { avgWarmth: 0, minWarmthNormal: 0 }, moves: 0, tier: 0 },
            previousAssignments: {}, updatedAssignments: { [householdId]: tableId }, guestsAffected: 1,
            deactivatedRuleIds: [], summary: "Late household added as a proposal.",
          });
        }
        const solution = { status: "infeasible", engine: "cpsat", seed: 42, assignments: {}, metrics: null, explanations: null, diagnostics: null };
        return reply({ status: "INFEASIBLE", problem, solution, diff: { moved: [], added: [], removed: [], metricsDelta: { avgWarmth: 0, minWarmthNormal: 0 }, moves: 0, tier: 0 }, previousAssignments: {}, updatedAssignments: {}, guestsAffected: 0, deactivatedRuleIds: [], summary: "No valid repair." });
      }
      return reply(response ?? optimalResponse);
    }
    if (url === "/events" && method === "GET") {
      return reply({ events: [...events.values()].map(({ id, name, date, revision, createdAt, updatedAt }) => ({ id, name, date, revision, createdAt, updatedAt })) });
    }
    if (url === "/events" && method === "POST") {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      const event = { ...body, revision: 1, latestAcceptedPlan: null, createdAt: "now", updatedAt: "now" };
      events.set(String(body.id), event);
      return reply({ event });
    }
    const eventMatch = url.match(/^\/events\/([^/]+)$/);
    if (eventMatch && method === "GET") {
      const eventId = decodeURIComponent(eventMatch[1]);
      const response = reply({ event: events.get(eventId) });
      if (eventId === delayedEventId) {
        return new Promise((resolve) => {
          releaseDelayedEventLoad = () => { delayedEventId = ""; resolve(response); };
        });
      }
      return response;
    }
    if (eventMatch && method === "PUT") {
      const id = decodeURIComponent(eventMatch[1]);
      const existing = events.get(id) ?? {};
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      if (body.revision !== existing.revision) return reply({ error: { code: "revision_conflict" } }, false);
      const updated = { ...existing, ...body, revision: Number(existing.revision) + 1, updatedAt: "later" };
      events.set(id, updated);
      return reply({ event: updated });
    }
    const plansMatch = url.match(/^\/events\/([^/]+)\/plans$/);
    if (plansMatch && method === "GET") return reply({ plans: [...plans.values()].filter((plan) => plan.eventId === decodeURIComponent(plansMatch[1])) });
    const repairMatch = url.match(/^\/events\/([^/]+)\/repairs$/);
    if (repairMatch && method === "GET") return reply({ repairs: repairs.get(decodeURIComponent(repairMatch[1])) ?? [] });
    if (plansMatch && method === "POST") {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      const plan = { ...body, id: "plan-1", eventId: decodeURIComponent(plansMatch[1]), version: 1, status: (body.solution as { status: string }).status, accepted: false, createdAt: "now" };
      plans.set("plan-1", plan);
      return reply({ plan });
    }
    const acceptPlanMatch = url.match(/^\/events\/([^/]+)\/plans\/([^/]+)\/accept$/);
    if (acceptPlanMatch && method === "POST") {
      const eventId = decodeURIComponent(acceptPlanMatch[1]);
      const planId = decodeURIComponent(acceptPlanMatch[2]);
      const body = JSON.parse(String(init?.body)) as { revision?: number };
      const event = events.get(eventId);
      const plan = plans.get(planId);
      if (!event || !plan || plan.eventId !== eventId) return reply({ error: { code: "not_found" } }, false);
      if (body.revision !== event.revision || JSON.stringify(plan.problem) !== JSON.stringify(event.problem)) {
        return Promise.resolve({ ok: false, status: 409, text: async () => JSON.stringify({ error: { code: "revision_conflict" } }) });
      }
      for (const [id, item] of plans) if (item.eventId === eventId) plans.set(id, { ...item, accepted: false });
      const accepted = { ...plan, accepted: true };
      plans.set(planId, accepted);
      return reply({ plan: accepted });
    }
    if (repairMatch && method === "POST") {
      const eventId = decodeURIComponent(repairMatch[1]);
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      const result = body.result as { status?: string; problem?: unknown; solution?: { status?: string } };
      const resultPlanId = result.status === "PROPOSED" ? "repair-plan-1" : null;
      if (resultPlanId && result.solution) {
        plans.set(resultPlanId, { id: resultPlanId, eventId, version: plans.size + 1, status: result.solution.status, accepted: false, problem: result.problem, solution: result.solution, createdAt: "2027-01-01T12:00:00Z" });
      }
      const historyItem = { repairId: "repair-1", eventId, planId: body.planId ?? null, resultPlanId, sourceRevision: body.sourceRevision, decision: resultPlanId ? "PENDING" : "NOT_APPLICABLE", delta: body.delta, result: body.result, createdAt: "2027-01-01T12:00:00Z" };
      repairs.set(eventId, [historyItem, ...(repairs.get(eventId) ?? [])]);
      return reply({ repair: historyItem });
    }
    const repairActionMatch = url.match(/^\/events\/([^/]+)\/repairs\/([^/]+)\/(accept|reject)$/);
    if (repairActionMatch && method === "POST") {
      const eventId = decodeURIComponent(repairActionMatch[1]);
      const repairId = decodeURIComponent(repairActionMatch[2]);
      const history = repairs.get(eventId) ?? [];
      const historyItem = history.find((item) => item.repairId === repairId);
      if (!historyItem || historyItem.decision !== "PENDING") return reply({ error: { code: "invalid_state" } }, false);
      if (repairActionMatch[3] === "reject") {
        const rejected = { ...historyItem, decision: "REJECTED" };
        repairs.set(eventId, history.map((item) => item.repairId === repairId ? rejected : item));
        return reply({ repair: rejected });
      }
      const body = JSON.parse(String(init?.body)) as { revision?: number };
      const event = events.get(eventId);
      const plan = plans.get(String(historyItem.resultPlanId));
      if (!event || body.revision !== event.revision || body.revision !== historyItem.sourceRevision || !plan) {
        return Promise.resolve({ ok: false, status: 409, text: async () => JSON.stringify({ error: { code: "revision_conflict" } }) });
      }
      for (const [id, item] of plans) if (item.eventId === eventId) plans.set(id, { ...item, accepted: false });
      const acceptedPlan = { ...plan, accepted: true };
      plans.set(String(historyItem.resultPlanId), acceptedPlan);
      const updatedEvent = { ...event, problem: plan.problem, revision: Number(event.revision) + 1, latestAcceptedPlan: acceptedPlan };
      events.set(eventId, updatedEvent);
      const acceptedRepair = { ...historyItem, decision: "ACCEPTED" };
      repairs.set(eventId, history.map((item) => item.repairId === repairId ? acceptedRepair : item));
      return reply({ event: updatedEvent, plan: acceptedPlan, repair: acceptedRepair });
    }
    return reply({ error: { code: "unexpected_test_request" } }, false);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubGlobal("confirm", vi.fn(() => true));
  return fetchMock;
}

async function renderWorkspace() {
  const view = render(<App />);
  await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Saved to local database"));
  return view;
}

async function createSecondEvent(): Promise<string> {
  fireEvent.click(screen.getByRole("button", { name: "New event" }));
  fireEvent.change(screen.getByLabelText("Event name"), { target: { value: "Second wedding" } });
  fireEvent.click(screen.getByRole("button", { name: "Create event from selected fixture" }));
  const eventSelect = screen.getByLabelText("Wedding event") as HTMLSelectElement;
  await waitFor(() => expect(eventSelect.options.length).toBe(2));
  return [...eventSelect.options].map((option) => option.value).find((id) => id !== eventSelect.value) as string;
}

async function holdEventSwitch(targetEventId: string): Promise<void> {
  delayedEventId = targetEventId;
  fireEvent.change(screen.getByLabelText("Wedding event"), { target: { value: targetEventId } });
  await waitFor(() => expect(releaseDelayedEventLoad).toBeTypeOf("function"));
  expect(screen.getByText("Opening event…")).toBeTruthy();
}

async function acceptDisplayedPlan(): Promise<void> {
  fireEvent.click(screen.getByRole("button", { name: "Accept this plan" }));
  await waitFor(() => expect(screen.getByLabelText("Saved seating plans").textContent).toContain("accepted"));
}

describe("seating planner", () => {
  it("uses the injected asynchronous API adapter instead of the local workspace", async () => {
    const api = {
      capabilities: { eventRevisionReads: true, eventCreateIdempotency: true,
        serverPaginatedRepairHistory: true, asynchronousJobs: true },
      events: { list: vi.fn().mockResolvedValue([]) },
    } as unknown as SeatingApi;
    const authClient: AuthClient = {
      getAccessToken: vi.fn().mockResolvedValue("test-token"),
      refreshAccessToken: vi.fn().mockResolvedValue("test-token"),
      restoreSession: vi.fn().mockResolvedValue({ username: "planner" }),
      signIn: vi.fn(), confirmSignIn: vi.fn(), signOut: vi.fn(), handleUnauthorized: vi.fn(),
    };
    render(<AuthProvider client={authClient}><App api={api} /></AuthProvider>);

    expect(await screen.findByRole("heading", { name: "Events and seating plans" })).toBeTruthy();
    expect(api.events.list).toHaveBeenCalledOnce();
    expect(screen.queryByLabelText("Demo fixture")).toBeNull();
  });

  it("does not make cloud requests before sign-in and opens the cloud workspace after authentication", async () => {
    const api = {
      capabilities: { eventRevisionReads: true, eventCreateIdempotency: true,
        serverPaginatedRepairHistory: true, asynchronousJobs: true },
      events: { list: vi.fn().mockResolvedValue([]) },
    } as unknown as SeatingApi;
    const authClient: AuthClient = {
      getAccessToken: vi.fn().mockResolvedValue("test-token"),
      refreshAccessToken: vi.fn().mockResolvedValue("test-token"),
      restoreSession: vi.fn().mockResolvedValue(null),
      signIn: vi.fn().mockResolvedValue({ user: { username: "planner" }, nextStep: null }),
      confirmSignIn: vi.fn(), signOut: vi.fn(), handleUnauthorized: vi.fn(),
    };
    render(<AuthProvider client={authClient}><App api={api} /></AuthProvider>);
    expect(await screen.findByRole("heading", { name: "Sign in to your cloud workspace" })).toBeTruthy();
    expect(api.events.list).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Email or username"), { target: { value: "planner" } });
    fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("heading", { name: "Events and seating plans" })).toBeTruthy();
    expect(api.events.list).toHaveBeenCalledOnce();
  });

  it("shows the selected fixture overview and household data", async () => {
    installFetchMock();
    await renderWorkspace();

    expect(screen.getByText("Guests invited")).toBeTruthy();
    expect(screen.getByText("400")).toBeTruthy();
    expect(screen.getByText("Sharma Elders (1)")).toBeTruthy();
  });

  it("shows only the actual solver response after a solve request", async () => {
    const fetchMock = installFetchMock([optimalResponse]);
    await renderWorkspace();

    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));

    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    expect(screen.getByText("1 households placed · independently verified")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api", expect.objectContaining({ method: "POST" }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => url === "/api")).toBe(true));
  });

  it("shows an unavailable-backend error instead of a canned plan", async () => {
    installFetchMock([new Error("Failed to fetch")]);
    await renderWorkspace();

    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/No seating result has been made up or substituted/)).toBeTruthy();
  });

  it("keeps the loading state visible while the solver request is pending", async () => {
    const fetchMock = installFetchMock([optimalResponse]);
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));
    expect(screen.getByText("Finding a thoughtful arrangement")).toBeTruthy();
    expect(screen.getByRole("button", { name: /finding seats/i }).hasAttribute("disabled")).toBe(true);
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/api", expect.objectContaining({ method: "POST" }));
  });

  it("reconciles an acceptance response failure without retrying acceptance", async () => {
    const fetchMock = installFetchMock([optimalResponse]);
    const normalFetch = fetchMock.getMockImplementation();
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();

    fetchMock.mockImplementationOnce(async (input, init) => {
      const response = await normalFetch?.(input, init);
      if (String(input).endsWith("/accept")) {
        return {
          ok: false, status: 500,
          text: async () => JSON.stringify({ error: {
            code: "acceptance_committed_response_unavailable",
            message: "The acceptance committed, but its result could not be loaded.",
            committed: true,
          } }),
        };
      }
      return response as Response;
    });
    fireEvent.click(screen.getByRole("button", { name: "Accept this plan" }));
    expect(await screen.findByText(/An acceptance may have committed/i)).toBeTruthy();
    expect(document.querySelector("fieldset.workspace-lock")?.hasAttribute("disabled")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Accept this plan" }));
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/accept"))).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Reload accepted state" }));
    await waitFor(() => expect(screen.queryByText(/An acceptance may have committed/i)).toBeNull());
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/accept"))).toHaveLength(1);
  });

  it("adds a guest into an existing household from the guest list", async () => {
    installFetchMock();
    await renderWorkspace();
    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });
    fireEvent.click(screen.getByRole("button", { name: /guest list/i }));
    fireEvent.click(screen.getByRole("button", { name: /add guest/i }));
    fireEvent.change(screen.getByLabelText("Guest name"), { target: { value: "New sample guest" } });
    fireEvent.change(screen.getByLabelText("Household", { selector: "select" }), { target: { value: "H1" } });
    const guestForm = screen.getByLabelText("Guest name").closest("form");
    expect(guestForm).toBeTruthy();
    fireEvent.click(within(guestForm as HTMLFormElement).getByRole("button", { name: "Add guest" }));
    expect(screen.getByText(/New sample guest/)).toBeTruthy();
    expect(screen.getByText(/H1.*3 guests/)).toBeTruthy();
  });

  it("creates a household with an accessible need and can pin its table", async () => {
    installFetchMock();
    await renderWorkspace();
    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });
    fireEvent.click(screen.getByRole("button", { name: /guest list/i }));
    fireEvent.click(screen.getByRole("button", { name: /new household/i }));
    fireEvent.change(screen.getByLabelText("Household name"), { target: { value: "New family" } });
    fireEvent.change(screen.getByLabelText("Guest name"), { target: { value: "Wheelchair guest" } });
    fireEvent.click(screen.getByLabelText("wheelchair"));
    fireEvent.click(screen.getByRole("button", { name: /create household/i }));
    expect(screen.getByText(/H_1.*1 guests.*2 weighted seats/)).toBeTruthy();

    const householdRow = screen.getByText("New family").closest("tr");
    expect(householdRow).toBeTruthy();
    fireEvent.click(within(householdRow as HTMLTableRowElement).getByRole("button", { name: /edit/i }));
    fireEvent.change(screen.getByLabelText("Pinned table (optional)"), { target: { value: "T1" } });
    fireEvent.click(screen.getByRole("button", { name: /save household/i }));
    expect(screen.getByText("Pinned · T1")).toBeTruthy();
  });

  it("adds supported together rules and calls the real repair operation", async () => {
    const fetchMock = installFetchMock([optimalResponse, { status: "INFEASIBLE", solution: { status: "infeasible" }, summary: "No valid repair." }]);
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating rules/i }));
    fireEvent.change(screen.getByLabelText("Rule type"), { target: { value: "together" } });
    fireEvent.change(screen.getByLabelText("First guest"), { target: { value: "G001" } });
    fireEvent.change(screen.getByLabelText("Second guest"), { target: { value: "G002" } });
    fireEvent.click(screen.getByRole("button", { name: /add hard rule/i }));
    expect(screen.getByText(/Rule added/)).toBeTruthy();
    await waitFor(() => expect(fetchMock.mock.calls.some(([url, init]) =>
      String(url).startsWith("/events/") && init?.method === "PUT",
    )).toBe(true));
    await waitFor(() => expect(document.querySelector(".save-state")?.textContent).toBe("Saved to local database"));

    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /solve seating/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    await acceptDisplayedPlan();
    fireEvent.change(screen.getByLabelText("Household name", { selector: "input" }), { target: { value: "Late RSVP" } });
    fireEvent.change(screen.getByPlaceholderText("Guest one, Guest two"), { target: { value: "Late guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair" }));
    expect(await screen.findByText("Repair is infeasible")).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api").at(-1)).toEqual(["/api", expect.objectContaining({ body: expect.stringContaining('"operation":"repair"') })]);
    fireEvent.click(screen.getByRole("button", { name: /repair history/i }));
    expect(await screen.findByText("1 saved repair")).toBeTruthy();
    expect(screen.getByText("No proposed plan")).toBeTruthy();
    expect(screen.getByText("No households moved.")).toBeTruthy();
  });

  it("keeps a repair proposal separate and rejection preserves the event", async () => {
    const fetchMock = installFetchMock([optimalResponse, "proposal"]);
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /solve seating/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    await acceptDisplayedPlan();
    fireEvent.change(screen.getByLabelText("Household name", { selector: "input" }), { target: { value: "Late RSVP" } });
    fireEvent.change(screen.getByPlaceholderText("Guest one, Guest two"), { target: { value: "Late guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair" }));
    expect(await screen.findByText("Repair proposed")).toBeTruthy();
    const putCalls = fetchMock.mock.calls.filter(([url, init]) => String(url).startsWith("/events/") && init?.method === "PUT");
    expect(putCalls).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: /repair history/i }));
    expect(await screen.findByText(/active event and accepted plan are unchanged/i)).toBeTruthy();
    expect(screen.getByText("Proposed assignments (1)")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Reject proposal" }));
    expect(await screen.findByText("REJECTED")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/repairs/repair-1/reject"))).toBe(true);
    expect(fetchMock.mock.calls.filter(([url, init]) => String(url).startsWith("/events/") && init?.method === "PUT")).toHaveLength(0);
  });

  it("requires an explicitly accepted base plan before submitting a repair", async () => {
    const fetchMock = installFetchMock([optimalResponse, "proposal"]);
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /solve seating/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Household name", { selector: "input" }), { target: { value: "Late RSVP" } });
    fireEvent.change(screen.getByPlaceholderText("Guest one, Guest two"), { target: { value: "Late guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair" }));

    expect(await screen.findByText(/Accept the current seating plan before creating a repair proposal/)).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api")).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([url, init]) => String(url).includes("/repairs") && init?.method === "POST")).toHaveLength(0);
  });

  it("restores a pending proposal after refresh and accepts it explicitly", async () => {
    const fetchMock = installFetchMock([optimalResponse, "proposal"]);
    const view = await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /solve seating/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    await acceptDisplayedPlan();
    fireEvent.change(screen.getByLabelText("Household name", { selector: "input" }), { target: { value: "Late RSVP" } });
    fireEvent.change(screen.getByPlaceholderText("Guest one, Guest two"), { target: { value: "Late guest" } });
    fireEvent.click(screen.getByRole("button", { name: "Submit repair" }));
    expect(await screen.findByText("Repair proposed")).toBeTruthy();
    view.unmount();

    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /repair history/i }));
    expect(await screen.findByText(/proposed from event revision 1/i)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Accept proposal" }));
    expect(await screen.findByText("ACCEPTED")).toBeTruthy();
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith("/repairs/repair-1/accept"))).toBe(true);
    expect(screen.getAllByText(/Late family/).length).toBeGreaterThan(0);
  });

  it("blocks event switching while a change is dirty and retries a failed save", async () => {
    const fetchMock = installFetchMock();
    await renderWorkspace();
    fetchMock.mockImplementationOnce(() => Promise.reject(new Error("connection lost")));
    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });
    expect(screen.getByLabelText("Wedding event").hasAttribute("disabled")).toBe(true);
    expect(await screen.findByText(/local service is unreachable/i)).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: "Retry save" })[0]);
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Saved to local database"));
    expect(screen.getByLabelText("Wedding event").hasAttribute("disabled")).toBe(false);
  });

  it("locks rule edits while another event is loading", async () => {
    installFetchMock();
    await renderWorkspace();
    const otherEventId = await createSecondEvent();
    fireEvent.click(screen.getByRole("button", { name: /seating rules/i }));
    const originalRuleCount = screen.getByText(/rules in this plan/).textContent;
    await holdEventSwitch(otherEventId);
    expect(document.querySelector("fieldset.workspace-lock")?.hasAttribute("disabled")).toBe(true);
    fireEvent.change(screen.getByLabelText("Rule type"), { target: { value: "together" } });
    fireEvent.change(screen.getByLabelText("First guest"), { target: { value: "G001" } });
    fireEvent.change(screen.getByLabelText("Second guest"), { target: { value: "G002" } });
    fireEvent.click(screen.getByRole("button", { name: /add hard rule/i }));
    releaseDelayedEventLoad?.();
    await waitFor(() => expect(screen.queryByText("Opening event…")).toBeNull());
    expect(screen.getByText(/rules in this plan/).textContent).toBe(originalRuleCount);
  }, 10_000);

  it("locks repair submission and event switching while another event is loading", async () => {
    const fetchMock = installFetchMock([optimalResponse]);
    await renderWorkspace();
    const otherEventId = await createSecondEvent();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();

    const activeId = (screen.getByLabelText("Wedding event") as HTMLSelectElement).value;
    await holdEventSwitch(otherEventId);
    expect(document.querySelector("fieldset.workspace-lock")?.hasAttribute("disabled")).toBe(true);
    expect(screen.getByLabelText("Wedding event").hasAttribute("disabled")).toBe(true);
    const eventReadsBefore = fetchMock.mock.calls.filter(([url]) => /^\/events\/[^/]+$/.test(String(url))).length;
    fireEvent.change(screen.getByLabelText("Wedding event"), { target: { value: activeId } });
    expect(fetchMock.mock.calls.filter(([url]) => /^\/events\/[^/]+$/.test(String(url)))).toHaveLength(eventReadsBefore);
    releaseDelayedEventLoad?.();
    await waitFor(() => expect((screen.getByLabelText("Wedding event") as HTMLSelectElement).value).toBe(otherEventId));
    expect(activeId).not.toBe(otherEventId);
  });

  it("does not restore an accepted plan for a problem that has since changed", async () => {
    installFetchMock([optimalResponse]);
    const view = await renderWorkspace();
    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Saved to local database"));
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /create seating plan/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Accept this plan" }));
    await waitFor(() => expect(screen.getByLabelText("Saved seating plans").textContent).toContain("accepted"));

    fireEvent.click(screen.getByRole("button", { name: /guest list/i }));
    fireEvent.click(screen.getByRole("button", { name: /add guest/i }));
    fireEvent.change(screen.getByLabelText("Guest name"), { target: { value: "Post-plan guest" } });
    fireEvent.change(screen.getByLabelText("Household", { selector: "select" }), { target: { value: "H1" } });
    const guestForm = screen.getByLabelText("Guest name").closest("form");
    fireEvent.click(within(guestForm as HTMLFormElement).getByRole("button", { name: "Add guest" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Saved to local database"));

    view.unmount();
    await renderWorkspace();
    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    expect(screen.getByText("Your seating plan starts here")).toBeTruthy();
    expect(screen.queryByText("A valid seating plan is ready")).toBeNull();
  });

  it("labels an edited saved problem as custom instead of claiming a demo fixture", async () => {
    installFetchMock();
    const view = await renderWorkspace();
    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });
    fireEvent.click(screen.getByRole("button", { name: /guest list/i }));
    fireEvent.click(screen.getByRole("button", { name: /add guest/i }));
    fireEvent.change(screen.getByLabelText("Guest name"), { target: { value: "Custom event guest" } });
    fireEvent.change(screen.getByLabelText("Household", { selector: "select" }), { target: { value: "H1" } });
    const guestForm = screen.getByLabelText("Guest name").closest("form");
    fireEvent.click(within(guestForm as HTMLFormElement).getByRole("button", { name: "Add guest" }));
    await waitFor(() => expect(screen.getByRole("status").textContent).toBe("Saved to local database"));
    view.unmount();
    await renderWorkspace();
    expect((screen.getByLabelText("Demo fixture") as HTMLSelectElement).value).toBe("custom");
    expect(screen.getByLabelText("Demo fixture").textContent).toContain("Current event data · custom");
  });

  it("keeps the current event unchanged when replacing it with a demo fixture is cancelled", async () => {
    const fetchMock = installFetchMock();
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    await renderWorkspace();

    fireEvent.change(screen.getByLabelText("Demo fixture"), { target: { value: "tiny" } });

    expect(confirm).toHaveBeenCalledOnce();
    expect(screen.getByText("400")).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([url, init]) => url !== "/api" && init?.method === "PUT")).toHaveLength(0);
  });
});
