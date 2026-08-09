#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${LOB_RESEARCH_BUILD_DIR:-${PROJECT_ROOT}/build-research}"
PYTHON_COMMAND="${PYTHON:-}"
if [[ -z "${PYTHON_COMMAND}" && -x "${PROJECT_ROOT}/.venv/bin/python" ]]; then
  PYTHON_COMMAND="${PROJECT_ROOT}/.venv/bin/python"
fi
PYTHON_COMMAND="${PYTHON_COMMAND:-python3}"
PYTHON_BIN="$("${PYTHON_COMMAND}" -c 'import sys; print(sys.executable)')"
CMAKE_ARGS=(
  --fresh
  -S "${PROJECT_ROOT}"
  -B "${BUILD_DIR}"
  -G Ninja
  -DCMAKE_BUILD_TYPE=Release
  -DPython_EXECUTABLE="${PYTHON_BIN}"
  -DLOB_BUILD_TESTS=OFF
  -DLOB_BUILD_BENCHMARKS=OFF
)

if [[ -n "${AR:-}" ]]; then
  CMAKE_ARGS+=("-DCMAKE_AR=${AR}")
fi
if [[ -n "${RANLIB:-}" ]]; then
  CMAKE_ARGS+=("-DCMAKE_RANLIB=${RANLIB}")
fi

MPLCONFIGDIR="${BUILD_DIR}/matplotlib" \
  "${PYTHON_BIN}" -c "import matplotlib, numpy, scipy, statsmodels"
cmake "${CMAKE_ARGS[@]}"
cmake --build "${BUILD_DIR}" --target lobsim

PYTHONPATH="${BUILD_DIR}" \
MPLCONFIGDIR="${BUILD_DIR}/matplotlib" \
  "${PYTHON_BIN}" "${PROJECT_ROOT}/scripts/analyze_baseline_mm.py" "$@"
