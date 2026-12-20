import { afterEach, describe, expect, it, vi } from "vitest";
import { createCloudApi, type AccessTokenProvider } from "./cloud-api.js";
import { localApi } from "./local-api.js";
import { selectApi } from "./selection.js";

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

const problem = { version: 1, seed: 42, hall: { sources: [] }, tables: [], households: [], guests: [], rules: [], weights: {}, options: {} };
const event = {
  eventId: "event-1", name: "Reception", date: null, revision: 4,
  createdAt: "2026-12-20T09:31:00Z", updatedAt: "2026-12-21T09:31:00Z",
  problem, acceptedPlanId: null,
};
const tokenProvider: AccessTokenProvider = { getAccessToken: vi.fn().mockResolvedValue("test-access-token") };
const response = (body: unknown, status = 200, headers: Record<string, string> = {}) => ({
  ok: status >= 200 && status < 300,
  status,
  headers: new Headers(headers),
  text: async () => body === null ? "" : JSON.stringify(body),
});

describe("API adapter selection", () => {
  it("selects local mode by default and ignores cloud settings in local mode", () => {
    expect(selectApi({})).toBe(localApi);
    expect(selectApi({ VITE_API_MODE: "local", VITE_CLOUD_API_URL: "not a URL" })).toBe(localApi);
  });

  it("selects cloud mode only with an explicit URL and injected token provider", () => {
    const selected = selectApi({ VITE_API_MODE: "cloud", VITE_CLOUD_API_URL: "https://api.example.test" }, tokenProvider);
    expect(selected).not.toBe(localApi);
    expect(selected.capabilities.asynchronousJobs).toBe(true);
  });

  it("fails closed for invalid mode, missing URL, and missing token provider", () => {
    expect(() => selectApi({ VITE_API_MODE: "remote" })).toThrow(/VITE_API_MODE/);
    expect(() => selectApi({ VITE_API_MODE: "cloud" }, tokenProvider)).toThrow(/VITE_CLOUD_API_URL/);
    expect(() => selectApi({ VITE_API_MODE: "cloud", VITE_CLOUD_API_URL: "https://api.example.test" }))
      .toThrow(/access-token provider/);
    expect(() => createCloudApi("javascript:alert(1)", tokenProvider)).toThrow(/absolute HTTP\(S\) URL/);
  });
});

