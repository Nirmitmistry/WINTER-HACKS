"""DynamoDB adapter contract tests against a deterministic transaction fake."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, cast

import pytest

from aws_repository import DynamoDBRepository, _av, _unmarshal_item
from aws_snapshot_store import S3Client, S3SnapshotStore
from seating.cpsat import solve
from seating.io import load_problem, problem_to_dict, solution_to_dict
from service import (
    EventRecord,
    PlanRecord,
    RepairRecord,
    RepositoryConflict,
    RepositoryError,
    RepositoryNotFound,
    RepositoryRevisionConflict,
)
from workflow import LeaseClaimRequest, WorkflowConflict


class _Body:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body


class _S3(S3Client):
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, **kwargs: object) -> Mapping[str, object]:
        key = cast(str, kwargs["Key"])
        if key in self.objects:
            error = RuntimeError("conditional collision")
            error.response = {  # type: ignore[attr-defined]
                "Error": {"Code": "PreconditionFailed"},
                "ResponseMetadata": {"HTTPStatusCode": 412},
            }
            raise error
        self.objects[key] = cast(bytes, kwargs["Body"])
        return {}

    def get_object(self, **kwargs: object) -> Mapping[str, object]:
        key = cast(str, kwargs["Key"])
        if key not in self.objects:
            raise AssertionError("unexpected missing object")
        return {"Body": _Body(self.objects[key])}

    def list_objects_v2(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Contents": [], "IsTruncated": False}


class _Dynamo:
    def __init__(self) -> None:
        self.items: dict[tuple[str, str], dict[str, object]] = {}
        self.transactions: list[list[dict[str, object]]] = []
        self.fail_next_transaction = False
        self.fail_next_with: Exception | None = None

    def get_item(self, **kwargs: object) -> Mapping[str, object]:
        key = cast(dict[str, object], kwargs["Key"])
        pk = cast(str, _unmarshal_item({"PK": key["PK"]})["PK"])
        sk = cast(str, _unmarshal_item({"SK": key["SK"]})["SK"])
        item = self.items.get((pk, sk))
        return {} if item is None else {"Item": {name: _av(value) for name, value in item.items()}}

    def query(self, **kwargs: object) -> Mapping[str, object]:
        del kwargs
        return {"Items": []}

    def transact_write_items(self, **kwargs: object) -> Mapping[str, object]:
        actions = cast(list[dict[str, object]], kwargs["TransactItems"])
        self.transactions.append(actions)
        if self.fail_next_transaction:
            self.fail_next_transaction = False
            raise _TransactionFailure()
        if self.fail_next_with is not None:
            error = self.fail_next_with
            self.fail_next_with = None
            raise error
        pending: list[tuple[tuple[str, str], dict[str, object]]] = []
        for action in actions:
            if "Put" in action:
                put = cast(dict[str, object], action["Put"])
                item = _unmarshal_item(put["Item"])
                key = (cast(str, item["PK"]), cast(str, item["SK"]))
                current = self.items.get(key)
                _assert_expression_bindings(put)
                if not _condition_holds(
                    cast(str, put.get("ConditionExpression", "")),
                    cast(dict[str, str], put.get("ExpressionAttributeNames", {})),
                    cast(dict[str, object], put.get("ExpressionAttributeValues", {})),
                    current,
                ):
                    raise _TransactionFailure()
                pending.append((key, item))
            elif "ConditionCheck" in action:
                check = cast(dict[str, object], action["ConditionCheck"])
                _assert_expression_bindings(check)
                key_raw = cast(dict[str, object], check["Key"])
                key = (
                    cast(str, _unmarshal_item({"PK": key_raw["PK"]})["PK"]),
                    cast(str, _unmarshal_item({"SK": key_raw["SK"]})["SK"]),
                )
                if not _condition_holds(
                    cast(str, check["ConditionExpression"]),
                    cast(dict[str, str], check.get("ExpressionAttributeNames", {})),
                    cast(dict[str, object], check.get("ExpressionAttributeValues", {})),
                    self.items.get(key),
                ):
                    raise _TransactionFailure()
        self.items.update(pending)
        return {}


class _TransactionFailure(Exception):
    def __init__(self) -> None:
        self.response = {
            "Error": {"Code": "TransactionCanceledException"},
            "CancellationReasons": [{"Code": "ConditionalCheckFailed"}],
        }


class _TransactionContention(Exception):
    def __init__(self) -> None:
        self.response = {
            "Error": {"Code": "TransactionCanceledException"},
            "CancellationReasons": [{"Code": "TransactionConflict"}],
        }


def _assert_expression_bindings(action: dict[str, object]) -> None:
    expression = cast(str, action.get("ConditionExpression", ""))
    names = cast(dict[str, str], action.get("ExpressionAttributeNames", {}))
    values = cast(dict[str, object], action.get("ExpressionAttributeValues", {}))
    for alias in names:
        if alias not in expression:
            raise AssertionError("unused expression-name binding")
    for alias in values:
        if alias not in expression:
            raise AssertionError("unused expression-value binding")


def _condition_holds(
    expression: str,
    names: dict[str, str],
    values: dict[str, object],
    item: dict[str, object] | None,
) -> bool:
    if not expression:
        return True
    text = expression.strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    for operator in (" OR ", " AND "):
        pieces = _split_boolean(text, operator)
        if pieces:
            results = [_condition_holds(part, names, values, item) for part in pieces]
            return any(results) if operator == " OR " else all(results)
    if text.startswith("attribute_not_exists("):
        attribute = text[len("attribute_not_exists(") : -1]
        name = names.get(attribute, attribute)
        return item is None or name not in item
    match = re.fullmatch(r"([^ ]+)\s*(=|<=|>=|<|>)\s*([^ ]+)", text)
    if match is None or item is None:
        return False
    field = names.get(match.group(1), match.group(1))
    right_raw = values.get(match.group(3))
    right = _unmarshal_item({"value": right_raw}).get("value")
    left = item.get(field)
    if match.group(2) == "=":
        return left == right
    if not isinstance(left, (str, int, float)) or not isinstance(right, (str, int, float)):
        return False
    comparable_left = cast(Any, left)
    comparable_right = cast(Any, right)
    if match.group(2) == "<=":
        return bool(comparable_left <= comparable_right)
    if match.group(2) == ">=":
        return bool(comparable_left >= comparable_right)
    if match.group(2) == "<":
        return bool(comparable_left < comparable_right)
    return bool(comparable_left > comparable_right)


def _split_boolean(text: str, operator: str) -> list[str]:
    depth = 0
    for index in range(len(text)):
        if text[index] == "(":
            depth += 1
        elif text[index] == ")":
            depth -= 1
        elif depth == 0 and text.startswith(operator, index):
            return [text[:index].strip(), text[index + len(operator) :].strip()]
    return []


def _repository() -> tuple[DynamoDBRepository, _Dynamo]:
    dynamo = _Dynamo()
    repository = DynamoDBRepository(
        dynamo,
        S3SnapshotStore(_S3(), "private-test-bucket"),
        "test-table",
        now=lambda: 100,
    )
    return repository, dynamo


def _event() -> EventRecord:
    return EventRecord(
        "event-1", "owner-1", "Wedding", None, 1, {"guests": [], "tables": []}
    )


def _verified_plan(plan_id: str, version: int, created_at: int) -> PlanRecord:
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[2] / "fixtures" / "tiny_feasible.json"
    problem = load_problem(fixture)
    solution = solve(problem)
    return PlanRecord(
        plan_id,
        "event-1",
        version,
        solution.status,
        False,
        problem_to_dict(problem),
        solution_to_dict(solution),
        1,
        created_at,
    )


def test_event_owner_isolation_and_revision_conflict_are_transactional() -> None:
    repository, dynamo = _repository()
    repository.create_event(_event())
    assert repository.get_owned_event("event-1", "owner-1") is not None
    assert repository.get_owned_event("event-1", "owner-2") is None

    updated = repository.update_event(
        "event-1", "owner-1", 1, "Updated", None, {"guests": [], "tables": []}
    )
    assert updated.revision == 2
    with pytest.raises(RepositoryRevisionConflict):
        repository.update_event(
            "event-1", "owner-1", 1, "Stale", None, {"guests": [], "tables": []}
        )
    saved = repository.get_owned_event("event-1", "owner-1")
    assert saved is not None and saved.name == "Updated" and saved.revision == 2
    assert len(dynamo.transactions[-1]) == 2
    final_put = cast(dict[str, object], dynamo.transactions[-1][-1]["Put"])
    assert "#rev = :expected" in cast(str, final_put["ConditionExpression"])


def test_transaction_failure_is_sanitized_and_publishes_nothing() -> None:
    repository, dynamo = _repository()
    dynamo.fail_next_transaction = True
    with pytest.raises(RepositoryConflict, match="state condition") as error:
        repository.create_event(_event())
    assert "TransactionCanceledException" not in str(error.value)
    assert repository.get_owned_event("event-1", "owner-1") is None


def test_transaction_contention_is_reported_as_retryable_storage_error() -> None:
    repository, dynamo = _repository()
    dynamo.fail_next_with = _TransactionContention()
    with pytest.raises(RepositoryError, match="temporarily unavailable"):
        repository.create_event(_event())
    assert repository.get_owned_event("event-1", "owner-1") is None


def test_job_creation_is_atomic_and_idempotent() -> None:
    repository, dynamo = _repository()
    repository.create_event(_event())
    job = repository.create_or_get_job(
        owner_sub="owner-1",
        event_id="event-1",
        operation="solve",
        key="logical-request-1",
        request_hash="request-hash",
        expected_revision=1,
        source_revision=1,
        base_plan_id=None,
        canonical_request='{"objectiveProfile":"balanced"}',
        request={"objectiveProfile": "balanced"},
    )
    assert repository.create_or_get_job(
        owner_sub="owner-1",
        event_id="event-1",
        operation="solve",
        key="logical-request-1",
        request_hash="request-hash",
        expected_revision=1,
        source_revision=1,
        base_plan_id=None,
        canonical_request='{"objectiveProfile":"balanced"}',
        request={"objectiveProfile": "balanced"},
    ) == job
    creation = dynamo.transactions[-1]
    assert len(creation) == 6
    assert {next(iter(action)) for action in creation} == {"Put", "ConditionCheck"}
    with pytest.raises(RepositoryConflict, match="another request"):
        repository.create_or_get_job(
            owner_sub="owner-1",
            event_id="event-1",
            operation="solve",
            key="logical-request-1",
            request_hash="different",
            expected_revision=1,
            source_revision=1,
            base_plan_id=None,
            canonical_request='{"objectiveProfile":"warmth_first"}',
            request={"objectiveProfile": "warmth_first"},
        )
    assert repository.get_job_for_owner("owner-2", "event-1", job.job_id) is None


def test_dispatch_and_worker_claim_retries_are_idempotent_and_scoped() -> None:
    repository, _ = _repository()
    repository.create_event(_event())
    job = repository.create_or_get_job(
        owner_sub="owner-1",
        event_id="event-1",
        operation="solve",
        key="logical-request-1",
        request_hash="request-hash",
        expected_revision=1,
        source_revision=1,
        base_plan_id=None,
        canonical_request="{}",
        request={},
    )
    dispatch_request = LeaseClaimRequest(
        "dispatch-attempt-1", "owner-1", "event-1", job.job_id, 1, "dispatcher"
    )
    first_dispatch = repository.claim_dispatch(dispatch_request, 101, 10)
    assert repository.claim_dispatch(dispatch_request, 102, 10) == first_dispatch
    with pytest.raises(WorkflowConflict, match="unavailable"):
        repository.claim_dispatch(
            LeaseClaimRequest(
                "wrong-owner", "owner-2", "event-1", job.job_id, 1, "dispatcher"
            ),
            102,
            10,
        )
    replacement_dispatch_request = LeaseClaimRequest(
        "dispatch-attempt-2", "owner-1", "event-1", job.job_id, 1, "dispatcher"
    )
    replacement_dispatch = repository.claim_dispatch(replacement_dispatch_request, 112, 10)
    assert replacement_dispatch.job.dispatcher_epoch == 2
    with pytest.raises(WorkflowConflict):
        repository.confirm_dispatch(
            job.job_id, 1, first_dispatch.outbox.lease_token or "", 1, 113
        )
    confirmed = repository.confirm_dispatch(
        job.job_id, 1, replacement_dispatch.outbox.lease_token or "", 2, 114
    )
    assert repository.confirm_dispatch(
        job.job_id, 1, replacement_dispatch.outbox.lease_token or "", 2, 115
    ) == confirmed
    worker_request = LeaseClaimRequest(
        "worker-attempt-1", "owner-1", "event-1", job.job_id, 1, "worker"
    )
    claimed = repository.claim_worker(worker_request, 116, 20)
    assert repository.claim_worker(worker_request, 117, 20) == claimed
    assert claimed.worker_epoch == 1 and claimed.status == "RUNNING"
    replacement_request = LeaseClaimRequest(
        "worker-attempt-2", "owner-1", "event-1", job.job_id, 1, "worker"
    )
    replacement = repository.claim_worker(replacement_request, 137, 20)
    assert replacement.worker_epoch == 2
    with pytest.raises(WorkflowConflict, match="lease is no longer valid"):
        repository.heartbeat_worker(
            job.job_id,
            claimed.worker_token or "",
            claimed.worker_epoch,
            138,
            140,
        )


def test_repair_rejection_is_owner_scoped_and_mutually_exclusive() -> None:
    repository, _ = _repository()
    repository.create_event(_event())
    repair = RepairRecord(
        "repair-1",
        "event-1",
        "base-plan-1",
        "candidate-plan-1",
        1,
        "PENDING",
        "job-1",
        101,
        None,
        {"status": "PROPOSED"},
    )
    repository.save_repair(repair)

    with pytest.raises(RepositoryNotFound):
        repository.reject_repair("event-1", "owner-2", "repair-1")
    rejected = repository.reject_repair("event-1", "owner-1", "repair-1")
    assert rejected.decision == "REJECTED"
    with pytest.raises(RepositoryConflict, match="not pending"):
        repository.accept_repair("event-1", "owner-1", "repair-1", 1)
    unchanged = repository.get_owned_event("event-1", "owner-1")
    assert unchanged is not None and unchanged.revision == 1


def test_plan_acceptance_preserves_version_order_and_single_active_marker() -> None:
    repository, _ = _repository()
    from pathlib import Path

    fixture = Path(__file__).resolve().parents[2] / "fixtures" / "tiny_feasible.json"
    problem = problem_to_dict(load_problem(fixture))
    repository.create_event(EventRecord("event-1", "owner-1", "Wedding", None, 1, problem))
    first = repository.save_plan(_verified_plan("plan-1", 1, 101))
    second = repository.save_plan(_verified_plan("plan-2", 2, 102))

    assert repository.accept_plan("event-1", "owner-1", first.plan_id, 1).accepted
    assert repository.accept_plan("event-1", "owner-1", second.plan_id, 1).accepted
    assert repository.get_plan("event-1", first.plan_id) is not None
    first_saved = repository.get_plan("event-1", first.plan_id)
    second_saved = repository.get_plan("event-1", second.plan_id)
    assert first_saved is not None and not first_saved.accepted
    assert second_saved is not None and second_saved.accepted
    with pytest.raises(RepositoryRevisionConflict, match="version is stale"):
        repository.accept_plan("event-1", "owner-1", first.plan_id, 1)
