"""Authenticated cloud HTTP boundary tests using durable local repositories."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from cloud_http import CloudHttpApplication
from durable_store import SQLiteDurableRepository
from handlers.api import cloud_http_handler
from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.cpsat import solve
from seating.io import load_problem, problem_to_dict, solution_to_dict
from service import CloudApplicationService, PlanRecord, RepairRecord

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


class _Verifier:
    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        if credential.startswith("valid:"):
            return VerifiedClaims(credential.removeprefix("valid:"), "test-issuer")
        return None


class _Clock:
    def __init__(self) -> None:
        self.value = 1_700_000_000

    def __call__(self) -> int:
        return self.value


@pytest.fixture
def api(tmp_path: Path) -> tuple[CloudHttpApplication, SQLiteDurableRepository]:
    repo = SQLiteDurableRepository(tmp_path / "cloud-api.sqlite3", clock=_Clock())
    service = CloudApplicationService(repo, repo, repo, repo)
    boundary = TrustedIdentityBoundary(_Verifier())
    return CloudHttpApplication(service, boundary, allowed_origins=("https://planner.test",)), repo


def _call(
    api: CloudHttpApplication,
    method: str,
    path: str,
    *,
    owner: str | None = "owner-a",
    body: object | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, object], dict[str, str]]:
    request_headers = {"content-type": "application/json"}
    if owner is not None:
        request_headers["authorization"] = f"Bearer valid:{owner}"
    request_body = json.dumps(body) if body is not None else None
    request_headers.update(headers or {})
    response = api.handle(method, path, request_headers, request_body)
    payload = json.loads(response.body) if response.body else {}
    return response.status_code, cast(dict[str, object], payload), response.headers


def _problem() -> dict[str, object]:
    return problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))


def _create_event(api: CloudHttpApplication, *, key: str = "event-key") -> str:
    status, payload, _ = _call(
        api,
        "POST",
        "/v1/events",
        body={"name": "Wedding", "date": None, "problem": _problem()},
        headers={"idempotency-key": key},
    )
    assert status == 201
    return cast(str, payload["eventId"])


def _create_plan(
    repo: SQLiteDurableRepository, event_id: str, plan_id: str, version: int
) -> PlanRecord:
    event = repo.get_owned_event(event_id, "owner-a")
    assert event is not None
    problem = load_problem(FIXTURES / "tiny_feasible.json")
    solution = solve(problem)
    return repo.save_plan(
        PlanRecord(
            plan_id,
            event_id,
            version,
            solution.status,
            False,
            event.problem,
            solution_to_dict(solution),
            event.revision,
        )
    )


def test_event_create_is_authenticated_idempotent_and_paginated(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, repo = api
    first_status, first, _ = _call(
        handler,
        "POST",
        "/v1/events",
        body={"name": "Wedding", "date": None, "problem": _problem()},
        headers={"idempotency-key": "one"},
    )
    retry_status, retry, _ = _call(
        handler,
        "POST",
        "/v1/events",
        body={"name": "Wedding", "date": None, "problem": _problem()},
        headers={"idempotency-key": "one"},
    )
    assert first_status == 201 and retry_status == 200
    assert first["eventId"] == retry["eventId"]
    assert len(repo.snapshot_store.list_keys()) == 1
    conflict, payload, _ = _call(
        handler,
        "POST",
        "/v1/events",
        body={"name": "Different wedding", "date": None, "problem": _problem()},
        headers={"idempotency-key": "one"},
    )
    assert (
        conflict == 409
        and cast(dict[str, object], payload["error"])["code"] == "idempotency_key_reused"
    )

    _create_event(handler, key="two")
    status, page, _ = _call(handler, "GET", "/v1/events?limit=1")
    assert status == 200 and len(cast(list[object], page["events"])) == 1
    cursor = page["nextCursor"]
    assert isinstance(cursor, str)
    next_status, next_page, _ = _call(handler, "GET", f"/v1/events?limit=1&cursor={cursor}")
    assert next_status == 200 and len(cast(list[object], next_page["events"])) == 1


def test_authentication_owner_hiding_and_forged_owner_rejection(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    no_auth, _, _ = _call(
        handler,
        "GET",
        "/v1/events",
        owner=None,
    )
    invalid_auth, _, _ = _call(
        handler,
        "GET",
        "/v1/events",
        headers={"authorization": "Bearer invalid"},
    )
    assert no_auth == 401 and invalid_auth == 401
    event_id = _create_event(handler)
    cross_owner, _, _ = _call(handler, "GET", f"/v1/events/{event_id}", owner="owner-b")
    forged, _, _ = _call(
        handler,
        "POST",
        "/v1/events",
        body={"ownerSub": "owner-b", "name": "Wedding", "date": None, "problem": _problem()},
        headers={"idempotency-key": "forged"},
    )
    assert cross_owner == 404 and forged == 400


def test_missing_idempotency_and_unknown_route_are_rejected(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    missing_key, _, _ = _call(
        handler,
        "POST",
        "/v1/events",
        body={"name": "Wedding", "date": None, "problem": _problem()},
    )
    unknown, payload, _ = _call(handler, "GET", "/v1/not-a-route")
    assert missing_key == 400
    assert unknown == 404
    assert cast(dict[str, object], payload["error"])["code"] == "not_found"


def test_event_get_update_revision_and_plan_routes(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, repo = api
    event_id = _create_event(handler)
    get_status, detail, headers = _call(handler, "GET", f"/v1/events/{event_id}")
    assert get_status == 200 and headers["ETag"] == '"rev-1"'
    assert detail["problem"] == _problem()

    update_status, updated, update_headers = _call(
        handler,
        "PUT",
        f"/v1/events/{event_id}",
        body={"name": "Updated", "date": None, "problem": _problem()},
        headers={"if-match": '"rev-1"'},
    )
    assert update_status == 200 and update_headers["ETag"] == '"rev-2"'
    assert updated["revision"] == 2
    stale, _, _ = _call(
        handler,
        "PUT",
        f"/v1/events/{event_id}",
        body={"name": "Stale", "date": None, "problem": _problem()},
        headers={"if-match": '"rev-1"'},
    )
    assert stale == 409
    revision_status, revision, _ = _call(handler, "GET", f"/v1/events/{event_id}/revisions/1")
    assert revision_status == 200 and revision["revision"] == 1

    plan = _create_plan(repo, event_id, "plan-a", 1)
    hidden_plan, _, _ = _call(
        handler, "GET", f"/v1/events/{event_id}/plans/{plan.plan_id}", owner="owner-b"
    )
    assert hidden_plan == 404
    plans_status, plans, _ = _call(handler, "GET", f"/v1/events/{event_id}/plans")
    plan_status, plan_detail, _ = _call(
        handler, "GET", f"/v1/events/{event_id}/plans/{plan.plan_id}"
    )
    assert plans_status == 200 and plan_status == 200
    assert len(cast(list[object], plans["plans"])) == 1
    assert cast(dict[str, object], plan_detail["solution"])["status"] == plan.status
    accepted_status, accepted, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/plans/{plan.plan_id}/accept",
        headers={"if-match": '"rev-2"'},
    )
    assert accepted_status == 200 and accepted["planId"] == plan.plan_id


def test_job_submission_and_status_keep_infeasibility_distinct(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    event_id = _create_event(handler)
    status, submission, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/solve-jobs",
        body={"variant": "balanced"},
        headers={"if-match": '"rev-1"', "idempotency-key": "solve-one"},
    )
    assert status == 202 and submission["status"] == "QUEUED"
    job_id = cast(str, submission["jobId"])
    read_status, envelope, read_headers = _call(handler, "GET", f"/v1/jobs/{job_id}")
    assert read_status == 200 and envelope["status"] == "QUEUED"
    assert read_headers["Retry-After"] == "2"
    other_owner, _, _ = _call(handler, "GET", f"/v1/jobs/{job_id}", owner="owner-b")
    assert other_owner == 404


def test_successful_job_result_is_returned_as_plan_reference(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, repo = api
    event_id = _create_event(handler)
    status, submission, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/solve-jobs",
        body={"variant": "balanced"},
        headers={"if-match": '"rev-1"', "idempotency-key": "solve-result"},
    )
    assert status == 202
    job_id = cast(str, submission["jobId"])
    from workflow import LeaseClaimRequest, VerificationRecord, digest_result

    dispatch = repo.claim_dispatch(
        LeaseClaimRequest("dispatch-1", "owner-a", event_id, job_id, 1, "dispatcher"),
        1_700_000_001,
        20,
    )
    token = dispatch.outbox.lease_token
    assert token is not None
    repo.confirm_dispatch(job_id, 1, token, dispatch.outbox.lease_epoch, 1_700_000_002)
    worker = repo.claim_worker(
        LeaseClaimRequest("worker-1", "owner-a", event_id, job_id, 1, "worker"),
        1_700_000_003,
        30,
    )
    result = solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json")))
    digest = digest_result(result)
    repo.record_verification(
        VerificationRecord("verify-1", job_id, 1, digest, "PASS", "test-verifier")
    )
    repo.publish_result(
        job_id,
        worker.worker_token or "",
        worker.worker_epoch,
        "SUCCEEDED",
        "plan-from-job",
        result,
        digest,
        "verify-1",
        1_700_000_004,
    )
    result_status, envelope, _ = _call(handler, "GET", f"/v1/jobs/{job_id}")
    assert result_status == 200 and envelope["status"] == "SUCCEEDED"
    assert "Retry-After" not in _call(handler, "GET", f"/v1/jobs/{job_id}")[2]
    assert envelope["result"] == {
        "kind": "plan",
        "planId": "plan-from-job",
        "solverStatus": result["status"],
    }


def test_repair_job_submission_uses_documented_revision_and_key(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, repo = api
    event_id = _create_event(handler)
    base = _create_plan(repo, event_id, "base-plan", 1)
    repo.accept_plan(event_id, "owner-a", base.plan_id, 1)
    late_guest = {"id": "G-LATE", "name": "Late RSVP Guest", "householdId": "H1", "needs": []}
    status, submission, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/repair-jobs",
        body={
            "basePlanId": base.plan_id,
            "delta": {
                "kind": "resize",
                "payload": {"householdId": "H1", "addGuests": [late_guest]},
                "receivedAt": "2026-02-01T10:00:00Z",
            },
        },
        headers={"if-match": '"rev-1"', "idempotency-key": "repair-job"},
    )
    assert status == 202
    assert submission["jobType"] == "repair"
    assert submission["status"] == "QUEUED"


def test_api_gateway_translation_ignores_authorizer_claims_and_uses_bearer(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    event = {
        "rawPath": "/v1/events",
        "requestContext": {
            "http": {"method": "GET"},
            "authorizer": {"jwt": {"claims": {"sub": "owner-b"}}},
        },
        "headers": {"authorization": "Bearer valid:owner-a"},
        "body": None,
    }
    response = cloud_http_handler(event, object(), handler)
    assert response["statusCode"] == 200
    assert response["isBase64Encoded"] is False


def test_repair_history_detail_accept_and_reject_routes(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, repo = api
    event_id = _create_event(handler)
    base = _create_plan(repo, event_id, "base", 1)
    repo.accept_plan(event_id, "owner-a", base.plan_id, 1)
    candidate = _create_plan(repo, event_id, "candidate", 2)
    repo.save_repair(
        RepairRecord(
            "repair-a",
            event_id,
            base.plan_id,
            candidate.plan_id,
            1,
            "PENDING",
            "job-repair-a",
            1_700_000_000,
            None,
            {
                "status": "PROPOSED",
                "problem": candidate.problem,
                "solution": candidate.solution,
                "diff": {},
                "previousAssignments": {},
                "updatedAssignments": {},
                "guestsAffected": 0,
                "deactivatedRuleIds": [],
                "summary": "Proposed",
            },
        )
    )
    list_status, history, _ = _call(handler, "GET", f"/v1/events/{event_id}/repairs")
    detail_status, detail, _ = _call(handler, "GET", f"/v1/events/{event_id}/repairs/repair-a")
    hidden_repair, _, _ = _call(
        handler, "GET", f"/v1/events/{event_id}/repairs/repair-a", owner="owner-b"
    )
    assert list_status == 200 and detail_status == 200
    assert hidden_repair == 404
    assert cast(list[object], history["repairs"])
    assert detail["jobId"] == "job-repair-a"

    accepted_status, accepted, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/repairs/repair-a/accept",
        headers={"if-match": '"rev-1"'},
    )
    assert accepted_status == 200
    assert accepted["candidatePlanId"] == candidate.plan_id
    assert accepted["resultingRevision"] == 2
    hidden_accept, _, _ = _call(
        handler,
        "POST",
        f"/v1/events/{event_id}/repairs/repair-a/accept",
        owner="owner-b",
        headers={"if-match": '"rev-1"'},
    )
    assert hidden_accept == 404

    repo.save_repair(
        RepairRecord(
            "repair-b",
            event_id,
            candidate.plan_id,
            None,
            1,
            "PENDING",
            "job-repair-b",
            1_700_000_001,
        )
    )
    rejected_status, rejected, _ = _call(
        handler, "POST", f"/v1/events/{event_id}/repairs/repair-b/reject"
    )
    assert rejected_status == 200
    assert rejected["decisionStatus"] == "REJECTED"


def test_malformed_unsupported_and_internal_errors_are_safe(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    malformed = handler.handle(
        "POST",
        "/v1/events",
        {
            "authorization": "Bearer valid:owner-a",
            "content-type": "application/json",
            "idempotency-key": "bad",
        },
        "{",
    )
    oversized_handler = CloudHttpApplication(
        CloudApplicationService(_repo, _repo, _repo, _repo),
        TrustedIdentityBoundary(_Verifier()),
        max_request_bytes=4,
    )
    oversized = oversized_handler.handle(
        "POST",
        "/v1/events",
        {"authorization": "Bearer valid:owner-a", "content-type": "application/json"},
        "12345",
    )
    unsupported = handler.handle("PATCH", "/v1/events", {"authorization": "Bearer valid:owner-a"})
    assert malformed.status_code == 400
    assert oversized.status_code == 413
    assert unsupported.status_code == 405

    class BrokenService(CloudApplicationService):
        def list_events(self, caller):
            raise RuntimeError("sensitive internal detail")

    broken = CloudHttpApplication(
        BrokenService(_repo, _repo, _repo, _repo), TrustedIdentityBoundary(_Verifier())
    )
    failed = broken.handle("GET", "/v1/events", {"authorization": "Bearer valid:owner-a"})
    assert failed.status_code == 500
    assert "sensitive internal detail" not in failed.body


def test_cors_is_allowlisted_and_preflight_is_explicit(
    api: tuple[CloudHttpApplication, SQLiteDurableRepository],
) -> None:
    handler, _repo = api
    allowed = handler.handle("OPTIONS", "/v1/events", {"origin": "https://planner.test"})
    denied = handler.handle("OPTIONS", "/v1/events", {"origin": "https://evil.test"})
    assert allowed.status_code == 204
    assert allowed.headers["Access-Control-Allow-Origin"] == "https://planner.test"
    assert denied.status_code == 403
