"""Tests for the local SQLite event and plan repository."""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from application import repair_result_to_dict
from seating.cpsat import solve
from seating.io import (
    ValidationError,
    delta_from_dict,
    load_problem,
    problem_to_dict,
    solution_to_dict,
)
from seating.model import Solution
from seating.repair import repair
from store import CommittedResponseError, SQLiteRepository, StoreConflictError, StoreError

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def make_repository(tmp_path: Path) -> SQLiteRepository:
    return SQLiteRepository(tmp_path / "local.sqlite3")


def problem_data() -> dict[str, object]:
    return problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))


def make_proposal() -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    problem = load_problem(FIXTURES / "tiny_feasible.json")
    previous = solve(problem)
    delta = {
        "kind": "add_household",
        "payload": {
            "household": {
                "id": "H_STORE_LATE",
                "name": "Late household",
                "guestIds": ["G_STORE_LATE"],
                "side": "both",
                "tier": "normal",
            },
            "guests": [
                {
                    "id": "G_STORE_LATE",
                    "name": "Late guest",
                    "householdId": "H_STORE_LATE",
                    "needs": [],
                }
            ],
        },
        "receivedAt": "2026-12-18T00:00:00Z",
    }
    result = repair(problem, previous, delta_from_dict(delta))
    assert result.status == "PROPOSED"
    result_data = repair_result_to_dict(result)
    candidate_problem = result_data["problem"]
    assert isinstance(candidate_problem, dict)
    return candidate_problem, delta, result_data


def accept_fixture_plan(
    repository: SQLiteRepository,
    event_id: str,
    raw_problem: dict[str, object],
    revision: int,
) -> dict[str, object]:
    plan = repository.save_plan(
        event_id,
        raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
        accepted=True,
        expected_revision=revision,
    )
    assert plan is not None
    return plan


def test_create_and_reload_event_persists_households_guests_tables_and_rules(
    tmp_path: Path,
) -> None:
    repository = make_repository(tmp_path)
    problem = problem_data()

    saved = repository.save_event("event-1", "Winter wedding", "2027-02-14", problem)
    restored = repository.get_event("event-1")

    assert saved is not None
    assert restored is not None
    assert restored["name"] == "Winter wedding"
    restored_problem = restored["problem"]
    assert isinstance(restored_problem, dict)
    assert len(restored_problem["guests"]) == len(problem["guests"])
    assert len(restored_problem["households"]) == len(problem["households"])
    assert len(restored_problem["tables"]) == len(problem["tables"])
    assert len(restored_problem["rules"]) == len(problem["rules"])
    assert repository.list_events()[0]["id"] == "event-1"


