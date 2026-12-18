"""Tests for the local SQLite event and plan repository."""

from __future__ import annotations

from pathlib import Path

import pytest

from seating.cpsat import solve
from seating.io import ValidationError, load_problem, problem_to_dict, solution_to_dict
from seating.model import Solution
from store import SQLiteRepository, StoreConflictError, StoreError

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def make_repository(tmp_path: Path) -> SQLiteRepository:
    return SQLiteRepository(tmp_path / "local.sqlite3")


def problem_data() -> dict[str, object]:
    return problem_to_dict(load_problem(FIXTURES / "tiny_feasible.json"))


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
    repository.save_event("event-1", "Wedding", None, raw_problem)
    feasible = solve(problem)
    accepted = repository.save_plan(
        "event-1", raw_problem, solution_to_dict(feasible), accepted=True
    )
    failed = Solution(status="error", engine="cpsat", seed=42)
    repository.save_plan("event-1", raw_problem, solution_to_dict(failed))

    assert accepted is not None and accepted["accepted"] is True
    assert repository.latest_accepted_plan("event-1")["id"] == accepted["id"]  # type: ignore[index]
    assert len(repository.list_plans("event-1")) == 2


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


def test_database_error_is_reported_as_store_error(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    with repository._connect() as connection:
        connection.execute("DROP TABLE events")

    with pytest.raises(StoreError):
        repository.list_events()
