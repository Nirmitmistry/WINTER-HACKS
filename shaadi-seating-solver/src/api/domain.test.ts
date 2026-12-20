import { afterEach, describe, expect, it, vi } from "vitest";
import type { SeatingApi } from "./domain.js";
import type { SolverProblem } from "./types.js";
import { localApi } from "./local-api.js";
import {
  cloudEventDetailToDomain, cloudJobSubmissionToDomain, cloudPlanDetailToDomain,
  cloudRepairAcceptanceToDomain, cloudRepairToDomain, decodeCloudJobEnvelope,
  cloudRepairHistoryPageToDomain, decodeCloudRepairHistoryItem,
  type CloudRepairHistoryPageDto,
} from "./cloud-contract.js";
import { ApiError } from "./client.js";

afterEach(() => vi.unstubAllGlobals());

const localCompatibilityCheck: SeatingApi = localApi;
void localCompatibilityCheck;

describe("shared API domain and local adapter", () => {
  it("maps the existing local event summary into the shared application model", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ events: [{
        id: "evt-1", name: "Reception", date: null, revision: 3,
        createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z",
      }] }),
    }));

    await expect(localApi.events.list()).resolves.toEqual([{
      eventId: "evt-1", name: "Reception", date: null, revision: 3,
      createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-02T00:00:00Z",
    }]);
    expect(localApi.capabilities).toEqual({
      eventRevisionReads: false,
      eventCreateIdempotency: false,
      serverPaginatedRepairHistory: false,
      asynchronousJobs: false,
    });
  });

  it("maps shared revision preconditions to the unchanged local update request", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      text: async () => JSON.stringify({ event: {
        id: "evt-1", name: "Reception", date: null, revision: 4,
        createdAt: "2026-01-01T00:00:00Z", updatedAt: "2026-01-04T00:00:00Z",
        problem: { version: 1, seed: 42, hall: { sources: [] }, tables: [], households: [], guests: [], rules: [], weights: {}, options: {} },
        latestAcceptedPlan: null,
      } }),
    });
    vi.stubGlobal("fetch", fetchMock);
    const problem: SolverProblem = {
      version: 1, seed: 42, hall: { sources: [] }, tables: [], households: [], guests: [], rules: [], weights: {}, options: {},
    };

    const updated = await localApi.events.update("evt-1", {
      name: "Reception", date: null, problem, expectedRevision: 3,
    });

    expect(updated.revision).toBe(4);
    expect(fetchMock).toHaveBeenCalledWith("/events/evt-1", expect.objectContaining({
      method: "PUT", body: expect.stringContaining('"revision":3'),
    }));
  });

  it("reports cloud-only async job operations as unsupported instead of faking jobs", async () => {
    await expect(localApi.jobs.get("job-1")).rejects.toBeInstanceOf(ApiError);
    await expect(localApi.jobs.get("job-1")).rejects.toMatchObject({ kind: "unsupported" });
  });

  it("does not claim local event creation enforces cloud idempotency", async () => {
    await expect(localApi.events.create({ name: "Reception", date: null, problem: {} as never,
      idempotencyKey: "key-1" })).rejects.toMatchObject({ kind: "unsupported" });
  });
});

