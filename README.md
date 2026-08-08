# High-Performance Limit Order Book Simulator

This repository is a research and benchmarking simulator for studying limit-order-book matching and market-making strategies. It is intentionally not presented as a production exchange.

## Current status

Phase 2 completes the first correctness campaign around the deterministic single-book matching core. In addition to focused matching tests, the suite now includes an independent reference-model oracle over 60,000 randomized commands and a sanitizer-instrumented libFuzzer target. Modify/cancel-replace, IOC/FOK, optimized book structures, Python bindings, and research models remain deliberately deferred.

## Phase 1 semantics

- Prices are positive integer ticks; quantities are positive unsigned integers.
- Each accepted submission receives a monotonic order id and event sequence. The arrival sequence is the deterministic logical timestamp used for time priority.
- Limit orders execute at resting-order prices and rest any unfilled quantity at their limit.
- Market orders walk all available opposite-side levels. Any residual after book exhaustion is recorded in the event as `residual_quantity` and dropped; market orders never rest.
- A partial maker fill changes only `remaining_quantity`, preserving its queue position and arrival sequence.
- Successful cancels are logged. Missing, fully filled, previously canceled, and non-resting market-order ids return `false` without changing the log.
- `events_since(sequence)` and `trades_since(sequence)` are exclusive of the supplied sequence.
- Replay accepts a full contiguous log beginning at sequence 1 and validates every regenerated event outcome.

The public C++ API is declared in `engine/include/engine.hpp`.

## Prerequisites

- CMake 3.24 or newer
- Ninja
- A C++20 compiler (Clang or GCC)
- Git and network access on the first configure, so CMake can fetch pinned Catch2 and Google Benchmark dependencies

## Build and test

```bash
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
ctest --test-dir build --output-on-failure
```

Run the CI-equivalent local workflow, including an ASan/UBSan build and test pass, with:

```bash
scripts/check.sh
```

Compiler selection respects `CXX`. If a non-system compiler needs matching binary tools, `scripts/check.sh` also accepts `AR` and `RANLIB` overrides.

## Correctness and fuzzing

The Catch2 suite covers limit and market submissions, exact cancellation, resting-price execution, price-time priority, partial fills, multi-level walks, exact and partial book exhaustion, failed cancellation, snapshots, event tails, and deterministic replay. A separate randomized test compares every event, trade, and full book snapshot against a flat-vector reference model after each of 60,000 operations. Its per-operation checks include the uncrossed-book invariant, aggregate and total resting-quantity conservation, unique active ids, and a bijection between active ids and visible orders.

Build and run the libFuzzer harness with Clang using:

```bash
LOB_FUZZ_SECONDS=60 scripts/run_fuzz.sh
```

`LOB_FUZZ_SECONDS` is the budget per job. Set `LOB_FUZZ_JOBS` to run independent jobs concurrently; for example, four 15-minute jobs provide roughly one aggregate CPU-hour:

```bash
LOB_FUZZ_SECONDS=900 LOB_FUZZ_JOBS=4 scripts/run_fuzz.sh
```

The harness interprets each complete eight-byte chunk as a limit, market, or cancel command; validates structural, event-log, and trade invariants after every command; then replays the complete accepted-command log and compares the snapshot, trade log, event log, and canonical state hash. Generated corpus, artifact, and worker-log directories are intentionally ignored. The tracked seed corpus and recorded campaign report remain versioned under `engine/tests/fuzz_corpus/` and `results/fuzz/`.

## Repository map

- `engine/`: C++ matching-engine library, replay executable, tests, and fuzz target
- `bindings/`: future pybind11 module
- `bench/`: throughput and latency benchmark entry points
- `sim/`: future Python research layer
- `scripts/`: repeatable checks and experiment entry points
- `notebooks/`: results analysis
- `results/`: benchmark and experiment artifacts
- `docs/`: design decisions and tradeoffs recorded phase by phase
