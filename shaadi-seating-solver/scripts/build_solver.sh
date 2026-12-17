#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
image_name="${SOLVER_IMAGE:-shaadi-seating-solver:py312-arm64}"
target_platform="linux/arm64"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is required to build the Lambda image." >&2
  exit 2
fi

if ! docker buildx version >/dev/null 2>&1; then
  echo "Docker Buildx is required to build the Lambda image." >&2
  exit 2
fi

docker buildx build \
  --platform "${target_platform}" \
  --provenance=false \
  --load \
  --file "${repo_root}/Dockerfile" \
  --tag "${image_name}" \
  "${repo_root}"

image_size_bytes="$(docker image inspect --format='{{.Size}}' "${image_name}")"
image_size_mib="$((image_size_bytes / 1024 / 1024))"

printf 'Built image: %s\n' "${image_name}"
printf 'Build architecture: %s\n' "${target_platform}"
printf 'Image size (uncompressed): %s bytes (%s MiB)\n' \
  "${image_size_bytes}" "${image_size_mib}"
