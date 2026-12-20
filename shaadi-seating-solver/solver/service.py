"""Cloud-independent application service and repository contracts.

The service contains ownership, revision, validation, and idempotency policy.
Concrete storage adapters must enforce conditional writes atomically; this module
uses only core problem validation and independent verification, not SQLite, HTTP,
AWS, or the CP-SAT optimization runtime.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from identity import VerifiedPrincipal
from seating.io import (
    ValidationError,
    delta_from_dict,
    delta_to_dict,
    problem_from_dict,
    problem_to_dict,
    solution_from_dict,
)
from seating.model import Problem
from seating.repair import validate_delta
from seating.verify import verify
from workflow import (
    MAX_JOB_EXECUTION_DURATION_SECONDS,
    EventRevisionRecord,
    JobInputRecord,
    JobOperation,
    JobRecord,
)

JsonObject = dict[str, object]
_VARIANTS = frozenset({"balanced", "warmth_first", "affinity_first"})
_IDENTITY_PATTERN = re.compile(r"^[^\x00-\x1f\x7f]+$")


@dataclass(frozen=True)
class EventRecord:
    event_id: str
    owner_sub: str
    name: str
    event_date: str | None
    revision: int
    problem: JsonObject
    created_at: int | None = None
    updated_at: int | None = None


@dataclass(frozen=True)
class PlanRecord:
    plan_id: str
    event_id: str
    version: int
    status: str
    accepted: bool
    problem: JsonObject
    solution: JsonObject
    source_revision: int
    created_at: int | None = None


@dataclass(frozen=True)
class RepairRecord:
    repair_id: str
    event_id: str
    base_plan_id: str | None
    resulting_plan_id: str | None
    source_revision: int
    decision: str
    job_id: str | None = None
    created_at: int | None = None
    decision_at: int | None = None
    result: JsonObject | None = None


class ServiceError(Exception):
    """Base for safe application failures; transport status mapping stays outside."""

    code = "application_error"

    def __init__(self, message: str) -> None:
        self.diagnostic_category: str | None = None
        super().__init__(message)


class UnauthenticatedError(ServiceError):
    code = "unauthenticated"


class EventNotFoundError(ServiceError):
    code = "not_found"


class RevisionConflictError(ServiceError):
    code = "revision_conflict"


class ValidationFailure(ServiceError):
    code = "validation_error"

    def __init__(self, issue_codes: tuple[str, ...] = ()) -> None:
        self.issue_codes = issue_codes
        super().__init__("The request failed validation.")


class IdempotencyConflictError(ServiceError):
    code = "idempotency_key_reused"


class InvalidOperationError(ServiceError):
    code = "invalid_operation"


class RepositoryFailureError(ServiceError):
    code = "repository_failure"


class RepositoryError(Exception):
    """Sanitized adapter failure; concrete database details must not escape."""


class RepositoryConflict(RepositoryError):
    """Conditional repository write did not match current state."""


class RepositoryRevisionConflict(RepositoryConflict):
    """Atomic job operation could not match the requested revision/base plan."""


class RepositoryNotFound(RepositoryError):
    """A conditional repository operation found no matching owned record."""


def service_error_payload(error: ServiceError) -> JsonObject:
    """Build the public-safe error body; never serialize internal diagnostics."""
    public_messages = {
        "application_error": "The request could not be completed.",
        "unauthenticated": "An authenticated caller is required.",
        "not_found": "The requested resource was not found.",
        "revision_conflict": "The resource changed. Reload and retry.",
        "validation_error": "The request failed validation.",
        "idempotency_key_reused": "The idempotency key was used for another request.",
        "invalid_operation": "The requested operation is not allowed.",
        "repository_failure": "The operation could not be completed.",
    }
    detail: JsonObject = {
        "code": error.code,
        "message": public_messages.get(error.code, "The request could not be completed."),
    }
    if isinstance(error, ValidationFailure):
        detail["issueCodes"] = list(error.issue_codes)
    return {"error": detail}


def safe_service_log_fields(error: ServiceError) -> JsonObject:
    """Return allowlisted error metadata for logs, excluding message and cause."""
    fields: JsonObject = {"errorCode": error.code}
    if error.diagnostic_category is not None:
        fields["diagnosticCategory"] = error.diagnostic_category
    return fields


def _with_diagnostic(public_error: ServiceError, cause: Exception) -> ServiceError:
    """Retain only the exception class for private diagnostics, never its text."""
    public_error.diagnostic_category = type(cause).__name__
    return public_error


class EventRepository(Protocol):
    """Owner-scoped event access with atomic revision preconditions."""

    def get_owned_event(self, event_id: str, owner_sub: str) -> EventRecord | None: ...

    def get_owned_revision(
        self, event_id: str, owner_sub: str, revision: int
    ) -> EventRevisionRecord | None:
        """Read an immutable revision only after checking its parent owner."""
        ...

    def list_owned_events(self, owner_sub: str) -> list[EventRecord]: ...

    def create_event(self, event: EventRecord) -> EventRecord: ...

    def create_or_get_event(
        self, event: EventRecord, *, key: str, request_hash: str
    ) -> tuple[EventRecord, bool]:
        """Atomically create or return an owner-scoped event-create retry."""
        ...

    def update_event(
        self,
        event_id: str,
        owner_sub: str,
        expected_revision: int,
        name: str,
        event_date: str | None,
        problem: JsonObject,
    ) -> EventRecord:
        """Atomically publish a complete next event revision.

        The transaction must condition-check the event head's owner and exact
        expected revision, create the immutable next-revision snapshot only if
        absent, and advance the head metadata/revision. It must also invalidate
        the current accepted-plan pointer (or otherwise mark it non-current) in
        that same transaction; historical plan records remain immutable.
        A conflict or storage failure must leave every item unchanged.
        """
        ...


class PlanRepository(Protocol):
    """Plan reads and decisions scoped to an already authorized event."""

    def save_plan(self, plan: PlanRecord) -> PlanRecord:
        """Persist an immutable plan snapshot and metadata pointer once."""
        ...

    def get_plan(self, event_id: str, plan_id: str) -> PlanRecord | None: ...

    def list_plans(self, event_id: str) -> list[PlanRecord]: ...

    def get_accepted_plan(self, event_id: str) -> PlanRecord | None: ...

    def accept_plan(
        self, event_id: str, owner_sub: str, plan_id: str, expected_revision: int
    ) -> PlanRecord:
        """Atomically accept a plan for the exact current event revision.

        The transaction must condition-check event owner and current revision,
        plan event ID and source_revision, feasible/verified result state, and
        nondecreasing plan version before updating the accepted-plan pointer and
        decision metadata. Reaccepting the already accepted same plan is
        idempotent. Any failed condition leaves all decision/pointer state intact.
        """
        ...


class RepairRepository(Protocol):
    """Repair reads and state transitions scoped to an authorized event."""

    def save_repair(self, repair: RepairRecord) -> RepairRecord:
        """Persist one immutable repair proposal before an explicit decision."""
        ...

    def get_repair(self, event_id: str, repair_id: str) -> RepairRecord | None: ...

    def list_repairs(self, event_id: str) -> list[RepairRecord]: ...

    def accept_repair(
        self, event_id: str, owner_sub: str, repair_id: str, expected_revision: int
    ) -> RepairRecord:
        """Atomically publish an accepted pending repair.

        A single transaction must condition-check owner, exact event revision,
        repair event/state/source revision, current accepted base-plan identity,
        candidate identity and source consistency; create the immutable next
        event revision; advance the event head and accepted-plan pointer; and
        transition the repair decision to ACCEPTED. Concurrent stale decisions
        must conflict with no partial writes.
        """
        ...

    def reject_repair(self, event_id: str, owner_sub: str, repair_id: str) -> RepairRecord:
        """Conditionally transition an owned, same-event PENDING repair once.

        The atomic operation must leave event revision and accepted-plan pointer
        unchanged; repeated or racing decisions conflict without partial writes.
        """
        ...


class JobRepository(Protocol):
    """Atomically create or retrieve a job and all durable creation records.

    Implementations must scope `(owner_sub, event_id, operation, key)` and perform
    idempotency lookup/reservation, job insertion, immutable job-input insertion,
    and generation-1 outbox insertion as one atomic operation. For a new key, the
    same transaction conditionally checks the event owner/revision and (for
    repair) current accepted base plan. A matching existing key returns the
    original job and its original immutable input before mutable event state is
    rechecked; a mismatched digest conflicts. No workflow start is performed by
    this repository method.
    """

    def get_job(self, event_id: str, job_id: str) -> JobRecord | None: ...

    def get_job_for_owner(self, owner_sub: str, event_id: str, job_id: str) -> JobRecord | None: ...

    def get_job_by_owner(self, owner_sub: str, job_id: str) -> JobRecord | None: ...

    def get_job_result(self, event_id: str, job_id: str) -> JsonObject | None:
        """Read the immutable published solver result after event authorization."""
        ...

    def get_job_input(self, owner_sub: str, event_id: str, job_id: str) -> JobInputRecord | None:
        """Read only an immutable input linked to this owned event/job."""
        ...

    def create_or_get_job(
        self,
        *,
        owner_sub: str,
        event_id: str,
        operation: JobOperation,
        key: str,
        request_hash: str,
        expected_revision: int,
        source_revision: int,
        base_plan_id: str | None,
        canonical_request: str,
        request: JsonObject,
    ) -> JobRecord:
        """Create the job with one immutable deadline derived from created_at.

        Persist that deadline atomically with idempotency, immutable input, job,
        and outbox records. Idempotent retries return the original deadline.
        """
        ...


class CloudApplicationService:
    """Apply cloud API business rules over injected repository interfaces."""

    def __init__(
        self,
        events: EventRepository,
        plans: PlanRepository,
        repairs: RepairRepository,
        jobs: JobRepository,
    ) -> None:
        self._events = events
        self._plans = plans
        self._repairs = repairs
        self._jobs = jobs

    def create_event(
        self,
        caller: VerifiedPrincipal | None,
        event_id: str,
        name: str,
        event_date: str | None,
        raw_problem: Mapping[str, object],
    ) -> EventRecord:
        owner_sub = _subject(caller)
        problem = _parse_problem(raw_problem)
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValidationFailure(("missing_event_id",))
        if not isinstance(name, str) or not name.strip():
            raise ValidationFailure(("missing_field",))
        if event_date is not None and not isinstance(event_date, str):
            raise ValidationFailure(("invalid_date",))
        event = EventRecord(
            event_id, owner_sub, name.strip(), event_date, 1, problem_to_dict(problem)
        )
        try:
            created = self._events.create_event(event)
            if created.event_id != event_id or created.owner_sub != owner_sub:
                raise RepositoryError("Event adapter returned a mismatched record.")
            return created
        except RepositoryConflict as error:
            raise _with_diagnostic(
                InvalidOperationError("The event ID is already in use."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The event could not be created."), error
            ) from None

    def create_event_idempotent(
        self,
        caller: VerifiedPrincipal | None,
        name: str,
        event_date: str | None,
        raw_problem: Mapping[str, object],
        idempotency_key: str,
    ) -> tuple[EventRecord, bool]:
        """Create an event with the documented owner-scoped retry semantics."""
        owner_sub = _subject(caller)
        problem = _parse_problem(raw_problem)
        if not isinstance(name, str) or not name.strip():
            raise ValidationFailure(("missing_field",))
        if event_date is not None and not isinstance(event_date, str):
            raise ValidationFailure(("invalid_date",))
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key
            or len(idempotency_key) > 200
            or not _IDENTITY_PATTERN.fullmatch(idempotency_key)
        ):
            raise ValidationFailure(("invalid_idempotency_key",))
        normalized_name = name.strip()
        normalized_problem = problem_to_dict(problem)
        canonical = json.dumps(
            {"name": normalized_name, "date": event_date, "problem": normalized_problem},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        event = EventRecord(
            uuid.uuid4().hex, owner_sub, normalized_name, event_date, 1, normalized_problem
        )
        try:
            created, is_new = self._events.create_or_get_event(
                event, key=idempotency_key, request_hash=request_hash
            )
            if created.owner_sub != owner_sub:
                raise RepositoryError("Event adapter returned a mismatched owner.")
            return created, is_new
        except RepositoryConflict as error:
            raise _with_diagnostic(
                IdempotencyConflictError("The event idempotency key was reused."), error
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(
                EventNotFoundError("The requested resource was not found."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The event could not be created."), error
            ) from None

    def list_events(self, caller: VerifiedPrincipal | None) -> list[EventRecord]:
        owner_sub = _subject(caller)
        try:
            return [
                event
                for event in self._events.list_owned_events(owner_sub)
                if event.owner_sub == owner_sub
            ]
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("Events could not be loaded."), error
            ) from None

    def get_event(self, caller: VerifiedPrincipal | None, event_id: str) -> EventRecord:
        owner_sub = _subject(caller)
        return self._owned_event(event_id, owner_sub)

    def get_event_revision(
        self, caller: VerifiedPrincipal | None, event_id: str, revision: int
    ) -> EventRevisionRecord:
        owner_sub = _subject(caller)
        _require_revision(revision)
        try:
            record = self._events.get_owned_revision(event_id, owner_sub, revision)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The event revision could not be loaded."), error
            ) from None
        if record is None or record.event_id != event_id or record.revision != revision:
            raise EventNotFoundError("The requested resource was not found.")
        return record

    def update_event(
        self,
        caller: VerifiedPrincipal | None,
        event_id: str,
        expected_revision: int,
        name: str,
        event_date: str | None,
        raw_problem: Mapping[str, object],
    ) -> EventRecord:
        owner_sub = _subject(caller)
        event = self._owned_event(event_id, owner_sub)
        _require_revision(expected_revision)
        if expected_revision != event.revision:
            raise RevisionConflictError("The event changed in another save.")
        if not isinstance(name, str) or not name.strip():
            raise ValidationFailure(("missing_field",))
        if event_date is not None and not isinstance(event_date, str):
            raise ValidationFailure(("invalid_date",))
        problem = _parse_problem(raw_problem)
        try:
            updated = self._events.update_event(
                event_id,
                owner_sub,
                expected_revision,
                name.strip(),
                event_date,
                problem_to_dict(problem),
            )
            if (
                updated.event_id != event_id
                or updated.owner_sub != owner_sub
                or updated.revision != expected_revision + 1
            ):
                raise RepositoryError("Event adapter returned a mismatched update.")
            return updated
        except RepositoryConflict as error:
            raise _with_diagnostic(
                RevisionConflictError("The event changed in another save."), error
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(EventNotFoundError("The event does not exist."), error) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The event could not be updated."), error
            ) from None

    def get_plan(self, caller: VerifiedPrincipal | None, event_id: str, plan_id: str) -> PlanRecord:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        try:
            plan = self._plans.get_plan(event_id, plan_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The plan could not be loaded."), error
            ) from None
        if plan is None or plan.event_id != event_id:
            raise EventNotFoundError("The requested resource was not found.")
        if plan.plan_id != plan_id:
            raise RepositoryFailureError("The plan repository returned a mismatched record.")
        return plan

    def list_plans(self, caller: VerifiedPrincipal | None, event_id: str) -> list[PlanRecord]:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        try:
            plans = self._plans.list_plans(event_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("Plans could not be loaded."), error
            ) from None
        if any(plan.event_id != event_id for plan in plans):
            raise RepositoryFailureError("The plan repository returned mismatched records.")
        return plans

    def get_repair(
        self, caller: VerifiedPrincipal | None, event_id: str, repair_id: str
    ) -> RepairRecord:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        try:
            repair = self._repairs.get_repair(event_id, repair_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The repair could not be loaded."), error
            ) from None
        if repair is None or repair.event_id != event_id:
            raise EventNotFoundError("The requested resource was not found.")
        if repair.repair_id != repair_id:
            raise RepositoryFailureError("The repair repository returned a mismatched record.")
        return repair

    def list_repairs(self, caller: VerifiedPrincipal | None, event_id: str) -> list[RepairRecord]:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        try:
            repairs = self._repairs.list_repairs(event_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("Repair history could not be loaded."), error
            ) from None
        if any(repair.event_id != event_id for repair in repairs):
            raise RepositoryFailureError("The repair repository returned mismatched records.")
        return repairs

    def get_job(self, caller: VerifiedPrincipal | None, event_id: str, job_id: str) -> JobRecord:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        try:
            job = self._jobs.get_job(event_id, job_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The job could not be loaded."), error
            ) from None
        if job is None or job.event_id != event_id or job.owner_sub != owner_sub:
            raise EventNotFoundError("The requested resource was not found.")
        return job

    def get_job_by_id(self, caller: VerifiedPrincipal | None, job_id: str) -> JobRecord:
        """Resolve a job only through the verified owner's event relationship."""
        owner_sub = _subject(caller)
        try:
            job = self._jobs.get_job_by_owner(owner_sub, job_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The job could not be loaded."), error
            ) from None
        if job is None or job.owner_sub != owner_sub:
            raise EventNotFoundError("The requested resource was not found.")
        self._owned_event(job.event_id, owner_sub)
        return job

    def get_job_result(
        self, caller: VerifiedPrincipal | None, event_id: str, job_id: str
    ) -> JsonObject | None:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        job = self.get_job(caller, event_id, job_id)
        if job.result_id is None:
            return None
        try:
            result = self._jobs.get_job_result(event_id, job_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The job result could not be loaded."), error
            ) from None
        if result is None:
            raise EventNotFoundError("The requested resource was not found.")
        return result

    def get_job_input(
        self, caller: VerifiedPrincipal | None, event_id: str, job_id: str
    ) -> JobInputRecord:
        """Return the original owner-authorized immutable request for a worker."""
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        job = self.get_job(caller, event_id, job_id)
        try:
            job_input = self._jobs.get_job_input(owner_sub, event_id, job_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The job input could not be loaded."), error
            ) from None
        if (
            job_input is None
            or job_input.input_id != job.input_id
            or job_input.job_id != job.job_id
            or job_input.event_id != event_id
            or job_input.owner_sub != owner_sub
            or job_input.operation != job.operation
            or job_input.source_revision != job.source_revision
            or job_input.base_plan_id != job.base_plan_id
            or job_input.request_digest != job.request_hash
            or hashlib.sha256(job_input.canonical_request.encode("utf-8")).hexdigest()
            != job_input.request_digest
        ):
            raise EventNotFoundError("The requested resource was not found.")
        return job_input

    def accept_plan(
        self, caller: VerifiedPrincipal | None, event_id: str, plan_id: str, expected_revision: int
    ) -> PlanRecord:
        owner_sub = _subject(caller)
        event = self._owned_event(event_id, owner_sub)
        _require_revision(expected_revision)
        if expected_revision != event.revision:
            raise RevisionConflictError("The event changed before the plan could be accepted.")
        plan = self.get_plan(caller, event_id, plan_id)
        if plan.source_revision != expected_revision or plan.problem != event.problem:
            raise RevisionConflictError("The plan was produced from a stale event revision.")
        if plan.status not in {"optimal", "feasible"}:
            raise InvalidOperationError(
                "Only a feasible plan for the current event can be accepted."
            )
        if not _plan_is_verified(plan):
            raise InvalidOperationError("Only an independently verified plan can be accepted.")
        try:
            accepted = self._plans.accept_plan(event_id, owner_sub, plan_id, expected_revision)
            if (
                accepted.event_id != event_id
                or accepted.plan_id != plan_id
                or accepted.source_revision != expected_revision
                or not accepted.accepted
            ):
                raise RepositoryError("Plan adapter returned a mismatched decision.")
            return accepted
        except RepositoryConflict as error:
            raise _with_diagnostic(
                RevisionConflictError("The plan is stale or no longer acceptable."), error
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(
                EventNotFoundError("The requested resource was not found."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The plan could not be accepted."), error
            ) from None

    def accept_repair(
        self,
        caller: VerifiedPrincipal | None,
        event_id: str,
        repair_id: str,
        expected_revision: int,
    ) -> RepairRecord:
        owner_sub = _subject(caller)
        event = self._owned_event(event_id, owner_sub)
        _require_revision(expected_revision)
        if expected_revision != event.revision:
            raise RevisionConflictError("The event changed before the repair could be accepted.")
        repair = self.get_repair(caller, event_id, repair_id)
        if repair.source_revision != expected_revision:
            raise RevisionConflictError("The repair proposal is stale.")
        if repair.base_plan_id is None or repair.resulting_plan_id is None:
            raise InvalidOperationError("The repair proposal is incomplete.")
        base = self.get_plan(caller, event_id, repair.base_plan_id)
        candidate = self.get_plan(caller, event_id, repair.resulting_plan_id)
        try:
            current = self._plans.get_accepted_plan(event_id)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The accepted plan could not be loaded."), error
            ) from None
        if (
            repair.decision != "PENDING"
            or current is None
            or not base.accepted
            or current.plan_id != repair.base_plan_id
            or base.problem != event.problem
            or base.source_revision != expected_revision
            or candidate.source_revision != expected_revision
            or candidate.status not in {"optimal", "feasible"}
            or not _plan_is_verified(candidate)
        ):
            raise RevisionConflictError("The repair proposal no longer matches the accepted plan.")
        try:
            accepted = self._repairs.accept_repair(
                event_id, owner_sub, repair_id, expected_revision
            )
            if (
                accepted.event_id != event_id
                or accepted.repair_id != repair_id
                or accepted.source_revision != expected_revision
                or accepted.decision != "ACCEPTED"
            ):
                raise RepositoryError("Repair adapter returned a mismatched decision.")
            return accepted
        except RepositoryConflict as error:
            raise _with_diagnostic(
                RevisionConflictError("The repair proposal is stale or no longer acceptable."),
                error,
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(
                EventNotFoundError("The requested resource was not found."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The repair could not be accepted."), error
            ) from None

    def reject_repair(
        self, caller: VerifiedPrincipal | None, event_id: str, repair_id: str
    ) -> RepairRecord:
        owner_sub = _subject(caller)
        self._owned_event(event_id, owner_sub)
        self.get_repair(caller, event_id, repair_id)
        try:
            rejected = self._repairs.reject_repair(event_id, owner_sub, repair_id)
            if (
                rejected.event_id != event_id
                or rejected.repair_id != repair_id
                or rejected.decision != "REJECTED"
            ):
                raise RepositoryError("Repair adapter returned a mismatched decision.")
            return rejected
        except RepositoryConflict as error:
            raise _with_diagnostic(
                InvalidOperationError("The repair is no longer pending."), error
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(
                EventNotFoundError("The requested resource was not found."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The repair could not be rejected."), error
            ) from None

    def create_solve_job(
        self,
        caller: VerifiedPrincipal | None,
        event_id: str,
        expected_revision: int,
        idempotency_key: str,
        variant: str,
    ) -> JobRecord:
        owner_sub = _subject(caller)
        event = self._owned_event(event_id, owner_sub)
        _require_revision(expected_revision)
        if not isinstance(variant, str) or variant not in _VARIANTS:
            raise ValidationFailure(("invalid_variant",))
        request: JsonObject = {"variant": variant}
        return self._create_job(
            owner_sub, event, "solve", idempotency_key, expected_revision, request
        )

    def create_repair_job(
        self,
        caller: VerifiedPrincipal | None,
        event_id: str,
        expected_revision: int,
        idempotency_key: str,
        base_plan_id: str,
        raw_delta: Mapping[str, object],
    ) -> JobRecord:
        owner_sub = _subject(caller)
        event = self._owned_event(event_id, owner_sub)
        _require_revision(expected_revision)
        base_plan = self.get_plan(caller, event_id, base_plan_id)
        if not isinstance(raw_delta, Mapping):
            raise ValidationFailure(("invalid_delta_type",))
        try:
            delta = delta_from_dict(raw_delta)
        except ValidationError as error:
            raise _with_diagnostic(
                ValidationFailure(tuple(issue.code for issue in error.issues)), error
            ) from None
        if base_plan.event_id != event_id or base_plan.source_revision != expected_revision:
            raise EventNotFoundError("The requested resource was not found.")
        if not _plan_is_verified(base_plan):
            raise InvalidOperationError("A verified current plan is required for repair.")
        try:
            validate_delta(
                problem_from_dict(base_plan.problem),
                solution_from_dict(base_plan.solution),
                delta,
            )
        except ValidationError as error:
            raise _with_diagnostic(
                ValidationFailure(tuple(issue.code for issue in error.issues)), error
            ) from None
        request: JsonObject = {"basePlanId": base_plan_id, "delta": delta_to_dict(delta)}
        return self._create_job(
            owner_sub, event, "repair", idempotency_key, expected_revision, request
        )

    def _owned_event(self, event_id: str, owner_sub: str) -> EventRecord:
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValidationFailure(("invalid_event_id",))
        try:
            event = self._events.get_owned_event(event_id, owner_sub)
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The event could not be loaded."), error
            ) from None
        if event is None:
            raise EventNotFoundError("The requested resource was not found.")
        if event.owner_sub != owner_sub:
            raise EventNotFoundError("The requested resource was not found.")
        return event

    def _create_job(
        self,
        owner_sub: str,
        event: EventRecord,
        operation: JobOperation,
        key: str,
        expected_revision: int,
        request: JsonObject,
    ) -> JobRecord:
        if (
            not isinstance(key, str)
            or not key
            or len(key) > 200
            or not _IDENTITY_PATTERN.fullmatch(key)
        ):
            raise ValidationFailure(("invalid_idempotency_key",))
        canonical = json.dumps(
            {
                "eventId": event.event_id,
                "sourceRevision": expected_revision,
                "operation": operation,
                "request": request,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        request_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        requested_base_plan_id = request.get("basePlanId")
        base_plan_id = requested_base_plan_id if isinstance(requested_base_plan_id, str) else None
        try:
            job = self._jobs.create_or_get_job(
                owner_sub=owner_sub,
                event_id=event.event_id,
                operation=operation,
                key=key,
                request_hash=request_hash,
                expected_revision=expected_revision,
                source_revision=expected_revision,
                base_plan_id=base_plan_id,
                canonical_request=canonical,
                request=request,
            )
            if (
                job.owner_sub != owner_sub
                or job.event_id != event.event_id
                or job.operation != operation
                or job.source_revision != expected_revision
                or job.base_plan_id != base_plan_id
                or not job.input_id
                or isinstance(job.created_at, bool)
                or not isinstance(job.created_at, int)
                or job.execution_deadline_at != job.created_at + MAX_JOB_EXECUTION_DURATION_SECONDS
                or job.request_hash != request_hash
            ):
                raise RepositoryError("Job adapter returned a mismatched record.")
            return job
        except RepositoryRevisionConflict as error:
            raise _with_diagnostic(
                RevisionConflictError("The event or accepted base plan changed before queuing."),
                error,
            ) from None
        except RepositoryConflict as error:
            raise _with_diagnostic(
                IdempotencyConflictError("The idempotency key was used with another request."),
                error,
            ) from None
        except RepositoryNotFound as error:
            raise _with_diagnostic(
                EventNotFoundError("The requested resource was not found."), error
            ) from None
        except RepositoryError as error:
            raise _with_diagnostic(
                RepositoryFailureError("The operation could not be queued."), error
            ) from None


def _subject(caller: VerifiedPrincipal | None) -> str:
    if not isinstance(caller, VerifiedPrincipal) or not isinstance(caller.subject, str):
        raise UnauthenticatedError("An authenticated caller is required.")
    subject = caller.subject
    if not subject.strip() or not _IDENTITY_PATTERN.fullmatch(subject):
        raise UnauthenticatedError("An authenticated caller is required.")
    return subject


def _require_revision(revision: object) -> None:
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise ValidationFailure(("invalid_revision",))


def _parse_problem(raw_problem: object) -> Problem:
    if not isinstance(raw_problem, Mapping):
        raise ValidationFailure(("invalid_problem_type",))
    try:
        return problem_from_dict(raw_problem)
    except ValidationError as error:
        raise _with_diagnostic(
            ValidationFailure(tuple(issue.code for issue in error.issues)), error
        ) from None


def _plan_is_verified(plan: PlanRecord) -> bool:
    try:
        problem = problem_from_dict(plan.problem)
        solution = solution_from_dict(plan.solution)
    except ValidationError:
        return False
    return solution.status in {"optimal", "feasible"} and not verify(problem, solution.assignments)
