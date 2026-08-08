# High-Performance Limit Order Book Simulator

This repository is a research and benchmarking simulator for studying limit-order-book matching and market-making strategies. It is intentionally not presented as a production exchange.

## Current status

Phase 1 implements the deterministic single-book matching core: limit orders, market orders, exact cancellation, price-time priority, trade records, event replay, snapshots, and canonical full-book hashing. Modify/cancel-replace, IOC/FOK, optimized book structures, Python bindings, and research models remain deliberately deferred.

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

## Repository map

- `engine/`: C++ matching-engine library, replay executable, tests, and fuzz target
- `bindings/`: future pybind11 module
- `bench/`: throughput and latency benchmark entry points
- `sim/`: future Python research layer
- `scripts/`: repeatable checks and experiment entry points
- `notebooks/`: results analysis
- `results/`: benchmark and experiment artifacts
- `docs/`: design decisions and tradeoffs recorded phase by phase
