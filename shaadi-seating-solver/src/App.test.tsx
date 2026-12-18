import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import App from "./App.js";

const optimalResponse = {
  status: "optimal",
  engine: "cpsat",
  seed: 42,
  assignments: { H001: "T01" },
  metrics: { violations: 0, avgWarmth: 73, minWarmthNormal: 42, minWarmthCritical: 80, freeSeats: 12, tablesWithSlack: 6, solveMs: 1200 },
  explanations: { H001: { table: "T01", warmthRank: 1, whyNotBetter: [] } },
  diagnostics: null,
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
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
    if (eventMatch && method === "GET") return reply({ event: events.get(decodeURIComponent(eventMatch[1])) });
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
    if (url.endsWith("/accept")) {
      const plan = plans.get("plan-1");
      if (!plan) return reply({ error: { code: "missing_plan" } }, false);
      const accepted = { ...plan, accepted: true };
      plans.set("plan-1", accepted);
      return reply({ plan: accepted });
    }
    if (repairMatch && method === "POST") {
      const eventId = decodeURIComponent(repairMatch[1]);
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      const historyItem = { repairId: "repair-1", eventId, planId: body.planId ?? null, resultPlanId: body.resultPlanId ?? null, delta: body.delta, result: body.result, createdAt: "2027-01-01T12:00:00Z" };
      repairs.set(eventId, [historyItem, ...(repairs.get(eventId) ?? [])]);
      return reply({ repair: historyItem });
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

describe("seating planner", () => {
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

    fireEvent.click(screen.getByRole("button", { name: /seating plan/i }));
    fireEvent.click(screen.getByRole("button", { name: /solve seating/i }));
    expect(await screen.findByText("A valid seating plan is ready")).toBeTruthy();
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
