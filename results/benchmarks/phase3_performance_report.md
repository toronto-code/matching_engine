# Performance and Profiling Report

## Scope

This report measures the single-threaded research simulator end to end. It is not an exchange-capacity claim: the workload is synthetic, networking and persistence are absent, and measurements come from one laptop. The purpose is a reproducible baseline, an evidence-driven optimization, and an honest before/after comparison.

## Hardware and toolchain

All numbers in this report were measured on the same host:

| Component | Recorded value |
|---|---|
| Machine | MacBook Air, model `MacBookAir10,1` |
| CPU | Apple M1, 8 cores: 4 performance + 4 efficiency |
| Memory | 8 GiB / 8,589,934,592 bytes |
| Power | AC power, battery charging |
| OS | macOS 15.6.1 (24G90), Darwin 24.6.0 arm64 |
| Compiler | Homebrew Clang 22.1.8, C++20, `-O3 -DNDEBUG` |
| Build | CMake 4.4.2, Ninja 1.13.2 |
| Benchmark library | Google Benchmark 1.9.1 |
| Profiler | macOS `/usr/bin/sample` |

Google Benchmark cannot query a meaningful fixed `hw.cpufrequency` on Apple Silicon and prints a synthetic 24 MHz metadata value. That value is ignored; timing uses monotonic wall time and the CPU is identified explicitly above and in the raw JSON contexts.

## Workload

Both variants run the same deterministic steady-state workload. The book is seeded with 32 bid and 32 ask levels and four orders per level. An eight-event cycle then maintains constant depth:

1. cancel and replace one deep bid;
2. cancel and replace one deep ask;
3. market-buy one unit and replenish the best ask; and
4. market-sell one unit and replenish the best bid.

The resulting mix is 50% limit submissions, 25% market submissions, and 25% successful cancels. The best bid/ask remain separated by two integer ticks. Initialization is outside latency samples. Throughput includes creation, initialization, and destruction once per 1,048,576-event batch; the large batch bounds event-log memory while amortizing lifecycle cost.

## Measurement protocol

### Latency

- Clock: `std::chrono::steady_clock`, verified at compile time to be monotonic.
- Thread policy: macOS `QOS_CLASS_USER_INITIATED` for both variants.
- Cooldown: 20 seconds before each final variant run.
- Warm-up: 200,000 events per trial, discarded.
- Trials: 10 independent trials per variant.
- Samples: 1,000,000 timed events per trial; 10,000,000 pooled samples per variant.
- Percentiles: nearest-rank p50, p90, p99, and p999 over the pooled raw integer-nanosecond samples.
- Timer baseline: 100,000 adjacent clock reads. Observed p50 was 0–41 ns and p99 was 42 ns. Results are not overhead-subtracted.

The complete per-trial outputs are committed as [`baseline_latency.txt`](baseline_latency.txt) and [`optimized_latency.txt`](optimized_latency.txt).

`steady_clock` was chosen over `rdtsc`: it is portable, monotonic wall time and is supported on this ARM64 host. Correct `rdtsc` use would be x86-specific and would additionally require serialization, invariant-frequency validation, and protection against core migration. Since p50 is close to clock quantization, it should not be interpreted more precisely than the integer nanoseconds shown; the higher percentiles and independently timed throughput are important corroboration.

### Sustained throughput

- Timer: Google Benchmark real time; no per-event clock reads.
- Thread policy: macOS `QOS_CLASS_USER_INITIATED` for both variants.
- Cooldown: 20 seconds before each final variant run.
- Library warm-up: at least 1 second, discarded.
- Trial length: at least 2 seconds.
- Repetitions: 10 per variant.
- Work per benchmark iteration: 1,048,576 events.
- Reported statistic: median events/sec, with mean and coefficient of variation retained to expose noise.

The raw repetition records, hardware context, load averages, and aggregate statistics are committed as [`baseline_throughput.json`](baseline_throughput.json) and [`optimized_throughput.json`](optimized_throughput.json).

## Baseline and profile

The baseline is the original `std::map` price-level book with `std::list` FIFO queues and `std::unordered_map` order locators, compiled with `LOB_USE_PMR_BOOK=OFF`.

The final baseline was profiled for 10 seconds at one-millisecond intervals during the same 1,048,576-event workload using:

