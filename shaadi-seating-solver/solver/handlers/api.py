"""AWS Lambda-compatible API Gateway adapter with no AWS SDK dependency."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping

from application import handle_json_request
from cloud_http import CloudHttpApplication


def lambda_handler(event: object, context: object) -> dict[str, object]:
    """Translate an API Gateway proxy event into a JSON HTTP response."""
    del context
    body = event.get("body") if isinstance(event, Mapping) else None
    if not isinstance(body, str):
        status, payload = handle_json_request("null")
    else:
        if isinstance(event, Mapping) and event.get("isBase64Encoded") is True:
            try:
                body = base64.b64decode(body, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                body = "<invalid-base64>"
        status, payload = handle_json_request(body)
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json; charset=utf-8"},
        "body": json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
    }


def cloud_http_handler(
    event: object, context: object, application: CloudHttpApplication
) -> dict[str, object]:
    """Translate an API Gateway-style event through an injected cloud boundary.

    The injected application's credential verifier remains the sole source of
    identity. Authorizer claims in an event are deliberately ignored here.
    """
    del context
    if not isinstance(event, Mapping):
        response = application.handle("", "")
    else:
        request_context = event.get("requestContext")
        http_context = request_context.get("http") if isinstance(request_context, Mapping) else None
        method = (
            http_context.get("method")
            if isinstance(http_context, Mapping)
            else event.get("httpMethod")
        )
        path = event.get("rawPath", event.get("path", ""))
        headers = event.get("headers")
        body = event.get("body")
        if isinstance(event.get("isBase64Encoded"), bool) and event["isBase64Encoded"]:
            if not isinstance(body, str):
                body = b"\xff"
            else:
                try:
                    body = base64.b64decode(body, validate=True)
                except (binascii.Error, ValueError):
                    body = b"\xff"
        response = application.handle(
            method if isinstance(method, str) else "",
            path if isinstance(path, str) else "",
            headers if isinstance(headers, Mapping) else {},
            body if isinstance(body, (str, bytes)) else None,
        )
    return {
        "statusCode": response.status_code,
        "headers": response.headers,
        "body": response.body,
        "isBase64Encoded": False,
    }
