# Design Notes

This document records decisions and tradeoffs as each phase is implemented. The project is a research and benchmarking simulator, not a production exchange.

## Phase 0 — Scaffolding

### Scope

Phase 0 creates only the repository structure and verification plumbing. Matching semantics, storage layouts, replay formats, bindings, market-making models, and empirical claims remain intentionally undecided until their respective phases.

### Toolchain decisions

- **Language:** C++20. It retains the requested C++ ecosystem while allowing modern standard-library features in later phases.
- **Build:** CMake 3.24+ with Ninja. Targets expose project-wide warning and sanitizer settings through an interface library.
- **Testing:** Catch2 v3.8.1, pinned and fetched by CMake when no compatible system package is available.
- **Benchmarking:** Google Benchmark v1.9.1 for throughput-oriented microbenchmarks, plus a separate custom latency executable for future percentile reporting.
- **Dynamic analysis:** ASan and UBSan are enabled together in a separate debug build so instrumentation does not contaminate release benchmark binaries.

### Build graph

- `lob_engine`: static C++ core library
- `lob_replay`: replay executable placeholder
- `lob_tests`: Catch2 test executable registered with CTest
- `lob_bench_throughput`: Google Benchmark executable placeholder
- `lob_bench_latency`: custom latency-harness placeholder
- `fuzz_book`: opt-in libFuzzer placeholder (`LOB_BUILD_FUZZERS=ON`, Clang only)

### Verification policy

`scripts/check.sh` performs a fresh release configure, build, and CTest pass, then a separate fresh debug ASan/UBSan configure, build, and CTest pass. Dependencies are pinned for reproducibility; the first CMake configure requires network access unless matching packages are already installed.

The fetched Google Benchmark target disables its own warnings-as-errors and suppresses LLVM 22's `-Wc2y-extensions` diagnostic for the dependency's `__COUNTER__` feature probe. The same narrowly scoped suppression is applied where Catch2 and Google Benchmark macros expand into project test and benchmark sources. Other simulator code retains the full warning policy. The check script accepts `AR` and `RANLIB` overrides so a non-system compiler can be paired with compatible binary tools.

## Phase 1 — Matching engine core

### Scope and operating model

Phase 1 implements one deterministic, single-threaded limit order book with limit submission, market submission, and cancellation. It does not implement modify/cancel-replace, IOC/FOK, concurrency, persistence, networking, or exchange-grade recovery. The simulator remains a research and benchmarking system rather than a production exchange.

### Domain model

- `Price` is a signed 64-bit integer tick value and must be positive for limit orders. Floating-point prices are excluded so ordering and replay do not depend on rounding behavior.
- `Qty`, `OrderId`, and `SeqNum` are unsigned 64-bit integers. Quantity must be nonzero.
- Every accepted submission receives a monotonic order id. Every accepted submission and successful cancel receives a monotonic event sequence.
- An order's arrival sequence is its deterministic logical timestamp and price-time-priority key. No wall-clock timestamp participates in matching.
- Resting orders retain id, side, price, original quantity, remaining quantity, and arrival sequence.

### Book representation and complexity

- Bids use `std::map<Price, PriceLevel, std::greater<Price>>`; asks use ascending `std::map` ordering.
- Each price level owns a `std::list<Order>` FIFO queue and a cached aggregate quantity.
- An `std::unordered_map<OrderId, OrderLocator>` points to the side, price, and stable list iterator for each resting order.
- Best-price lookup is constant time after the map lookup, new-level insertion is `O(log L)`, FIFO maker removal is constant time, and cancellation is average `O(1)` locator lookup plus `O(log L)` level lookup.
- This allocation-heavy baseline is intentional. Phase 3 can optimize it against measured results without changing matching semantics.

### Matching semantics

- A buy limit crosses asks at or below its limit; a sell limit crosses bids at or above its limit.
- Price priority precedes time priority. Within a level, matching always consumes the list front.
- Every trade executes at the resting maker's price. The aggressor's limit does not set the execution price.
- Partial fills decrement the maker in place. Its iterator, list position, and arrival sequence do not change.
- Fully filled makers are removed from the FIFO and order-id locator. A fully executed aggressor never enters the locator.
- A market order has no price limit and walks the opposite book until filled or exhausted. Residual quantity is logged and dropped; it never becomes a resting order.
- Before a limit mutation, the projected residual is computed from opposite-side level aggregates so same-level aggregate overflow can be rejected without partially mutating the book.

### Cancellation semantics

A successful cancel erases the exact list iterator identified by the locator and leaves all neighboring iterators and their relative order unchanged. Missing ids—including filled, previously canceled, and market-order ids—return `false`, do not consume a sequence number, and do not append an event.

### Event, trade, and replay model

The event log is an accepted-command log. Each event contains sequence, type, order id, side, price, requested quantity, executed quantity, and residual quantity. Limit residual means quantity resting after the command; market residual means quantity dropped after exhaustion. Successful cancel events also record the removed order's side, price, and remaining quantity.

Individual fills are emitted into a deterministic trade log containing the aggressor event sequence, maker id, taker id, maker price, and fill quantity. Events are sufficient to reconstruct the book because fills are a deterministic consequence of the command sequence; trade records make execution-price and priority behavior directly testable.

Replay requires a contiguous full event stream beginning at sequence 1. It resubmits each command, verifies assigned ids, and compares every regenerated event—including derived execution and residual quantities—with the recorded event. Tests additionally compare regenerated trades and snapshots.

### Canonical state hash

`state_hash()` computes FNV-1a over an explicit byte encoding of both sides in book order. It includes side markers, level counts, prices, aggregate quantities, FIFO lengths, and every resting order field. It does not depend on pointer values, allocator layout, unordered-map iteration, or implementation-defined `std::hash` behavior. FNV-1a is used as a deterministic regression fingerprint, not as a cryptographic integrity mechanism; replay tests also compare the full structured snapshot.

### Invariants and verification

After every internal book mutation, debug builds assert that an occupied two-sided book satisfies `best_bid < best_ask`. Tests cover resting-price execution, best-price walking, explicit FIFO ordering, partial-fill priority preservation, middle-of-queue cancellation, failed cancellation, validation, event-tail semantics, replay tamper rejection, and state-hash sensitivity.

The long replay test generates exactly 1,000,000 accepted randomized events using a fixed seed. Each cycle randomizes side, price, and sizes while creating two makers, a market sweep that fully consumes the first and partially consumes the second, and either a successful cancel or a final non-crossing quote. The final book is intentionally non-empty so the final-state hash comparison exercises order fields rather than comparing two empty books. The same test runs in the ASan/UBSan CTest build.

## Future decision log

Later-phase design choices will be appended here when they are implemented and validated.
