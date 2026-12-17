# solver

Python 3.12 core and Lambda handlers for the Shaadi Seating Solver.

```
solver/
├── seating/
│   ├── model.py        # dataclasses: Problem, Solution, Delta, Diff
│   ├── io.py           # JSON load/dump and validation
│   ├── physics.py      # warmth, draught, accessibility
│   ├── verify.py       # independent verifier + why_not
│   ├── cpsat.py        # primary engine
│   ├── heuristic.py    # fallback engine (stdlib only)
│   ├── repair.py       # tiers 0 to 3 for late changes
│   ├── explain.py      # explanations and infeasibility diagnosis
│   └── cli.py          # python -m seating.cli solve|late-rsvp|verify
├── handlers/           # Lambda entry points: normalize, solve, select_best, repair, verify, diagnose
├── tests/
├── requirements.txt    # runtime (ortools pinned)
├── requirements-dev.txt
└── AGENTS.md
```

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest
python -m seating.cli solve ../fixtures/wedding_400.json
python -m seating.cli late-rsvp ../fixtures/wedding_400.json ../fixtures/late_small_family.json
```

See `docs/SOLVER.md` for the model and `docs/TESTING.md` for the test plan.
