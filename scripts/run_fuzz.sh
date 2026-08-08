#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${PROJECT_ROOT}/build-fuzz"
CORPUS_DIR="${PROJECT_ROOT}/results/fuzz/corpus"
ARTIFACT_DIR="${PROJECT_ROOT}/results/fuzz/artifacts"
LOG_DIR="${PROJECT_ROOT}/results/fuzz/logs"
FUZZ_SECONDS="${LOB_FUZZ_SECONDS:-60}"
FUZZ_JOBS="${LOB_FUZZ_JOBS:-1}"
CMAKE_TOOL_OVERRIDES=()

if [[ ! "${FUZZ_SECONDS}" =~ ^[1-9][0-9]*$ ]]; then
  echo "LOB_FUZZ_SECONDS must be a positive integer" >&2
  exit 2
fi
if [[ ! "${FUZZ_JOBS}" =~ ^[1-9][0-9]*$ ]]; then
  echo "LOB_FUZZ_JOBS must be a positive integer" >&2
  exit 2
fi
if [[ -n "${AR:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_AR=${AR}")
fi
if [[ -n "${RANLIB:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_RANLIB=${RANLIB}")
fi

cmake \
  --fresh \
  -S "${PROJECT_ROOT}" \
  -B "${BUILD_DIR}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Debug \
  -DLOB_BUILD_TESTS=OFF \
  -DLOB_BUILD_BENCHMARKS=OFF \
  -DLOB_BUILD_PYTHON_BINDINGS=OFF \
  -DLOB_BUILD_FUZZERS=ON \
  -DLOB_ENABLE_SANITIZERS=ON \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${BUILD_DIR}" --target fuzz_book

cmake -E make_directory "${CORPUS_DIR}" "${ARTIFACT_DIR}" "${LOG_DIR}"
cmake -E copy_directory "${PROJECT_ROOT}/engine/tests/fuzz_corpus" "${CORPUS_DIR}"

FUZZ_ARGS=(
  "${CORPUS_DIR}"
  "-artifact_prefix=${ARTIFACT_DIR}/"
  "-max_total_time=${FUZZ_SECONDS}"
  -max_len=4096
  -timeout=10
  -rss_limit_mb=4096
  -print_final_stats=1
  -verbosity=0
)
if ((FUZZ_JOBS > 1)); then
  FUZZ_ARGS+=("-jobs=${FUZZ_JOBS}" "-workers=${FUZZ_JOBS}")
fi

cd "${LOG_DIR}"
"${BUILD_DIR}/fuzz_book" "${FUZZ_ARGS[@]}"
