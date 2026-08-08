#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
BUILD_DIR="${LOB_BENCH_BUILD_DIR:-${PROJECT_ROOT}/build-bench}"
USE_PMR_BOOK="${LOB_BENCH_USE_PMR_BOOK:-ON}"
if [[ -n "${LOB_BENCH_VARIANT:-}" ]]; then
  VARIANT="${LOB_BENCH_VARIANT}"
elif [[ "${USE_PMR_BOOK}" == "ON" ]]; then
  VARIANT="pmr_pool_optimized"
else
  VARIANT="std_map_baseline"
fi
WARMUP_EVENTS="${LOB_BENCH_WARMUP_EVENTS:-200000}"
SAMPLES_PER_TRIAL="${LOB_BENCH_SAMPLES_PER_TRIAL:-1000000}"
TRIALS="${LOB_BENCH_TRIALS:-10}"
COOLDOWN_SECONDS="${LOB_BENCH_COOLDOWN_SECONDS:-10}"
CMAKE_TOOL_OVERRIDES=()

for benchmark_value in "${WARMUP_EVENTS}" "${SAMPLES_PER_TRIAL}" "${TRIALS}"; do
  if [[ ! "${benchmark_value}" =~ ^[1-9][0-9]*$ ]]; then
    echo "benchmark counts must be positive integers" >&2
    exit 2
  fi
done
if [[ "${USE_PMR_BOOK}" != "ON" && "${USE_PMR_BOOK}" != "OFF" ]]; then
  echo "LOB_BENCH_USE_PMR_BOOK must be ON or OFF" >&2
  exit 2
fi
if [[ ! "${COOLDOWN_SECONDS}" =~ ^[0-9]+$ ]] ||
  ((COOLDOWN_SECONDS > 60)); then
  echo "LOB_BENCH_COOLDOWN_SECONDS must be an integer from 0 to 60" >&2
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
  -DCMAKE_BUILD_TYPE=Release \
  -DLOB_BUILD_TESTS=OFF \
  -DLOB_BUILD_BENCHMARKS=ON \
  -DLOB_BUILD_PYTHON_BINDINGS=OFF \
  -DLOB_USE_PMR_BOOK="${USE_PMR_BOOK}" \
  -DLOB_BENCH_VARIANT="${VARIANT}" \
  "${CMAKE_TOOL_OVERRIDES[@]}"
cmake --build "${BUILD_DIR}" --target lob_bench_latency lob_bench_throughput

sleep "${COOLDOWN_SECONDS}"
"${BUILD_DIR}/lob_bench_latency" \
  "--warmup=${WARMUP_EVENTS}" \
  "--samples=${SAMPLES_PER_TRIAL}" \
  "--trials=${TRIALS}"

sleep "${COOLDOWN_SECONDS}"
"${BUILD_DIR}/lob_bench_throughput" \
  --benchmark_min_warmup_time=1 \
  --benchmark_min_time=2s \
  --benchmark_repetitions=10 \
  --benchmark_report_aggregates_only=true
