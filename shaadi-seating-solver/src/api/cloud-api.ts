import {
  ApplicationApiError,
  type EventDetail,
  type EventRevision,
  type EventSummary,
  type JobResponse,
  type JobSubmission,
  type PlanDetail,
  type PlanSummary,
  type RepairDecisionResult,
  type RepairHistoryItem,
  type RepairHistoryPage,
  type RepairHistoryQuery,
  type RepairProposal,
  type SeatingApi,
  type SubmitRepairJobCommand,
  type SubmitSolveJobCommand,
} from "./domain.js";
import {
  cloudEventDetailToDomain,
  cloudEventRevisionToDomain,
  cloudEventSummaryToDomain,
  cloudJobSubmissionToDomain,
  cloudJobToDomain,
  cloudPlanDetailToDomain,
  cloudPlanSummaryToDomain,
  cloudRepairAcceptanceToDomain,
  cloudRepairHistoryItemToDomain,
  cloudRepairHistoryPageToDomain,
  cloudRepairToDomain,
} from "./cloud-contract.js";

export interface AccessTokenProvider {
  getAccessToken(): Promise<string | null>;
  refreshAccessToken?(): Promise<string | null>;
  handleUnauthorized?(): void;
}

interface CloudResponse {
  body: unknown;
  headers: Headers;
}

type Decoder<T> = (value: unknown) => T;

function safeRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function retryAfterSeconds(headers: Headers): number | undefined {
  const value = headers.get("Retry-After");
  if (value === null) return undefined;
  const seconds = Number(value);
  if (Number.isFinite(seconds) && seconds >= 0) return Math.ceil(seconds);
  const at = Date.parse(value);
  return Number.isFinite(at) ? Math.max(0, Math.ceil((at - Date.now()) / 1000)) : undefined;
}

function errorForResponse(status: number, body: unknown, headers: Headers): ApplicationApiError {
  const envelope = safeRecord(body);
  const detail = safeRecord(envelope?.error);
  const code = typeof detail?.code === "string" ? detail.code : "http_error";
  if (status === 400 || code === "validation_error" || code === "invalid_request") {
    return new ApplicationApiError("validation", "The request did not match the cloud API contract.", status, code);
  }
  if (status === 401) return new ApplicationApiError("authentication", "Sign in is required to continue.", status, code);
  if (status === 403) return new ApplicationApiError("authorization", "You do not have permission to perform this action.", status, code);
  if (status === 404) return new ApplicationApiError("not_found", "The requested event or record could not be found.", status, code);
  if (status === 409) {
    const message = code === "revision_conflict"
      ? "This event changed since you loaded it. Refresh the event before continuing."
      : code === "idempotency_key_reused"
        ? "This idempotency key was already used for a different request. Start a new operation with a new key."
        : code === "invalid_operation"
          ? "This operation is not valid in the current state. Refresh the event or repair history before continuing."
          : "The request conflicts with the current state. Refresh and try again.";
    return new ApplicationApiError("conflict", message, status, code);
  }
  if (status === 429) {
    return new ApplicationApiError("rate_limited", "The cloud service is busy. Wait before trying again.",
      status, code, retryAfterSeconds(headers));
  }
  if (status >= 500) return new ApplicationApiError("server", "The cloud service could not complete the request.",
    status, code, undefined, "cloud_http_server_error");
  return new ApplicationApiError("unknown", "The cloud service returned an unclassified error.",
    status, "unclassified_http_error", undefined, "unclassified_cloud_http_error");
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pageCursor(value: unknown): string | null {
  if (!isObject(value) || !(value.nextCursor === null
    || (typeof value.nextCursor === "string" && value.nextCursor.length > 0))) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid page.");
  }
  return value.nextCursor;
}

function revisionTag(value: string | null, revision: number): void {
  if (value === null || (value !== `"rev-${revision}"` && value !== `rev-${revision}`)) {
    throw new ApplicationApiError("invalid_response", "The cloud API returned inconsistent revision metadata.");
  }
}

function requireIdentity(actual: string, expected: string, label: string): void {
  if (actual !== expected) throw new ApplicationApiError("invalid_response", `The cloud API returned a mismatched ${label}.`);
}

