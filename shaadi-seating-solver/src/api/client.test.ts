import { afterEach, describe, expect, it, vi } from "vitest";
import { acceptPlan, apiErrorMessage, listEvents, solveSeating } from "./client.js";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("local API error and response handling", () => {
  it("classifies validation errors from structured responses", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status: 400,
      text: async () => JSON.stringify({ error: { code: "validation_error", issues: [{ message: "problem is invalid" }] } }),
    }));

    await expect(listEvents()).rejects.toMatchObject({ kind: "validation", message: "problem is invalid" });
  });

  it.each([
    [401, "authentication"],
    [403, "authorization"],
    [404, "not_found"],
  ] as const)("maps HTTP %s to the shared safe error kind", async (status, kind) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status, headers: new Headers(),
      text: async () => JSON.stringify({ error: { code: "denied", message: "private server detail" } }),
    }));
    await expect(listEvents()).rejects.toMatchObject({ kind, message: expect.not.stringContaining("private server detail") });
  });

  it("maps throttling to a typed rate limit and retains Retry-After seconds", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status: 429, headers: new Headers({ "Retry-After": "12" }),
      text: async () => JSON.stringify({ error: { code: "throttled", message: "internal detail" } }),
    }));
    await expect(listEvents()).rejects.toMatchObject({
      kind: "rate_limited", retryAfterSeconds: 12,
      message: expect.not.stringContaining("internal detail"),
    });
  });

  it.each([
    ["revision_conflict", "This event changed since you loaded it. Refresh the event before continuing."],
    ["idempotency_key_reused", "This idempotency key was already used for a different request. Start a new operation with a new key."],
    ["invalid_operation", "This operation is not valid in the current state. Refresh the event or repair history before continuing."],
  ] as const)("maps HTTP 409 %s to a typed conflict with a cause-specific safe message", async (code, message) => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: false, status: 409, headers: new Headers(),
      text: async () => JSON.stringify({ error: { code, message: "private server detail" } }),
    }));

    await expect(listEvents()).rejects.toMatchObject({ kind: "conflict", code, message });
  });

  it("uses the caller's safe fallback for unknown thrown errors", () => {
    expect(apiErrorMessage(new Error("guest name and stack detail"), "The operation failed safely."))
      .toBe("The operation failed safely.");
  });

  it("sends an expected revision and identifies a committed acceptance response failure", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false, status: 500,
      text: async () => JSON.stringify({ error: {
        code: "acceptance_committed_response_unavailable",
        message: "The acceptance committed, but its result could not be loaded.",
        committed: true,
      } }),
    });
    vi.stubGlobal("fetch", fetchMock);

    await expect(acceptPlan("event-1", "plan-1", 7)).rejects.toMatchObject({
      kind: "committed", code: "acceptance_committed_response_unavailable",
    });
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ revision: 7 });
  });

  it("maps a non-JSON proxy error by HTTP status without leaking its response body", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404, text: async () => "<html>not found</html>" }));

    await expect(listEvents()).rejects.toMatchObject({ kind: "not_found", message: "The requested event or record could not be found." });
  });

  it("rejects malformed successful payloads at runtime", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, status: 200, text: async () => "{}" }));

    await expect(listEvents()).rejects.toMatchObject({ kind: "invalid_response" });
  });

  it("rejects arrays where solver response objects are required", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true, status: 200,
      text: async () => JSON.stringify({ status: "optimal", engine: "cpsat", seed: 1, assignments: {}, metrics: [], explanations: null, diagnostics: null }),
    }));
    await expect(solveSeating({} as never, "balanced")).rejects.toMatchObject({ kind: "invalid_response" });
  });

  it("distinguishes network failures from solver infeasibility", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    await expect(solveSeating({} as never, "balanced")).rejects.toMatchObject({ kind: "network" });

    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true, status: 200,
      text: async () => JSON.stringify({ status: "infeasible", engine: "cpsat", seed: 1, assignments: {}, metrics: null, explanations: null, diagnostics: { reasons: [], suggestions: [], relaxedGroups: [] } }),
    }));
    await expect(solveSeating({} as never, "balanced")).resolves.toMatchObject({ status: "infeasible" });
  });

  it("aborts requests that exceed the client timeout", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn((_input: RequestInfo | URL, init?: RequestInit) => new Promise((_resolve, reject) => {
      init?.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    })));
    const request = listEvents();
    const assertion = expect(request).rejects.toMatchObject({ kind: "timeout" });
    await vi.advanceTimersByTimeAsync(15_000);
    await assertion;
  });

  it("keeps the timeout active while reading a slow response body", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true, status: 200, text: () => new Promise<string>(() => undefined),
    }));
    const request = listEvents();
    const assertion = expect(request).rejects.toMatchObject({ kind: "timeout" });
    await vi.advanceTimersByTimeAsync(15_000);
    await assertion;
  });
});