describe("cloud HTTP adapter", () => {
  it("uses the cloud origin, injected bearer token, and decodes event details", async () => {
    const fetchMock = vi.fn().mockResolvedValue(response(event, 200, { ETag: '"rev-4"' }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test/v1/", tokenProvider);

    await expect(api.events.get("event-1")).resolves.toMatchObject({ eventId: "event-1", revision: 4, problem });
    expect(fetchMock).toHaveBeenCalledWith("https://api.example.test/v1/events/event-1", expect.objectContaining({
      method: "GET", headers: expect.objectContaining({ Authorization: "Bearer test-access-token" }),
    }));
    expect(tokenProvider.getAccessToken).toHaveBeenCalled();
  });

  it("uses ETags for revision-conditional updates", async () => {
    const updated = { ...event, revision: 5, updatedAt: "2026-12-22T09:31:00Z" };
    const fetchMock = vi.fn().mockResolvedValue(response(updated, 200, { ETag: '"rev-5"' }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.events.update("event-1", {
      expectedRevision: 4, name: "Reception", date: null, problem,
    })).resolves.toMatchObject({ revision: 5 });
    expect(fetchMock).toHaveBeenCalledWith("https://api.example.test/v1/events/event-1", expect.objectContaining({
      method: "PUT", headers: expect.objectContaining({ "If-Match": '"rev-4"' }),
    }));
  });

  it("validates plan acceptance, then fetches the accepted plan detail", async () => {
    const plan = { planId: "plan-1", eventId: "event-1", version: 1, solverStatus: "feasible",
      sourceRevision: 4, accepted: true, createdAt: "2026-12-20T09:31:00Z", problem,
      solution: { status: "feasible", engine: "cpsat", seed: 42, assignments: {}, metrics: null, explanations: null, diagnostics: null } };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ planId: "plan-1", resultingRevision: 5 }))
      .mockResolvedValueOnce(response(plan));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.plans.accept("event-1", "plan-1", { expectedRevision: 4 }))
      .resolves.toMatchObject({ planId: "plan-1", accepted: true });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.test/v1/events/event-1/plans/plan-1/accept");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ method: "POST",
      headers: expect.objectContaining({ "If-Match": '"rev-4"' }) });
  });

  it("uses an idempotency key for event creation and fetches the created detail", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ eventId: "event-1", name: "Reception", date: null, revision: 1,
        createdAt: "2026-12-20T09:31:00Z", updatedAt: "2026-12-20T09:31:00Z" }, 201, { ETag: '"rev-1"' }))
      .mockResolvedValueOnce(response({ ...event, revision: 1 }, 200, { ETag: '"rev-1"' }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.events.create({ name: "Reception", date: null, problem, idempotencyKey: "create-key" }))
      .resolves.toMatchObject({ eventId: "event-1", revision: 1 });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.test/v1/events");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({
      method: "POST", headers: expect.objectContaining({ "Idempotency-Key": "create-key" }),
    });
    expect(fetchMock.mock.calls[1]?.[0]).toBe("https://api.example.test/v1/events/event-1");
  });

  it("submits solve and repair jobs with documented routes, preconditions, and distinct IDs", async () => {
    const solve = { jobId: "job-1", eventId: "event-1", jobType: "solve", status: "QUEUED", sourceRevision: 4,
      statusUrl: "/v1/jobs/job-1" };
    const repair = { jobId: "job-2", eventId: "event-1", jobType: "repair", status: "QUEUED", sourceRevision: 4,
      statusUrl: "/v1/jobs/job-2" };
    const fetchMock = vi.fn().mockResolvedValueOnce(response(solve, 202)).mockResolvedValueOnce(response(repair, 202));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.jobs.submitSolve({ eventId: "event-1", expectedRevision: 4, variant: "balanced", idempotencyKey: "solve-key" }))
      .resolves.toMatchObject({ jobId: "job-1", jobType: "solve" });
    await expect(api.repairs.submit({ eventId: "event-1", expectedRevision: 4, basePlanId: "plan-base",
      delta: { kind: "cancel", payload: {}, receivedAt: "2026-12-20T09:31:00Z" }, idempotencyKey: "repair-key" }))
      .resolves.toMatchObject({ jobId: "job-2", jobType: "repair" });
    expect(fetchMock.mock.calls[0]).toMatchObject([
      "https://api.example.test/v1/events/event-1/solve-jobs",
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({ "If-Match": '"rev-4"', "Idempotency-Key": "solve-key" }) }),
    ]);
    expect(fetchMock.mock.calls[1]).toMatchObject([
      "https://api.example.test/v1/events/event-1/repair-jobs",
      expect.objectContaining({ method: "POST", headers: expect.objectContaining({ "If-Match": '"rev-4"', "Idempotency-Key": "repair-key" }) }),
    ]);
  });

  it("retrieves a typed cloud job envelope by its distinct job ID", async () => {
    const fetchMock = vi.fn().mockResolvedValue(response({
      jobId: "job-1", eventId: "event-1", jobType: "solve", status: "QUEUED", sourceRevision: 4,
      createdAt: "2026-12-20T09:31:00Z", result: null, error: null,
    }, 200, { "Retry-After": "7" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.jobs.get("job-1")).resolves.toMatchObject({
      jobId: "job-1", status: "QUEUED", pollAfterSeconds: 7, error: null,
    });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.test/v1/jobs/job-1");
  });

  it("rejects malformed DTOs and maps conflict and Retry-After errors safely", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ ...event, problem: undefined }))
      .mockResolvedValueOnce(response({ error: { code: "revision_conflict", message: "private detail" } }, 409))
      .mockResolvedValueOnce(response({ error: { code: "throttled", message: "private detail" } }, 429, { "Retry-After": "7" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.events.get("event-1")).rejects.toMatchObject({ kind: "invalid_response" });
    await expect(api.events.get("event-1")).rejects.toMatchObject({
      kind: "conflict", code: "revision_conflict", message: expect.stringContaining("Refresh the event"),
    });
    await expect(api.events.get("event-1")).rejects.toMatchObject({ kind: "rate_limited", retryAfterSeconds: 7 });
  });

  it.each(["revision_conflict", "idempotency_key_reused", "invalid_operation"] as const)(
    "keeps cloud %s as a typed conflict without exposing server text", async (code) => {
      vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ error: { code, message: "sensitive backend detail" } }, 409)));
      const api = createCloudApi("https://api.example.test", tokenProvider);
      const expected = code === "revision_conflict" ? "Refresh the event"
        : code === "idempotency_key_reused" ? "different request" : "not valid in the current state";
      await expect(api.events.list()).rejects.toMatchObject({
        kind: "conflict", code, message: expect.stringContaining(expected),
      });
      await expect(api.events.list()).rejects.not.toMatchObject({ message: expect.stringContaining("sensitive backend detail") });
    },
  );

  it("passes repair-history pagination parameters and preserves record identities", async () => {
    const item = { repairId: "repair-1", eventId: "event-1", jobId: "job-1", status: "PROPOSED",
      decisionStatus: "PENDING", basePlanId: "plan-base", sourceRevision: 4, candidatePlanId: "plan-candidate",
      createdAt: "2026-12-20T09:31:00Z", decisionAt: null };
    const fetchMock = vi.fn().mockResolvedValue(response({ repairs: [item], nextCursor: "page-2" }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.repairs.list("event-1", { limit: 25, cursor: "page-1" })).resolves.toMatchObject({
      items: [{ repairId: "repair-1", jobId: "job-1", candidatePlanId: "plan-candidate" }], nextCursor: "page-2",
    });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.test/v1/events/event-1/repairs?limit=25&cursor=page-1");
  });

  it("follows event and plan cursors and never falls back to local requests on cloud failure", async () => {
    const planPage = { plans: [], nextCursor: null };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ events: [{ eventId: "event-1", name: "Reception", date: null, revision: 1,
        createdAt: "2026-12-20T09:31:00Z", updatedAt: "2026-12-20T09:31:00Z" }], nextCursor: "event-page-2" }))
      .mockResolvedValueOnce(response({ events: [], nextCursor: null }))
      .mockResolvedValueOnce(response({ plans: [{ planId: "plan-1", eventId: "event-1", version: 1,
        solverStatus: "feasible", sourceRevision: 1, accepted: false, createdAt: "2026-12-20T09:31:00Z" }], nextCursor: "plan-page-2" }))
      .mockResolvedValueOnce(response(planPage))
      .mockRejectedValueOnce(new TypeError("offline"));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.events.list()).resolves.toHaveLength(1);
    await expect(api.plans.list("event-1")).resolves.toHaveLength(1);
    expect(fetchMock.mock.calls[1]?.[0]).toContain("cursor=event-page-2");
    expect(fetchMock.mock.calls[3]?.[0]).toContain("cursor=plan-page-2");
    await expect(api.events.list()).rejects.toMatchObject({ kind: "network" });
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(fetchMock.mock.calls[4]?.[0]).toContain("https://api.example.test/v1/events");
  });

  it("uses the repair proposal ID separately from its candidate plan ID on acceptance", async () => {
    const repair = { repairId: "repair-1", eventId: "event-1", jobId: "job-1", status: "PROPOSED",
      decisionStatus: "ACCEPTED", basePlanId: "plan-base", sourceRevision: 4,
      candidatePlanId: "plan-candidate", createdAt: "2026-12-20T09:31:00Z", decisionAt: "2026-12-21T09:31:00Z" };
    const fetchMock = vi.fn().mockResolvedValue(response({ repair, candidatePlanId: "plan-candidate", resultingRevision: 5 }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.repairs.accept("event-1", "repair-1", { expectedRevision: 4 })).resolves.toMatchObject({
      repair: { repairId: "repair-1", jobId: "job-1", candidatePlanId: "plan-candidate" },
      acceptedPlanId: "plan-candidate", eventRevision: 5,
    });
    expect(fetchMock.mock.calls[0]?.[0]).toBe("https://api.example.test/v1/events/event-1/repairs/repair-1/accept");
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ method: "POST",
      headers: expect.objectContaining({ "If-Match": '"rev-4"' }) });
  });

  it("requires token access and does not attempt a local fallback", async () => {
    const noToken: AccessTokenProvider = { getAccessToken: async () => null };
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", noToken);
    await expect(api.events.list()).rejects.toMatchObject({ kind: "authentication" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("refreshes once after 401, retries with the new access token, and does not use local routes", async () => {
    const provider: AccessTokenProvider = {
      getAccessToken: vi.fn().mockResolvedValue("expired-token"),
      refreshAccessToken: vi.fn().mockResolvedValue("fresh-token"),
      handleUnauthorized: vi.fn(),
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(response({ error: { code: "unauthorized" } }, 401))
      .mockResolvedValueOnce(response({ events: [], nextCursor: null }));
    vi.stubGlobal("fetch", fetchMock);
    const api = createCloudApi("https://api.example.test", provider);
    await expect(api.events.list()).resolves.toEqual([]);
    expect(provider.refreshAccessToken).toHaveBeenCalledOnce();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[0]?.[1]).toMatchObject({ headers: { Authorization: "Bearer expired-token" } });
    expect(fetchMock.mock.calls[1]?.[1]).toMatchObject({ headers: { Authorization: "Bearer fresh-token" } });
    expect(provider.handleUnauthorized).not.toHaveBeenCalled();
    expect(fetchMock.mock.calls.every(([url]) => String(url).startsWith("https://api.example.test/v1/"))).toBe(true);
  });

  it("clears authenticated state after refresh failure or a second 401", async () => {
    const provider: AccessTokenProvider = {
      getAccessToken: vi.fn().mockResolvedValue("expired-token"),
      refreshAccessToken: vi.fn().mockResolvedValue(null),
      handleUnauthorized: vi.fn(),
    };
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ error: { code: "unauthorized" } }, 401)));
    const api = createCloudApi("https://api.example.test", provider);
    await expect(api.events.list()).rejects.toMatchObject({ kind: "authentication" });
    expect(provider.handleUnauthorized).toHaveBeenCalledOnce();
    expect(provider.refreshAccessToken).toHaveBeenCalledOnce();
    expect(fetch).toHaveBeenCalledOnce();
  });

  it("clears authenticated state when a refreshed token also receives 401", async () => {
    const provider: AccessTokenProvider = {
      getAccessToken: vi.fn().mockResolvedValue("expired-token"),
      refreshAccessToken: vi.fn().mockResolvedValue("still-invalid-token"),
      handleUnauthorized: vi.fn(),
    };
    vi.stubGlobal("fetch", vi.fn()
      .mockResolvedValueOnce(response({ error: { code: "unauthorized" } }, 401))
      .mockResolvedValueOnce(response({ error: { code: "unauthorized" } }, 401)));
    const api = createCloudApi("https://api.example.test", provider);
    await expect(api.events.list()).rejects.toMatchObject({ kind: "authentication" });
    expect(provider.handleUnauthorized).toHaveBeenCalledOnce();
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("maps non-JSON HTTP failures by status without exposing their body", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status: 404, headers: new Headers(), text: async () => "private proxy detail",
    }));
    const api = createCloudApi("https://api.example.test", tokenProvider);
    await expect(api.events.list()).rejects.toMatchObject({
      kind: "not_found", message: "The requested event or record could not be found.",
    });
  });

  it("classifies an aborted cloud request as a timeout", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_input: RequestInfo | URL, init?: RequestInit) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })));
    const api = createCloudApi("https://api.example.test", tokenProvider);
    const pending = expect(api.events.list()).rejects.toMatchObject({ kind: "timeout" });
    await vi.advanceTimersByTimeAsync(15_000);
    await pending;
  });
});
