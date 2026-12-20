"""AWS Lambda solver-worker entry point with an IDs-only payload."""

from __future__ import annotations

from aws_runtime import get_lambda_runtime
from handlers.worker import worker_handler

_MINIMUM_REMAINING_TIME_MS = 1000


def lambda_handler(event: object, context: object) -> dict[str, object]:
    """Run an authorized Lambda invocation through the durable fenced engine.

    Invocation authorization is provided by the future Lambda resource policy
    and Step Functions service role. This code does not accept HTTP requests or
    identity claims in the event and is not safe to expose through a public API.
    """
    runtime = get_lambda_runtime()
    if runtime is None:
        return {
            "statusCode": 503,
            "body": {
                "error": {
                    "code": "worker_runtime_unconfigured",
                    "message": "The worker runtime is not configured.",
                }
            },
        }
    if not _has_time_budget(context):
        return {
            "statusCode": 503,
            "body": {
                "error": {
                    "code": "runtime_deadline_near",
                    "message": "The worker cannot safely start now.",
                }
            },
        }
    return worker_handler(event, context, runtime.workflow_engine)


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
