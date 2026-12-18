"""Local HTTP adapter for the Python solver and SQLite development repository."""

from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

solver_dir = Path(__file__).resolve().parents[1] / "solver"
repo_dir = solver_dir.parent
sys.path.insert(0, str(solver_dir))

from application import handle_json_request  # noqa: E402
from seating.io import ValidationError  # noqa: E402
from store import CommittedResponseError, SQLiteRepository, StoreConflictError, StoreError  # noqa: E402

database_path = Path(os.environ.get("SHAADI_DB_PATH", repo_dir / ".local" / "shaadi.sqlite3"))
repository = SQLiteRepository(database_path)


class SolverRequestHandler(BaseHTTPRequestHandler):
    """Handle local solver operations and event persistence without logging payloads."""

    def do_GET(self) -> None:  # noqa: N802
        parts = [unquote(part) for part in urlsplit(self.path).path.strip("/").split("/") if part]
        try:
            if parts == ["events"]:
                self._send(200, {"events": repository.list_events()})
            elif len(parts) == 2 and parts[0] == "events":
                event = repository.get_event(parts[1])
                self._send(200 if event else 404, {"event": event} if event else {"error": {"code": "not_found"}})
            elif len(parts) == 3 and parts[0] == "events" and parts[2] == "plans":
                self._send(200, {"plans": repository.list_plans(parts[1])})
            elif len(parts) == 3 and parts[0] == "events" and parts[2] == "repairs":
                self._send(200, {"repairs": repository.list_repairs(parts[1])})
            else:
                self._send(404, {"error": {"code": "not_found"}})
        except StoreError:
            self._send(500, {"error": {"code": "persistence_error", "message": "Local data could not be loaded."}})

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api":
            body = self._read_body()
            if body is None:
                return
            status, payload = handle_json_request(body)
            self._send(status, payload)
            return
        self._handle_persistence("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_persistence("PUT")

    def _handle_persistence(self, method: str) -> None:
        parts = [unquote(part) for part in urlsplit(self.path).path.strip("/").split("/") if part]
        body_text = self._read_body()
        if body_text is None:
            return
        try:
            body = json.loads(body_text)
            if not isinstance(body, dict):
                self._send(400, {"error": {"code": "invalid_request"}})
                return
            if method == "POST" and parts == ["events"]:
                event_id = body.get("id", body.get("eventId"))
                name = body.get("name")
                problem = body.get("problem")
                if not isinstance(event_id, str) or not isinstance(name, str) or not isinstance(problem, dict):
                    self._send(400, {"error": {"code": "invalid_request"}})
                    return
                event = repository.save_event(event_id, name, self._optional_string(body.get("date")), problem)
                self._send(201, {"event": event})
            elif method == "PUT" and len(parts) == 2 and parts[0] == "events":
                name, problem = body.get("name"), body.get("problem")
                revision = body.get("revision")
                if (
                    not isinstance(name, str)
                    or not isinstance(problem, dict)
                    or isinstance(revision, bool)
                    or not isinstance(revision, int)
                    or revision < 1
                ):
                    self._send(400, {"error": {"code": "invalid_request"}})
                    return
                event = repository.save_event(
                    parts[1], name, self._optional_string(body.get("date")), problem,
                    expected_revision=revision,
                )
                self._send(200 if event else 404, {"event": event} if event else {"error": {"code": "not_found"}})
            elif method == "POST" and len(parts) == 3 and parts[0] == "events" and parts[2] == "plans":
                problem, solution = body.get("problem"), body.get("solution")
                if not isinstance(problem, dict) or not isinstance(solution, dict):
                    self._send(400, {"error": {"code": "invalid_request"}})
                    return
                accepted = body.get("accepted") is True
                revision = body.get("revision")
                if accepted and (
                    isinstance(revision, bool) or not isinstance(revision, int) or revision < 1
                ):
                    self._send(400, {"error": {"code": "revision_required"}})
                    return
                plan = repository.save_plan(
                    parts[1], problem, solution, accepted=accepted,
                    expected_revision=revision if isinstance(revision, int) else None,
                )
                self._send(201 if plan else 404, {"plan": plan} if plan else {"error": {"code": "not_found"}})
            elif method == "POST" and len(parts) == 5 and parts[0] == "events" and parts[2] == "plans" and parts[4] == "accept":
                revision = body.get("revision")
                if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                    self._send(400, {"error": {"code": "revision_required"}})
                    return
                plan = repository.accept_plan(parts[1], parts[3], revision)
                self._send(200 if plan else 404, {"plan": plan} if plan else {"error": {"code": "not_found"}})
            elif method == "POST" and len(parts) == 3 and parts[0] == "events" and parts[2] == "repairs":
                delta, result = body.get("delta"), body.get("result")
                if not isinstance(delta, dict) or not isinstance(result, dict):
                    self._send(400, {"error": {"code": "invalid_request"}})
                    return
                source_revision = body.get("sourceRevision")
                if isinstance(source_revision, bool) or not isinstance(source_revision, int) or source_revision < 1:
                    self._send(400, {"error": {"code": "invalid_request"}})
                    return
                history = repository.save_repair(
                    parts[1], delta, result, self._optional_string(body.get("planId")),
                    self._optional_string(body.get("resultPlanId")), source_revision,
                )
                self._send(201 if history else 404, {"repair": history} if history else {"error": {"code": "not_found"}})
            elif method == "POST" and len(parts) == 5 and parts[0] == "events" and parts[2] == "repairs":
                repair_id, action = parts[3], parts[4]
                if action == "accept":
                    revision = body.get("revision")
                    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
                        self._send(400, {"error": {"code": "invalid_request"}})
                        return
                    accepted = repository.accept_repair(parts[1], repair_id, revision)
                    self._send(200 if accepted else 404, accepted or {"error": {"code": "not_found"}})
                elif action == "reject":
                    rejected = repository.reject_repair(parts[1], repair_id)
                    self._send(200 if rejected else 404, {"repair": rejected} if rejected else {"error": {"code": "not_found"}})
                else:
                    self._send(404, {"error": {"code": "not_found"}})
            else:
                self._send(404, {"error": {"code": "not_found"}})
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send(400, {"error": {"code": "malformed_json"}})
        except ValidationError as error:
            self._send(400, {"error": {"code": "validation_error", "issues": [
                {"code": issue.code, "message": issue.message, "resolutions": list(issue.resolutions)}
                for issue in error.issues
            ]}})
        except StoreConflictError:
            self._send(409, {"error": {
                "code": "revision_conflict",
                "message": "The event or current plan changed; reload the latest state before retrying.",
            }})
        except CommittedResponseError:
            self._send(500, {"error": {
                "code": "acceptance_committed_response_unavailable",
                "message": "The acceptance committed, but its result could not be loaded. Reload the event before retrying.",
                "committed": True,
            }})
        except StoreError:
            self._send(500, {"error": {"code": "persistence_error", "message": "Local data could not be saved."}})

    def _read_body(self) -> str | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > 2_000_000:
                self._send(413, {"error": {"code": "payload_too_large"}})
                return None
            return self.rfile.read(length).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            self._send(400, {"error": {"code": "malformed_json"}})
            return None

    @staticmethod
    def _optional_string(value: object) -> str | None:
        return value if isinstance(value, str) else None

    def _send(self, status: int, payload: dict[str, object]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: object) -> None:
        print(f"local app: {self.command} {urlsplit(self.path).path} {args[1] if len(args) > 1 else ''}")


if __name__ == "__main__":
    address = (
        os.environ.get("SOLVER_HOST", "127.0.0.1"),
        int(os.environ.get("SOLVER_PORT", "8765")),
    )
    print(f"Local solver and data service listening on http://{address[0]}:{address[1]}")
    ThreadingHTTPServer(address, SolverRequestHandler).serve_forever()
