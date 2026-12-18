# Local development persistence

The local Python HTTP adapter owns the SQLite development database. The React app
uses this adapter for event data and plan history; solver requests continue through
the existing `/api` application boundary. Solver modules do not import or depend on
the repository layer.

## Storage

By default, data is stored in `.local/shaadi.sqlite3` at the project root. `.local/`
is ignored by Git. Set `SHAADI_DB_PATH` to use a different database file. SQLite is
included in Python's standard library, so persistence adds no runtime dependency.

The repository stores events, validated household/guest relationships, tables,
rules, immutable plan snapshots, and repair history. Event edits replace the event's
child records in one transaction after the complete solver problem has passed
`problem_from_dict` validation. Foreign keys also protect child records. Plan
assignments with a feasible/optimal status are independently checked before saving.

A feasible repair is persisted as a separate unaccepted candidate plan and a
pending repair-history record containing its `sourceRevision`; creating the
proposal does not change the active event problem, revision or accepted-plan
pointer. Existing SQLite databases are migrated additively with nullable
`source_revision` and a `decision` column; old history rows are labeled `LEGACY`.
Rejecting a proposal only records `REJECTED`. Acceptance requires explicit UI
confirmation, checks that the current event revision still equals the proposal's
source revision, and independently verifies the candidate again. One SQLite
transaction publishes the new event problem and child records, increments the
revision, makes the candidate plan accepted, clears the former accepted pointer,
and records `ACCEPTED` in repair history. Any failed check or write rolls back the
whole transaction. A proposal restored after refresh remains pending; it is never
accepted implicitly. Failed solver outcomes remain history and cannot replace the
accepted plan.

Ordinary plan acceptance also requires the caller's expected event revision. The
plan must belong to the event and its normalized problem must match the current
event problem. The store guards the revision and problem inside the write
transaction before changing accepted flags. Reaccepting the current plan is
idempotent. A plan with an older version than the currently accepted plan returns
a revision conflict and cannot replace it, even when both plans were created for
the same event revision and problem.

A feasible repair proposal must identify the event's currently accepted base plan.
That plan ID is persisted in repair history and must still be the accepted plan
when the proposal is accepted. If another plan is accepted first, the proposal is
stale and must be rejected and recomputed; the store never rebases it automatically.

## Run locally

From the repository root, start the Python adapter and Vite in separate terminals:

```bash
solver/.venv/bin/python scripts/dev_solver_server.py
npm run dev
```

The app opens the most recently updated event, or seeds a first event from the
selected synthetic demo fixture. Create additional events from the fixture selector.
Guest, household, hall, and rule edits are saved after a short debounce. Saved plans
can be reopened and explicitly accepted. Repair proposals are saved separately;
review them in repair history, then explicitly accept or reject them.

This is local development persistence only. It has no authentication, encryption,
cloud backup, concurrency policy beyond SQLite transactions, or deployment adapter.
Do not use it as a production wedding-data store.
