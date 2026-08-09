#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
RELEASE_BUILD_DIR="${PROJECT_ROOT}/build-soak"
SANITIZER_BUILD_DIR="${PROJECT_ROOT}/build-soak-sanitize"
RESULT_DIR="${PROJECT_ROOT}/results/stress"
OPERATIONS="${LOB_SOAK_OPERATIONS:-10000000}"
CMAKE_TOOL_OVERRIDES=()

if [[ ! "${OPERATIONS}" =~ ^[1-9][0-9]*$ ]] || (( OPERATIONS < 10000000 )); then
  echo "LOB_SOAK_OPERATIONS must be an integer of at least 10000000" >&2
  exit 2
fi
if [[ -n "${AR:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_AR=${AR}")
fi
if [[ -n "${RANLIB:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_RANLIB=${RANLIB}")
fi

cmake -E make_directory "${RESULT_DIR}"

cmake \
  --fresh \
  -S "${PROJECT_ROOT}" \
  -B "${RELEASE_BUILD_DIR}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DLOB_BUILD_TESTS=OFF \
  -DLOB_BUILD_BENCHMARKS=OFF \
  -DLOB_BUILD_PYTHON_BINDINGS=OFF \
  -DLOB_BUILD_SOAK=ON \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${RELEASE_BUILD_DIR}" --target lob_soak
"${RELEASE_BUILD_DIR}/lob_soak" \
  "--operations=${OPERATIONS}" \
  2>&1 | tee "${RESULT_DIR}/soak_release.txt"

cmake \
  --fresh \
  -S "${PROJECT_ROOT}" \
  -B "${SANITIZER_BUILD_DIR}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Debug \
  -DLOB_BUILD_TESTS=OFF \
  -DLOB_BUILD_BENCHMARKS=OFF \
  -DLOB_BUILD_PYTHON_BINDINGS=OFF \
  -DLOB_BUILD_SOAK=ON \
  -DLOB_ENABLE_SANITIZERS=ON \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${SANITIZER_BUILD_DIR}" --target lob_soak
ASAN_OPTIONS="detect_leaks=1:halt_on_error=1" \
UBSAN_OPTIONS="halt_on_error=1:print_stacktrace=1" \
  "${SANITIZER_BUILD_DIR}/lob_soak" \
    "--operations=${OPERATIONS}" \
    2>&1 | tee "${RESULT_DIR}/soak_sanitized.txt"
