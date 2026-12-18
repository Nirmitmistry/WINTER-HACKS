# Python Solver API Contract

This document records the pure Python solver/application contract and its Lambda adapter. `solver/application.py` parses operation requests and returns solver results; `solver/handlers/api.py` adapts API Gateway proxy events to JSON HTTP responses without importing AWS SDKs. Neither boundary implements authentication, persistence, or asynchronous job management. The separate local development HTTP adapter in `scripts/dev_solver_server.py` implements SQLite event, plan, and repair-history persistence through `solver/store.py`, but has no authentication and is not a cloud persistence implementation. The proposed cloud repository and job layer remain unimplemented.

## Implemented entry points

The pure Python core is the backend boundary:

| Operation | Implemented entry point | Input | Result |
|---|---|---|---|
| Parse and validate | `seating.io.problem_from_dict` | A JSON-decoded `Problem` object | `Problem`; raises `ValidationError` on invalid input |
| Normalize derived values | `seating.physics.apply_hall_physics` (also applied by normal parsing and solver entry points) | `Problem` | Normalized `Problem` with table physics and household size/seat cost |
| Optimize | `seating.cpsat.solve` | `Problem`, optional previous solution, variant and repair options | `Solution` |
| Independently verify | `seating.verify.verify` | `Problem`, assignments map | List of `Violation` records |
| Repair | `seating.repair.repair` | `Problem`, previous `Solution`, `Delta` | `RepairResult` Python dataclass |
| Explain | `seating.explain.explain_plan`, `explain_household`, `attach_explanations` | `Problem`, `Solution` or assignments | Explanation records / enriched `Solution` |
| Diagnose | `seating.explain.diagnose` | `Problem` | `Diagnostics` |
| Application dispatch | `application.handle_request`, `handle_json_request` | Operation envelope as JSON object/body | HTTP status and JSON-compatible response |
| Lambda adapter | `handlers.api.lambda_handler` | API Gateway proxy event | API Gateway proxy response |

`solve` currently invokes CP-SAT; the `heuristic` engine name in the shared data model is not an implemented fallback. The application layer does not select among multiple profiles, persist results, authenticate callers, or manage asynchronous job status.

## Problem input

`problem_from_dict` accepts a JSON object. It defaults `version` to `1`, `seed` to `42`, `hall.sources` and top-level arrays to empty arrays, table defaults, weights, and options as described in [DATA_MODEL.md](DATA_MODEL.md). For a useful seating problem, provide all `guests`, `households`, and `tables`; household records refer to guest IDs. Table, household, and guest IDs must be unique within their respective entity types. IDs are opaque strings; display names and table labels are not identifiers.

```json
{
  "version": 1,
  "seed": 42,
  "hall": {"sources": []},
  "tables": [{"id": "T01", "label": "Table 1", "pos": {"x": 1, "y": 1}, "capacity": 10, "wheelchairBays": 1, "accessible": true}],
  "households": [{"id": "H01", "name": "Family", "guestIds": ["G01"], "side": "bride", "tier": "normal", "splittable": false, "size": 0, "seatCost": 0}],
  "guests": [{"id": "G01", "name": "Guest", "householdId": "H01", "needs": []}],
  "rules": [],
  "weights": {"tier": {"critical": 3, "high": 2, "normal": 1}, "fairNormal": 50, "fairCritical": 200, "affinity": 10, "slack": 5, "move": 100},
  "options": {"timeLimitSec": 20, "workers": 2, "variants": ["balanced", "warmth_first", "affinity_first"], "draughtThreshold": 0.3, "wheelchairSeatCost": 2}
}
```

Although the compact `Problem` example in DATA_MODEL.md omits the `guests` array, the implemented parser expects it (empty is allowed only when there are no household guest references). The `Problem` serialized by `problem_to_dict` includes guests. The frontend should send the canonical complete structure.

### Derived values

`problem_from_dict(..., normalize=True)` validates the structure and normalizes it. `seatCost` is recomputed from the household’s guest records using `options.wheelchairSeatCost` per wheelchair guest and one slot per other guest. `size` is recomputed from guest membership. A wheelchair guest therefore costs two seats by default; accessible table bay limits are checked separately. Do not treat caller-supplied `size` or `seatCost` as authoritative. Hall physics computes table draught and warmth from source geometry, except that `warmthOverride` supplies warmth. The formulas and thresholds are specified in [DATA_MODEL.md](DATA_MODEL.md) and implemented in `physics.py`.

