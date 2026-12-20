"""DynamoDB implementation of the cloud service and workflow contracts.

This module uses the low-level DynamoDB client shape through an injected
protocol. It does not import boto3, obtain credentials, or call AWS at import
time. Transactions replace complete metadata records with condition expressions
on the previously read owner, state, revision, epoch, and lease values.
"""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol, TypeVar, cast

import workflow as wf
from aws_snapshot_store import S3SnapshotStore, SnapshotStorageError
from seating.io import ValidationError, problem_from_dict, solution_from_dict
from seating.verify import verify
from service import (
    EventRecord,
    EventRepository,
    JobRepository,
    PlanRecord,
    PlanRepository,
    RepairRecord,
    RepairRepository,
    RepositoryConflict,
    RepositoryError,
    RepositoryNotFound,
    RepositoryRevisionConflict,
)
from snapshot_store import SnapshotIntegrityError, SnapshotPointer
from workflow import (
    DispatchClaim,
    DispatchFailure,
    DispatchOutboxRecord,
    DispatchReconciliation,
    EventHeadRecord,
    EventRevisionRecord,
    ExecutionObservation,
    JobInputRecord,
    JobOutboxTransition,
    JobRecord,
    LeaseClaimGrant,
    LeaseClaimRequest,
    RetryPolicy,
    VerificationRecord,
    WorkflowConflict,
    WorkflowRepository,
    execution_deadline_for_job,
    new_dispatch_outbox,
)

AttributeValue = dict[str, object]
T = TypeVar("T")


class DynamoDBClient(Protocol):
    """Low-level boto3-compatible DynamoDB operations used by the adapter."""

    def get_item(self, **kwargs: object) -> Mapping[str, object]: ...

    def query(self, **kwargs: object) -> Mapping[str, object]: ...

    def transact_write_items(self, **kwargs: object) -> Mapping[str, object]: ...


