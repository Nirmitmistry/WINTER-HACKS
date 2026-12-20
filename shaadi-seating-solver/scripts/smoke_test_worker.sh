#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image_name="${SOLVER_IMAGE:-shaadi-seating-solver:py312-arm64}"
fixture_path="${FIXTURE:-${repo_root}/fixtures/wedding_400.json}"
worker_script="${repo_root}/scripts/smoke_test_worker.py"
fixture_path="$(cd "$(dirname "${fixture_path}")" && pwd)/$(basename "${fixture_path}")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required to run the ARM64 worker smoke test." >&2
  exit 2
fi
if ! docker image inspect "${image_name}" >/dev/null 2>&1; then
  echo "Image ${image_name} was not found. Run scripts/build_solver.sh first." >&2
  exit 2
fi

docker run --rm \
  --platform linux/arm64 \
  --stop-timeout 10 \
  --env PYTHONPATH=/var/task \
  --tmpfs /tmp:rw,noexec,nosuid,size=2048m \
  --volume "${fixture_path}:/tmp/wedding_400.json:ro" \
  --volume "${worker_script}:/tmp/smoke_test_worker.py:ro" \
  --entrypoint python \
  "${image_name}" \
  /tmp/smoke_test_worker.py --fixture /tmp/wedding_400.json