function idempotencyKey(): string {
  if (typeof crypto === "undefined" || typeof crypto.randomUUID !== "function") {
    throw new ApplicationApiError("configuration", "This browser cannot create a secure idempotency key.");
  }
  return crypto.randomUUID();
}

export function createCloudApi(baseUrl: string, tokenProvider: AccessTokenProvider): SeatingApi {
  if (!tokenProvider || typeof tokenProvider.getAccessToken !== "function") {
    throw new ApplicationApiError("configuration", "Cloud mode requires an injected access-token provider.");
  }
  let parsedBase: URL;
  try { parsedBase = new URL(baseUrl); }
  catch { throw new ApplicationApiError("configuration", "Cloud API URL must be an absolute HTTP(S) URL."); }
  if (!['http:', 'https:'].includes(parsedBase.protocol) || parsedBase.username || parsedBase.password
    || parsedBase.search || parsedBase.hash) {
    throw new ApplicationApiError("configuration", "Cloud API URL must be an absolute HTTP(S) URL without credentials or query data.");
  }
  const root = parsedBase.toString().replace(/\/$/, "");
  const apiRoot = root.endsWith("/v1") ? root : `${root}/v1`;

  async function request<T>(path: string, decoder: Decoder<T>, init: RequestInit = {}): Promise<CloudResponse & { value: T }> {
    let token: string | null;
    try { token = await tokenProvider.getAccessToken(); }
    catch { throw new ApplicationApiError("authentication", "A valid sign-in token is unavailable."); }
    if (typeof token !== "string" || !token.trim()) {
      tokenProvider.handleUnauthorized?.();
      throw new ApplicationApiError("authentication", "Sign in is required to continue.");
    }
    const fetchWithTimeout = async (accessToken: string): Promise<Response> => {
      const controller = new AbortController();
      let timedOut = false;
      const timeoutId = globalThis.setTimeout(() => { timedOut = true; controller.abort(); }, 15_000);
      try {
        const response = await fetch(`${apiRoot}${path}`, {
          ...init,
          signal: controller.signal,
          headers: {
            Accept: "application/json",
            ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
            ...init.headers,
            Authorization: `Bearer ${accessToken}`,
          },
        });
        globalThis.clearTimeout(timeoutId);
        if (timedOut) throw new ApplicationApiError("timeout", "The cloud request timed out.", undefined, undefined, undefined, "cloud_timeout");
        return response;
      } catch (cause) {
        globalThis.clearTimeout(timeoutId);
        if (cause instanceof ApplicationApiError) throw cause;
        if (timedOut) throw new ApplicationApiError("timeout", "The cloud request timed out.", undefined, undefined, undefined, "cloud_timeout");
        throw new ApplicationApiError("network", "Could not reach the cloud service.", undefined, undefined, undefined, "cloud_network_error");
      }
    };
    let response = await fetchWithTimeout(token);
    if (response.status === 401) {
      let refreshed: string | null = null;
      try { refreshed = await tokenProvider.refreshAccessToken?.() ?? null; }
      catch { refreshed = null; }
      if (refreshed?.trim()) response = await fetchWithTimeout(refreshed);
      if (response.status === 401) tokenProvider.handleUnauthorized?.();
    }
    let text: string;
    try { text = await response.text(); }
    catch {
      throw new ApplicationApiError("network", "The cloud response could not be read.", undefined, undefined, undefined, "cloud_network_error");
    }
    let body: unknown = null;
    if (text.length > 0) {
      try { body = JSON.parse(text) as unknown; }
      catch {
        if (response.ok) throw new ApplicationApiError("invalid_response", "The cloud service returned invalid JSON.");
      }
    }
    if (!response.ok) throw errorForResponse(response.status, body, response.headers);
    return { body, headers: response.headers, value: decoder(body) };
  }

  async function collectPages<T>(
    path: string,
    key: string,
    decode: Decoder<T>,
  ): Promise<T[]> {
    const collected: T[] = [];
    let cursor: string | null = null;
    const seenCursors = new Set<string>();
    do {
      if (cursor !== null) {
        if (seenCursors.has(cursor) || seenCursors.size >= 1000) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid pagination sequence.");
        }
        seenCursors.add(cursor);
      }
      const query = new URLSearchParams({ limit: "100" });
      if (cursor !== null) query.set("cursor", cursor);
      const pagePath = `${path}?${query.toString()}`;
      const page = await request(pagePath, (value) => {
        if (!isObject(value) || !Array.isArray(value[key])) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid page.");
        }
        return value;
      });
      const pageBody = page.value as unknown as Record<string, unknown>;
      collected.push(...(pageBody[key] as unknown[]).map(decode));
      cursor = pageCursor(pageBody);
    } while (cursor !== null);
    return collected;
  }

  const json = (method: string, body?: unknown, headers?: Record<string, string>): RequestInit => ({
    method,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(headers === undefined ? {} : { headers }),
  });

  return {
    capabilities: {
      eventRevisionReads: true,
      eventCreateIdempotency: true,
      serverPaginatedRepairHistory: true,
      asynchronousJobs: true,
    },
    events: {
      async list(): Promise<EventSummary[]> {
        return collectPages("/events", "events", cloudEventSummaryToDomain);
      },
      async create(command): Promise<EventDetail> {
        const key = command.idempotencyKey ?? idempotencyKey();
        const created = await request("/events", cloudEventSummaryToDomain,
          json("POST", { name: command.name, date: command.date, problem: command.problem }, { "Idempotency-Key": key }));
        revisionTag(created.headers.get("ETag"), created.value.revision);
        const detail = await request(`/events/${encodeURIComponent(created.value.eventId)}`,
          cloudEventDetailToDomain, { method: "GET" });
        revisionTag(detail.headers.get("ETag"), detail.value.revision);
        return detail.value;
      },
      async get(eventId): Promise<EventDetail> {
        const result = await request(`/events/${encodeURIComponent(eventId)}`, cloudEventDetailToDomain, { method: "GET" });
        requireIdentity(result.value.eventId, eventId, "event ID");
        revisionTag(result.headers.get("ETag"), result.value.revision);
        return result.value;
      },
      async getRevision(eventId, revision): Promise<EventRevision> {
        const result = (await request(`/events/${encodeURIComponent(eventId)}/revisions/${revision}`,
          cloudEventRevisionToDomain, { method: "GET" })).value;
        requireIdentity(result.eventId, eventId, "event ID");
        if (result.revision !== revision) throw new ApplicationApiError("invalid_response", "The cloud API returned a mismatched event revision.");
        return result;
      },
      async update(eventId, command): Promise<EventDetail> {
        const result = await request(`/events/${encodeURIComponent(eventId)}`, cloudEventDetailToDomain,
          json("PUT", { name: command.name, date: command.date, problem: command.problem },
            { "If-Match": `"rev-${command.expectedRevision}"` }));
        if (result.value.revision !== command.expectedRevision + 1) {
          throw new ApplicationApiError("invalid_response", "The cloud API returned an unexpected event revision.");
        }
        requireIdentity(result.value.eventId, eventId, "event ID");
        revisionTag(result.headers.get("ETag"), result.value.revision);
        return result.value;
      },
    },
    plans: {
      async list(eventId): Promise<PlanSummary[]> {
        return collectPages(`/events/${encodeURIComponent(eventId)}/plans`, "plans", (value) => {
          const plan = cloudPlanSummaryToDomain(value);
          requireIdentity(plan.eventId, eventId, "plan event ID");
          return plan;
        });
      },
      async get(eventId, planId): Promise<PlanDetail> {
        const plan = (await request(`/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(planId)}`,
          cloudPlanDetailToDomain, { method: "GET" })).value;
        requireIdentity(plan.eventId, eventId, "plan event ID");
        requireIdentity(plan.planId, planId, "plan ID");
        return plan;
      },
      async accept(eventId, planId, precondition): Promise<PlanDetail> {
        await request(`/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(planId)}/accept`,
          (value) => {
            if (!isObject(value) || value.planId !== planId || value.resultingRevision !== precondition.expectedRevision + 1) {
              throw new ApplicationApiError("invalid_response", "The cloud API returned an invalid plan acceptance response.");
            }
            return value;
          }, json("POST", undefined, { "If-Match": `"rev-${precondition.expectedRevision}"` }));
        const detail = await request(`/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(planId)}`,
          cloudPlanDetailToDomain, { method: "GET" });
        requireIdentity(detail.value.eventId, eventId, "plan event ID");
        requireIdentity(detail.value.planId, planId, "plan ID");
        return detail.value;
      },
    },
    repairs: {
      async list(eventId, query: RepairHistoryQuery = {}): Promise<RepairHistoryPage> {
        if (query.limit !== undefined && (!Number.isInteger(query.limit) || query.limit < 1 || query.limit > 100)) {
          throw new ApplicationApiError("validation", "Repair history page size must be between 1 and 100.", 400, "invalid_page_size");
        }
        const params = new URLSearchParams();
        if (query.limit !== undefined) params.set("limit", String(query.limit));
        if (query.cursor !== undefined) params.set("cursor", query.cursor);
        const suffix = params.size === 0 ? "" : `?${params.toString()}`;
        const page = (await request(`/events/${encodeURIComponent(eventId)}/repairs${suffix}`,
          cloudRepairHistoryPageToDomain, { method: "GET" })).value;
        page.items.forEach((item) => requireIdentity(item.eventId, eventId, "repair event ID"));
        return page;
      },
      async get(eventId, repairId): Promise<RepairProposal> {
        const repair = (await request(`/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(repairId)}`,
          cloudRepairToDomain, { method: "GET" })).value;
        requireIdentity(repair.eventId, eventId, "repair event ID");
        requireIdentity(repair.repairId, repairId, "repair ID");
        return repair;
      },
      async submit(command: SubmitRepairJobCommand): Promise<JobSubmission> {
        const path = `/events/${encodeURIComponent(command.eventId)}/repair-jobs`;
        const submission = (await request(path, cloudJobSubmissionToDomain,
          json("POST", { basePlanId: command.basePlanId, delta: command.delta }, {
            "If-Match": `"rev-${command.expectedRevision}"`, "Idempotency-Key": command.idempotencyKey,
          }))).value;
        requireIdentity(submission.eventId, command.eventId, "job event ID");
        if (submission.jobType !== "repair") throw new ApplicationApiError("invalid_response", "The cloud API returned the wrong job type.");
        return submission;
      },
      async accept(eventId, repairId, precondition): Promise<RepairDecisionResult> {
        const decision = (await request(`/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(repairId)}/accept`,
          (value) => cloudRepairAcceptanceToDomain(value, precondition.expectedRevision),
          json("POST", undefined, { "If-Match": `"rev-${precondition.expectedRevision}"` }))).value;
        requireIdentity(decision.repair.eventId, eventId, "repair event ID");
        requireIdentity(decision.repair.repairId, repairId, "repair ID");
        return decision;
      },
      async reject(eventId, repairId): Promise<RepairHistoryItem> {
        const repair = (await request(`/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(repairId)}/reject`,
          cloudRepairHistoryItemToDomain, json("POST"))).value;
        requireIdentity(repair.eventId, eventId, "repair event ID");
        requireIdentity(repair.repairId, repairId, "repair ID");
        return repair;
      },
    },
    jobs: {
      async submitSolve(command: SubmitSolveJobCommand): Promise<JobSubmission> {
        const path = `/events/${encodeURIComponent(command.eventId)}/solve-jobs`;
        const submission = (await request(path, cloudJobSubmissionToDomain,
          json("POST", { variant: command.variant }, {
            "If-Match": `"rev-${command.expectedRevision}"`, "Idempotency-Key": command.idempotencyKey,
          }))).value;
        requireIdentity(submission.eventId, command.eventId, "job event ID");
        if (submission.jobType !== "solve") throw new ApplicationApiError("invalid_response", "The cloud API returned the wrong job type.");
        return submission;
      },
      async get(jobId): Promise<JobResponse> {
        const response = await request(`/jobs/${encodeURIComponent(jobId)}`, cloudJobToDomain, { method: "GET" });
        const job = response.value;
        requireIdentity(job.jobId, jobId, "job ID");
        const pollAfterSeconds = retryAfterSeconds(response.headers);
        return pollAfterSeconds === undefined ? job : { ...job, pollAfterSeconds };
      },
    },
  };
}