## Optimization profiles and solution output

`solve(problem, variant=...)` accepts exactly one profile per call: `balanced`, `warmth_first`, or `affinity_first`. `options.variants` is validated and serialized as configuration, but `solve` does not run all profiles or choose the best result. That selection/orchestration is not implemented.

The implemented objective scaling is: `balanced` uses configured weights; `warmth_first` doubles tier and fairness weights and halves affinity; `affinity_first` multiplies affinity by four and halves fairness. These are solver objective preferences only. None of the profiles changes hard constraints.

Use `solution_to_dict` for the implemented JSON serialization. The output shape is:

```json
{
  "status": "optimal",
  "engine": "cpsat",
  "seed": 42,
  "assignments": {"H01": "T01"},
  "metrics": {"violations": 0, "avgWarmth": 50.0, "minWarmthNormal": 50, "minWarmthCritical": 0, "freeSeats": 9, "tablesWithSlack": 1, "solveMs": 10},
  "explanations": {"H01": {"table": "T01", "warmthRank": 1, "whyNotBetter": []}},
  "diagnostics": null
}
```

Statuses are `optimal`, `feasible`, `infeasible`, and `error`. `infeasible` means the solver proved no assignment under the hard constraints; it is a business result with diagnostics, not an infrastructure failure. `error` includes unresolved/unknown time-limited solves and solver/model errors; it must not be displayed as proven infeasibility. For an infeasible `Solution`, assignments are empty and `diagnostics` may explain blocking constraints. For a feasible/optimal result, the independent verifier must accept all assignments before the application saves or presents a committed plan.

`ValidationError.issues` is a list of `ValidationIssue` values: `code`, `message`, and optional `resolutions`. The code is a machine-readable category (for example `invalid_type`, `duplicate_id`, `unknown_household`, `unknown_table`, or `conflicting_rules`); messages include a field path or offending identifier. The implemented adapter returns:

```json
{"error": {"code": "validation_error", "issues": [{"code": "invalid_type", "message": "tables[0].capacity must be an integer", "resolutions": []}]}}
```

Malformed JSON returns HTTP 400 with `error.code = malformed_json`. Structural and semantic request errors return HTTP 400 with `error.code = validation_error`. A feasibility diagnosis requested for a proven-feasible problem returns 409; if feasibility is unknown, diagnosis returns 503 with `solver_unknown`. Unexpected runtime failures return a sanitized HTTP 500 `solver_runtime_error`. Solver `status = error` and proven infeasibility remain Solution/RepairResult data and are not converted to exceptions.

## Application request envelope

The operation field selects one of four operations. Problem objects follow the canonical schema above. The solve response is the direct `Solution` object; repair returns the direct `RepairResult` object. Explain and diagnose return a wrapper for their respective maps.

### Solve

```json
{"operation":"solve","variant":"balanced","problem":{"version":1,"seed":42,"hall":{"sources":[]},"tables":[],"households":[],"guests":[],"rules":[]}}
```

The example is only an envelope illustration; a non-empty solvable problem is required for assignments. Response is the documented `Solution` shape, with independently verified assignments and explanations attached when feasible.

### Repair

```json
{"operation":"repair","problem":{},"previousSolution":{},"delta":{"kind":"cancel","payload":{"householdId":"H01"},"receivedAt":"2026-12-17T12:00:00Z"}}
```

Response uses the complete `RepairResult` shape: status, updated problem, solution, diff, previous/updated assignments, affected count, deactivated rules, and summary. A PROPOSED result is independently verified before it is returned.

### Explain and diagnose

```json
{"operation":"explain","problem":{},"solution":{}}
{"operation":"diagnose","problem":{}}
```

Explain requires a feasible/optimal solution that passes the verifier and responds as `{"explanations":{"H01":{"table":"T01","warmthRank":1,"whyNotBetter":[]}}}`. Diagnose first runs a feasibility solve and only calls relaxation diagnosis if infeasibility is proven. It responds as `{"diagnostics":{"reasons":[],"suggestions":[],"relaxedGroups":[]}}`; a timeout/error is returned as `solver_unknown`, never as a diagnosis of proven infeasibility.

The Lambda adapter expects an API Gateway proxy event with a string `body` and returns `statusCode`, JSON content-type, and a compact deterministic JSON `body`. This synchronous adapter is for local/service integration only; it does not provide asynchronous job semantics.

## Repair contract

