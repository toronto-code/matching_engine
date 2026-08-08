# Correctness Fuzzing Report

## Campaign

- **Date:** 2026-08-08
- **Host:** macOS 15.6.1, arm64
- **Compiler:** Homebrew Clang 22.1.8
- **Build tools:** CMake 4.4.2, Ninja 1.13.2
- **Instrumentation:** libFuzzer coverage guidance, AddressSanitizer, and UndefinedBehaviorSanitizer
- **Budget:** four concurrent jobs, 900 seconds per job; 3,600 aggregate scheduled CPU-seconds and approximately 15 minutes wall time
- **Input bound:** 4,096 bytes, or at most 512 complete eight-byte commands per test case
- **Per-input limits:** 10-second timeout and 4,096 MB RSS
- **Starting corpus:** 634 inputs carried forward from the clean shakeout
- **Ending corpus:** 2,226 inputs

The recorded command was:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar \
RANLIB=/usr/bin/ranlib \
LOB_FUZZ_SECONDS=900 \
LOB_FUZZ_JOBS=4 \
./scripts/run_fuzz.sh
```

## Results

| Job | Exit | Executions | Average exec/s | New units reported | Peak RSS |
|---:|---:|---:|---:|---:|---:|
| 0 | 0 | 264,458 | 293 | 477 | 407 MB |
| 1 | 0 | 243,753 | 270 | 461 | 403 MB |
| 2 | 0 | 241,615 | 268 | 404 | 397 MB |
| 3 | 0 | 242,998 | 269 | 432 | 398 MB |
| **Total** | **all clean** | **992,824** | — | **1,774** | **407 MB maximum** |

All four jobs completed their fixed budgets and exited successfully. No crash, timeout, ASan diagnostic, UBSan diagnostic, or artifact file was produced. The sum of per-worker new-unit counters is larger than the net corpus growth because concurrent workers can independently discover inputs before the shared corpus merge deduplicates them.

Before the recorded campaign, a 30-second single-worker shakeout completed 93,377 executions at an average 3,012 executions per second, reached 25,464 features and 632 corpus entries, peaked at 316 MB RSS, and produced no finding. Its purpose was to validate the parser, sanitizer linkage, and artifact routing before spending the larger budget.

## Interpretation

Each fuzz input drives limit submissions, market submissions, and both successful and failed cancellation attempts. The harness validates the full visible-book structure and logs after every decoded command, then replays the complete accepted-command log and requires identical snapshots, hashes, events, and trades.

This clean campaign is evidence against memory-safety, undefined-behavior, invariant, and replay failures within the explored input space. It is not a proof of correctness, and one aggregate CPU-hour is a deliberately bounded project-level campaign rather than an exchange-grade continuous fuzzing program. The persistent generated corpus is retained locally for follow-up runs but omitted from version control; the deterministic seed corpus and this report are versioned.
