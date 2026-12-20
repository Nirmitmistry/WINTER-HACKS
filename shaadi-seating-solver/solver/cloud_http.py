"""Provider-independent authenticated HTTP boundary for the cloud API contract.

This module accepts an injected credential boundary and application service. It
does not parse JWTs, create cloud clients, or change the local development API.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from urllib.parse import parse_qs, unquote, urlsplit

from identity import AuthenticationError, TrustedIdentityBoundary, VerifiedPrincipal
from service import (
    CloudApplicationService,
    EventNotFoundError,
    EventRecord,
    IdempotencyConflictError,
    InvalidOperationError,
    PlanRecord,
    RepairRecord,
    RepositoryFailureError,
    RevisionConflictError,
    ServiceError,
    UnauthenticatedError,
    ValidationFailure,
    service_error_payload,
)
from workflow import JobRecord

MAX_REQUEST_BYTES = 1024 * 1024
_IF_MATCH = re.compile(r'^"rev-([1-9][0-9]*)"$')


@dataclass(frozen=True, slots=True)
class HttpApplicationResponse:
    status_code: int
    headers: dict[str, str]
    body: str


class CloudHttpApplication:
    """Route authenticated JSON requests to the existing cloud service."""

    def __init__(
        self,
        service: CloudApplicationService,
        identity: TrustedIdentityBoundary,
        *,
        allowed_origins: tuple[str, ...] = (),
        max_request_bytes: int = MAX_REQUEST_BYTES,
    ) -> None:
        if (
            isinstance(max_request_bytes, bool)
            or not isinstance(max_request_bytes, int)
            or max_request_bytes < 1
        ):
            raise ValueError("max_request_bytes must be a positive integer")
        self._service = service
        self._identity = identity
        self._allowed_origins = frozenset(allowed_origins)
        self._max_request_bytes = max_request_bytes

    def handle(
        self,
        method: str,
        target: str,
        headers: Mapping[str, object] | None = None,
        body: str | bytes | None = None,
    ) -> HttpApplicationResponse:
        """Handle one HTTP request and return a safe JSON response."""
        normalized_headers = _headers(headers or {})
        origin = normalized_headers.get("origin")
        cors = self._cors_headers(origin)
        try:
            if not isinstance(method, str) or not isinstance(target, str):
                raise _HttpError(400, "validation_error", "The request is invalid.")
            method = method.upper()
            parsed = urlsplit(target)
            if parsed.scheme or parsed.netloc or parsed.fragment:
                raise _HttpError(400, "validation_error", "The request target is invalid.")
            segments = _path_segments(parsed.path)
            if method == "OPTIONS":
                if origin not in self._allowed_origins:
                    raise _HttpError(403, "forbidden", "This origin is not allowed.")
                return self._response(204, None, cors)
            if origin is not None and self._allowed_origins and origin not in self._allowed_origins:
                raise _HttpError(403, "forbidden", "This origin is not allowed.")

            raw_body = _body_bytes(body)
            if len(raw_body) > self._max_request_bytes:
                raise _HttpError(413, "request_too_large", "The request exceeds the allowed size.")
            decoded_body: dict[str, object] | None = None
            if raw_body:
                content_type = (
                    normalized_headers.get("content-type", "").split(";", 1)[0].strip().lower()
                )
                if content_type != "application/json":
                    raise _HttpError(
                        400, "unsupported_media_type", "Content-Type must be application/json."
                    )
                decoded_body = _parse_json_object(raw_body)
                if any(
                    key in decoded_body
                    for key in ("owner", "ownerId", "ownerSub", "userId", "subject")
                ):
                    raise _HttpError(
                        400,
                        "validation_error",
                        "Owner identity cannot be supplied in the request body.",
                    )

            if len(segments) < 2 or segments[0] != "v1":
                raise _HttpError(404, "not_found", "The requested route was not found.")
            if segments[1] == "events":
                result = self._events(
                    method, segments[2:], normalized_headers, decoded_body, parsed.query
                )
            elif segments[1] == "jobs":
                result = self._jobs(method, segments[2:], normalized_headers, decoded_body)
            else:
                raise _HttpError(404, "not_found", "The requested route was not found.")
            status, payload, extra_headers = result
            return self._response(status, payload, {**cors, **extra_headers})
        except AuthenticationError:
            return self._error(401, "unauthenticated", "An authenticated caller is required.", cors)
        except _HttpError as error:
            return self._error(error.status, error.code, error.message, cors)
        except ServiceError as error:
            status = _service_status(error)
            payload = service_error_payload(error)
            if isinstance(error, ValidationFailure):
                detail = cast(dict[str, object], payload["error"])
                detail["issues"] = [
                    {"field": "request", "code": code, "resolutions": []}
                    for code in error.issue_codes
                ]
                detail.pop("issueCodes", None)
            return self._response(status, payload, cors)
        except Exception:
            # Do not serialize exception text or attach an exception chain to the response.
            return self._error(500, "internal_error", "The request could not be completed.", cors)

    def _events(
        self,
        method: str,
        tail: list[str],
        headers: dict[str, str],
        body: dict[str, object] | None,
        query: str,
    ) -> tuple[int, object, dict[str, str]]:
        principal = self._authenticate(headers)
        if not tail:
            if method == "GET":
                values = self._service.list_events(principal)
                page, cursor = _page(values, query, _scope(principal.subject, "events"))
                return (
                    200,
                    {"events": [_event_summary(event) for event in page], "nextCursor": cursor},
                    {},
                )
            if method == "POST":
                if body is None:
                    raise _HttpError(400, "validation_error", "A JSON request body is required.")
                _reject_unknown(body, {"name", "date", "problem"})
                key = headers.get("idempotency-key")
                if key is None:
                    raise _HttpError(400, "validation_error", "Idempotency-Key is required.")
                name = body.get("name")
                event_date = body.get("date")
                problem = body.get("problem")
                if not isinstance(problem, Mapping):
                    raise _HttpError(400, "validation_error", "A complete problem is required.")
                event, created = self._service.create_event_idempotent(
                    principal,
                    cast(str, name),
                    cast(str | None, event_date),
                    cast(Mapping[str, object], problem),
                    key,
                )
                return (
                    (201 if created else 200),
                    _event_summary(event),
                    {"ETag": _etag(event.revision)},
                )
            raise _method_not_allowed("GET, POST")

        event_id = tail[0]
        if len(tail) == 1:
            if method == "GET":
                event = self._service.get_event(principal, event_id)
                plans = self._service.list_plans(principal, event_id)
                accepted = next((plan.plan_id for plan in plans if plan.accepted), None)
                return 200, _event_detail(event, accepted), {"ETag": _etag(event.revision)}
            if method == "PUT":
                if body is None:
                    raise _HttpError(400, "validation_error", "A JSON request body is required.")
                _reject_unknown(body, {"name", "date", "problem"})
                expected = _if_match(headers)
                name = body.get("name")
                event_date = body.get("date")
                problem = body.get("problem")
                if not isinstance(problem, Mapping):
                    raise _HttpError(400, "validation_error", "A complete problem is required.")
                event = self._service.update_event(
                    principal,
                    event_id,
                    expected,
                    cast(str, name),
                    cast(str | None, event_date),
                    cast(Mapping[str, object], problem),
                )
                plans = self._service.list_plans(principal, event_id)
                accepted = next((plan.plan_id for plan in plans if plan.accepted), None)
                return 200, _event_detail(event, accepted), {"ETag": _etag(event.revision)}
            raise _method_not_allowed("GET, PUT")

        if tail[1] == "revisions" and len(tail) == 3 and method == "GET":
            revision = _positive_int(tail[2], "revision")
            record = self._service.get_event_revision(principal, event_id, revision)
            if record.problem is None:
                raise _HttpError(500, "internal_error", "The event revision is unavailable.")
            return (
                200,
                {
                    "eventId": record.event_id,
                    "revision": record.revision,
                    "createdAt": _timestamp(record.created_at),
                    "problem": record.problem,
                },
                {},
            )

        if tail[1] == "solve-jobs" and len(tail) == 2 and method == "POST":
            if body is None:
                raise _HttpError(400, "validation_error", "A JSON request body is required.")
            _reject_unknown(body, {"variant"})
            try:
                job = self._service.create_solve_job(
                    principal,
                    event_id,
                    _if_match(headers),
                    _required_header(headers, "idempotency-key"),
                    cast(str, body.get("variant")),
                )
            except RepositoryFailureError:
                raise _HttpError(
                    503,
                    "job_submission_unavailable",
                    "The job could not be queued. Retry with the same idempotency key.",
                ) from None
            return 202, _submission(job), {}

        if tail[1] == "repair-jobs" and len(tail) == 2 and method == "POST":
            if body is None:
                raise _HttpError(400, "validation_error", "A JSON request body is required.")
            _reject_unknown(body, {"basePlanId", "delta"})
            base_plan_id = body.get("basePlanId")
            delta = body.get("delta")
            if not isinstance(base_plan_id, str) or not isinstance(delta, Mapping):
                raise _HttpError(400, "validation_error", "basePlanId and delta are required.")
            try:
                job = self._service.create_repair_job(
                    principal,
                    event_id,
                    _if_match(headers),
                    _required_header(headers, "idempotency-key"),
                    base_plan_id,
                    cast(Mapping[str, object], delta),
                )
            except RepositoryFailureError:
                raise _HttpError(
                    503,
                    "job_submission_unavailable",
                    "The job could not be queued. Retry with the same idempotency key.",
                ) from None
            return 202, _submission(job), {}

        if tail[1] == "plans":
            if len(tail) == 2 and method == "GET":
                plans = self._service.list_plans(principal, event_id)
                plan_page, cursor = _page(
                    plans, query, _scope(principal.subject, event_id, "plans")
                )
                return (
                    200,
                    {"plans": [_plan_summary(plan) for plan in plan_page], "nextCursor": cursor},
                    {},
                )
            if len(tail) == 3 and method == "GET":
                return 200, _plan_detail(self._service.get_plan(principal, event_id, tail[2])), {}
            if len(tail) == 4 and tail[3] == "accept" and method == "POST":
                plan = self._service.accept_plan(principal, event_id, tail[2], _if_match(headers))
                event = self._service.get_event(principal, event_id)
                return (
                    200,
                    {"planId": plan.plan_id, "resultingRevision": event.revision},
                    {"ETag": _etag(event.revision)},
                )
            raise _method_not_allowed("GET, POST")

        if tail[1] == "repairs":
            if len(tail) == 2 and method == "GET":
                repairs = self._service.list_repairs(principal, event_id)
                repair_page, cursor = _page(
                    repairs, query, _scope(principal.subject, event_id, "repairs")
                )
                return (
                    200,
                    {
                        "repairs": [_repair_item(repair) for repair in repair_page],
                        "nextCursor": cursor,
                    },
                    {},
                )
            if len(tail) == 3 and method == "GET":
                repair = self._service.get_repair(principal, event_id, tail[2])
                return 200, _repair_detail(repair), {}
            if len(tail) == 4 and tail[3] in {"accept", "reject"} and method == "POST":
                repair_id = tail[2]
                if tail[3] == "accept":
                    expected = _if_match(headers)
                    repair = self._service.accept_repair(principal, event_id, repair_id, expected)
                    event = self._service.get_event(principal, event_id)
                    candidate = repair.resulting_plan_id
                    if candidate is None:
                        raise _HttpError(
                            500, "internal_error", "The accepted repair is unavailable."
                        )
                    return (
                        200,
                        {
                            "repair": _repair_item(repair),
                            "candidatePlanId": candidate,
                            "resultingRevision": event.revision,
                        },
                        {"ETag": _etag(event.revision)},
                    )
                repair = self._service.reject_repair(principal, event_id, repair_id)
                return 200, _repair_detail(repair), {}
            raise _method_not_allowed("GET, POST")

        raise _HttpError(404, "not_found", "The requested route was not found.")

    def _jobs(
        self,
        method: str,
        tail: list[str],
        headers: dict[str, str],
        body: dict[str, object] | None,
    ) -> tuple[int, object, dict[str, str]]:
        del body
        principal = self._authenticate(headers)
        if method != "GET" or len(tail) != 1:
            raise _method_not_allowed("GET")
        job = self._service.get_job_by_id(principal, tail[0])
        result: object = None
        if job.result_id is not None:
            stored = self._service.get_job_result(principal, job.event_id, job.job_id)
            if stored is None:
                raise _HttpError(500, "internal_error", "The published job result is unavailable.")
            raw_result = stored.get("result")
            if job.status == "INFEASIBLE":
                result = {"kind": "solver_result", "solution": raw_result}
            elif job.status == "SUCCEEDED" and job.operation == "solve":
                plan = self._service.get_plan(principal, job.event_id, job.result_id)
                result = {"kind": "plan", "planId": plan.plan_id, "solverStatus": plan.status}
            elif job.status == "SUCCEEDED" and job.operation == "repair":
                repair = next(
                    (
                        item
                        for item in self._service.list_repairs(principal, job.event_id)
                        if item.job_id == job.job_id
                    ),
                    None,
                )
                if repair is None or repair.resulting_plan_id is None:
                    raise _HttpError(500, "internal_error", "The repair result is unavailable.")
                candidate = self._service.get_plan(
                    principal, job.event_id, repair.resulting_plan_id
                )
                result = {
                    "kind": "repair_proposal",
                    "repairId": repair.repair_id,
                    "candidatePlanId": candidate.plan_id,
                    "solverStatus": candidate.status,
                }
        error = None
        if job.status in {"FAILED", "STALE"}:
            code, message = _job_error(job.error_code, job.status)
            error = {"code": code, "message": message}
        envelope: dict[str, object] = {
            "jobId": job.job_id,
            "eventId": job.event_id,
            "jobType": job.operation,
            "status": job.status,
            "sourceRevision": job.source_revision,
            "createdAt": _timestamp(job.created_at),
            "result": result,
            "error": error,
            "diagnostics": None,
        }
        retry_headers = (
            {"Retry-After": "2"}
            if job.status in {"QUEUED", "DISPATCHING", "RUNNING"}
            else {}
        )
        return 200, envelope, retry_headers

    def _authenticate(self, headers: dict[str, str]) -> VerifiedPrincipal:
        authorization = headers.get("authorization", "")
        scheme, separator, credential = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not credential.strip():
            raise AuthenticationError()
        return self._identity.authenticate(credential.strip())

    def _cors_headers(self, origin: str | None) -> dict[str, str]:
        if origin is None or origin not in self._allowed_origins:
            return {}
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
            "Access-Control-Allow-Headers": (
                "Authorization, Content-Type, If-Match, Idempotency-Key"
            ),
            "Vary": "Origin",
        }

    @staticmethod
    def _response(status: int, payload: object, headers: dict[str, str]) -> HttpApplicationResponse:
        output_headers = {"Content-Type": "application/json; charset=utf-8", **headers}
        body = (
            ""
            if payload is None
            else json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        )
        return HttpApplicationResponse(status, output_headers, body)

    def _error(
        self, status: int, code: str, message: str, headers: dict[str, str]
    ) -> HttpApplicationResponse:
        return self._response(status, {"error": {"code": code, "message": message}}, headers)


class _HttpError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def _headers(raw: Mapping[str, object]) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, str):
            result[key.lower()] = value
    return result


def _body_bytes(body: str | bytes | None) -> bytes:
    if body is None:
        return b""
    if isinstance(body, bytes):
        return body
    if isinstance(body, str):
        return body.encode("utf-8")
    raise _HttpError(400, "validation_error", "The request body is invalid.")


def _parse_json_object(raw: bytes) -> dict[str, object]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _HttpError(400, "malformed_json", "Request body must be valid JSON.") from None
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise _HttpError(400, "validation_error", "Request body must be a JSON object.")
    return cast(dict[str, object], value)


def _path_segments(path: str) -> list[str]:
    if not path.startswith("/") or "//" in path:
        raise _HttpError(400, "validation_error", "The request path is invalid.")
    parts = [part for part in path.strip("/").split("/") if part]
    decoded: list[str] = []
    for part in parts:
        value = unquote(part)
        if value in {".", ".."} or "/" in value or any(ord(char) < 32 for char in value):
            raise _HttpError(400, "validation_error", "The request path is invalid.")
        decoded.append(value)
    return decoded


def _positive_int(value: str, field: str) -> int:
    try:
        result = int(value)
    except ValueError:
        raise _HttpError(400, "validation_error", f"{field} must be a positive integer.") from None
    if str(result) != value or result < 1:
        raise _HttpError(400, "validation_error", f"{field} must be a positive integer.")
    return result


def _if_match(headers: dict[str, str]) -> int:
    value = headers.get("if-match")
    match = _IF_MATCH.fullmatch(value) if value is not None else None
    if match is None:
        raise _HttpError(400, "validation_error", 'If-Match must be formatted as "rev-{revision}".')
    return int(match.group(1))


def _required_header(headers: dict[str, str], name: str) -> str:
    value = headers.get(name)
    if not value or not value.strip():
        raise _HttpError(400, "validation_error", f"{name.title()} is required.")
    return value.strip()


def _reject_unknown(body: dict[str, object], allowed: set[str]) -> None:
    if set(body) - allowed:
        raise _HttpError(400, "validation_error", "The request contains unsupported fields.")


def _page[T](values: list[T], query: str, scope: str) -> tuple[list[T], str | None]:
    try:
        params = parse_qs(query, keep_blank_values=True, strict_parsing=True) if query else {}
    except ValueError:
        raise _HttpError(400, "validation_error", "Pagination parameters are invalid.") from None
    if set(params) - {"limit", "cursor"} or any(len(items) != 1 for items in params.values()):
        raise _HttpError(400, "validation_error", "Pagination parameters are invalid.")
    limit = 50
    if "limit" in params:
        limit = _positive_int(params["limit"][0], "limit")
        if limit > 100:
            raise _HttpError(400, "validation_error", "limit cannot exceed 100.")
    offset = 0
    cursor = params.get("cursor", [None])[0]
    if cursor is not None:
        try:
            decoded = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
            cursor_scope, raw_offset = decoded.split(":", 1)
            if cursor_scope != scope or not raw_offset.isdigit():
                raise ValueError
            offset = int(raw_offset)
        except (ValueError, UnicodeDecodeError, binascii.Error):
            raise _HttpError(400, "validation_error", "The pagination cursor is invalid.") from None
    selected = values[offset : offset + limit]
    next_offset = offset + len(selected)
    next_cursor = (
        None
        if next_offset >= len(values)
        else base64.urlsafe_b64encode(f"{scope}:{next_offset}".encode("ascii"))
        .decode("ascii")
        .rstrip("=")
    )
    return selected, next_cursor


def _scope(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]


def _timestamp(value: int | None) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _HttpError(500, "internal_error", "A stored timestamp is unavailable.")
    return datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _etag(revision: int) -> str:
    return f'"rev-{revision}"'


def _event_summary(event: EventRecord) -> dict[str, object]:
    return {
        "eventId": event.event_id,
        "name": event.name,
        "date": event.event_date,
        "revision": event.revision,
        "createdAt": _timestamp(event.created_at),
        "updatedAt": _timestamp(event.updated_at),
    }


def _event_detail(event: EventRecord, accepted_plan_id: str | None) -> dict[str, object]:
    return {**_event_summary(event), "problem": event.problem, "acceptedPlanId": accepted_plan_id}


def _plan_summary(plan: PlanRecord) -> dict[str, object]:
    return {
        "planId": plan.plan_id,
        "eventId": plan.event_id,
        "version": plan.version,
        "solverStatus": plan.status,
        "sourceRevision": plan.source_revision,
        "accepted": plan.accepted,
        "createdAt": _timestamp(plan.created_at),
    }


def _plan_detail(plan: PlanRecord) -> dict[str, object]:
    return {**_plan_summary(plan), "problem": plan.problem, "solution": plan.solution}


def _submission(job: object) -> dict[str, object]:
    job_record = cast(JobRecord, job)
    return {
        "jobId": job_record.job_id,
        "eventId": job_record.event_id,
        "jobType": job_record.operation,
        "status": job_record.status,
        "sourceRevision": job_record.source_revision,
        "statusUrl": f"/v1/jobs/{job_record.job_id}",
    }


def _job_error(error_code: str | None, status: str) -> tuple[str, str]:
    messages = {
        "SOLVER_TIMEOUT": ("SOLVER_TIMEOUT", "The solver reached its time limit."),
        "SOLVER_UNKNOWN": ("SOLVER_UNKNOWN", "The solver could not determine a result."),
        "SOLVER_FAILURE": ("SOLVER_FAILURE", "The solver could not complete this request."),
        "VERIFICATION_FAILED": (
            "VERIFICATION_FAILED",
            "The solver result did not pass verification.",
        ),
        "JOB_DEADLINE_EXCEEDED": (
            "JOB_DEADLINE_EXCEEDED",
            "The job exceeded its execution deadline.",
        ),
        "WORKER_INTERRUPTED": ("WORKER_INTERRUPTED", "The solver worker stopped unexpectedly."),
        "WORKER_LEASE_EXPIRED": ("WORKER_LEASE_EXPIRED", "The solver worker lease expired."),
        "DISPATCH_UNAVAILABLE": (
            "DISPATCH_UNAVAILABLE",
            "The solver workflow could not be dispatched.",
        ),
        "DISPATCH_TIMEOUT": ("DISPATCH_TIMEOUT", "The solver workflow dispatch timed out."),
        "INVALID_WORKFLOW_INPUT": (
            "INVALID_WORKFLOW_INPUT",
            "The solver workflow input was invalid.",
        ),
        "WORKFLOW_EXECUTION_FAILED": (
            "WORKFLOW_EXECUTION_FAILED",
            "The workflow could not complete.",
        ),
        "WORKFLOW_EXECUTION_TIMED_OUT": ("WORKFLOW_EXECUTION_TIMED_OUT", "The workflow timed out."),
        "WORKFLOW_EXECUTION_ABORTED": ("WORKFLOW_EXECUTION_ABORTED", "The workflow was aborted."),
        "STALE_REVISION": ("STALE_REVISION", "The event changed while this job was running."),
        "STALE_BASE_PLAN": (
            "STALE_BASE_PLAN",
            "The accepted plan changed while this job was running.",
        ),
    }
    if status == "STALE":
        return messages.get(error_code or "STALE_REVISION", messages["STALE_REVISION"])
    return messages.get(error_code or "SOLVER_FAILURE", messages["SOLVER_FAILURE"])


def _repair_item(repair: RepairRecord) -> dict[str, object]:
    if repair.job_id is None or repair.base_plan_id is None:
        raise _HttpError(500, "internal_error", "Repair history metadata is unavailable.")
    return {
        "repairId": repair.repair_id,
        "eventId": repair.event_id,
        "jobId": repair.job_id,
        "status": "PROPOSED",
        "decisionStatus": repair.decision,
        "basePlanId": repair.base_plan_id,
        "sourceRevision": repair.source_revision,
        "candidatePlanId": repair.resulting_plan_id,
        "createdAt": _timestamp(repair.created_at),
        "decisionAt": None if repair.decision_at is None else _timestamp(repair.decision_at),
    }


def _repair_detail(repair: RepairRecord) -> dict[str, object]:
    return {**_repair_item(repair), "result": repair.result}


def _service_status(error: ServiceError) -> int:
    if isinstance(error, (UnauthenticatedError,)):
        return 401
    if isinstance(error, EventNotFoundError):
        return 404
    if isinstance(error, (RevisionConflictError, IdempotencyConflictError, InvalidOperationError)):
        return 409
    if isinstance(error, ValidationFailure):
        return 400
    if isinstance(error, RepositoryFailureError):
        return 500
    return 500


def _method_not_allowed(allow: str) -> _HttpError:
    return _HttpError(405, "method_not_allowed", f"Method not allowed. Allowed: {allow}.")