```bash
sample <pid> 10 1 -fullPaths -file results/benchmarks/baseline_profile.sample.txt
```

The raw [`baseline_profile.sample.txt`](baseline_profile.sample.txt) contains 8,310 main-thread samples. Its collapsed top-of-stack section includes:

| Symbol | Samples | Interpretation |
|---|---:|---|
| `_platform_memmove` | 946 | Event/trade-log vector growth; not addressed by this optimization |
| `free_tiny` | 702 | System allocator release path |
| `tiny_malloc_from_free_list` | 459 | System allocator acquisition path |
| `tiny_free_no_lock` | 429 | System allocator release path |
| `lob::OrderBook::rest` | 426 | Book node insertion hot path |
| `tiny_malloc_should_clear` | 307 | System allocator acquisition path |
| hash-node insertion | 198 | Active-order locator insertion |
| hash-node removal | 183 | Active-order locator removal |

The recurring malloc/free stacks under `rest`, cancel, and maker removal identify container-node churn as a concrete bottleneck rather than an assumed one.

## Targeted optimization

The optimized variant retains the same tree/list/hash algorithms and matching semantics, but gives each book a `std::pmr::unsynchronized_pool_resource`. Its `std::pmr::map`, `std::pmr::list`, and `std::pmr::unordered_map` reuse released container-node storage instead of returning to the system allocator on each cancel, match, and replenishment. The resource has shared lifetime only across moves and is released when the last related book instance is destroyed. It is deliberately unsynchronized because the engine is explicitly single-threaded.

`LOB_USE_PMR_BOOK=ON` is the default. `OFF` compiles the exact original standard-allocator containers, keeping the baseline reproducible from the same source tree. Custom move handling preserves allocator lifetime; the full differential, replay, sanitizer, and explicit moved-engine tests cover semantic equivalence.

## Results

### Per-event latency

Every row below was measured on the Apple M1 / 8-core / 8-GiB host described above, using 200,000 discarded warm-up events and 10,000,000 measured events.

| Variant | p50 | p90 | p99 | p999 |
|---|---:|---:|---:|---:|
| `std_map_baseline` | 83 ns | 125 ns | 167 ns | 1,166 ns |
| `pmr_pool_optimized` | 42 ns | 83 ns | 84 ns | 1,083 ns |
| Relative reduction | 49.4% | 33.6% | 49.7% | 7.1% |

### Sustained throughput

Every row below was measured on the same Apple M1 / 8-core / 8-GiB host with ten repetitions after a one-second library warm-up.

| Variant | Mean events/sec | Median events/sec | Real-time CV |
|---|---:|---:|---:|
| `std_map_baseline` | 8.724M | 8.744M | 3.79% |
| `pmr_pool_optimized` | 12.736M | 12.636M | 4.06% |

Median sustained throughput improved by **44.5%**. The center and p99 of the latency distribution improved materially, supporting the allocation-churn diagnosis. The p999 reduction is only 7.1%; the profile's event-log `memmove` samples and operating-system scheduling remain plausible tail contributors outside this one-change optimization.

## Correctness verification

- Optimized default: 20 Catch2 cases / 199 assertions passed in release and ASan/UBSan builds.
- Standard-allocator baseline: the same 20 cases / 199 assertions passed in release and ASan/UBSan builds.
- Both configurations include the 60,000-operation differential oracle and one-million-event replay test.
- The optimized sanitizer/libFuzzer binary executed all three deterministic seed files without a finding.

## Reproduction

Run the baseline and optimized variants with identical defaults:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
LOB_BENCH_BUILD_DIR=build-bench-baseline \
LOB_BENCH_VARIANT=std_map_baseline \
LOB_BENCH_USE_PMR_BOOK=OFF \
LOB_BENCH_COOLDOWN_SECONDS=20 \
./scripts/run_benchmarks.sh

CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
LOB_BENCH_BUILD_DIR=build-bench-optimized \
LOB_BENCH_VARIANT=pmr_pool_optimized \
LOB_BENCH_USE_PMR_BOOK=ON \
LOB_BENCH_COOLDOWN_SECONDS=20 \
./scripts/run_benchmarks.sh
```

Results should not be compared across different machines without recording their hardware and software context. This study establishes a trustworthy local before/after result, not a universal latency claim.
