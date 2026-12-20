"""Strict AWS API Gateway HTTP API v2 Lambda entry point.

The process runtime must be installed by trusted cold-start bootstrap code.
API Gateway authorizer claims are not treated as verified identity here; the
cloud HTTP application verifies the Authorization bearer credential itself.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from aws_runtime import get_lambda_runtime
from handlers.api import cloud_http_handler

_MINIMUM_REMAINING_TIME_MS = 1000


def lambda_handler(event: object, context: object) -> dict[str, object]:
    """Handle only an HTTP API v2 proxy event; fail closed if unconfigured."""
    runtime = get_lambda_runtime()
    if runtime is None:
        return _error(503, "runtime_unconfigured", "The API runtime is not configured.")
    if not _has_time_budget(context):
        return _error(503, "runtime_deadline_near", "The request cannot safely start now.")
    if not _is_http_api_v2_event(event):
        return _error(400, "invalid_http_event", "The HTTP request event is invalid.")
    assert isinstance(event, Mapping)
    normalized = dict(event)
    query = event.get("rawQueryString")
    path = event.get("rawPath")
    if isinstance(query, str) and query:
        normalized["rawPath"] = f"{path}?{query}"
    return cloud_http_handler(normalized, context, runtime.http_application)


def _has_time_budget(context: object) -> bool:
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    if not callable(remaining):
        return True
    try:
        value = remaining()
    except Exception:
        return False
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value >= _MINIMUM_REMAINING_TIME_MS
    )


def _is_http_api_v2_event(event: object) -> bool:
    if not isinstance(event, Mapping):
        return False
    if event.get("version") != "2.0":
        return False
    path = event.get("rawPath")
    query = event.get("rawQueryString")
    headers = event.get("headers")
    body = event.get("body")
    encoded = event.get("isBase64Encoded")
    request_context = event.get("requestContext")
    http = request_context.get("http") if isinstance(request_context, Mapping) else None
    method = http.get("method") if isinstance(http, Mapping) else None
    return (
        isinstance(path, str)
        and path.startswith("/")
        and isinstance(query, str)
        and isinstance(headers, Mapping)
        and (body is None or isinstance(body, str))
        and isinstance(encoded, bool)
        and isinstance(method, str)
    )


def _error(status: int, code: str, message: str) -> dict[str, object]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8"},
        "body": json.dumps(
            {"error": {"code": code, "message": message}},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ),
        "isBase64Encoded": False,
    }
