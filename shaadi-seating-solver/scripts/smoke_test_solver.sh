#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image_name="${SOLVER_IMAGE:-shaadi-seating-solver:py312-arm64}"
fixture_path="${FIXTURE:-${repo_root}/fixtures/wedding_400.json}"
small_fixture_path="${SMALL_FIXTURE:-${repo_root}/fixtures/tiny_feasible.json}"
infeasible_fixture_path="${INFEASIBLE_FIXTURE:-${repo_root}/fixtures/no_accessible_table.json}"
repair_delta_path="${REPAIR_DELTA:-${repo_root}/fixtures/late_small_family.json}"
smoke_script="${repo_root}/scripts/smoke_test_solver.py"
fixture_path="$(cd "$(dirname "${fixture_path}")" && pwd)/$(basename "${fixture_path}")"
small_fixture_path="$(cd "$(dirname "${small_fixture_path}")" && pwd)/$(basename "${small_fixture_path}")"
infeasible_fixture_path="$(cd "$(dirname "${infeasible_fixture_path}")" && pwd)/$(basename "${infeasible_fixture_path}")"
repair_delta_path="$(cd "$(dirname "${repair_delta_path}")" && pwd)/$(basename "${repair_delta_path}")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required to run the Linux image smoke test." >&2
  exit 2
fi

if ! docker image inspect "${image_name}" >/dev/null 2>&1; then
  echo "Image ${image_name} was not found. Run scripts/build_solver.sh first." >&2
  exit 2
fi

docker run --rm \
  --platform linux/arm64 \
  --volume "${fixture_path}:/tmp/wedding_400.json:ro" \
  --volume "${small_fixture_path}:/tmp/tiny_feasible.json:ro" \
  --volume "${infeasible_fixture_path}:/tmp/no_accessible_table.json:ro" \
  --volume "${repair_delta_path}:/tmp/late_small_family.json:ro" \
  --volume "${smoke_script}:/tmp/smoke_test_solver.py:ro" \
  --entrypoint python \
  "${image_name}" \
  /tmp/smoke_test_solver.py \
  --fixture /tmp/wedding_400.json \
  --small-fixture /tmp/tiny_feasible.json \
  --infeasible-fixture /tmp/no_accessible_table.json \
  --repair-delta /tmp/late_small_family.json
