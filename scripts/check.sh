#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${PROJECT_ROOT}/build"
SANITIZER_BUILD_DIR="${PROJECT_ROOT}/build-sanitize"
CMAKE_TOOL_OVERRIDES=()
PYTHON_CMAKE_OVERRIDE=()

if [[ -n "${AR:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_AR=${AR}")
fi
if [[ -n "${RANLIB:-}" ]]; then
  CMAKE_TOOL_OVERRIDES+=("-DCMAKE_RANLIB=${RANLIB}")
fi
PYTHON_COMMAND="${PYTHON:-}"
if [[ -z "${PYTHON_COMMAND}" && -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
  PYTHON_COMMAND="${PROJECT_ROOT}/.venv/bin/python"
fi
if [[ -n "${PYTHON_COMMAND}" ]]; then
  PYTHON_PATH="$("${PYTHON_COMMAND}" -c 'import sys; print(sys.executable)')"
  PYTHON_CMAKE_OVERRIDE+=("-DPython_EXECUTABLE=${PYTHON_PATH}")
fi

cmake \
  --fresh \
  -S "${PROJECT_ROOT}" \
  -B "${BUILD_DIR}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  "${PYTHON_CMAKE_OVERRIDE[@]}" \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${BUILD_DIR}"
ctest --test-dir "${BUILD_DIR}" --output-on-failure

cmake \
  --fresh \
  -S "${PROJECT_ROOT}" \
  -B "${SANITIZER_BUILD_DIR}" \
  -G Ninja \
  -DCMAKE_BUILD_TYPE=Debug \
  -DLOB_BUILD_BENCHMARKS=OFF \
  -DLOB_BUILD_PYTHON_BINDINGS=OFF \
  -DLOB_ENABLE_SANITIZERS=ON \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${SANITIZER_BUILD_DIR}"
ctest --test-dir "${SANITIZER_BUILD_DIR}" --output-on-failure
