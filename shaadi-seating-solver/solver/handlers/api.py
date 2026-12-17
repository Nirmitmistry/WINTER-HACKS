"""AWS Lambda-compatible API Gateway adapter with no AWS SDK dependency."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping

from application import handle_json_request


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
