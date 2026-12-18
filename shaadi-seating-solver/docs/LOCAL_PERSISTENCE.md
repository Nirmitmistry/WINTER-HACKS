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
An accepted plan is only changed by an explicit accept operation; failed solver and
repair results are retained as history without replacing it.

## Run locally

From the repository root, start the Python adapter and Vite in separate terminals:

```bash
solver/.venv/bin/python scripts/dev_solver_server.py
npm run dev
```

The app opens the most recently updated event, or seeds a first event from the
selected synthetic demo fixture. Create additional events from the fixture selector.
Guest, household, hall, and rule edits are saved after a short debounce. Saved plans
can be reopened and explicitly accepted. Repair outcomes are recorded in the event's
repair history.

This is local development persistence only. It has no authentication, encryption,
cloud backup, concurrency policy beyond SQLite transactions, or deployment adapter.
Do not use it as a production wedding-data store.