class DynamoDBRepository(
    EventRepository, PlanRepository, RepairRepository, JobRepository, WorkflowRepository
):
    """Owner-scoped one-table adapter with bounded queries and conditional writes.

    The client and private S3 adapter must be constructed by a trusted runtime
    factory. The table layout matches `docs/CLOUD_DATA_MODEL.md`; GSI reads only
    discover candidates while strongly consistent base-table and transaction
    conditions enforce ownership and state.
    """

    def __init__(
        self,
        client: DynamoDBClient,
        snapshot_store: S3SnapshotStore,
        table_name: str,
        *,
        now: Callable[[], int] | None = None,
        max_query_pages: int = 20,
        page_size: int = 100,
        dispatch_shards: int = 16,
        deadline_shards: int = 16,
        worker_lease_shards: int = 16,
    ) -> None:
        if not isinstance(table_name, str) or not table_name.strip():
            raise ValueError("A DynamoDB table name is required.")
        for value, label in (
            (max_query_pages, "query page limit"),
            (page_size, "query page size"),
            (dispatch_shards, "dispatch shard count"),
            (deadline_shards, "deadline shard count"),
            (worker_lease_shards, "worker lease shard count"),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"The {label} is invalid.")
        if page_size > 1000:
            raise ValueError("The DynamoDB query page size exceeds its safe bound.")
        self._client = client
        self.snapshot_store = snapshot_store
        self.table_name = table_name
        self._now = now or (lambda: int(time.time()))
        self._max_query_pages = max_query_pages
        self._page_size = page_size
        self._dispatch_shards = dispatch_shards
        self._deadline_shards = deadline_shards
        self._worker_lease_shards = worker_lease_shards

    # ---- service repository: events, plans, repairs, and jobs -----------------

    def get_owned_event(self, event_id: str, owner_sub: str) -> EventRecord | None:
        head = self._get_event_head(event_id)
        if head is None or head.owner_sub != owner_sub:
            return None
        return self._load_event(head)

    def get_owned_revision(
        self, event_id: str, owner_sub: str, revision: int
    ) -> EventRevisionRecord | None:
        head = self._get_event_head(event_id)
        if head is None or head.owner_sub != owner_sub:
            return None
        item = self._get(self._event_pk(event_id), self._revision_sk(revision))
        return None if item is None else self._revision_from_item(item)

    def list_owned_events(self, owner_sub: str) -> list[EventRecord]:
        items = self._query(
            "GSI1",
            "#gpk = :owner",
            {"#gpk": "GSI1PK"},
            {":owner": f"OWNER#{owner_sub}"},
        )
        events: list[EventRecord] = []
        for item in items:
            head = self._decode(item, EventHeadRecord)
            if head.owner_sub == owner_sub:
                events.append(self._load_event(head))
        return sorted(events, key=lambda event: (event.name.casefold(), event.event_id))

    def create_event(self, event: EventRecord) -> EventRecord:
        now = self._now()
        pointer = self._put_snapshot(event.event_id, event.problem)
        revision = self._revision(event.event_id, 1, None, event.owner_sub, now, pointer)
        head = EventHeadRecord(
            event.event_id, event.owner_sub, event.name, event.event_date, 1, None, None, now, now
        )
        self._transact(
            [
                self._put_action(self._head_item(head, pointer), "attribute_not_exists(PK)"),
                self._put_action(
                    self._revision_item(revision, pointer), "attribute_not_exists(PK)"
                ),
            ]
        )
        return replace(event, created_at=now, updated_at=now)

    def create_or_get_event(
        self, event: EventRecord, *, key: str, request_hash: str
    ) -> tuple[EventRecord, bool]:
        idem_pk = f"ACTOR#{event.owner_sub}"
        idem_sk = f"IDEMP#EVENT#{_digest(key)}"
        existing = self._get(idem_pk, idem_sk)
        if existing is not None:
            row = self._data(existing)
            if row.get("requestHash") != request_hash:
                raise RepositoryConflict("event idempotency key has another request")
            saved = self.get_owned_event(_string(row, "eventId"), event.owner_sub)
            if saved is None:
                raise RepositoryError("The idempotent event record is unavailable.")
            return saved, False
        now = self._now()
        pointer = self._put_snapshot(event.event_id, event.problem)
        revision = self._revision(event.event_id, 1, None, event.owner_sub, now, pointer)
        head = EventHeadRecord(
            event.event_id, event.owner_sub, event.name, event.event_date, 1, None, None, now, now
        )
        idem = self._item(
            idem_pk,
            idem_sk,
            "IDEMPOTENCY",
            {"requestHash": request_hash, "eventId": event.event_id},
        )
        try:
            self._transact(
                [
                    self._put_action(self._head_item(head, pointer), "attribute_not_exists(PK)"),
                    self._put_action(
                        self._revision_item(revision, pointer), "attribute_not_exists(PK)"
                    ),
                    self._put_action(idem, "attribute_not_exists(PK)"),
                ]
            )
        except RepositoryConflict:
            raced = self._get(idem_pk, idem_sk)
            if raced is None:
                raise
            data = self._data(raced)
            if data.get("requestHash") != request_hash:
                raise RepositoryConflict("event idempotency key has another request") from None
            saved = self.get_owned_event(_string(data, "eventId"), event.owner_sub)
            if saved is None:
                raise RepositoryError("The idempotent event record is unavailable.") from None
            return saved, False
        return replace(event, created_at=now, updated_at=now), True

    def update_event(
        self,
        event_id: str,
        owner_sub: str,
        expected_revision: int,
        name: str,
        event_date: str | None,
        problem: dict[str, object],
    ) -> EventRecord:
        head = self._get_event_head(event_id)
        if head is None or head.owner_sub != owner_sub:
            raise RepositoryNotFound("event unavailable")
        if head.current_revision != expected_revision:
            raise RepositoryRevisionConflict("event revision is stale")
        next_revision = expected_revision + 1
        now = self._now()
        pointer = self._put_snapshot(event_id, problem)
        revision = self._revision(
            event_id, next_revision, expected_revision, owner_sub, now, pointer
        )
        updated = replace(
            head,
            name=name,
            event_date=event_date,
            current_revision=next_revision,
            accepted_plan_id=None,
            accepted_plan_version=None,
            updated_at=now,
        )
        self._transact(
            [
                self._put_action(
                    self._revision_item(revision, pointer), "attribute_not_exists(PK)"
                ),
                self._put_action(
                    self._head_item(updated, pointer),
                    "#owner = :owner AND #rev = :expected",
                    names={"#owner": "ownerSub", "#rev": "currentRevision"},
                    values={":owner": owner_sub, ":expected": expected_revision},
                ),
            ],
            revision_conflict=True,
        )
        return EventRecord(
            event_id, owner_sub, name, event_date, next_revision, problem, head.created_at, now
        )

    def save_plan(self, plan: PlanRecord) -> PlanRecord:
        head = self._get_event_head(plan.event_id)
        if head is None:
            raise RepositoryNotFound("event unavailable")
        if head.current_revision != plan.source_revision:
            raise RepositoryConflict("plan source revision is stale")
        pointer = self._put_snapshot(
            plan.event_id, {"problem": plan.problem, "solution": plan.solution}
        )
        key = self._plan_sk(plan.created_at or self._now(), plan.plan_id)
        created = plan.created_at or self._now()
        item = self._record_item(
            self._event_pk(plan.event_id),
            key,
            "PLAN",
            replace(plan, problem={}, solution={}, created_at=created),
            planId=plan.plan_id,
            eventId=plan.event_id,
            version=plan.version,
            sourceRevision=plan.source_revision,
            accepted=plan.accepted,
            verified=plan.status in {"optimal", "feasible"},
            snapshot=asdict(pointer),
            GSI4PK=f"ID#{plan.plan_id}",
            GSI4SK="PLAN#ROOT",
        )
        self._transact(
            [
                self._condition_action(
                    self._event_pk(plan.event_id),
                    "META",
                    "#owner = :owner AND #revision = :revision",
                    {"#owner": "ownerSub", "#revision": "currentRevision"},
                    {":owner": head.owner_sub, ":revision": plan.source_revision},
                ),
                self._put_action(item, "attribute_not_exists(PK)"),
                self._put_action(
                    self._id_item(plan.plan_id, "PLAN", plan.event_id, item["PK"], item["SK"]),
                    "attribute_not_exists(PK)",
                ),
            ]
        )
        return replace(plan, created_at=created)

    def get_plan(self, event_id: str, plan_id: str) -> PlanRecord | None:
        item = self._get_by_id(plan_id, "PLAN")
        if item is None or item.get("eventId") != event_id:
            return None
        pointer = self._pointer(item)
        snapshot = self._read_snapshot(pointer, event_id)
        raw = self._data(item)
        return PlanRecord(
            plan_id=plan_id,
            event_id=event_id,
            version=_int(raw, "version"),
            status=_string(raw, "status"),
            accepted=bool(raw.get("accepted", False)),
            problem=_dict(snapshot, "problem"),
            solution=_dict(snapshot, "solution"),
            source_revision=_int(raw, "source_revision"),
            created_at=_optional_int(raw.get("created_at")),
        )

    def list_plans(self, event_id: str) -> list[PlanRecord]:
        items = self._query(
            None,
            "#pk = :pk AND begins_with(#sk, :prefix)",
            {"#pk": "PK", "#sk": "SK"},
            {":pk": self._event_pk(event_id), ":prefix": "PLAN#"},
        )
        plans: list[PlanRecord] = []
        for item in items:
            plan_id = item.get("planId")
            if isinstance(plan_id, str):
                plan = self.get_plan(event_id, plan_id)
                if plan is not None:
                    plans.append(plan)
        return sorted(plans, key=lambda plan: (plan.version, plan.plan_id))

    def get_accepted_plan(self, event_id: str) -> PlanRecord | None:
        head = self._get_event_head(event_id)
        if head is None or head.accepted_plan_id is None:
            return None
        return self.get_plan(event_id, head.accepted_plan_id)

    def accept_plan(
        self, event_id: str, owner_sub: str, plan_id: str, expected_revision: int
    ) -> PlanRecord:
        head = self._get_event_head(event_id)
        plan = self.get_plan(event_id, plan_id)
        if head is None or head.owner_sub != owner_sub or plan is None:
            raise RepositoryNotFound("plan unavailable")
        if head.current_revision != expected_revision or plan.source_revision != expected_revision:
            raise RepositoryRevisionConflict("plan revision is stale")
        if plan.status not in {"optimal", "feasible"} or not _verified(plan.problem, plan.solution):
            raise RepositoryConflict("plan is not independently verified")
        prior_version = head.accepted_plan_version or 0
        if head.accepted_plan_id == plan_id:
            return plan
        if plan.version < prior_version:
            raise RepositoryRevisionConflict("plan version is stale")
        updated_head = replace(
            head,
            accepted_plan_id=plan_id,
            accepted_plan_version=plan.version,
            updated_at=self._now(),
        )
        accepted = replace(plan, accepted=True)
        plan_item = self._get_by_id(plan_id, "PLAN")
        if plan_item is None:
            raise RepositoryNotFound("plan unavailable")
        self._set_plan_accepted(plan_item, True)
        decision_id = f"ACCEPT#{plan_id}#{expected_revision}"
        decision = self._item(
            self._event_pk(event_id),
            f"DECISION#{decision_id}",
            "DECISION",
            {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": plan_id,
                "actorSub": owner_sub,
                "decision": "ACCEPTED",
                "sourceRevision": expected_revision,
                "createdAt": self._now(),
            },
        )
        actions = [
                self._put_action(
                    self._head_item(
                        updated_head, self._head_snapshot_pointer(event_id, head.current_revision)
                    ),
                    "#owner = :owner AND #revision = :revision AND "
                    "(attribute_not_exists(acceptedPlanVersion) OR #acceptedVersion = :prior)",
                    names={
                        "#owner": "ownerSub",
                        "#revision": "currentRevision",
                        "#acceptedVersion": "acceptedPlanVersion",
                    },
                    values={
                        ":owner": owner_sub,
                        ":revision": expected_revision,
                        ":prior": prior_version,
                    },
                ),
                self._put_action(
                    plan_item,
                    "#event = :event AND #source = :revision AND #verified = :yes "
                    "AND #version = :version",
                    names={
                        "#event": "eventId",
                        "#source": "sourceRevision",
                        "#verified": "verified",
                        "#version": "version",
                    },
                    values={
                        ":event": event_id,
                        ":revision": expected_revision,
                        ":yes": True,
                        ":version": plan.version,
                    },
                ),
                self._put_action(decision, "attribute_not_exists(PK)"),
            ]
        if head.accepted_plan_id is not None:
            prior_item = self._get_by_id(head.accepted_plan_id, "PLAN")
            if prior_item is None:
                raise RepositoryConflict("the accepted plan record is unavailable")
            self._set_plan_accepted(prior_item, False)
            actions.append(
                self._put_action(
                    prior_item,
                    "#event = :event AND #accepted = :yes",
                    names={"#event": "eventId", "#accepted": "accepted"},
                    values={":event": event_id, ":yes": True},
                )
            )
        self._transact(actions, revision_conflict=True)
        return accepted

    def save_repair(self, repair: RepairRecord) -> RepairRecord:
        created = repair.created_at or self._now()
        pointer = self._put_snapshot(
            repair.event_id,
            {"result": repair.result} if repair.result is not None else {"result": None},
        )
        saved = replace(repair, created_at=created)
        item = self._record_item(
            self._event_pk(repair.event_id),
            self._repair_sk(created, repair.repair_id),
            "REPAIR",
            replace(saved, result=None),
            repairId=repair.repair_id,
            eventId=repair.event_id,
            decision=repair.decision,
            sourceRevision=repair.source_revision,
            basePlanId=repair.base_plan_id,
            resultingPlanId=repair.resulting_plan_id,
            snapshot=asdict(pointer),
            GSI4PK=f"ID#{repair.repair_id}",
            GSI4SK="REPAIR#ROOT",
        )
        self._transact(
            [
                self._put_action(item, "attribute_not_exists(PK)"),
                self._put_action(
                    self._id_item(
                        repair.repair_id,
                        "REPAIR",
                        repair.event_id,
                        item["PK"],
                        item["SK"],
                    ),
                    "attribute_not_exists(PK)",
                ),
            ]
        )
        return saved

    def get_repair(self, event_id: str, repair_id: str) -> RepairRecord | None:
        item = self._get_by_id(repair_id, "REPAIR")
        if item is None or item.get("eventId") != event_id:
            return None
        raw = self._data(item)
        snapshot = self._read_snapshot(self._pointer(item), event_id)
        result = snapshot.get("result")
        return RepairRecord(
            repair_id=repair_id,
            event_id=event_id,
            base_plan_id=cast(str | None, raw.get("base_plan_id")),
            resulting_plan_id=cast(str | None, raw.get("resulting_plan_id")),
            source_revision=_int(raw, "source_revision"),
            decision=_string(raw, "decision"),
            job_id=cast(str | None, raw.get("job_id")),
            created_at=_optional_int(raw.get("created_at")),
            decision_at=_optional_int(raw.get("decision_at")),
            result=cast(dict[str, object] | None, result),
        )

    def list_repairs(self, event_id: str) -> list[RepairRecord]:
        items = self._query(
            None,
            "#pk = :pk AND begins_with(#sk, :prefix)",
            {"#pk": "PK", "#sk": "SK"},
            {":pk": self._event_pk(event_id), ":prefix": "REPAIR#"},
        )
        repairs: list[RepairRecord] = []
        for item in items:
            repair_id = item.get("repairId")
            if isinstance(repair_id, str):
                repair = self.get_repair(event_id, repair_id)
                if repair is not None:
                    repairs.append(repair)
        return sorted(
            repairs, key=lambda item: (item.created_at or 0, item.repair_id), reverse=True
        )

    def accept_repair(
        self, event_id: str, owner_sub: str, repair_id: str, expected_revision: int
    ) -> RepairRecord:
        head = self._get_event_head(event_id)
        repair = self.get_repair(event_id, repair_id)
        if head is None or head.owner_sub != owner_sub or repair is None:
            raise RepositoryNotFound("repair unavailable")
        if repair.decision != "PENDING":
            raise RepositoryConflict("repair is not pending")
        if (
            head.current_revision != expected_revision
            or repair.source_revision != expected_revision
        ):
            raise RepositoryRevisionConflict("repair revision is stale")
        base = self.get_plan(event_id, repair.base_plan_id or "")
        candidate = self.get_plan(event_id, repair.resulting_plan_id or "")
        if base is None or candidate is None or head.accepted_plan_id != base.plan_id:
            raise RepositoryRevisionConflict("repair base plan is stale")
        current_revision = self.get_owned_revision(event_id, owner_sub, expected_revision)
        if (
            current_revision is None
            or current_revision.problem != base.problem
            or base.source_revision != expected_revision
            or head.accepted_plan_version != base.version
            or candidate.version < base.version
        ):
            raise RepositoryRevisionConflict("repair base plan is stale")
        if candidate.source_revision != expected_revision or not _verified(
            candidate.problem, candidate.solution
        ):
            raise RepositoryConflict("repair candidate is not verified")
        now = self._now()
        pointer = self._put_snapshot(event_id, candidate.problem)
        revision = self._revision(
            event_id, expected_revision + 1, expected_revision, owner_sub, now, pointer
        )
        updated_head = replace(
            head,
            current_revision=expected_revision + 1,
            accepted_plan_id=candidate.plan_id,
            accepted_plan_version=candidate.version,
            updated_at=now,
        )
        updated_repair = replace(repair, decision="ACCEPTED", decision_at=now)
        repair_item = self._get_by_id(repair_id, "REPAIR")
        candidate_item = self._get_by_id(candidate.plan_id, "PLAN")
        if repair_item is None or candidate_item is None:
            raise RepositoryNotFound("repair unavailable")
        base_item = self._get_by_id(base.plan_id, "PLAN")
        if base_item is None:
            raise RepositoryNotFound("repair base plan unavailable")
        repair_item["decision"] = "ACCEPTED"
        repair_data = self._data(repair_item)
        repair_data["decision"] = "ACCEPTED"
        repair_data["decision_at"] = now
        repair_item["data"] = _json(repair_data)
        self._set_plan_accepted(candidate_item, True)
        self._set_plan_accepted(base_item, False)
        decision_id = f"REPAIR#{repair_id}#ACCEPTED"
        decision = self._item(
            self._event_pk(event_id),
            f"DECISION#{decision_id}",
            "DECISION",
            {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": candidate.plan_id,
                "actorSub": owner_sub,
                "decision": "ACCEPTED",
                "sourceRevision": expected_revision,
                "createdAt": now,
            },
        )
        self._transact(
            [
                self._put_action(
                    self._head_item(updated_head, pointer),
                    "#owner = :owner AND #revision = :revision AND #accepted = :base "
                    "AND #acceptedVersion = :baseVersion",
                    names={
                        "#owner": "ownerSub",
                        "#revision": "currentRevision",
                        "#accepted": "acceptedPlanId",
                        "#acceptedVersion": "acceptedPlanVersion",
                    },
                    values={
                        ":owner": owner_sub,
                        ":revision": expected_revision,
                        ":base": base.plan_id,
                        ":baseVersion": base.version,
                    },
                ),
                self._put_action(
                    repair_item,
                    "#event = :event AND #decision = :pending AND "
                    "#source = :revision AND #base = :base",
                    names={
                        "#event": "eventId",
                        "#decision": "decision",
                        "#source": "sourceRevision",
                        "#base": "basePlanId",
                    },
                    values={
                        ":event": event_id,
                        ":pending": "PENDING",
                        ":revision": expected_revision,
                        ":base": base.plan_id,
                    },
                ),
                self._put_action(
                    candidate_item,
                    "#event = :event AND #source = :revision AND #verified = :yes "
                    "AND #version = :candidateVersion",
                    names={
                        "#event": "eventId",
                        "#source": "sourceRevision",
                        "#verified": "verified",
                        "#version": "version",
                    },
                    values={
                        ":event": event_id,
                        ":revision": expected_revision,
                        ":yes": True,
                        ":candidateVersion": candidate.version,
                    },
                ),
                self._put_action(
                    base_item,
                    "#event = :event AND #source = :revision AND #accepted = :yes "
                    "AND #version = :baseVersion",
                    names={
                        "#event": "eventId",
                        "#source": "sourceRevision",
                        "#accepted": "accepted",
                        "#version": "version",
                    },
                    values={
                        ":event": event_id,
                        ":revision": expected_revision,
                        ":yes": True,
                        ":baseVersion": base.version,
                    },
                ),
                self._put_action(
                    self._revision_item(revision, pointer), "attribute_not_exists(PK)"
                ),
                self._put_action(decision, "attribute_not_exists(PK)"),
            ],
            revision_conflict=True,
        )
        return updated_repair

    def reject_repair(self, event_id: str, owner_sub: str, repair_id: str) -> RepairRecord:
        head = self._get_event_head(event_id)
        repair = self.get_repair(event_id, repair_id)
        item = self._get_by_id(repair_id, "REPAIR")
        if head is None or head.owner_sub != owner_sub or repair is None or item is None:
            raise RepositoryNotFound("repair unavailable")
        if repair.decision != "PENDING":
            raise RepositoryConflict("repair is not pending")
        updated = replace(repair, decision="REJECTED", decision_at=self._now())
        item["decision"] = "REJECTED"
        repair_data = self._data(item)
        repair_data["decision"] = "REJECTED"
        repair_data["decision_at"] = updated.decision_at
        item["data"] = _json(repair_data)
        decision_id = f"REPAIR#{repair_id}#REJECTED"
        decision = self._item(
            self._event_pk(event_id),
            f"DECISION#{decision_id}",
            "DECISION",
            {
                "decisionId": decision_id,
                "eventId": event_id,
                "planId": repair.resulting_plan_id or repair_id,
                "actorSub": owner_sub,
                "decision": "REJECTED",
                "sourceRevision": repair.source_revision,
                "createdAt": self._now(),
            },
        )
        self._transact(
            [
                self._condition_action(
                    self._event_pk(event_id),
                    "META",
                    "#owner = :owner",
                    {"#owner": "ownerSub"},
                    {":owner": owner_sub},
                ),
                self._put_action(
                    item,
                    "#event = :event AND #decision = :pending",
                    names={"#event": "eventId", "#decision": "decision"},
                    values={":event": event_id, ":pending": "PENDING"},
                ),
                self._put_action(decision, "attribute_not_exists(PK)"),
            ],
        )
        return updated

    def get_job(self, event_id: str, job_id: str) -> JobRecord | None:
        item = self._get_by_id(job_id, "JOB")
        if item is None or item.get("eventId") != event_id:
            return None
        return self._decode(item, JobRecord)

    def get_job_for_owner(self, owner_sub: str, event_id: str, job_id: str) -> JobRecord | None:
        job = self.get_job(event_id, job_id)
        if job is None or job.owner_sub != owner_sub:
            return None
        head = self._get_event_head(event_id)
        return job if head is not None and head.owner_sub == owner_sub else None

    def get_job_by_owner(self, owner_sub: str, job_id: str) -> JobRecord | None:
        item = self._get_by_id(job_id, "JOB")
        if item is None or item.get("ownerSub") != owner_sub:
            return None
        job = self._decode(item, JobRecord)
        head = self._get_event_head(job.event_id)
        return job if head is not None and head.owner_sub == owner_sub else None

    def get_job_result(self, event_id: str, job_id: str) -> dict[str, object] | None:
        job = self.get_job(event_id, job_id)
        if job is None or job.result_id is None:
            return None
        item = self._get(self._event_pk(event_id), f"RESULT#{job_id}")
        if item is None:
            raise RepositoryError("The published result record is unavailable.")
        return self._read_snapshot(self._pointer(item), event_id)

    def get_job_input(self, owner_sub: str, event_id: str, job_id: str) -> JobInputRecord | None:
        job = self.get_job_for_owner(owner_sub, event_id, job_id)
        if job is None:
            return None
        item = self._get(self._event_pk(event_id), f"INPUT#{job_id}")
        if item is None:
            return None
        raw = self._data(item)
        snapshot = self._read_snapshot(self._pointer(item), event_id)
        return JobInputRecord(
            input_id=_string(raw, "input_id"),
            job_id=job_id,
            event_id=event_id,
            owner_sub=owner_sub,
            operation=cast(wf.JobOperation, _string(raw, "operation")),
            source_revision=_int(raw, "source_revision"),
            base_plan_id=cast(str | None, raw.get("base_plan_id")),
            canonical_request=_string(snapshot, "canonicalRequest"),
            request_digest=_string(raw, "request_digest"),
        )

    def create_or_get_job(
        self,
        *,
        owner_sub: str,
        event_id: str,
        operation: wf.JobOperation,
        key: str,
        request_hash: str,
        expected_revision: int,
        source_revision: int,
        base_plan_id: str | None,
        canonical_request: str,
        request: dict[str, object],
    ) -> JobRecord:
        idem_sk = f"IDEMP#{operation}#{event_id}#{_digest(key)}"
        existing = self._get(f"ACTOR#{owner_sub}", idem_sk)
        if existing is not None:
            data = self._data(existing)
            if data.get("requestHash") != request_hash:
                raise RepositoryConflict("job idempotency key has another request")
            job = self.get_job(event_id, _string(data, "jobId"))
            if job is None:
                raise RepositoryError("The idempotent job is unavailable.")
            return job
        head = self._get_event_head(event_id)
        if head is None or head.owner_sub != owner_sub:
            raise RepositoryNotFound("event unavailable")
        if head.current_revision != expected_revision or source_revision != expected_revision:
            raise RepositoryRevisionConflict("event revision is stale")
        if operation == "repair" and (
            base_plan_id is None or head.accepted_plan_id != base_plan_id
        ):
            raise RepositoryRevisionConflict("accepted repair base is stale")
        now = self._now()
        job_id = uuid.uuid4().hex
        input_id = f"input_{job_id}"
        job = JobRecord(
            job_id=job_id,
            event_id=event_id,
            owner_sub=owner_sub,
            operation=operation,
            status="QUEUED",
            source_revision=source_revision,
            request_hash=request_hash,
            created_at=now,
            input_id=input_id,
            execution_deadline_at=execution_deadline_for_job(now),
            base_plan_id=base_plan_id,
        )
        outbox = new_dispatch_outbox(job, now=now)
        input_record = JobInputRecord(
            input_id,
            job_id,
            event_id,
            owner_sub,
            operation,
            source_revision,
            base_plan_id,
            canonical_request,
            request_hash,
        )
        input_pointer = self._put_snapshot(event_id, {"canonicalRequest": canonical_request})
        input_item = self._record_item(
            self._event_pk(event_id),
            f"INPUT#{job_id}",
            "INPUT",
            replace(input_record, canonical_request=""),
            jobId=job_id,
            ownerSub=owner_sub,
            snapshot=asdict(input_pointer),
        )
        idem_item = self._item(
            f"ACTOR#{owner_sub}",
            idem_sk,
            "IDEMPOTENCY",
            {
                "requestHash": request_hash,
                "jobId": job_id,
                "eventId": event_id,
                "operation": operation,
                "expiresAt": now + 86400 * 30,
            },
        )
        try:
            event_condition = "#owner = :owner AND #revision = :revision"
            event_names = {"#owner": "ownerSub", "#revision": "currentRevision"}
            event_values: dict[str, object] = {
                ":owner": owner_sub,
                ":revision": expected_revision,
            }
            if operation == "repair":
                event_condition += " AND #accepted = :base"
                event_names["#accepted"] = "acceptedPlanId"
                event_values[":base"] = base_plan_id
            self._transact(
                [
                    self._condition_action(
                        self._event_pk(event_id),
                        "META",
                        event_condition,
                        event_names,
                        event_values,
                    ),
                    self._put_action(idem_item, "attribute_not_exists(PK)"),
                    self._put_action(self._job_item(job), "attribute_not_exists(PK)"),
                    self._put_action(
                        self._id_item(
                            job.job_id,
                            "JOB",
                            event_id,
                            self._event_pk(event_id),
                            f"JOB#{job.created_at:012d}#{job.job_id}",
                        ),
                        "attribute_not_exists(PK)",
                    ),
                    self._put_action(input_item, "attribute_not_exists(PK)"),
                    self._put_action(self._outbox_item(outbox), "attribute_not_exists(PK)"),
                ],
                revision_conflict=True,
            )
        except RepositoryConflict:
            raced = self._get(f"ACTOR#{owner_sub}", idem_sk)
            if raced is None:
                raise
            data = self._data(raced)
            if data.get("requestHash") != request_hash:
                raise RepositoryConflict("job idempotency key has another request") from None
            saved = self.get_job(event_id, _string(data, "jobId"))
            if saved is None:
                raise RepositoryError("The idempotent job is unavailable.") from None
            return saved
        del request
        return job

    # ---- workflow repository -------------------------------------------------

    def get_job_for_execution(self, job_id: str) -> JobRecord | None:
        item = self._get_by_id(job_id, "JOB")
        if item is None:
            return None
        job = self._decode(item, JobRecord)
        head = self._get_event_head(job.event_id)
        return job if head is not None and head.owner_sub == job.owner_sub else None

    def get_dispatch_outbox(self, job_id: str, generation: int) -> DispatchOutboxRecord | None:
        job = self.get_job_for_execution(job_id)
        if job is None:
            return None
        item = self._get(self._event_pk(job.event_id), self._outbox_sk(job_id, generation))
        if item is None:
            return None
        outbox = self._decode(item, DispatchOutboxRecord)
        return outbox if outbox.job_id == job_id and outbox.event_id == job.event_id else None

    def list_dispatch_candidates(
        self, now: int, limit: int
    ) -> list[tuple[JobRecord, DispatchOutboxRecord]]:
        self._validate_scan(now, limit)
        candidates: dict[tuple[str, int], tuple[JobRecord, DispatchOutboxRecord]] = {}
        for shard in range(self._dispatch_shards):
            items = self._query(
                "GSI2",
                "#gpk = :pk AND #gsk <= :now",
                {"#gpk": "GSI2PK", "#gsk": "GSI2SK"},
                {":pk": f"OUTBOX#{shard:02d}", ":now": f"{now:010d}~\uffff"},
                per_query_limit=limit,
            )
            for item in items:
                outbox = self._decode(item, DispatchOutboxRecord)
                job = self.get_job_for_execution(outbox.job_id)
                if job is not None:
                    candidates[(job.job_id, outbox.generation)] = (job, outbox)
        return sorted(candidates.values(), key=lambda pair: (pair[1].available_at, pair[0].job_id))[
            :limit
        ]

    def list_expired_deadline_jobs(self, now: int, limit: int) -> list[JobRecord]:
        self._validate_scan(now, limit)
        jobs: dict[str, JobRecord] = {}
        for shard in range(self._deadline_shards):
            for item in self._query(
                "GSI3",
                "#gpk = :pk AND #gsk <= :now",
                {"#gpk": "GSI3PK", "#gsk": "GSI3SK"},
                {":pk": f"JOB-DEADLINE#{shard:02d}", ":now": f"{now:010d}~\uffff"},
                per_query_limit=limit,
            ):
                job = self._decode(item, JobRecord)
                if job.status not in wf.TERMINAL_JOB_STATES:
                    jobs[job.job_id] = job
        return sorted(jobs.values(), key=lambda job: (job.execution_deadline_at, job.job_id))[
            :limit
        ]

    def list_expired_worker_jobs(self, now: int, limit: int) -> list[JobRecord]:
        self._validate_scan(now, limit)
        jobs: dict[str, JobRecord] = {}
        for shard in range(self._worker_lease_shards):
            for item in self._query(
                "GSI5",
                "#gpk = :pk AND #gsk <= :now",
                {"#gpk": "GSI5PK", "#gsk": "GSI5SK"},
                {":pk": f"WORKER-LEASE#{shard:02d}", ":now": f"{now:010d}~\uffff"},
                per_query_limit=limit,
            ):
                job = self._decode(item, JobRecord)
                if (
                    job.status == "RUNNING"
                    and job.lease_expires_at is not None
                    and job.lease_expires_at <= now
                ):
                    jobs[job.job_id] = job
        return sorted(jobs.values(), key=lambda job: (job.lease_expires_at or 0, job.job_id))[
            :limit
        ]

    def claim_dispatch(
        self, request: LeaseClaimRequest, now: int, lease_seconds: int
    ) -> DispatchClaim:
        job, outbox = self._owned_pair(request.job_id, request.generation)
        if request.owner_sub != job.owner_sub or request.event_id != job.event_id:
            raise WorkflowConflict("The job is unavailable.")
        claim_item = self._claim_item_key(request)
        existing = self._get(claim_item[0], claim_item[1])
        if existing is not None:
            grant = self._existing_grant(
                existing,
                request,
                outbox.lease_token,
                job.dispatcher_epoch,
                outbox.lease_expires_at,
                now,
            )
        else:
            grant = LeaseClaimGrant(request, secrets.token_urlsafe(32), job.dispatcher_epoch + 1)
        result = wf.claim_dispatch(job, outbox, grant=grant, now=now, lease_seconds=lease_seconds)
        if existing is not None and result.job == job and result.outbox == outbox:
            return result
        if outbox.status == "PENDING":
            outbox_condition = "#state = :pending AND #available <= :now"
            outbox_names = {"#state": "status", "#available": "availableAt"}
            outbox_values: dict[str, object] = {":pending": "PENDING", ":now": now}
        else:
            outbox_condition = "#state = :claimed AND #epoch = :oldEpoch AND #expires <= :now"
            outbox_names = {
                "#state": "status",
                "#epoch": "leaseEpoch",
                "#expires": "leaseExpiresAt",
            }
            outbox_values = {
                ":claimed": "CLAIMED",
                ":oldEpoch": outbox.lease_epoch,
                ":now": now,
            }
        actions = [
            self._put_action(
                self._job_item(result.job),
                "#epoch = :oldEpoch AND #status = :oldStatus "
                "AND #generation = :generation AND #deadline > :now",
                names={
                    "#epoch": "dispatcherEpoch",
                    "#status": "status",
                    "#generation": "dispatchGeneration",
                    "#deadline": "executionDeadlineAt",
                },
                values={
                    ":oldEpoch": job.dispatcher_epoch,
                    ":oldStatus": job.status,
                    ":generation": request.generation,
                    ":now": now,
                },
            ),
            self._put_action(
                self._outbox_item(result.outbox),
                outbox_condition,
                names=outbox_names,
                values=outbox_values,
            ),
        ]
        if existing is None:
            actions.append(
                self._put_action(self._claim_item(request, grant), "attribute_not_exists(PK)")
            )
        self._transact(actions)
        return result

    def confirm_dispatch(
        self, job_id: str, generation: int, lease_token: str, lease_epoch: int, now: int
    ) -> DispatchOutboxRecord:
        _job, outbox = self._owned_pair(job_id, generation)
        updated = wf.confirm_dispatch(
            outbox, lease_token=lease_token, lease_epoch=lease_epoch, now=now
        )
        if updated == outbox:
            return updated
        condition, names, values = self._dispatcher_condition(lease_token, lease_epoch, now)
        self._transact(
            [self._put_action(self._outbox_item(updated), condition, names=names, values=values)]
        )
        return updated

    def record_dispatch_failure(
        self,
        job_id: str,
        generation: int,
        lease_token: str,
        lease_epoch: int,
        now: int,
        error_code: str,
        retryable: bool,
        retry_policy: RetryPolicy,
    ) -> DispatchFailure:
        job, outbox = self._owned_pair(job_id, generation)
        result = wf.record_dispatch_failure(
            job,
            outbox,
            lease_token=lease_token,
            lease_epoch=lease_epoch,
            now=now,
            error_code=error_code,
            retryable=retryable,
            max_attempts=retry_policy.max_attempts,
            base_delay_seconds=retry_policy.base_delay_seconds,
            max_delay_seconds=retry_policy.max_delay_seconds,
        )
        names = {
            "#status": "status",
            "#generation": "dispatchGeneration",
            "#epoch": "dispatcherEpoch",
        }
        values: dict[str, object] = {
            ":status": job.status,
            ":generation": generation,
            ":epoch": lease_epoch,
        }
        condition, outbox_names, outbox_values = self._dispatcher_condition(
            lease_token, lease_epoch, now
        )
        actions = [
            self._put_action(
                self._job_item(result.job),
                "#status = :status AND #generation = :generation AND #epoch = :epoch",
                names=names,
                values=values,
            ),
            self._put_action(
                self._outbox_item(result.outbox),
                condition,
                names=outbox_names,
                values=outbox_values,
            ),
        ]
        self._transact(actions)
        return result

    def reconcile_dispatch(
        self,
        job_id: str,
        generation: int,
        lease_token: str,
        lease_epoch: int,
        now: int,
        observation: ExecutionObservation,
        retry_policy: RetryPolicy | None = None,
    ) -> DispatchReconciliation:
        job, outbox = self._owned_pair(job_id, generation)
        result = wf.reconcile_dispatch(
            job,
            outbox,
            lease_token=lease_token,
            lease_epoch=lease_epoch,
            now=now,
            observation=observation,
            retry_policy=retry_policy,
        )
        condition, names, values = self._dispatcher_condition(lease_token, lease_epoch, now)
        self._write_dispatch_pair(job, outbox, result.job, result.outbox, condition, names, values)
        return result

    def record_workflow_execution_failure(
        self,
        job_id: str,
        generation: int,
        observation: ExecutionObservation,
        now: int,
        dispatcher_lease_token: str | None = None,
        dispatcher_lease_epoch: int | None = None,
    ) -> DispatchReconciliation:
        job, outbox = self._owned_pair(job_id, generation)
        result = wf.record_workflow_execution_failure(
            job,
            outbox,
            observation=observation,
            now=now,
            dispatcher_lease_token=dispatcher_lease_token,
            dispatcher_lease_epoch=dispatcher_lease_epoch,
        )
        if result.job == job and result.outbox == outbox:
            return result
        if dispatcher_lease_token is not None and dispatcher_lease_epoch is not None:
            condition, names, values = self._dispatcher_condition(
                dispatcher_lease_token, dispatcher_lease_epoch, now
            )
        else:
            condition, names, values = self._confirmed_condition(outbox)
        self._write_dispatch_pair(job, outbox, result.job, result.outbox, condition, names, values)
        return result

    def claim_worker(self, request: LeaseClaimRequest, now: int, lease_seconds: int) -> JobRecord:
        job, outbox = self._owned_pair(request.job_id, request.generation)
        if request.owner_sub != job.owner_sub or request.event_id != job.event_id:
            raise WorkflowConflict("The job is unavailable.")
        if outbox.status != "CONFIRMED":
            raise WorkflowConflict("The workflow dispatch has not been confirmed.")
        key = self._claim_item_key(request)
        existing = self._get(*key)
        if existing is not None:
            grant = self._existing_grant(
                existing, request, job.worker_token, job.worker_epoch, job.lease_expires_at, now
            )
        else:
            grant = LeaseClaimGrant(request, secrets.token_urlsafe(32), job.worker_epoch + 1)
        updated = wf.claim_worker(job, grant=grant, now=now, lease_seconds=lease_seconds)
        if existing is not None and updated == job:
            return updated
        actions = [
            self._condition_action(
                self._event_pk(job.event_id),
                self._outbox_sk(job.job_id, request.generation),
                "#status = :confirmed AND #generation = :generation",
                {"#status": "status", "#generation": "generation"},
                {":confirmed": "CONFIRMED", ":generation": request.generation},
            ),
            self._put_action(
                self._job_item(updated),
                "#status = :status AND #epoch = :epoch "
                "AND #generation = :generation AND #deadline > :now",
                names={
                    "#status": "status",
                    "#epoch": "workerEpoch",
                    "#generation": "dispatchGeneration",
                    "#deadline": "executionDeadlineAt",
                },
                values={
                    ":status": job.status,
                    ":epoch": job.worker_epoch,
                    ":generation": request.generation,
                    ":now": now,
                },
            ),
        ]
        if existing is None:
            actions.append(
                self._put_action(self._claim_item(request, grant), "attribute_not_exists(PK)")
            )
        self._transact(actions)
        return updated

    def heartbeat_worker(
        self, job_id: str, worker_token: str, worker_epoch: int, now: int, lease_until: int
    ) -> JobRecord:
        job = self.get_job_for_execution(job_id)
        if job is None:
            raise WorkflowConflict("The job is unavailable.")
        updated = wf.heartbeat_worker(
            job,
            worker_token=worker_token,
            worker_epoch=worker_epoch,
            now=now,
            lease_until=lease_until,
        )
        action = self._put_action(
            self._job_item(updated),
            "#status = :running AND #token = :token AND #epoch = :epoch "
            "AND #generation = :generation AND #lease > :now AND #deadline > :now "
            "AND attribute_not_exists(executionFailureState) "
            "AND attribute_not_exists(executionFailureName) "
            "AND attribute_not_exists(executionFailureGeneration)",
            names={
                "#status": "status",
                "#token": "workerToken",
                "#epoch": "workerEpoch",
                "#generation": "dispatchGeneration",
                "#lease": "leaseExpiresAt",
                "#deadline": "executionDeadlineAt",
            },
            values={
                ":running": "RUNNING",
                ":token": worker_token,
                ":epoch": worker_epoch,
                ":generation": job.dispatch_generation,
                ":now": now,
            },
        )
        self._transact([action])
        return updated

    def record_verification(self, record: VerificationRecord) -> VerificationRecord:
        job = self.get_job_for_execution(record.job_id)
        if job is None or job.source_revision != record.source_revision:
            raise WorkflowConflict("The verification job is unavailable.")
        item = self._record_item(
            self._event_pk(job.event_id),
            f"VERIFY#{record.verification_id}",
            "VERIFY",
            record,
            jobId=job.job_id,
            sourceRevision=record.source_revision,
            candidateResultDigest=record.candidate_result_digest,
            outcome=record.outcome,
        )
        self._transact([self._put_action(item, "attribute_not_exists(PK)")])
        return record

    def publish_result(
        self,
        job_id: str,
        worker_token: str,
        worker_epoch: int,
        outcome: wf.JobOutcome,
        result_id: str,
        result: dict[str, object],
        result_digest: str,
        verification_id: str | None,
        now: int,
    ) -> JobRecord:
        job, outbox = self._owned_pair(job_id)
        if wf.digest_result(result) != result_digest.lower():
            raise WorkflowConflict("The canonical result digest does not match.")
        verification: VerificationRecord | None = None
        if verification_id is not None:
            verify_item = self._get(self._event_pk(job.event_id), f"VERIFY#{verification_id}")
            if verify_item is None:
                raise WorkflowConflict("A persisted result verification is required.")
            verification = self._decode(verify_item, VerificationRecord)
        head_item = self._get(self._event_pk(job.event_id), "META")
        if head_item is None:
            raise WorkflowConflict("The event is unavailable.")
        head = self._decode(head_item, EventHeadRecord)
        updated = wf.publish_result(
            job,
            worker_token=worker_token,
            worker_epoch=worker_epoch,
            outcome=outcome,
            result_id=result_id,
            result=result,
            result_digest=result_digest,
            now=now,
            current_revision=head.current_revision,
            current_accepted_plan_id=head.accepted_plan_id,
            verification_record=verification,
        )
        if job.status in wf.TERMINAL_JOB_STATES:
            return updated
        result_pointer = self._put_snapshot(job.event_id, {"outcome": outcome, "result": result})
        result_item = self._item(
            self._event_pk(job.event_id),
            f"RESULT#{job_id}",
            "RESULT",
            {"outcome": outcome},
            snapshot=asdict(result_pointer),
            jobId=job_id,
            resultId=result_id,
            resultDigest=result_digest.lower(),
        )
        head_condition = "#owner = :owner AND #revision = :revision"
        head_names = {"#owner": "ownerSub", "#revision": "currentRevision"}
        head_values: dict[str, object] = {
            ":owner": job.owner_sub,
            ":revision": job.source_revision,
        }
        if job.operation == "repair":
            if job.base_plan_id is None:
                raise WorkflowConflict("The repair base plan is unavailable.")
            head_condition += " AND #accepted = :base"
            head_names["#accepted"] = "acceptedPlanId"
            head_values[":base"] = job.base_plan_id
        actions: list[dict[str, object]] = [
            self._condition_action(
                self._event_pk(job.event_id),
                "META",
                head_condition,
                head_names,
                head_values,
            ),
        ]
        if verification_id is not None:
            actions.append(
                self._condition_action(
                    self._event_pk(job.event_id),
                    f"VERIFY#{verification_id}",
                    "#job = :job AND #revision = :revision "
                    "AND #digest = :digest AND #outcome = :pass",
                    {
                        "#job": "jobId",
                        "#revision": "sourceRevision",
                        "#digest": "candidateResultDigest",
                        "#outcome": "outcome",
                    },
                    {
                        ":job": job_id,
                        ":revision": job.source_revision,
                        ":digest": result_digest.lower(),
                        ":pass": "PASS",
                    },
                )
            )
        actions.append(self._put_action(result_item, "attribute_not_exists(PK)"))
        plan: PlanRecord | None = None
        if updated.status == "SUCCEEDED":
            raw_solution = result.get("solution") if job.operation == "repair" else result
            if not isinstance(raw_solution, dict):
                raise WorkflowConflict("The successful result snapshot is malformed.")
            if job.operation == "repair":
                raw_problem = result.get("problem")
                if not isinstance(raw_problem, dict):
                    raise WorkflowConflict("The repair candidate snapshot is malformed.")
            else:
                revision = self.get_owned_revision(job.event_id, job.owner_sub, job.source_revision)
                if revision is None or revision.problem is None:
                    raise WorkflowConflict("The job source revision is unavailable.")
                raw_problem = revision.problem
            solver_status = raw_solution.get("status")
            if solver_status not in {"optimal", "feasible"} or not _verified(
                raw_problem, raw_solution
            ):
                raise WorkflowConflict("The successful result failed independent verification.")
            version_item = self._get(self._event_pk(job.event_id), "PLANVERSION")
            previous_version = (
                0 if version_item is None else _int(self._data(version_item), "version")
            )
            version = previous_version + 1
            created_at = now
            plan = PlanRecord(
                plan_id=result_id,
                event_id=job.event_id,
                version=version,
                status=cast(str, solver_status),
                accepted=False,
                problem=raw_problem,
                solution=raw_solution,
                source_revision=job.source_revision,
                created_at=created_at,
            )
            plan_pointer = self._put_snapshot(
                job.event_id, {"problem": raw_problem, "solution": raw_solution}
            )
            plan_item = self._record_item(
                self._event_pk(job.event_id),
                self._plan_sk(created_at, result_id),
                "PLAN",
                replace(plan, problem={}, solution={}),
                planId=result_id,
                eventId=job.event_id,
                version=version,
                sourceRevision=job.source_revision,
                accepted=False,
                verified=True,
                snapshot=asdict(plan_pointer),
                GSI4PK=f"ID#{result_id}",
                GSI4SK="PLAN#ROOT",
            )
            version_record = self._item(
                self._event_pk(job.event_id),
                "PLANVERSION",
                "PLAN_VERSION",
                {"version": version},
            )
            version_condition = (
                "attribute_not_exists(PK)" if version_item is None else "#version = :prior"
            )
            version_action = self._put_action(
                version_record,
                version_condition,
                names={"#version": "version"} if version_item is not None else None,
                values={":prior": previous_version} if version_item is not None else None,
            )
            actions.extend(
                [
                    self._put_action(plan_item, "attribute_not_exists(PK)"),
                    self._put_action(
                        self._id_item(
                            result_id,
                            "PLAN",
                            job.event_id,
                            plan_item["PK"],
                            plan_item["SK"],
                        ),
                        "attribute_not_exists(PK)",
                    ),
                    version_action,
                ]
            )
            if job.operation == "repair":
                repair_id = f"repair_{job.job_id}"
                repair = RepairRecord(
                    repair_id,
                    job.event_id,
                    job.base_plan_id,
                    result_id,
                    job.source_revision,
                    "PENDING",
                    job.job_id,
                    created_at,
                    None,
                    result,
                )
                repair_pointer = self._put_snapshot(job.event_id, {"result": result})
                repair_item = self._record_item(
                    self._event_pk(job.event_id),
                    self._repair_sk(created_at, repair_id),
                    "REPAIR",
                    replace(repair, result=None),
                    repairId=repair_id,
                    eventId=job.event_id,
                    decision="PENDING",
                    sourceRevision=job.source_revision,
                    basePlanId=job.base_plan_id,
                    resultingPlanId=result_id,
                    snapshot=asdict(repair_pointer),
                    GSI4PK=f"ID#{repair_id}",
                    GSI4SK="REPAIR#ROOT",
                )
                actions.extend(
                    [
                        self._put_action(repair_item, "attribute_not_exists(PK)"),
                        self._put_action(
                            self._id_item(
                                repair_id,
                                "REPAIR",
                                job.event_id,
                                repair_item["PK"],
                                repair_item["SK"],
                            ),
                            "attribute_not_exists(PK)",
                        ),
                    ]
                )
        actions.append(
            self._put_action(
                self._job_item(updated),
                "#status = :running AND #token = :token AND #epoch = :epoch "
                "AND #generation = :generation AND #lease > :now AND #deadline > :now",
                names={
                    "#status": "status",
                    "#token": "workerToken",
                    "#epoch": "workerEpoch",
                    "#generation": "dispatchGeneration",
                    "#lease": "leaseExpiresAt",
                    "#deadline": "executionDeadlineAt",
                },
                values={
                    ":running": "RUNNING",
                    ":token": worker_token,
                    ":epoch": worker_epoch,
                    ":generation": job.dispatch_generation,
                    ":now": now,
                },
            )
        )
        self._transact(actions, revision_conflict=True)
        return updated

    def fail_worker(
        self,
        job_id: str,
        worker_token: str,
        worker_epoch: int,
        now: int,
        error_code: str,
        retryable: bool,
        retry_policy: RetryPolicy,
    ) -> JobRecord:
        job, outbox = self._owned_pair(job_id)
        updated = wf.fail_worker(
            job,
            worker_token=worker_token,
            worker_epoch=worker_epoch,
            now=now,
            error_code=error_code,
            retryable=retryable,
            max_attempts=retry_policy.max_attempts,
            base_delay_seconds=retry_policy.base_delay_seconds,
            max_delay_seconds=retry_policy.max_delay_seconds,
        )
        actions = [
            self._put_action(
                self._job_item(updated),
                "#status = :running AND #token = :token AND #epoch = :epoch "
                "AND #generation = :generation AND #lease > :now AND #deadline > :now",
                names={
                    "#status": "status",
                    "#token": "workerToken",
                    "#epoch": "workerEpoch",
                    "#generation": "dispatchGeneration",
                    "#lease": "leaseExpiresAt",
                    "#deadline": "executionDeadlineAt",
                },
                values={
                    ":running": "RUNNING",
                    ":token": worker_token,
                    ":epoch": worker_epoch,
                    ":generation": job.dispatch_generation,
                    ":lease": now,
                    ":now": now,
                },
            )
        ]
        if updated.dispatch_generation != job.dispatch_generation:
            actions.append(
                self._put_action(
                    self._outbox_item(
                        replace(
                            outbox,
                            status="DEAD",
                            lease_token=None,
                            lease_expires_at=None,
                            last_error_code=error_code,
                        )
                    ),
                    "#state = :state",
                    names={"#state": "status"},
                    values={":state": outbox.status},
                )
            )
            actions.append(
                self._put_action(
                    self._outbox_item(new_dispatch_outbox(updated, now=now)),
                    "attribute_not_exists(PK)",
                )
            )
        elif updated.status == "FAILED" and outbox.status != "CONFIRMED":
            actions.append(
                self._put_action(
                    self._outbox_item(
                        replace(
                            outbox,
                            status="DEAD",
                            lease_token=None,
                            lease_expires_at=None,
                            last_error_code=error_code,
                        )
                    ),
                    "#state = :state",
                    names={"#state": "status"},
                    values={":state": outbox.status},
                )
            )
        self._transact(actions)
        return updated

    def cancel_job(self, job_id: str, owner_sub: str, now: int) -> JobOutboxTransition:
        job, outbox = self._owned_pair(job_id)
        if job.owner_sub != owner_sub:
            raise WorkflowConflict("The job is unavailable.")
        if now >= job.execution_deadline_at:
            transition = wf.recover_job_deadline(job, outbox, now=now)
        else:
            transition = wf.cancel_job(job, outbox)
        self._transact(
            [
                self._condition_action(
                    self._event_pk(job.event_id),
                    "META",
                    "#owner = :owner",
                    {"#owner": "ownerSub"},
                    {":owner": owner_sub},
                ),
                self._put_action(
                    self._job_item(transition.job),
                    "#owner = :owner AND #status = :queued",
                    names={"#owner": "ownerSub", "#status": "status"},
                    values={":owner": owner_sub, ":queued": "QUEUED"},
                ),
                self._put_action(
                    self._outbox_item(transition.outbox),
                    "#state = :pending",
                    names={"#state": "status"},
                    values={":pending": "PENDING"},
                ),
            ]
        )
        return transition

    def recover_job_deadline(self, job_id: str, now: int) -> JobOutboxTransition:
        job, outbox = self._owned_pair(job_id)
        transition = wf.recover_job_deadline(job, outbox, now=now)
        if job.status in wf.TERMINAL_JOB_STATES:
            return transition
        job_condition = (
            "#deadline <= :now AND #status = :oldStatus "
            "AND #dispatcherEpoch = :dispatcherEpoch "
            "AND #generation = :generation AND #workerEpoch = :workerEpoch"
        )
        job_names = {
            "#deadline": "executionDeadlineAt",
            "#status": "status",
            "#generation": "dispatchGeneration",
            "#workerEpoch": "workerEpoch",
            "#dispatcherEpoch": "dispatcherEpoch",
        }
        job_values: dict[str, object] = {
            ":now": now,
            ":oldStatus": job.status,
            ":generation": job.dispatch_generation,
            ":workerEpoch": job.worker_epoch,
            ":dispatcherEpoch": job.dispatcher_epoch,
        }
        if job.worker_token is None:
            job_condition += " AND attribute_not_exists(workerToken)"
        else:
            job_condition += " AND #workerToken = :workerToken"
            job_names["#workerToken"] = "workerToken"
            job_values[":workerToken"] = job.worker_token
        if job.lease_expires_at is None:
            job_condition += " AND attribute_not_exists(leaseExpiresAt)"
        else:
            job_condition += " AND #workerLease = :workerLease"
            job_names["#workerLease"] = "leaseExpiresAt"
            job_values[":workerLease"] = job.lease_expires_at
        self._write_dispatch_pair(
            job,
            outbox,
            transition.job,
            transition.outbox,
            "#status = :oldStatus AND #generation = :generation",
            {"#status": "status", "#generation": "generation"},
            {":oldStatus": outbox.status, ":generation": outbox.generation},
            job_condition=job_condition,
            job_names=job_names,
            job_values=job_values,
        )
        return transition

    def recover_expired_worker(
        self, job_id: str, worker_token: str, worker_epoch: int, now: int, retry_policy: RetryPolicy
    ) -> JobRecord:
        job, outbox = self._owned_pair(job_id)
        updated = wf.recover_expired_worker(
            job,
            worker_token=worker_token,
            worker_epoch=worker_epoch,
            now=now,
            max_attempts=retry_policy.max_attempts,
            base_delay_seconds=retry_policy.base_delay_seconds,
            max_delay_seconds=retry_policy.max_delay_seconds,
        )
        if updated == job:
            return updated
        actions = [
            self._put_action(
                self._job_item(updated),
                "#status = :running AND #token = :token AND #epoch = :epoch "
                "AND #generation = :generation AND #dispatcherEpoch = :dispatcherEpoch "
                "AND (#lease <= :now OR #deadline <= :now)",
                names={
                    "#status": "status",
                    "#token": "workerToken",
                    "#epoch": "workerEpoch",
                    "#generation": "dispatchGeneration",
                    "#dispatcherEpoch": "dispatcherEpoch",
                    "#lease": "leaseExpiresAt",
                    "#deadline": "executionDeadlineAt",
                },
                values={
                    ":running": "RUNNING",
                    ":token": worker_token,
                    ":epoch": worker_epoch,
                    ":generation": job.dispatch_generation,
                    ":dispatcherEpoch": job.dispatcher_epoch,
                    ":now": now,
                },
            )
        ]
        if updated.dispatch_generation != job.dispatch_generation:
            actions.extend(
                [
                    self._put_action(
                        self._outbox_item(
                            replace(
                                outbox,
                                status="DEAD",
                                lease_token=None,
                                lease_expires_at=None,
                                last_error_code=updated.error_code,
                            )
                        ),
                        "#state = :oldState",
                        names={"#state": "status"},
                        values={":oldState": outbox.status},
                    ),
                    self._put_action(
                        self._outbox_item(new_dispatch_outbox(updated, now=now)),
                        "attribute_not_exists(PK)",
                    ),
                ]
            )
        elif updated.status == "FAILED" and outbox.status != "CONFIRMED":
            actions.append(
                self._put_action(
                    self._outbox_item(
                        replace(
                            outbox,
                            status="DEAD",
                            lease_token=None,
                            lease_expires_at=None,
                            last_error_code=updated.error_code,
                        )
                    ),
                    "#state = :oldState",
                    names={"#state": "status"},
                    values={":oldState": outbox.status},
                )
            )
        self._transact(actions)
        return updated

    # ---- record helpers -------------------------------------------------------

    @staticmethod
    def _event_pk(event_id: str) -> str:
        return f"EVENT#{event_id}"

    @staticmethod
    def _revision_sk(revision: int) -> str:
        return f"REV#{revision:012d}"

    @staticmethod
    def _plan_sk(created_at: int, plan_id: str) -> str:
        return f"PLAN#{created_at:012d}#{plan_id}"

    @staticmethod
    def _repair_sk(created_at: int, repair_id: str) -> str:
        return f"REPAIR#{created_at:012d}#{repair_id}"

    @staticmethod
    def _outbox_sk(job_id: str, generation: int) -> str:
        return f"OUTBOX#{job_id}#{generation:04d}"

    def _item(
        self, pk: str, sk: str, entity: str, data: object, **attributes: object
    ) -> dict[str, object]:
        stored_data = asdict(cast(Any, data)) if is_dataclass(data) else data
        item: dict[str, object] = {
            "PK": pk,
            "SK": sk,
            "entity": entity,
            "data": _json(stored_data),
        }
        item.update(attributes)
        return item

    def _record_item(
        self, pk: str, sk: str, entity: str, record: object, **attributes: object
    ) -> dict[str, object]:
        item = self._item(pk, sk, entity, record, **attributes)
        return item

    @staticmethod
    def _set_plan_accepted(item: dict[str, object], accepted: bool) -> None:
        item["accepted"] = accepted
        data = DynamoDBRepository._data(item)
        data["accepted"] = accepted
        item["data"] = _json(data)

    def _head_item(self, head: EventHeadRecord, pointer: SnapshotPointer) -> dict[str, object]:
        shard = _shard(head.event_id, self._deadline_shards)
        return self._item(
            self._event_pk(head.event_id),
            "META",
            "EVENT_HEAD",
            head,
            eventId=head.event_id,
            ownerSub=head.owner_sub,
            name=head.name,
            eventDate=head.event_date,
            currentRevision=head.current_revision,
            acceptedPlanId=head.accepted_plan_id,
            acceptedPlanVersion=head.accepted_plan_version,
            createdAt=head.created_at,
            updatedAt=head.updated_at,
            snapshot=asdict(pointer),
            GSI1PK=f"OWNER#{head.owner_sub}",
            GSI1SK=f"EVENT#{head.event_id}",
            _deadlineShard=shard,
        )

    def _revision(
        self,
        event_id: str,
        revision: int,
        parent: int | None,
        owner: str,
        now: int,
        pointer: SnapshotPointer,
    ) -> EventRevisionRecord:
        return EventRevisionRecord(
            event_id, revision, parent, owner, now, None, pointer.key, pointer.sha256
        )

    def _revision_item(
        self, revision: EventRevisionRecord, pointer: SnapshotPointer
    ) -> dict[str, object]:
        return self._item(
            self._event_pk(revision.event_id),
            self._revision_sk(revision.revision),
            "EVENT_REVISION",
            revision,
            eventId=revision.event_id,
            revision=revision.revision,
            ownerSub=revision.created_by,
            snapshot=asdict(pointer),
            sha256=revision.sha256,
        )

    def _job_item(self, job: JobRecord) -> dict[str, object]:
        item = self._record_item(
            self._event_pk(job.event_id),
            f"JOB#{job.created_at:012d}#{job.job_id}",
            "JOB",
            job,
            jobId=job.job_id,
            eventId=job.event_id,
            ownerSub=job.owner_sub,
            status=job.status,
            operation=job.operation,
            sourceRevision=job.source_revision,
            createdAt=job.created_at,
            executionDeadlineAt=job.execution_deadline_at,
            dispatchGeneration=job.dispatch_generation,
            dispatcherEpoch=job.dispatcher_epoch,
            workerEpoch=job.worker_epoch,
            workerToken=job.worker_token,
            workerClaimRequestId=job.worker_claim_request_id,
            leaseExpiresAt=job.lease_expires_at,
            executionFailureState=job.execution_failure_state,
            executionFailureName=job.execution_failure_name,
            executionFailureGeneration=job.execution_failure_generation,
            GSI4PK=f"ID#{job.job_id}",
            GSI4SK="JOB#ROOT",
        )
        item["GSI3PK"] = (
            f"JOB-DEADLINE#{_shard(job.job_id, self._deadline_shards):02d}"
            if job.status not in wf.TERMINAL_JOB_STATES
            else None
        )
        item["GSI3SK"] = (
            f"{job.execution_deadline_at:010d}~{job.job_id}"
            if job.status not in wf.TERMINAL_JOB_STATES
            else None
        )
        active_lease = job.status == "RUNNING" and job.lease_expires_at is not None
        item["GSI5PK"] = (
            f"WORKER-LEASE#{_shard(job.job_id, self._worker_lease_shards):02d}"
            if active_lease
            else None
        )
        item["GSI5SK"] = (
            f"{(job.lease_expires_at or 0):010d}~{job.job_id}" if active_lease else None
        )
        return item

    def _outbox_item(self, outbox: DispatchOutboxRecord) -> dict[str, object]:
        item = self._record_item(
            self._event_pk(outbox.event_id),
            self._outbox_sk(outbox.job_id, outbox.generation),
            "OUTBOX",
            outbox,
            jobId=outbox.job_id,
            eventId=outbox.event_id,
            generation=outbox.generation,
            status=outbox.status,
            availableAt=outbox.available_at,
            leaseToken=outbox.lease_token,
            leaseEpoch=outbox.lease_epoch,
            leaseExpiresAt=outbox.lease_expires_at,
            executionName=outbox.execution_name,
            confirmedByToken=outbox.confirmed_by_token,
            confirmedByEpoch=outbox.confirmed_by_epoch,
            confirmedByRequestId=outbox.confirmed_by_request_id,
        )
        if outbox.status in {"PENDING", "CLAIMED"}:
            item["GSI2PK"] = f"OUTBOX#{_shard(outbox.job_id, self._dispatch_shards):02d}"
            eligible = (
                outbox.lease_expires_at if outbox.status == "CLAIMED" else outbox.available_at
            )
            item["GSI2SK"] = (
                f"{(eligible or outbox.available_at):010d}~{outbox.job_id}~{outbox.generation:04d}"
            )
        else:
            item["GSI2PK"] = None
            item["GSI2SK"] = None
        return item

    def _claim_item_key(self, request: LeaseClaimRequest) -> tuple[str, str]:
        return self._event_pk(
            request.event_id
        ), f"CLAIM#{request.lease_type}#{request.job_id}#{request.request_id}"

    @staticmethod
    def _id_item(
        identifier: str,
        entity: str,
        event_id: str,
        target_pk: object,
        target_sk: object,
    ) -> dict[str, object]:
        return {
            "PK": f"LOOKUP#{entity}#{identifier}",
            "SK": "ROOT",
            "entity": "ID_LOOKUP",
            "eventId": event_id,
            "targetPK": target_pk,
            "targetSK": target_sk,
        }

    def _claim_item(
        self, request: LeaseClaimRequest, grant: LeaseClaimGrant | None = None
    ) -> dict[str, object]:
        data: dict[str, object] = {"request": asdict(request)}
        if grant is not None:
            data.update({"token": grant.token, "epoch": grant.epoch})
        return self._item(
            *self._claim_item_key(request),
            "CLAIM_REQUEST",
            data,
            ownerSub=request.owner_sub,
            jobId=request.job_id,
            leaseType=request.lease_type,
            generation=request.generation,
            token=None if grant is None else grant.token,
            epoch=None if grant is None else grant.epoch,
        )

    def _existing_grant(
        self,
        item: dict[str, object],
        request: LeaseClaimRequest,
        token: str | None,
        epoch: int,
        expires_at: int | None,
        now: int,
    ) -> LeaseClaimGrant:
        data = self._data(item)
        prior = data.get("request")
        if (
            prior != asdict(request)
            or data.get("token") != token
            or data.get("epoch") != epoch
            or expires_at is None
            or expires_at <= now
        ):
            raise WorkflowConflict("The lease claim request is no longer active.")
        return LeaseClaimGrant(request, cast(str, token), epoch)

    def _put_snapshot(self, scope_id: str, value: object) -> SnapshotPointer:
        payload = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
        ).encode("utf-8")
        try:
            return self.snapshot_store.put_immutable(scope_id, payload)
        except Exception:
            raise RepositoryError("The immutable snapshot could not be stored.") from None

    def _read_snapshot(
        self, pointer: SnapshotPointer, expected_event_id: str
    ) -> dict[str, object]:
        expected_fragment = f"/events/{expected_event_id}/sha256/{pointer.sha256}.json"
        if not pointer.key.endswith(expected_fragment):
            raise RepositoryError("A referenced snapshot has an invalid event scope.")
        try:
            raw = self.snapshot_store.get_verified(pointer)
            decoded = json.loads(raw)
        except (SnapshotIntegrityError, SnapshotStorageError, ValueError, TypeError):
            raise RepositoryError("A referenced snapshot failed integrity checks.") from None
        if not isinstance(decoded, dict):
            raise RepositoryError("A referenced snapshot is malformed.")
        return cast(dict[str, object], decoded)

    def _head_snapshot_pointer(self, event_id: str, revision: int) -> SnapshotPointer:
        item = self._get(self._event_pk(event_id), self._revision_sk(revision))
        if item is None:
            raise RepositoryNotFound("event revision unavailable")
        return self._pointer(item)

    def _get_event_head(self, event_id: str) -> EventHeadRecord | None:
        item = self._get(self._event_pk(event_id), "META")
        return None if item is None else self._decode(item, EventHeadRecord)

    def _load_event(self, head: EventHeadRecord) -> EventRecord:
        revision = self._get(
            self._event_pk(head.event_id), self._revision_sk(head.current_revision)
        )
        if revision is None:
            raise RepositoryError("The current event revision is unavailable.")
        snapshot = self._read_snapshot(self._pointer(revision), head.event_id)
        return EventRecord(
            head.event_id,
            head.owner_sub,
            head.name,
            head.event_date,
            head.current_revision,
            snapshot,
            head.created_at,
            head.updated_at,
        )

    def _revision_from_item(self, item: dict[str, object]) -> EventRevisionRecord:
        record = self._decode(item, EventRevisionRecord)
        event_id = _string(item, "eventId")
        snapshot = self._read_snapshot(self._pointer(item), event_id)
        return replace(record, problem=snapshot)

    def _owned_pair(
        self, job_id: str, generation: int | None = None
    ) -> tuple[JobRecord, DispatchOutboxRecord]:
        job = self.get_job_for_execution(job_id)
        if job is None:
            raise WorkflowConflict("The job is unavailable.")
        selected_generation = job.dispatch_generation if generation is None else generation
        outbox = self.get_dispatch_outbox(job_id, selected_generation)
        if outbox is None:
            raise WorkflowConflict("The dispatch record is unavailable.")
        return job, outbox

    def _write_dispatch_pair(
        self,
        before_job: JobRecord,
        before_outbox: DispatchOutboxRecord,
        job: JobRecord,
        outbox: DispatchOutboxRecord,
        outbox_condition: str,
        outbox_names: dict[str, str],
        outbox_values: dict[str, object],
        *,
        job_condition: str | None = None,
        job_names: dict[str, str] | None = None,
        job_values: dict[str, object] | None = None,
    ) -> None:
        condition = job_condition or (
            "#status = :status AND #generation = :generation AND #epoch = :epoch "
            "AND #workerEpoch = :workerEpoch"
        )
        names = job_names or {
            "#status": "status",
            "#generation": "dispatchGeneration",
            "#epoch": "dispatcherEpoch",
            "#workerEpoch": "workerEpoch",
        }
        values = job_values or {
            ":status": before_job.status,
            ":generation": before_job.dispatch_generation,
            ":epoch": before_job.dispatcher_epoch,
            ":workerEpoch": before_job.worker_epoch,
        }
        if job_condition is None:
            if before_job.worker_token is None:
                condition += " AND attribute_not_exists(workerToken)"
            else:
                condition += " AND #workerToken = :workerToken"
                names["#workerToken"] = "workerToken"
                values[":workerToken"] = before_job.worker_token
            if before_job.lease_expires_at is None:
                condition += " AND attribute_not_exists(leaseExpiresAt)"
            else:
                condition += " AND #workerLease = :workerLease"
                names["#workerLease"] = "leaseExpiresAt"
                values[":workerLease"] = before_job.lease_expires_at
        actions = [
            self._put_action(self._job_item(job), condition, names=names, values=values),
            self._put_action(
                self._outbox_item(outbox),
                outbox_condition,
                names=outbox_names,
                values=outbox_values,
            ),
        ]
        self._transact(actions, revision_conflict=True)
        del before_outbox

    @staticmethod
    def _dispatcher_condition(
        token: str, epoch: int, now: int
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        return (
            "#token = :token AND #epoch = :epoch AND #lease > :now AND #status = :claimed",
            {
                "#token": "leaseToken",
                "#epoch": "leaseEpoch",
                "#lease": "leaseExpiresAt",
                "#status": "status",
            },
            {":token": token, ":epoch": epoch, ":now": now, ":claimed": "CLAIMED"},
        )

    @staticmethod
    def _dispatcher_condition_text() -> str:
        return "#token = :token AND #epoch = :epoch AND #lease > :now AND #status = :claimed"

    @staticmethod
    def _dispatcher_names() -> dict[str, str]:
        return {
            "#token": "leaseToken",
            "#epoch": "leaseEpoch",
            "#lease": "leaseExpiresAt",
            "#status": "status",
        }

    @staticmethod
    def _dispatcher_values(token: str, epoch: int, now: int) -> dict[str, object]:
        return {":token": token, ":epoch": epoch, ":now": now, ":claimed": "CLAIMED"}

    def _confirmed_condition(
        self, outbox: DispatchOutboxRecord
    ) -> tuple[str, dict[str, str], dict[str, object]]:
        return (
            "#status = :confirmed AND #name = :execution AND #epoch = :epoch",
            {"#status": "status", "#name": "executionName", "#epoch": "confirmedByEpoch"},
            {
                ":confirmed": "CONFIRMED",
                ":execution": outbox.execution_name,
                ":epoch": outbox.confirmed_by_epoch or 0,
            },
        )

    def _get(self, pk: str, sk: str) -> dict[str, object] | None:
        try:
            response = self._client.get_item(
                TableName=self.table_name, Key={"PK": _av(pk), "SK": _av(sk)}, ConsistentRead=True
            )
        except Exception as error:
            raise _repository_error(error) from None
        raw = response.get("Item")
        return None if raw is None else _unmarshal_item(raw)

    def _get_by_id(self, identifier: str, entity: str) -> dict[str, object] | None:
        lookup = self._get(f"LOOKUP#{entity}#{identifier}", "ROOT")
        if lookup is None or lookup.get("entity") != "ID_LOOKUP":
            return None
        target_pk = lookup.get("targetPK")
        target_sk = lookup.get("targetSK")
        if not isinstance(target_pk, str) or not isinstance(target_sk, str):
            raise RepositoryError("The repository ID lookup record is malformed.")
        return self._get(target_pk, target_sk)

    def _query(
        self,
        index: str | None,
        key_expression: str,
        names: dict[str, str],
        values: dict[str, object],
        *,
        per_query_limit: int | None = None,
    ) -> list[dict[str, object]]:
        results: list[dict[str, object]] = []
        continuation: dict[str, object] | None = None
        page_limit = per_query_limit or self._page_size
        for _ in range(self._max_query_pages):
            request: dict[str, object] = {
                "TableName": self.table_name,
                "KeyConditionExpression": key_expression,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": {key: _av(value) for key, value in values.items()},
                "Limit": min(page_limit, self._page_size),
                "ConsistentRead": index is None,
            }
            if index is not None:
                request["IndexName"] = index
                request.pop("ConsistentRead", None)
            if continuation is not None:
                request["ExclusiveStartKey"] = continuation
            try:
                response = self._client.query(**request)
            except Exception as error:
                raise _repository_error(error) from None
            raw_items = response.get("Items", [])
            if not isinstance(raw_items, list):
                raise RepositoryError("The repository query response is malformed.")
            results.extend(_unmarshal_item(raw) for raw in raw_items)
            if len(results) > 10_000:
                raise RepositoryError("The repository query exceeded its result bound.")
            raw_cursor = response.get("LastEvaluatedKey")
            if not raw_cursor:
                return results
            if not isinstance(raw_cursor, Mapping):
                raise RepositoryError("The repository query cursor is malformed.")
            continuation = cast(dict[str, object], raw_cursor)
        raise RepositoryError("The repository query exceeded its page bound.")

    def _transact(
        self, actions: list[dict[str, object]], *, revision_conflict: bool = False
    ) -> None:
        if not actions or len(actions) > 100:
            raise RepositoryError("The repository transaction exceeds its action bound.")
        try:
            self._client.transact_write_items(
                TransactItems=actions,
                ReturnConsumedCapacity="NONE",
                ClientRequestToken=uuid.uuid4().hex,
            )
        except Exception as error:
            code = _aws_error_code(error)
            if code == "TransactionCanceledException":
                if _has_conditional_cancellation(error):
                    if revision_conflict:
                        raise RepositoryRevisionConflict(
                            "A repository revision condition changed."
                        ) from None
                    raise RepositoryConflict("A repository state condition changed.") from None
                raise RepositoryError(
                    "The repository is temporarily unavailable."
                ) from None
            if code in {
                "ProvisionedThroughputExceededException",
                "ThrottlingException",
                "RequestLimitExceeded",
                "InternalServerError",
                "ServiceUnavailable",
                "TransactionConflictException",
                "TransactionInProgressException",
            }:
                raise RepositoryError("The repository is temporarily unavailable.") from None
            raise RepositoryError("The repository transaction could not be completed.") from None

    def _put_action(
        self,
        item: dict[str, object],
        condition: str,
        *,
        names: dict[str, str] | None = None,
        values: dict[str, object] | None = None,
    ) -> dict[str, object]:
        put: dict[str, object] = {
            "TableName": self.table_name,
            "Item": _marshal_item(item),
            "ConditionExpression": condition,
        }
        if names:
            put["ExpressionAttributeNames"] = names
        if values:
            put["ExpressionAttributeValues"] = {key: _av(value) for key, value in values.items()}
        return {"Put": put}

    def _condition_action(
        self, pk: str, sk: str, condition: str, names: dict[str, str], values: dict[str, object]
    ) -> dict[str, object]:
        return {
            "ConditionCheck": {
                "TableName": self.table_name,
                "Key": {"PK": _av(pk), "SK": _av(sk)},
                "ConditionExpression": condition,
                "ExpressionAttributeNames": names,
                "ExpressionAttributeValues": {key: _av(value) for key, value in values.items()},
            }
        }

    def _decode(self, item: dict[str, object], record_type: type[T]) -> T:
        raw = self._data(item)
        try:
            return record_type(**raw)
        except (TypeError, ValueError):
            raise RepositoryError("A persisted repository record is malformed.") from None

    @staticmethod
    def _data(item: dict[str, object]) -> dict[str, object]:
        raw = item.get("data")
        if not isinstance(raw, str):
            raise RepositoryError("A persisted repository record is malformed.")
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            raise RepositoryError("A persisted repository record is malformed.") from None
        if not isinstance(parsed, dict):
            raise RepositoryError("A persisted repository record is malformed.")
        return cast(dict[str, object], parsed)

    @staticmethod
    def _pointer(item: dict[str, object]) -> SnapshotPointer:
        raw = item.get("snapshot")
        if not isinstance(raw, dict):
            raise RepositoryError("A persisted snapshot pointer is malformed.")
        try:
            return SnapshotPointer(str(raw["key"]), str(raw["sha256"]), int(raw["byte_length"]))
        except (KeyError, TypeError, ValueError):
            raise RepositoryError("A persisted snapshot pointer is malformed.") from None

    @staticmethod
    def _validate_scan(now: int, limit: int) -> None:
        if (
            isinstance(now, bool)
            or not isinstance(now, int)
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or limit < 1
            or limit > 1000
        ):
            raise ValueError("workflow scan bounds are invalid")


def _json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False
    )


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _shard(identifier: str, count: int) -> int:
    return int(hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:8], 16) % count