describe("cloud job envelope decoding", () => {
  const base = {
    jobId: "job-1", eventId: "event-1", jobType: "solve", sourceRevision: 4,
    createdAt: "2026-12-20T09:31:00Z", result: null, error: null,
  };

  it("accepts the documented lifecycle status values without inventing timeout states", () => {
    const statuses = ["QUEUED", "DISPATCHING", "RUNNING"] as const;
    for (const status of statuses) {
      expect(decodeCloudJobEnvelope({ ...base, status }).status).toBe(status);
    }
    expect(() => decodeCloudJobEnvelope({ ...base, status: "TIMED_OUT" })).toThrow(/invalid job envelope/i);
  });

  it("accepts only a proven infeasible solver result for INFEASIBLE", () => {
    const solution = { status: "infeasible", engine: "cpsat", seed: 42, assignments: {}, metrics: null, explanations: null,
      diagnostics: { reasons: ["Capacity is insufficient."], suggestions: ["Add tables."], relaxedGroups: [] } };
    expect(decodeCloudJobEnvelope({ ...base, status: "INFEASIBLE", result: { kind: "solver_result", solution } }).status)
      .toBe("INFEASIBLE");
    expect(() => decodeCloudJobEnvelope({ ...base, status: "INFEASIBLE", result: null,
      error: { code: "SOLVER_TIMEOUT", message: "Timed out." } })).toThrow(/proven infeasible/i);
  });

  it("requires safe terminal errors and result references for terminal states", () => {
    expect(decodeCloudJobEnvelope({ ...base, status: "FAILED",
      error: { code: "WORKFLOW_EXECUTION_TIMED_OUT", message: "The workflow timed out." } }).status)
      .toBe("FAILED");
    expect(() => decodeCloudJobEnvelope({ ...base, status: "FAILED" })).toThrow(/terminal job outcome/i);
    expect(decodeCloudJobEnvelope({ ...base, status: "SUCCEEDED",
      result: { kind: "plan", planId: "plan-1", solverStatus: "feasible" } }).status).toBe("SUCCEEDED");
    expect(decodeCloudJobEnvelope({ ...base, status: "CANCELLED" }).status).toBe("CANCELLED");
    expect(decodeCloudJobEnvelope({ ...base, status: "STALE",
      error: { code: "STALE_REVISION", message: "The event changed." } }).status).toBe("STALE");
  });

  it("preserves distinct repair, candidate plan, and job identifiers", () => {
    const dto: CloudRepairHistoryPageDto = {
      repairs: [{ repairId: "repair-1", eventId: "event-1", jobId: "job-1", status: "PROPOSED",
        decisionStatus: "PENDING", basePlanId: "plan-base", sourceRevision: 4,
        candidatePlanId: "plan-candidate", createdAt: "2026-12-20T09:31:00Z", decisionAt: null }],
      nextCursor: null,
    };
    const page = cloudRepairHistoryPageToDomain(dto);
    expect(page.items[0]).toMatchObject({ repairId: "repair-1", jobId: "job-1", candidatePlanId: "plan-candidate" });
    expect(() => decodeCloudRepairHistoryItem({ ...dto.repairs[0], candidatePlanId: "repair-1" }))
      .toThrow(/reused a repair/i);
    expect(() => decodeCloudJobEnvelope({ ...base, jobType: "repair", status: "SUCCEEDED",
      result: { kind: "repair_proposal", repairId: "job-1", candidatePlanId: "plan-candidate", solverStatus: "feasible" } }))
      .toThrow(/reused a repair/i);
  });

  it("does not accept both a result and an error", () => {
    expect(() => decodeCloudJobEnvelope({ ...base, status: "SUCCEEDED",
      result: { kind: "plan", planId: "plan-1", solverStatus: "feasible" },
      error: { code: "SOLVER_FAILURE", message: "Failed." } })).toThrow(/both result and error/i);
  });

  it.each(["DISPATCH_UNAVAILABLE", "DISPATCH_TIMEOUT", "INVALID_WORKFLOW_INPUT"] as const)(
    "accepts documented workflow failure code %s inside a FAILED envelope", (code) => {
      expect(decodeCloudJobEnvelope({ ...base, status: "FAILED", error: { code, message: "The workflow could not complete." } }))
        .toMatchObject({ status: "FAILED", error: { code } });
    },
  );
});

