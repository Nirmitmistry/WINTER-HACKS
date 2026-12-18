import { afterEach, describe, expect, it, vi } from "vitest";
import { listEvents, solveSeating } from "./client.js";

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

  it("handles a non-JSON proxy error without leaking the response body", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false, status: 404, text: async () => "<html>not found</html>" }));

    await expect(listEvents()).rejects.toMatchObject({ kind: "server", message: "The service returned HTTP 404 with an unreadable response." });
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