def _av(value: object) -> AttributeValue:
    if value is None:
        return {"NULL": True}
    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, str):
        return {"S": value}
    if isinstance(value, int):
        return {"N": str(value)}
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("DynamoDB cannot store non-finite numbers.")
        return {"N": repr(value)}
    if isinstance(value, Decimal):
        return {"N": str(value)}
    if isinstance(value, bytes):
        return {"B": value}
    if isinstance(value, list):
        return {"L": [_av(item) for item in value]}
    if isinstance(value, tuple):
        return {"L": [_av(item) for item in value]}
    if isinstance(value, dict):
        return {"M": {str(key): _av(item) for key, item in value.items()}}
    raise TypeError(f"Unsupported DynamoDB value type: {type(value).__name__}")


def _from_av(raw: object) -> object:
    if not isinstance(raw, Mapping) or len(raw) != 1:
        raise RepositoryError("A DynamoDB response item is malformed.")
    kind, value = next(iter(raw.items()))
    if kind == "S" and isinstance(value, str):
        return value
    if kind == "N" and isinstance(value, str):
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise RepositoryError("A DynamoDB numeric value is malformed.") from None
        return int(number) if number == number.to_integral_value() else float(number)
    if kind == "BOOL" and isinstance(value, bool):
        return value
    if kind == "NULL" and value is True:
        return None
    if kind == "B" and isinstance(value, bytes):
        return value
    if kind == "L" and isinstance(value, list):
        return [_from_av(item) for item in value]
    if kind == "M" and isinstance(value, Mapping):
        return {str(key): _from_av(item) for key, item in value.items()}
    raise RepositoryError("A DynamoDB response item is malformed.")