describe("cloud DTO runtime decoders", () => {
  const problem: SolverProblem = {
    version: 1, seed: 42, hall: { sources: [] }, tables: [], households: [], guests: [], rules: [], weights: {}, options: {},
  };
  const solution = {
    status: "feasible", engine: "cpsat", seed: 42, assignments: {},
    metrics: { violations: 0, avgWarmth: 0, minWarmthNormal: 0, minWarmthCritical: 0,
      freeSeats: 0, tablesWithSlack: 0, solveMs: 10 },
    explanations: {}, diagnostics: { reasons: [], suggestions: [], relaxedGroups: [] },
  };
  const event = {
    eventId: "event-1", name: "Reception", date: "2027-02-14", revision: 4,
    createdAt: "2026-12-20T09:31:00Z", updatedAt: "2026-12-21T09:31:00Z",
    problem, acceptedPlanId: null,
  };
  const repairItem = {
    repairId: "repair-1", eventId: "event-1", jobId: "job-1", status: "PROPOSED",
    decisionStatus: "ACCEPTED", basePlanId: "plan-base", sourceRevision: 4,
    candidatePlanId: "plan-candidate", createdAt: "2026-12-20T09:31:00Z",
    decisionAt: "2026-12-21T09:31:00Z",
  };
  const repairResult = {
    status: "PROPOSED", problem, solution, diff: {
      moved: [], added: [], removed: [], metricsDelta: { avgWarmth: 0, minWarmthNormal: 0 }, moves: 0, tier: 0,
    }, previousAssignments: {}, updatedAssignments: {}, guestsAffected: 0, deactivatedRuleIds: [], summary: "No moves required.",
  };

  it("rejects missing event problem data and invalid revision metadata", () => {
    const missingProblem: Record<string, unknown> = { ...event };
    delete missingProblem.problem;
    expect(() => cloudEventDetailToDomain(missingProblem)).toThrow(/invalid event problem/i);
    expect(() => cloudEventDetailToDomain({ ...event, revision: 0 })).toThrow(/invalid event summary/i);
  });

  it("validates nested plan solution, diagnostics, metrics and explanations", () => {
    expect(cloudPlanDetailToDomain({ planId: "plan-1", eventId: "event-1", version: 1,
      solverStatus: "feasible", sourceRevision: 4, accepted: false,
      createdAt: "2026-12-20T09:31:00Z", problem, solution })).toMatchObject({ planId: "plan-1", solution: { status: "feasible" } });

    expect(() => cloudPlanDetailToDomain({ planId: "plan-1", eventId: "event-1", version: 1,
      solverStatus: "feasible", sourceRevision: 4, accepted: false, createdAt: "2026-12-20T09:31:00Z",
      problem, solution: { ...solution, diagnostics: { reasons: [1], suggestions: [], relaxedGroups: [] } } }))
      .toThrow(/invalid solver result/i);
    expect(() => cloudPlanDetailToDomain({ planId: "plan-1", eventId: "event-1", version: 1,
      solverStatus: "feasible", sourceRevision: 4, accepted: false, createdAt: "2026-12-20T09:31:00Z",
      problem, solution: { ...solution, metrics: { ...solution.metrics, solveMs: "fast" } } }))
      .toThrow(/invalid solver result/i);
    expect(() => cloudPlanDetailToDomain({ planId: "plan-1", eventId: "event-1", version: 1,
      solverStatus: "feasible", sourceRevision: 4, accepted: false, createdAt: "2026-12-20T09:31:00Z",
      problem, solution: { ...solution, explanations: { household: { table: "t1", warmthRank: 1, whyNotBetter: [{ table: "t2" }] } } } }))
      .toThrow(/invalid solver result/i);
  });

  it("validates job envelope diagnostics and safely accepts valid submission and event DTOs", () => {
    expect(cloudEventDetailToDomain(event)).toMatchObject({ eventId: "event-1", revision: 4, problem });
    expect(cloudJobSubmissionToDomain({ jobId: "job-1", eventId: "event-1", jobType: "solve", status: "QUEUED",
      sourceRevision: 4, statusUrl: "/v1/jobs/job-1" })).toMatchObject({ jobId: "job-1", status: "QUEUED" });
    expect(() => decodeCloudJobEnvelope({ jobId: "job-1", eventId: "event-1", jobType: "solve", status: "FAILED",
      sourceRevision: 4, createdAt: "2026-12-20T09:31:00Z", result: null, error: null,
      diagnostics: { reasons: "bad", suggestions: [], relaxedGroups: [] } })).toThrow(/invalid diagnostics/i);
  });

  it("validates repair detail and acceptance identity and revision consistency", () => {
    expect(cloudRepairToDomain({ ...repairItem, result: repairResult })).toMatchObject({ repairId: "repair-1", result: { status: "PROPOSED" } });
    const accepted = { repair: repairItem, candidatePlanId: "plan-candidate", resultingRevision: 5 };
    expect(cloudRepairAcceptanceToDomain(accepted, 4)).toMatchObject({
      acceptedPlanId: "plan-candidate", eventRevision: 5, repair: { decisionStatus: "ACCEPTED" },
    });
    expect(() => cloudRepairAcceptanceToDomain({ ...accepted, candidatePlanId: "plan-other" }, 4))
      .toThrow(/inconsistent repair acceptance/i);
    expect(() => cloudRepairAcceptanceToDomain({ ...accepted, resultingRevision: 6 }, 4))
      .toThrow(/inconsistent repair acceptance/i);
    expect(() => cloudRepairAcceptanceToDomain(accepted, 3)).toThrow(/inconsistent repair acceptance/i);
  });
});