def test_new_repository_instance_restores_saved_event_after_process_reload(tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    repository = SQLiteRepository(database)
    original = problem_data()
    repository.save_event("event-1", "Winter wedding", "2027-02-14", original)

    restored = SQLiteRepository(database).get_event("event-1")

    assert restored is not None
    assert restored["problem"] == original


def test_upsert_replaces_event_without_duplicate_children(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    problem = problem_data()
    repository.save_event("event-1", "First name", None, problem)
    repository.save_event("event-1", "Updated name", None, problem)

    assert len(repository.list_events()) == 1
    assert repository.get_event("event-1")["name"] == "Updated name"  # type: ignore[index]


def test_event_revision_rejects_stale_writes_without_overwriting_newer_data(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    problem = problem_data()
    initial = repository.save_event("event-1", "Original", None, problem)
    assert initial is not None

    updated = repository.save_event(
        "event-1", "Newer", None, problem, expected_revision=initial["revision"]
    )
    assert updated is not None
    assert updated["revision"] == initial["revision"] + 1

    with pytest.raises(StoreConflictError):
        repository.save_event(
            "event-1", "Stale overwrite", None, problem, expected_revision=initial["revision"]
        )

    restored = repository.get_event("event-1")
    assert restored is not None
    assert restored["name"] == "Newer"
    assert restored["revision"] == updated["revision"]


def test_invalid_guest_household_reference_is_rejected_before_write(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    problem = problem_data()
    guests = problem["guests"]
    assert isinstance(guests, list)
    guests[0]["householdId"] = "unknown-household"  # type: ignore[index]

    with pytest.raises(ValidationError):
        repository.save_event("event-bad", "Bad event", None, problem)

    assert repository.get_event("event-bad") is None


def test_event_write_rolls_back_when_child_table_insert_fails(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    problem = problem_data()
    repository.save_event("event-1", "Saved version", None, problem)
    with repository._connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_table_insert BEFORE INSERT ON hall_tables "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )

    with pytest.raises(StoreError):
        repository.save_event("event-1", "Uncommitted version", None, problem)

    assert repository.get_event("event-1")["name"] == "Saved version"  # type: ignore[index]


def test_successful_plan_is_persisted_and_unsuccessful_result_does_not_replace_acceptance(
    tmp_path: Path,
) -> None:
    repository = make_repository(tmp_path)
    problem = load_problem(FIXTURES / "tiny_feasible.json")
    raw_problem = problem_to_dict(problem)
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    feasible = solve(problem)
    candidate = repository.save_plan(
        "event-1", raw_problem, solution_to_dict(feasible)
    )
    assert candidate is not None
    accepted = repository.accept_plan("event-1", candidate["id"], event["revision"])
    failed = Solution(status="error", engine="cpsat", seed=42)
    repository.save_plan("event-1", raw_problem, solution_to_dict(failed))

    assert accepted is not None and accepted["accepted"] is True
    assert repository.latest_accepted_plan("event-1")["id"] == accepted["id"]  # type: ignore[index]
    assert len(repository.list_plans("event-1")) == 2


def test_plan_acceptance_rejects_missing_revision_and_mismatched_problem(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    candidate_problem, _, result = make_proposal()
    candidate = repository.save_plan(
        "event-1", candidate_problem, result["solution"]  # type: ignore[arg-type]
    )
    assert candidate is not None

    with pytest.raises(StoreConflictError):
        repository.accept_plan("event-1", str(candidate["id"]), event["revision"])
    with pytest.raises(StoreConflictError):
        repository.save_plan(
            "event-1", raw_problem,
            solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
            accepted=True,
        )
    assert repository.latest_accepted_plan("event-1") is None


def test_plan_acceptance_requires_matching_event_id(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event_one = repository.save_event("event-1", "Wedding one", None, raw_problem)
    event_two = repository.save_event("event-2", "Wedding two", None, raw_problem)
    assert event_one is not None and event_two is not None
    plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert plan is not None

    result = repository.accept_plan("event-2", str(plan["id"]), event_two["revision"])

    assert result is None
    assert repository.latest_accepted_plan("event-1") is None
    assert repository.latest_accepted_plan("event-2") is None


def test_stale_plan_cannot_replace_accepted_repair_plan(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_solution = solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json")))
    current_plan = repository.save_plan("event-1", raw_problem, base_solution)
    stale_plan = repository.save_plan("event-1", raw_problem, base_solution)
    assert current_plan is not None and stale_plan is not None
    base_accepted = repository.accept_plan("event-1", str(current_plan["id"]), event["revision"])
    assert base_accepted is not None
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_accepted["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    accepted_repair = repository.accept_repair(
        "event-1", str(proposal["repairId"]), event["revision"]
    )
    assert accepted_repair is not None

    with pytest.raises(StoreConflictError):
        repository.accept_plan("event-1", str(stale_plan["id"]), event["revision"])
    with pytest.raises(StoreConflictError):
        repository.accept_plan(
            "event-1", str(stale_plan["id"]), accepted_repair["event"]["revision"]  # type: ignore[index]
        )

    latest_event = repository.get_event("event-1")
    latest_plan = repository.latest_accepted_plan("event-1")
    assert latest_event is not None and latest_plan is not None
    assert latest_plan["id"] == accepted_repair["plan"]["id"]  # type: ignore[index]
    assert latest_plan["problem"] == latest_event["problem"]


def test_older_same_revision_plan_cannot_replace_newer_accepted_plan(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    first_plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    second_plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert first_plan is not None and second_plan is not None

    accepted = repository.accept_plan("event-1", str(second_plan["id"]), event["revision"])
    assert accepted is not None and accepted["accepted"] is True
    with pytest.raises(StoreConflictError, match="older plan"):
        repository.accept_plan("event-1", str(first_plan["id"]), event["revision"])

    current = repository.latest_accepted_plan("event-1")
    assert current is not None and current["id"] == second_plan["id"]


def test_accepting_current_plan_twice_is_idempotent(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert plan is not None

    first = repository.accept_plan("event-1", str(plan["id"]), event["revision"])
    second = repository.accept_plan("event-1", str(plan["id"]), event["revision"])

    assert first is not None and second is not None
    assert first["accepted"] is True and second["accepted"] is True
    assert repository.latest_accepted_plan("event-1")["id"] == plan["id"]  # type: ignore[index]


def test_repair_history_is_persisted_without_accepting_proposed_plan(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.save_event("event-1", "Wedding", None, problem_data())
    delta = {
        "kind": "cancel",
        "payload": {"householdId": "H1"},
        "receivedAt": "2026-12-18T00:00:00Z",
    }
    result = {"status": "INFEASIBLE", "summary": "Protected household cannot be retained."}

    history = repository.save_repair("event-1", delta, result)

    assert history is not None
    assert repository.list_repairs("event-1")[0]["result"] == result
    assert repository.latest_accepted_plan("event-1") is None


def test_repair_proposal_is_persisted_without_mutating_event_or_acceptance(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_solution = solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json")))
    base_plan = repository.save_plan(
        "event-1", raw_problem, base_solution, accepted=True,
        expected_revision=event["revision"],
    )
    assert base_plan is not None
    candidate_problem, delta, result = make_proposal()

    proposal = repository.save_repair(
        "event-1", delta, result, base_plan["id"], source_revision=event["revision"]
    )

    current_event = repository.get_event("event-1")
    assert proposal is not None
    assert proposal["decision"] == "PENDING"
    assert proposal["sourceRevision"] == event["revision"]
    assert proposal["planId"] == base_plan["id"]
    assert proposal["resultPlanId"] is not None
    assert current_event is not None
    assert current_event["revision"] == event["revision"]
    assert current_event["problem"] == raw_problem
    assert current_event["latestAcceptedPlan"]["id"] == base_plan["id"]  # type: ignore[index]
    candidate = repository.get_plan(str(proposal["resultPlanId"]))
    assert candidate is not None and candidate["accepted"] is False
    assert candidate["problem"] == candidate_problem


def test_repair_proposal_requires_event_owned_accepted_base_plan(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event_one = repository.save_event("event-1", "Wedding one", None, raw_problem)
    event_two = repository.save_event("event-2", "Wedding two", None, raw_problem)
    assert event_one is not None and event_two is not None
    base_one = accept_fixture_plan(repository, "event-1", raw_problem, event_one["revision"])
    unaccepted_plan = repository.save_plan(
        "event-2", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert unaccepted_plan is not None
    _, delta, result = make_proposal()

    with pytest.raises(StoreConflictError, match="does not belong"):
        repository.save_repair(
            "event-2", delta, result, str(base_one["id"]), source_revision=event_two["revision"]
        )
    with pytest.raises(StoreConflictError, match="not the event's accepted plan"):
        repository.save_repair(
            "event-2",
            delta,
            result,
            str(unaccepted_plan["id"]),
            source_revision=event_two["revision"],
        )
    assert repository.list_repairs("event-2") == []


def test_repair_proposal_cannot_be_accepted_after_base_plan_changes(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    replacement = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert replacement is not None
    accepted_replacement = repository.accept_plan(
        "event-1", str(replacement["id"]), event["revision"]
    )
    assert accepted_replacement is not None

    with pytest.raises(StoreConflictError, match="base plan changed"):
        repository.accept_repair("event-1", str(proposal["repairId"]), event["revision"])

    current_event = repository.get_event("event-1")
    current_plan = repository.latest_accepted_plan("event-1")
    history = repository.list_repairs("event-1")[0]
    assert current_event is not None and current_event["revision"] == event["revision"]
    assert current_event["problem"] == raw_problem
    assert current_plan is not None and current_plan["id"] == replacement["id"]
    assert history["decision"] == "PENDING"


def test_rejecting_proposal_preserves_event_revision_and_accepted_plan(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
        accepted=True, expected_revision=event["revision"],
    )
    assert base_plan is not None
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, base_plan["id"], source_revision=event["revision"]
    )
    assert proposal is not None

    rejected = repository.reject_repair("event-1", str(proposal["repairId"]))
    current_event = repository.get_event("event-1")

    assert rejected is not None and rejected["decision"] == "REJECTED"
    assert current_event is not None
    assert current_event["revision"] == event["revision"]
    assert current_event["problem"] == raw_problem
    assert current_event["latestAcceptedPlan"]["id"] == base_plan["id"]  # type: ignore[index]


def test_accepting_proposal_atomically_publishes_problem_plan_and_history(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
        accepted=True, expected_revision=event["revision"],
    )
    assert base_plan is not None
    candidate_problem, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, base_plan["id"], source_revision=event["revision"]
    )
    assert proposal is not None

    accepted = repository.accept_repair(
        "event-1", str(proposal["repairId"]), event["revision"]
    )

    assert accepted is not None
    assert accepted["event"]["revision"] == event["revision"] + 1  # type: ignore[index]
    assert accepted["event"]["problem"] == candidate_problem  # type: ignore[index]
    assert accepted["plan"]["accepted"] is True  # type: ignore[index]
    assert accepted["event"]["latestAcceptedPlan"]["id"] == accepted["plan"]["id"]  # type: ignore[index]
    assert accepted["repair"]["decision"] == "ACCEPTED"  # type: ignore[index]
    assert repository.get_event("event-1")["latestAcceptedPlan"]["id"] == accepted["plan"]["id"]  # type: ignore[index]


def test_failed_repair_acceptance_rolls_back_every_published_record(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
        accepted=True, expected_revision=event["revision"],
    )
    assert base_plan is not None
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, base_plan["id"], source_revision=event["revision"]
    )
    assert proposal is not None
    with repository._connect() as connection:
        connection.execute(
            "CREATE TRIGGER fail_repair_table_insert BEFORE INSERT ON hall_tables "
            "BEGIN SELECT RAISE(ABORT, 'test failure'); END"
        )

    with pytest.raises(StoreError):
        repository.accept_repair("event-1", str(proposal["repairId"]), event["revision"])

    unchanged = repository.get_event("event-1")
    pending = repository.list_repairs("event-1")[0]
    candidate_plan = repository.get_plan(str(proposal["resultPlanId"]))
    assert unchanged is not None
    assert unchanged["revision"] == event["revision"]
    assert unchanged["problem"] == raw_problem
    assert unchanged["latestAcceptedPlan"]["id"] == base_plan["id"]  # type: ignore[index]
    assert pending["decision"] == "PENDING"
    assert candidate_plan is not None and candidate_plan["accepted"] is False


def test_stale_repair_proposal_cannot_be_accepted(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    changed = repository.save_event(
        "event-1", "Wedding changed", None, raw_problem, expected_revision=event["revision"]
    )
    assert changed is not None

    with pytest.raises(StoreConflictError):
        repository.accept_repair("event-1", str(proposal["repairId"]), changed["revision"])

    latest = repository.get_event("event-1")
    assert latest is not None
    assert latest["revision"] == changed["revision"]
    assert latest["problem"] == raw_problem
    assert repository.list_repairs("event-1")[0]["decision"] == "PENDING"


def test_pending_proposal_survives_reopen_without_becoming_accepted(
    tmp_path: Path,
) -> None:
    database = tmp_path / "local.sqlite3"
    repository = SQLiteRepository(database)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None

    reopened = SQLiteRepository(database)
    restored_event = reopened.get_event("event-1")
    restored_proposal = reopened.list_repairs("event-1")[0]

    assert restored_event is not None
    assert restored_event["revision"] == event["revision"]
    assert restored_event["problem"] == raw_problem
    assert restored_event["latestAcceptedPlan"]["id"] == base_plan["id"]  # type: ignore[index]
    assert restored_proposal["decision"] == "PENDING"
    assert restored_proposal["resultPlanId"] == proposal["resultPlanId"]


def test_repair_acceptance_reverifies_candidate_before_publishing(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    invalid_result = dict(result)
    invalid_solution = dict(invalid_result["solution"])  # type: ignore[arg-type]
    invalid_solution["assignments"] = {"UNKNOWN_HOUSEHOLD": "UNKNOWN_TABLE"}
    invalid_result["solution"] = invalid_solution
    with repository._connect() as connection:
        connection.execute(
            "UPDATE repair_history SET result_json=? WHERE repair_id=?",
            (json.dumps(invalid_result), proposal["repairId"]),
        )

    with pytest.raises(ValidationError):
        repository.accept_repair("event-1", str(proposal["repairId"]), event["revision"])

    unchanged = repository.get_event("event-1")
    assert unchanged is not None
    assert unchanged["revision"] == event["revision"]
    assert unchanged["problem"] == raw_problem
    assert repository.list_repairs("event-1")[0]["decision"] == "PENDING"


def test_repair_acceptance_reports_post_commit_reload_failure(monkeypatch, tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    repository = SQLiteRepository(database)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None

    def fail_event_reload(_event_id: str) -> None:
        raise StoreError("injected post-commit read failure")

    monkeypatch.setattr(repository, "get_event", fail_event_reload)
    with pytest.raises(CommittedResponseError):
        repository.accept_repair("event-1", str(proposal["repairId"]), event["revision"])

    reopened = SQLiteRepository(database)
    latest = reopened.get_event("event-1")
    accepted_repair = reopened.list_repairs("event-1")[0]
    assert latest is not None
    assert latest["revision"] == event["revision"] + 1
    assert latest["problem"] == result["problem"]
    assert latest["latestAcceptedPlan"]["id"] == proposal["resultPlanId"]  # type: ignore[index]
    assert accepted_repair["decision"] == "ACCEPTED"


def test_repair_acceptance_reports_post_commit_response_construction_failure(
    monkeypatch, tmp_path: Path,
) -> None:
    database = tmp_path / "local.sqlite3"
    repository = SQLiteRepository(database)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    base_plan = accept_fixture_plan(repository, "event-1", raw_problem, event["revision"])
    _, delta, result = make_proposal()
    proposal = repository.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None

    def fail_reconstruction(_row: sqlite3.Row) -> dict[str, object]:
        raise RuntimeError("injected post-commit response construction failure")

    monkeypatch.setattr(repository, "_repair_dict", fail_reconstruction)
    with pytest.raises(CommittedResponseError):
        repository.accept_repair("event-1", str(proposal["repairId"]), event["revision"])

    reopened = SQLiteRepository(database)
    latest = reopened.get_event("event-1")
    accepted_repair = reopened.list_repairs("event-1")[0]
    assert latest is not None and latest["revision"] == event["revision"] + 1
    assert latest["latestAcceptedPlan"]["id"] == proposal["resultPlanId"]  # type: ignore[index]
    assert accepted_repair["decision"] == "ACCEPTED"


def test_plan_acceptance_reports_post_commit_reload_failure(monkeypatch, tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    repository = SQLiteRepository(database)
    raw_problem = problem_data()
    event = repository.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    plan = repository.save_plan(
        "event-1", raw_problem,
        solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json"))),
    )
    assert plan is not None

    def fail_plan_reload(_plan_id: str) -> None:
        raise StoreError("injected post-commit read failure")

    monkeypatch.setattr(repository, "get_plan", fail_plan_reload)
    with pytest.raises(CommittedResponseError):
        repository.accept_plan("event-1", str(plan["id"]), event["revision"])

    reopened = SQLiteRepository(database)
    accepted = reopened.latest_accepted_plan("event-1")
    assert accepted is not None and accepted["id"] == plan["id"]
    assert accepted["accepted"] is True


def _run_two_concurrently(first, second):
    barrier = Barrier(2)

    def invoke(operation):
        barrier.wait()
        try:
            return ("success", operation())
        except Exception as error:  # captured for deterministic transition assertions
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as executor:
        left = executor.submit(invoke, first)
        right = executor.submit(invoke, second)
        return left.result(), right.result()


def test_two_sqlite_connections_cannot_accept_same_proposal_twice(tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    first = SQLiteRepository(database)
    second = SQLiteRepository(database)
    event = first.save_event("event-1", "Wedding", None, problem_data())
    assert event is not None
    base_plan = accept_fixture_plan(first, "event-1", problem_data(), event["revision"])
    _, delta, result = make_proposal()
    proposal = first.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    repair_id = str(proposal["repairId"])

    results = _run_two_concurrently(
        lambda: first.accept_repair("event-1", repair_id, event["revision"]),
        lambda: second.accept_repair("event-1", repair_id, event["revision"]),
    )

    assert sum(result[0] == "success" for result in results) == 1
    failure = next(result[1] for result in results if result[0] == "error")
    assert isinstance(failure, StoreConflictError)
    latest = SQLiteRepository(database).get_event("event-1")
    history = SQLiteRepository(database).list_repairs("event-1")[0]
    assert latest is not None and latest["revision"] == event["revision"] + 1
    assert history["decision"] == "ACCEPTED"
    assert latest["latestAcceptedPlan"]["problem"] == latest["problem"]  # type: ignore[index]


def test_accept_and_reject_race_has_one_terminal_transition(tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    first = SQLiteRepository(database)
    second = SQLiteRepository(database)
    event = first.save_event("event-1", "Wedding", None, problem_data())
    assert event is not None
    base_plan = accept_fixture_plan(first, "event-1", problem_data(), event["revision"])
    _, delta, result = make_proposal()
    proposal = first.save_repair(
        "event-1", delta, result, str(base_plan["id"]), source_revision=event["revision"]
    )
    assert proposal is not None
    repair_id = str(proposal["repairId"])

    results = _run_two_concurrently(
        lambda: first.accept_repair("event-1", repair_id, event["revision"]),
        lambda: second.reject_repair("event-1", repair_id),
    )

    assert sum(result[0] == "success" for result in results) == 1
    failure = next(result[1] for result in results if result[0] == "error")
    assert isinstance(failure, StoreConflictError)
    reopened = SQLiteRepository(database)
    latest = reopened.get_event("event-1")
    decision = reopened.list_repairs("event-1")[0]["decision"]
    assert decision in {"ACCEPTED", "REJECTED"}
    assert latest is not None
    if decision == "ACCEPTED":
        assert latest["revision"] == event["revision"] + 1
        assert latest["latestAcceptedPlan"]["problem"] == latest["problem"]  # type: ignore[index]
    else:
        assert latest["revision"] == event["revision"]
        assert latest["latestAcceptedPlan"]["id"] == base_plan["id"]  # type: ignore[index]


def test_concurrent_plan_and_repair_acceptance_never_publish_mismatched_state(
    tmp_path: Path,
) -> None:
    database = tmp_path / "local.sqlite3"
    first = SQLiteRepository(database)
    second = SQLiteRepository(database)
    raw_problem = problem_data()
    event = first.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None
    accepted_base = accept_fixture_plan(first, "event-1", raw_problem, event["revision"])
    base_solution = solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json")))
    ordinary_plan = first.save_plan("event-1", raw_problem, base_solution)
    assert ordinary_plan is not None
    _, delta, result = make_proposal()
    proposal = first.save_repair(
        "event-1", delta, result, str(accepted_base["id"]), source_revision=event["revision"]
    )
    assert proposal is not None

    results = _run_two_concurrently(
        lambda: first.accept_plan("event-1", str(ordinary_plan["id"]), event["revision"]),
        lambda: second.accept_repair("event-1", str(proposal["repairId"]), event["revision"]),
    )

    assert sum(status == "success" for status, _ in results) == 1
    failure = next(value for status, value in results if status == "error")
    assert isinstance(failure, StoreConflictError)
    reopened = SQLiteRepository(database)
    latest = reopened.get_event("event-1")
    accepted = reopened.latest_accepted_plan("event-1")
    assert latest is not None and accepted is not None
    assert accepted["problem"] == latest["problem"]
    if latest["revision"] == event["revision"]:
        assert accepted["id"] == ordinary_plan["id"]
    else:
        assert latest["revision"] == event["revision"] + 1
        assert accepted["id"] == proposal["resultPlanId"]


def test_concurrent_revision_writes_allow_only_one_stale_writer(tmp_path: Path) -> None:
    database = tmp_path / "local.sqlite3"
    first = SQLiteRepository(database)
    second = SQLiteRepository(database)
    raw_problem = problem_data()
    event = first.save_event("event-1", "Wedding", None, raw_problem)
    assert event is not None

    results = _run_two_concurrently(
        lambda: first.save_event(
            "event-1", "First concurrent edit", None, raw_problem,
            expected_revision=event["revision"],
        ),
        lambda: second.save_event(
            "event-1", "Second concurrent edit", None, raw_problem,
            expected_revision=event["revision"],
        ),
    )

    assert sum(result[0] == "success" for result in results) == 1
    failure = next(result[1] for result in results if result[0] == "error")
    assert isinstance(failure, StoreConflictError)
    restored = SQLiteRepository(database).get_event("event-1")
    assert restored is not None
    assert restored["revision"] == event["revision"] + 1
    assert restored["name"] in {"First concurrent edit", "Second concurrent edit"}


def test_previous_sqlite_schema_migrates_without_losing_records(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite3"
    raw_problem = problem_data()
    candidate_problem, delta, repair_result = make_proposal()
    base_solution = solution_to_dict(solve(load_problem(FIXTURES / "tiny_feasible.json")))
    base_plan_id = "legacy-plan-base"
    candidate_plan_id = "legacy-plan-candidate"
    repair_id = "legacy-repair"
    created_at = "2026-12-18T12:00:00+00:00"

    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE events (
              event_id TEXT PRIMARY KEY, name TEXT NOT NULL, event_date TEXT,
              problem_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
              revision INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE households (
              event_id TEXT NOT NULL, household_id TEXT NOT NULL, name TEXT NOT NULL,
              side TEXT NOT NULL, tier TEXT NOT NULL, pinned_table_id TEXT,
              guest_ids_json TEXT NOT NULL, PRIMARY KEY(event_id, household_id),
              FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
            );
            CREATE TABLE guests (
              event_id TEXT NOT NULL, guest_id TEXT NOT NULL, household_id TEXT NOT NULL,
              name TEXT NOT NULL, age INTEGER, needs_json TEXT NOT NULL,
              PRIMARY KEY(event_id, guest_id),
              FOREIGN KEY(event_id, household_id)
                REFERENCES households(event_id, household_id) ON DELETE CASCADE
            );
            CREATE TABLE hall_tables (
              event_id TEXT NOT NULL, table_id TEXT NOT NULL, data_json TEXT NOT NULL,
              PRIMARY KEY(event_id, table_id),
              FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
            );
            CREATE TABLE rules (
              event_id TEXT NOT NULL, rule_id TEXT NOT NULL, kind TEXT NOT NULL,
              data_json TEXT NOT NULL,
              PRIMARY KEY(event_id, rule_id),
              FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
            );
            CREATE TABLE plans (
              plan_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, version INTEGER NOT NULL,
              status TEXT NOT NULL, problem_json TEXT NOT NULL, solution_json TEXT NOT NULL,
              accepted INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
              FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE
            );
            CREATE INDEX plans_by_event ON plans(event_id, version DESC);
            CREATE TABLE repair_history (
              repair_id TEXT PRIMARY KEY, event_id TEXT NOT NULL, plan_id TEXT,
              resulting_plan_id TEXT, delta_json TEXT NOT NULL, result_json TEXT NOT NULL,
              created_at TEXT NOT NULL,
              FOREIGN KEY(event_id) REFERENCES events(event_id) ON DELETE CASCADE,
              FOREIGN KEY(plan_id) REFERENCES plans(plan_id) ON DELETE SET NULL,
              FOREIGN KEY(resulting_plan_id) REFERENCES plans(plan_id) ON DELETE SET NULL
            );
            CREATE INDEX repairs_by_event ON repair_history(event_id, created_at DESC);
            """
        )
        connection.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?)",
            ("event-legacy", "Legacy wedding", "2027-02-14", json.dumps(raw_problem),
             created_at, created_at, 7),
        )
        connection.execute(
            "INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
            (base_plan_id, "event-legacy", 1, "optimal", json.dumps(raw_problem),
             json.dumps(base_solution), 1, created_at),
        )
        connection.execute(
            "INSERT INTO plans VALUES(?,?,?,?,?,?,?,?)",
            (candidate_plan_id, "event-legacy", 2, "optimal", json.dumps(candidate_problem),
             json.dumps(repair_result["solution"]), 0, created_at),
        )
        connection.execute(
            "INSERT INTO repair_history VALUES(?,?,?,?,?,?,?)",
            (repair_id, "event-legacy", base_plan_id, candidate_plan_id,
             json.dumps(delta), json.dumps(repair_result), created_at),
        )

    migrated = SQLiteRepository(database)
    with migrated._connect() as connection:
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(repair_history)").fetchall()
        }
    event = migrated.get_event("event-legacy")
    plans = migrated.list_plans("event-legacy")
    repairs = migrated.list_repairs("event-legacy")

    assert {"source_revision", "decision"} <= columns
    assert event is not None and event["revision"] == 7
    assert event["problem"] == raw_problem
    assert event["latestAcceptedPlan"]["id"] == base_plan_id  # type: ignore[index]
    assert {plan["id"] for plan in plans} == {base_plan_id, candidate_plan_id}
    assert len(repairs) == 1
    assert repairs[0]["repairId"] == repair_id
    assert repairs[0]["decision"] == "LEGACY"
    assert repairs[0]["sourceRevision"] is None
    assert repairs[0]["planId"] == base_plan_id
    assert repairs[0]["resultPlanId"] == candidate_plan_id
    assert repairs[0]["result"] == repair_result


def test_database_error_is_reported_as_store_error(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    with repository._connect() as connection:
        connection.execute("DROP TABLE events")

    with pytest.raises(StoreError):
        repository.list_events()
