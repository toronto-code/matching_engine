# Comprehensive Correctness Test Report

## Recorded environment

- Date: 2026-08-08
- Host: Apple M1 MacBook Air, 8 cores (4 performance, 4 efficiency), 8 GB RAM
- OS: macOS 15.6.1 (24G90), arm64
- Compiler: Homebrew Clang 22.1.8
- Python: 3.14.6
- CMake / Ninja: 4.4.2 / 1.13.2

The project supports Python 3.11 and newer; this run used the local 3.14.6
environment. Machine identifiers and serial numbers are deliberately omitted.

## Commit-gating result

Command:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
PYTHON=.venv/bin/python ./scripts/check.sh
```

Result: **pass**.

| Configuration | Result | Recorded wall time |
|---|---:|---:|
| Release CTest | 7 / 7 targets passed | 17.91 s |
| Catch2 within release | 1,505 assertions, 23 cases passed | 0.61 s |
| One-simulated-hour pipeline target | Passed | 4.47 s |
| ASan + UBSan CTest | 1 / 1 target passed (all 23 C++ cases) | 10.33 s |

The release CTest targets are the C++ suite, Python binding tests, order-flow
tests, A–S tests, evaluation/statistics tests, learned-policy tests, and the
full-pipeline smoke test. The sanitizer build disables Python binding linkage
because loading an ASan module into a non-ASan interpreter is unsupported; the
same C++ engine sources are exercised directly by the sanitized Catch2 suite.

## Requested coverage mapping

| Requested behavior | Test evidence | Result |
|---|---|---:|
| Resting-price execution | `a crossing limit executes at the resting order price` | Pass |
| Larger/smaller aggressor partial fills and limit remainder | matching partial-priority case; multi-level limit remainder case | Pass |
| Partial maker retains FIFO priority | explicit two-maker/two-aggressor priority case | Pass |
| FIFO and sequence tie-break | FIFO case plus golden order sequence | Pass |
| Multi-level price walk and exact exhaustion | dedicated multi-level limit and exact market cases | Pass |
| Empty market and empty cancel | dedicated edge cases with logged dropped remainder / clean false cancel | Pass |
| Resting, filled, missing, and partially filled cancels | matching and edge-case cancel tests | Pass |
| Invalid C++ inputs | zero/negative price and zero quantity; identifier/sequence continuity checked | Pass |
| Book invariant after every mutation | 60,000-operation differential property test plus debug mutation assertions | Pass |
| Replay final hash | deterministic replay cases, including one million accepted events | Pass |
| Replay intermediate states | prefixes at sequences 1, 2, 3, 4, 39, 402, 1,003, and 4,999 | Pass |
| Identical seeded live event logs | two independent 10,000-event live runs | Pass |
| Randomized conservation / ids / quantities | independent flat-vector oracle after every one of 60,000 operations | Pass |
| Golden hand-computed scenario | ten operations, five exact trades, explicit events and final per-order snapshot | Pass |
| Python round trip | independent Python FIFO oracle compared to C++ snapshot, trades, and events | Pass |
| Python precision / overflow | 1e-8 tick, 16-digit price ticks, quantities above 2^53, int64/uint64 bounds | Pass |
| Python invalid inputs | negative/zero/off-tick/invalid-side inputs raise and leave engine usable | Pass |
| Poisson arrivals | count z-scores and exponential KS tests for all three independent clocks | Pass |
| Price offsets | near-mid concentration, monotone histogram, and geometric sample mean | Pass |
| Toxic probability and drift | binomial standard-error bound plus one-sided Welch test on aligned post-arrival drift | Pass |
| Flow seed determinism | repeated streams and different-seed distinction | Pass |
| A–S formula, inventory sign, terminal limit | direct closed-form assertions | Pass |
| A–S parameter monotonicity | sweeps over gamma, sigma, and kappa | Pass |
| Known-kappa calibration | synthetic exponential intensity curve fitted back to known A and kappa | Pass |
| Bootstrap analytic self-test | percentile bootstrap compared with large-sample normal mean interval | Pass |
| Wilcoxon effect and null self-tests | constant paired effect rejects; symmetric paired null does not reject | Pass |
| Experiment-cell determinism | full result tuples reproduced for the same three-seed list | Pass |
| Hand-computed markout | quantity-weighted buy/sell example including horizon censoring | Pass |
| Full-pipeline smoke | C++ engine + synthetic flow + calibrated A–S + all declared Phase 7 metrics for 3,600 simulated seconds | Pass |

The toxic-flow seed produced 4,077 base market arrivals, of which 456 were
toxic (0.11185 observed versus 0.12 configured). Mean direction-aligned
10-millisecond drift was 0.9912 ticks after toxic arrivals and 0.00083 ticks
after quiet arrivals; the one-sided Welch p-value underflowed below the
configured `1e-12` assertion threshold.

## Periodic fuzzing

Fresh validation command:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
LOB_FUZZ_SECONDS=60 LOB_FUZZ_JOBS=1 ./scripts/run_fuzz.sh
```

The ASan/UBSan-instrumented libFuzzer run completed 20,649 executions at an
average 338 executions/s, added 16 corpus units, and peaked at 427 MB RSS. It
produced no crash, timeout, sanitizer diagnostic, or artifact. Every decoded
command rechecks structural/log invariants, and every input ends with a replay
comparison.

The longer campaign already recorded in the
[correctness fuzzing report](../fuzz/phase2_fuzz_report.md)
scheduled four 900-second workers (one aggregate CPU-hour), completed 992,824
executions, and was also clean. Fuzzing is evidence over explored inputs, not a
proof of correctness.

## 10M-operation soak

Command:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
LOB_SOAK_OPERATIONS=10000000 ./scripts/run_soak.sh
```

Both variants use a separate 200,000-operation warm-up and ten consecutive
one-million-operation measurement windows.

| Variant | Operations | Throughput | Early median | Late median | Creep ratio | Peak RSS | Sanitizer finding |
|---|---:|---:|---:|---:|---:|---:|---:|
| Release | 10,000,000 | 8,999,281 ops/s | 66.683 ns/op | 59.521 ns/op | 0.893 | 748,093,440 B | N/A |
| ASan + UBSan | 10,000,000 | 250,712 ops/s | 3,852.436 ns/op | 4,061.196 ns/op | 1.054 | 814,186,496 B | None |

No latency creep crossed the predeclared 2.0 ratio guardrail. Individual
release windows include allocator/reallocation spikes, which is why the creep
comparison uses robust early/late medians rather than first/last points. The
high peak RSS is expected: this workload intentionally retains its complete
10M-event and trade audit history. LeakSanitizer reported no unreachable
allocation at process exit. The raw
[release](../stress/soak_release.txt) and
[sanitized](../stress/soak_sanitized.txt) window data are tracked alongside
this report.

## Conclusion

Every requested deterministic, randomized, binding, generator, model,
statistics, golden-path, and full-pipeline test passed. The periodic fuzz and
10M-operation soak checks also completed without a correctness, memory-safety,
undefined-behavior, leak, or latency-creep finding. These results support the
research simulator within the tested workloads; they do not imply
production-exchange verification.
