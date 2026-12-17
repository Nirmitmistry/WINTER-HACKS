"""Smoke tests verifying the Python 3.12 solver environment and OR-Tools."""

import sys

from ortools.sat.python import cp_model

import seating


def test_environment_smoke() -> None:
    """Verify Python 3.12+, seating package, and OR-Tools CP-SAT import."""
    assert sys.version_info >= (3, 12)
    assert seating is not None
    model = cp_model.CpModel()
    x = model.new_bool_var("x")
    model.add(x == 1)
    solver = cp_model.CpSolver()
    status = solver.solve(model)
    assert status == cp_model.OPTIMAL
    assert solver.value(x) == 1