def _marshal_item(item: dict[str, object]) -> dict[str, object]:
    return {key: _av(value) for key, value in item.items() if value is not None}


def _unmarshal_item(raw: object) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        raise RepositoryError("A DynamoDB response item is malformed.")
    return {str(key): _from_av(value) for key, value in raw.items()}


def _aws_error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return None
    detail = response.get("Error")
    if isinstance(detail, Mapping) and isinstance(detail.get("Code"), str):
        return cast(str, detail["Code"])
    return None


def _has_conditional_cancellation(error: Exception) -> bool:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return False
    reasons = response.get("CancellationReasons")
    return isinstance(reasons, list) and any(
        isinstance(reason, Mapping)
        and reason.get("Code") == "ConditionalCheckFailed"
        for reason in reasons
    )


def _repository_error(error: Exception) -> RepositoryError:
    code = _aws_error_code(error)
    if code == "ConditionalCheckFailedException":
        return RepositoryConflict("A repository condition changed.")
    if code in {
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "RequestLimitExceeded",
        "InternalServerError",
        "ServiceUnavailable",
    }:
        return RepositoryError("The repository is temporarily unavailable.")
    return RepositoryError("The repository operation could not be completed.")


def _string(value: dict[str, object], key: str) -> str:
    item = value.get(key)
    if not isinstance(item, str):
        raise RepositoryError("A persisted repository record is malformed.")
    return item


def _int(value: dict[str, object], key: str) -> int:
    item = value.get(key)
    if isinstance(item, bool) or not isinstance(item, int):
        raise RepositoryError("A persisted repository record is malformed.")
    return item


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise RepositoryError("A persisted repository record is malformed.")
    return value


def _dict(value: dict[str, object], key: str) -> dict[str, object]:
    item = value.get(key)
    if not isinstance(item, dict):
        raise RepositoryError("A persisted repository record is malformed.")
    return cast(dict[str, object], item)


def _verified(problem_data: dict[str, object], solution_data: dict[str, object]) -> bool:
    try:
        problem = problem_from_dict(problem_data)
        solution = solution_from_dict(solution_data)
    except ValidationError:
        return False
    return solution.status in {"optimal", "feasible"} and not verify(problem, solution.assignments)
