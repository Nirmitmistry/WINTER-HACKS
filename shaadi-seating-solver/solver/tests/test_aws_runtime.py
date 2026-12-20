"""Trusted runtime composition tests; all storage/session objects are local fakes."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import cast

import pytest

from aws_config import AWSRuntimeConfig, AWSStorageAdapters
from aws_repository import DynamoDBRepository
from aws_runtime import (
    AWSRuntime,
    AWSRuntimeError,
    configure_lambda_runtime,
    create_aws_runtime,
    create_aws_runtime_from_environment,
)
from aws_snapshot_store import S3SnapshotStore
from cloud_http import CloudHttpApplication
from durable_store import SQLiteDurableRepository
from handlers.aws_api import lambda_handler as api_lambda_handler
from handlers.aws_worker import lambda_handler as worker_lambda_handler
from identity import TrustedIdentityBoundary, VerifiedClaims
from seating.io import load_problem, problem_to_dict
from service import CloudApplicationService
from workflow import ExecutionObservation
from workflow_engine import DurableWorkflowEngine

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


class _Verifier:
    def verify_credential(self, credential: str) -> VerifiedClaims | None:
        if credential == "signed:owner-a":
            return VerifiedClaims("owner-a", "https://issuer.example.test")
        # Production verifier must reject signature, issuer, audience, expiry,
        # and token-use failures before returning VerifiedClaims.
        return None


class _Starter:
    def start(self, execution_name: str, payload: Mapping[str, object]) -> None:
        del execution_name, payload

    def observe(self, execution_name: str) -> ExecutionObservation:
        return ExecutionObservation(execution_name, "ABSENT")


class _DynamoClient:
    def get_item(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def query(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Items": []}

    def transact_write_items(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}


class _S3Client:
    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {}

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Contents": [], "IsTruncated": False}


class _Session:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def client(self, service_name: str, **kwargs: object) -> object:
        del kwargs
        self.calls.append(service_name)
        if service_name == "dynamodb":
            return _DynamoClient()
        if service_name == "s3":
            return _S3Client()
        raise AssertionError("unexpected AWS client")


class _Context:
    def __init__(self, remaining: object) -> None:
        self.remaining = remaining

    def get_remaining_time_in_millis(self) -> object:
        return self.remaining


def _local_runtime(tmp_path: Path) -> tuple[AWSRuntime, SQLiteDurableRepository]:
    repo = SQLiteDurableRepository(tmp_path / "isolated-runtime.sqlite3")
    service = CloudApplicationService(repo, repo, repo, repo)
    identity = TrustedIdentityBoundary(_Verifier())
    http = CloudHttpApplication(service, identity)
    engine = DurableWorkflowEngine(repo, _Starter())
    # Lambda entry-point tests use SQLite locally. The production AWS factory
    # builds actual DynamoDB/S3 adapter types from injected AWS-shaped clients.
    storage = AWSStorageAdapters(
        cast(DynamoDBRepository, repo), cast(S3SnapshotStore, repo.snapshot_store)
    )
    return AWSRuntime(storage, identity, service, http, engine), repo


def _api_event(
    *, method: str = "GET", path: str = "/v1/events", token: str | None = "signed:owner-a"
) -> dict[str, object]:
    headers: dict[str, str] = {"content-type": "application/json"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    return {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path.split("?", 1)[0],
        "rawQueryString": path.split("?", 1)[1] if "?" in path else "",
        "headers": headers,
        "requestContext": {"http": {"method": method}},
        "body": None,
        "isBase64Encoded": False,
    }


def test_aws_runtime_environment_is_validated_before_session_creation() -> None:
    calls: list[str] = []

    def session_factory(region: str) -> object:
        calls.append(region)
        return object()

    with pytest.raises(AWSRuntimeError, match="AWS_REGION"):
        create_aws_runtime_from_environment(
            {"SEATING_DDB_TABLE": "events", "SEATING_SNAPSHOT_BUCKET": "private"},
            _Verifier(),
            _Starter(),
            session_factory=session_factory,
        )
    assert calls == []


def test_runtime_requires_verifier_and_execution_adapter() -> None:
    config = AWSRuntimeConfig("ap-south-1", "events", "private-bucket")
    with pytest.raises(AWSRuntimeError, match="credential verifier"):
        create_aws_runtime(config, object(), _Starter())  # type: ignore[arg-type]
    with pytest.raises(AWSRuntimeError, match="execution adapter"):
        create_aws_runtime(config, _Verifier(), object())  # type: ignore[arg-type]


def test_runtime_factory_composes_all_services_with_injected_session() -> None:
    session = _Session()
    runtime = create_aws_runtime(
        AWSRuntimeConfig("ap-south-1", "events", "private-bucket"),
        _Verifier(),
        _Starter(),
        session_factory=lambda _region: session,
    )
    assert session.calls == ["dynamodb", "s3"]
    assert runtime.service is not None
    assert runtime.http_application is not None
    assert runtime.workflow_engine is not None


def test_aws_api_entrypoint_requires_http_v2_shape_and_trusted_runtime(
    tmp_path: Path,
) -> None:
    configure_lambda_runtime(None)
    unconfigured = api_lambda_handler(_api_event(), _Context(10_000))
    assert unconfigured["statusCode"] == 503
    assert api_lambda_handler({"httpMethod": "GET", "path": "/v1/events"}, None)[
        "statusCode"
    ] == 503

    runtime, _repo = _local_runtime(tmp_path)
    configure_lambda_runtime(runtime)
    try:
        malformed = api_lambda_handler({"httpMethod": "GET"}, _Context(10_000))
        assert malformed["statusCode"] == 400
        valid = api_lambda_handler(_api_event(), _Context(10_000))
        assert valid["statusCode"] == 200
        invalid_token = api_lambda_handler(_api_event(token="invalid"), _Context(10_000))
        assert invalid_token["statusCode"] == 401
        wrong_issuer_or_audience = api_lambda_handler(
            _api_event(token="expired-or-wrong-scope"), _Context(10_000)
        )
        assert wrong_issuer_or_audience["statusCode"] == 401
        nearly_expired = api_lambda_handler(_api_event(), _Context(999))
        assert nearly_expired["statusCode"] == 503
    finally:
        configure_lambda_runtime(None)


def test_api_entrypoint_preserves_http_api_query_string(tmp_path: Path) -> None:
    runtime, _repo = _local_runtime(tmp_path)
    configure_lambda_runtime(runtime)
    try:
        response = api_lambda_handler(
            _api_event(path="/v1/events?limit=1"), _Context(10_000)
        )
        assert response["statusCode"] == 200
    finally:
        configure_lambda_runtime(None)


def test_worker_entrypoint_accepts_ids_only_and_uses_durable_job_input(
    tmp_path: Path,
) -> None:
    runtime, repo = _local_runtime(tmp_path)
    problem = problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))
    principal = runtime.identity.authenticate("signed:owner-a")
    event = runtime.service.create_event(principal, "event-a", "Wedding", None, problem)
    job = runtime.service.create_solve_job(principal, event.event_id, 1, "solve-key", "balanced")
    runtime.workflow_engine.dispatch_due()

    configure_lambda_runtime(runtime)
    try:
        malformed = worker_lambda_handler(
            {"jobId": job.job_id, "generation": 1, "problem": problem}, _Context(10_000)
        )
        assert malformed["statusCode"] == 400
        completed = worker_lambda_handler(
            {"jobId": job.job_id, "generation": 1}, _Context(10_000)
        )
        assert completed["statusCode"] == 200
        result = repo.get_job_for_execution(job.job_id)
        assert result is not None and result.status == "SUCCEEDED"
        duplicate = worker_lambda_handler(
            {"jobId": job.job_id, "generation": 1}, _Context(10_000)
        )
        assert duplicate["statusCode"] == 409
        stale = worker_lambda_handler(
            {"jobId": job.job_id, "generation": 2}, _Context(10_000)
        )
        assert stale["statusCode"] == 409
    finally:
        configure_lambda_runtime(None)


def test_worker_entrypoint_fails_closed_when_runtime_is_missing() -> None:
    configure_lambda_runtime(None)
    response = worker_lambda_handler(
        {"jobId": "job-a", "generation": 1}, _Context(10_000)
    )
    assert response["statusCode"] == 503


def test_worker_does_not_claim_a_job_without_lambda_time_budget(tmp_path: Path) -> None:
    runtime, _repo = _local_runtime(tmp_path)
    configure_lambda_runtime(runtime)
    try:
        response = worker_lambda_handler(
            {"jobId": "job-a", "generation": 1}, _Context(999)
        )
        assert response["statusCode"] == 503
    finally:
        configure_lambda_runtime(None)
