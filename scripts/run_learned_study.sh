#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${LOB_RESEARCH_BUILD_DIR:-${PROJECT_ROOT}/build-research}"
PYTHON_COMMAND="${PYTHON:-}"
TRAINING_EPISODES="${LOB_TRAINING_EPISODES:-720}"
VALIDATION_INTERVAL="${LOB_VALIDATION_INTERVAL:-120}"

if [[ "${1:-}" == "--help" ]]; then
  echo "usage: scripts/run_learned_study.sh"
  echo "environment: LOB_TRAINING_EPISODES, LOB_VALIDATION_INTERVAL"
  exit 0
fi
if (( $# != 0 )); then
  echo "run_learned_study.sh does not accept positional arguments" >&2
  exit 2
fi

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
  "${PYTHON_BIN}" -c "import matplotlib, numpy, scipy, torch"
cmake "${CMAKE_ARGS[@]}"
cmake --build "${BUILD_DIR}" --target lobsim

PYTHONPATH="${BUILD_DIR}" \
  "${PYTHON_BIN}" "${PROJECT_ROOT}/scripts/train_learned_mm.py" \
    --episodes "${TRAINING_EPISODES}" \
    --validation-interval "${VALIDATION_INTERVAL}"
PYTHONPATH="${BUILD_DIR}" \
MPLCONFIGDIR="${BUILD_DIR}/matplotlib" \
  "${PYTHON_BIN}" "${PROJECT_ROOT}/scripts/run_learned_experiment_grid.py"