The core delta object is `{ "kind": ..., "payload": {...}, "receivedAt": "ISO-8601 string" }`; `delta_from_dict` validates the kind, object payload, and non-empty timestamp string. Supported kinds are:

| Kind | Payload fields used by `repair` |
|---|---|
| `add_household` | `household` object; optional `guests` and `rules` arrays |
| `resize` | `householdId`; optional `newSize` (positive integer), `addGuests` (guest objects), and `removeGuestIds` (IDs belonging to this household) |
| `cancel` | `householdId` |
| `add_rule` | `rule` object (or the payload itself) |
| `remove_table` | `tableId` |

`RepairResult` has `status` (`PROPOSED`, `INFEASIBLE`, or `ERROR`), updated `problem`, `solution`, `diff`, `previousAssignments`, `updatedAssignments`, `guestsAffected`, `deactivatedRuleIds`, and `summary`. A timeout/unknown repair returns `ERROR`, not `INFEASIBLE`. Protected critical and pinned placements are kept fixed; if their placement cannot be retained, repair returns a manual-intervention infeasible result. `repair_result_to_dict` and `repair_result_from_dict` serialize and parse the full result shape. The direct response is:

```json
{"status": "PROPOSED", "problem": {}, "solution": {}, "diff": {}, "previousAssignments": {}, "updatedAssignments": {}, "guestsAffected": 0, "deactivatedRuleIds": [], "summary": "..."}
```

The application must not persist a `PROPOSED` result as a committed plan without independent verification and planner approval. A proven repair infeasibility includes the `solution.diagnostics` fields described below.

## Explanations and diagnosis

Each household explanation uses the documented shape `{table, warmthRank, whyNotBetter}`. `warmthRank` ranks the chosen placement among theoretically eligible warmer tables that also have actual remaining capacity under the assignments; a full table does not count as currently available. `whyNotBetter` reports blocked warmer candidates and a blocking reason.

`Diagnostics` is `{reasons: string[], suggestions: string[], relaxedGroups: string[]}`. It can identify constraint groups whose *individual probe relaxation* restores feasibility (including wheelchair, draught, separation, together, avoid-table, pins, and capacity). `relaxedGroups` is diagnostic evidence only: the production problem and returned assignments never have these hard rules relaxed. If a probe times out or errors, it is inconclusive and must not be represented as a proven cause. If no single relaxation restores feasibility, diagnosis reports combined/uncertain constraints and planner suggestions rather than claiming a unique culprit.

## Stable serialization rules

- Serialize the dictionaries from `problem_to_dict`, `solution_to_dict`, `delta_to_dict`, and `diff_to_dict`; do not serialize dataclasses with a generic encoder.
- JSON property names use the existing camelCase contract (`guestIds`, `seatCost`, `warmthRank`, `solveMs`). IDs are opaque strings and must be preserved exactly. Names and labels are display text only.
- Assignment maps are keyed by household ID and contain table IDs. Every non-reserved household must appear exactly once in a verified valid plan; reserved tables are unavailable to the solver.
- Property ordering is not semantically significant. Use UTF-8 JSON for transport and measure the encoded byte count, not character count.
- `receivedAt` is currently checked as a non-empty string, not parsed as an ISO-8601 timestamp. The adapter should emit UTC ISO-8601 timestamps with an explicit timezone.
- The local API adapter catches malformed input and runtime exceptions and maps them to HTTP-style status codes. It does not implement idempotency, authentication, persistence, or retry policy.

## 400-guest payload sizing

Measured with the checked-in `fixtures/wedding_400.json`, normalized by `problem_from_dict` and serialized compactly as UTF-8 JSON:

| Payload | Encoded bytes | Approximate size |
|---|---:|---:|
| Problem | 58,825 | 57.4 KiB |
| Solution | 1,775 | 1.7 KiB |
| `{problem, solution}` | 60,624 | 59.2 KiB |

This is a fixture measurement, not a hard maximum. Names, descriptions, rules, and explanations can grow the payload. A repair request includes a prior solution and delta; its result includes a diff, so size it from actual UTF-8 JSON before placing it in an AWS workflow. Keep Step Functions task/state payloads below the 256 KiB service limit with headroom; use an S3 object reference if the request or result approaches the repository’s 200 KiB guidance. See [DEPLOYMENT.md](DEPLOYMENT.md).

## Frontend integration prerequisites

Before UI integration, add authentication, persistence, retries, asynchronous job status, and a deployed packaging/runtime smoke test. Current handlers are synchronous and have no database or identity integration.
