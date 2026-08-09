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

## Phase 2 — Correctness testing

### Focused regression coverage

The matching tests are deliberately outcome-sensitive: they assert maker ids, trade order, execution prices and quantities, residuals, FIFO contents, and level aggregates rather than merely checking that an operation returns. The explicit edge-case additions cover:

- canceling an empty book without changing its hash, logs, or order count;
- canceling the remainder of a just-partially-filled maker, including the cancel event's remaining quantity;
- one crossing limit consuming three ascending ask levels and resting only its residual;
- one market sell exactly consuming three descending bid levels and leaving an empty book; and
- an empty-book market order recording its entire quantity as dropped residual.

Together with the Phase 1 tests, this gives a direct regression for every matching rule: resting-price execution, strict price priority, FIFO at a price, retained priority after partial fill, exact cancellation without neighbor reordering, multi-level walking, full and partial exhaustion, and clean rejection of missing or inactive ids.

### Randomized reference model

The property test runs 15,000 commands for each of four fixed 64-bit seeds, for 60,000 operations per test invocation. Command selection mixes limit submissions, market submissions, successful cancellation of visible orders, and deliberately failed cancellation.

The oracle is structurally independent from the engine: it stores all active orders in a flat `std::vector`, scans the full vector to select the best maker by price and arrival sequence, and rebuilds sorted snapshots only for comparison. It does not reuse the engine's `std::map`, `std::list`, locator, matching, snapshot, event-generation, or trade-generation code.

After every generated command, the test checks:

- exact equality of the full snapshot against the reference model;
- strict `best_bid < best_ask` whenever both sides are occupied;
- side, price, positive remainder, and original-quantity bounds for every visible order;
- each cached price-level aggregate against the sum of its orders;
- total resting quantity against both an operation-level conservation equation and the reference model;
- uniqueness of visible ids and a bijection with reference-active ids, excluding orphaned or duplicated orders;
- monotonic submitted-order ids; and
- exact event outcome and trade sequence for each accepted command, with failed cancels producing neither.

Fixed seeds make a failure immediately reproducible. This is a randomized differential test, not a proof; the focused regressions and fuzzer exercise complementary failure modes.

### Coverage-guided fuzzing

The libFuzzer harness consumes complete eight-byte commands containing opcode, side, 16-bit price material, 16-bit quantity material, and a 16-bit cancel selector. Values are mapped into bounded valid domains. Cancel commands alternate between selected active ids and arbitrary ids so both successful and failed paths remain reachable.

After every command, the harness validates side ordering, FIFO arrival ordering, positive and bounded quantities, price-level aggregates, unique visible ids, event sequence continuity, submission quantity equations, cancel outcomes, and basic trade validity. At the end of every input it replays all accepted events and requires equal full snapshots, state hashes, event logs, and trade logs. ASan and UBSan instrument both the engine and harness.

`scripts/run_fuzz.sh` owns a persistent generated corpus and separate crash-artifact and worker-log directories under `results/fuzz/`; all three are ignored. Only small human-authored seed inputs and the campaign report are committed. `LOB_FUZZ_SECONDS` sets the per-job fixed budget and `LOB_FUZZ_JOBS` controls independent concurrent jobs.

On Apple Silicon, upstream Clang 19 and newer can emit an optional sanitizer PC-address table that the Apple system linker rejects with `invalid r_symbolnum`. The fuzz build disables only that PC table on this compiler/linker combination; inline counter instrumentation, libFuzzer guidance, ASan, and UBSan remain enabled.

The dated command, toolchain, statistics, and crash outcome for the completed fixed-budget campaign are recorded in `results/fuzz/phase2_fuzz_report.md`.

### Test cadence and long-run checks

The normal `scripts/check.sh` gate contains deterministic unit/integration
tests, the 60,000-operation differential property test, the million-event
replay, the hand-computed golden path, and a one-simulated-hour Python research
pipeline run. This deliberately exercises the real C++/Python boundary and the
research accounting on every commit while keeping wall time under a minute on
the reference host.

Coverage-guided fuzzing and the 10M-operation soak remain periodic. The soak
uses the same fixed-depth mixed workload as the latency study, discards a
separate 200,000-operation warm-up, and measures ten consecutive one-million
operation windows with `steady_clock`. It compares the median of the first
three windows with the last three and treats a ratio above 2.0 as latency
creep. Both release and ASan/UBSan variants retain the full event/trade audit
log, so peak RSS is expected to grow with the requested operation count; leak
safety is determined by the sanitizer result at process exit, not by assuming
constant memory for an intentionally append-only log.

The full coverage mapping, raw soak values, and latest gate/fuzzer outcomes are
recorded in the [comprehensive test report](../results/testing/comprehensive_test_report.md).

## Phase 3 — Performance and benchmarking

### Benchmark boundary

The benchmark unit is one accepted engine event, not an isolated container call. The deterministic mixed workload holds 32 levels per side with four seeded orders per level and cycles through 50% limit submissions, 25% market submissions, and 25% successful cancels. It keeps depth stable, avoids random-number-generation cost in the timed region, and exercises price-level lookup, FIFO maintenance, locator insertion/removal, matching, trade generation, and event logging.

Latency and throughput are separate measurements. The latency harness uses `std::chrono::steady_clock`, discards 200,000 warm-up events per trial, runs ten trials of one million samples, and reports nearest-rank percentiles over the pooled ten million raw samples. Timer overhead is measured and reported but not subtracted. `rdtsc` was rejected because this host is ARM64 and because correct cross-core x86 use would require serialization and invariant-frequency validation.

Google Benchmark measures sustained real-time throughput without per-event timestamp calls. It discards at least one second of warm-up, runs ten repetitions of at least two seconds, and processes 1,048,576 events per bounded-memory iteration. Both harnesses set macOS user-initiated QoS and emit hardware/toolchain metadata at runtime.

### Profile-guided change

The original `std::map` / `std::list` / `std::unordered_map` book was profiled with the macOS sampling profiler during the final benchmark workload. Repeated system allocator frames appeared beneath `OrderBook::rest`, active-order hash insertion/removal, cancellation, and maker removal. The raw sample also identifies event-log vector movement as a separate tail-latency candidate.

The single targeted change is a per-book `std::pmr::unsynchronized_pool_resource` used by PMR versions of the same map, list, and unordered map. This preserves the algorithms and price-time semantics while reusing node storage during churn. The resource is unsynchronized because the engine's operating model is explicitly single-threaded. Shared ownership keeps the allocator alive across engine moves; explicit move tests and the existing differential/replay suites guard semantics.

The optimization is enabled by default with `LOB_USE_PMR_BOOK=ON`. Compiling with `OFF` restores the exact standard-allocator container types for reproducible comparisons. On the recorded Apple M1 host, median sustained throughput improved 44.5%, p50/p90/p99 fell 49.4%/33.6%/49.7%, and p999 fell 7.1%. The smaller p999 change is reported rather than hidden; event-log growth and scheduling were intentionally not folded into a second optimization.

Full hardware, methodology, raw throughput JSON, profile evidence, commands, and limitations are recorded in `results/benchmarks/phase3_performance_report.md`.

## Phase 4 — Python research API

### Binding boundary

The `lobsim` pybind11 module owns one `MatchingEngine` per Python `Engine`. Python calls remain serialized by the GIL, matching the core's deliberately single-threaded operating model. Snapshots, events, and trades cross the boundary as copied dictionaries and lists rather than borrowed views, so Python lifetime or mutation cannot invalidate C++ iterators or alter engine state.

The public wrapper accepts the research-facing `side="buy"|"sell"` interface and keeps the C++ order-id result for limit submissions. A market submission returns only the fills generated by that command; the full C++ trade log remains available through the exclusive `trades_since(seq)` query. Price-bearing results contain both a human-facing `decimal.Decimal` and the signed 64-bit `price_ticks` used for matching. Quantities, ids, and sequences remain Python integers and are range-checked before conversion to their unsigned 64-bit C++ types.

### Exact price conversion

No binary floating-point value enters the book. Inputs of type `int`, `float`, `str`, or `decimal.Decimal` first use their Python decimal string representation. The binding converts both price and tick size to exact integer ratios, divides them using arbitrary-precision Python integers, and accepts the price only when the remainder is zero and the tick count fits `Price`. It never truncates or tolerance-rounds an off-grid quote. Consequently, a computed float such as `0.1 + 0.2` is rejected on a `0.01` tick rather than silently becoming `0.30`; callers can state the intended market price with `Decimal("0.30")` or the string `"0.30"`.

Prices returned from raw ticks are reconstructed through the exact `Decimal` tuple representation rather than context-limited decimal multiplication. This preserves every digit even if the caller has reduced the active decimal context precision. The API additionally exposes raw ticks so research tests can audit the exact matching key directly.

### Reset and dependency policy

`reset(seed)` replaces the core engine, restarting order ids and event sequences at one and clearing all book and log state. The matching engine has no random behavior, so the wrapper stores the seed as experiment metadata for later stochastic Python components rather than pretending it affects matching.

The build requires Python 3.11+ development files and pins pybind11 v3.0.2 when a compatible installed package is unavailable. Python bindings are enabled in the normal release build and tested through CTest; only that configuration compiles the static engine as position-independent code for linkage into the extension. The sanitizer build disables the extension because loading an ASan-linked module into a non-ASan Python executable is not a valid runtime configuration; the same engine sources remain fully covered by the C++ ASan/UBSan tests. Benchmark and fuzz scripts also disable the unrelated binding target—and therefore preserve the Phase 3 non-PIC benchmark build—to isolate their build graphs.

### Independent verification

The Python round-trip test implements its own flat dictionary/list FIFO oracle. It assigns ids and sequences, walks prices, executes at resting prices, updates partial makers in place, cancels exact orders, and independently constructs the expected top-of-book structure. A mixed sequence containing same-level FIFO orders, a multi-level crossing limit, a market fill, a successful cancel, and a repeated failed cancel must match the C++ snapshot exactly.

Boundary tests use a quantity above `2^53`, a 16-decimal-place price, the maximum signed 64-bit tick count, a deliberately off-tick decimal, an off-tick computed float, and integer overflows. A reduced Python decimal context separately verifies that returned prices retain all digits. Reset tests require identical ids and canonical state hashes after repeating the same commands with the same seed.

## Phase 5 — Synthetic order flow

### Stochastic-process construction

Limit, market, and cancel commands each have their own exponential interarrival clock. Merging those scheduled clocks in timestamp order is mathematically equivalent to sampling independent Poisson processes while retaining the originating process label. A fourth independent clock drives symmetric exogenous reference-mid moves. Zero rates disable individual processes; at least one order-command rate must remain positive.

Each call to `SyntheticFlow.generate(duration, seed=...)` constructs a fresh NumPy `Generator`, so identical configuration, duration, and seed produce an identical immutable `FlowEvent` sequence without hidden state from previous calls. Price and quantity ranges, rates, probability bounds, tick alignment, seed width, and distribution-specific constraints are validated before generation.

Limit sides are balanced and quotes are placed at a strictly positive tick offset from the current reference mid. Exponential offsets use `ceil(Exponential(scale))`; geometric offsets use success probability `1 / scale`, making `scale` their mean tick distance. Prices are reconstructed from tick counts without relying on the active Decimal context. Cancel arrivals carry a deterministic uniform selector rather than guessing an order id before the event reaches a particular engine state.

### Engine integration

`SyntheticFlow.run` deliberately requires an empty, reset Python engine. It tracks the remaining quantity of every resting order it submitted, decrements makers from the actual returned C++ trades, adds only the observed residual of a new limit order, and maps each cancel selector onto the sorted active-id set. A supposedly active id that the engine cannot cancel is a hard error. The final active-id count must equal `Engine.resting_order_count`.

The run result retains generated/applied event records, exact engine outcomes, optional compact book observations, the final snapshot and canonical hash, the last reference mid, and cancel counts. Full engine snapshots are sampled only at the requested cadence; they are not part of the stochastic process or matching decision.

### Toxic lead–lag semantics

With probability `toxic_burst_prob` per baseline market arrival, that arrival becomes the first member of a same-side burst. The remaining market commands are inserted into the event calendar at `toxic_burst_spacing_seconds`; a same-direction reference-mid move is scheduled one spacing interval after the final burst member. Other independent arrivals may interleave naturally. A burst reaching the simulation horizon may be right-censored, and no post-horizon event is emitted.

The diagnostic statistic does not inspect the internal toxic label. For every reference-mid move, it sums signed market quantity in a fixed 10 ms lookback window and multiplies by the subsequent move direction, then averages across moves. Thus baseline and toxic paths are measured using the same observable side/quantity/timestamp/mid data.

### Verification and limitations

Tests check deterministic paths, invalid configurations, Poisson count deviations, exponential interarrival goodness-of-fit, exponential and geometric offset behavior, structural toxic-burst ordering, deterministic engine outcomes, tracker/book agreement, and a multi-replication Welch comparison. The committed diagnostic uses 40 independent seeds per group and a fixed bootstrap seed; raw replication scores remain in JSON.

This process is designed for controlled experiments, not calibrated exchange realism. Quantities are uniform within configured bounds, cancellations select active generated orders uniformly, the reference mid is exogenous rather than derived from the book, and the toxic parameters intentionally produce a strong stress regime. Public tick-data replay remains an optional future realism upgrade and is not represented as completed.

Full configurations, statistics, raw scores, the generated plot, and reproduction command are recorded in `results/experiments/phase5_order_flow_report.md`.

## Phase 6 — Classical market-making baseline

### Formula boundary and execution adapter

`AvellanedaStoikovAgent` directly evaluates the finite-horizon approximation
from equations (29)--(30) of Avellaneda and Stoikov (2008).  Its continuous
reservation price and total spread are returned before any market mechanics
are applied.  The simulation adapter separately rounds bids downward and asks
upward to integer ticks, then clamps against the live opposite best level to
guarantee passive submission.  Keeping these layers separate makes formula
tests exact and makes the discretization assumption visible.

The fixed-spread control is centered on mid regardless of inventory.  Its
static width equals the time-average, zero-inventory A--S width so it is not
given an arbitrary spread disadvantage.  The naive inventory control uses the
same width and a declared constant shift of one tick per 20 inventory units;
it deliberately has no dependence on volatility, risk aversion, or remaining
horizon.

### Calibration choices

Realized volatility is `sqrt(sum(delta_mid^2) / elapsed_seconds)`, expressed in
price units per square-root second to match the simulator's time base.  The
recorded 1,800-second path produced `sigma=0.01415784` from 3,608 one-tick
moves.

Fill intensity is measured inside the actual C++ book after a 30-second
external-book warm-up.  One-unit, two-sided probes are observed for 120 seconds
under each of 12 seeds at distances one through six ticks and immediately
reposted after fills.  A Poisson GLM uses log exposure as an offset, rather than
regressing noisy log rates or inventing pseudo-counts.  The fitted
`A=13.60296/s` and `kappa=179.44382` are simulator estimates; no literature
default enters the policy.  Raw side/seed counts are retained.

### Experiment accounting and inference

Market-maker order ids and external-flow order ids have distinct trackers.
Every engine trade decrements exactly one tracker; market-maker executions
update integer-tick cash and signed inventory from the maker side.  Terminal
P&L is exact tick cash plus inventory marked at the final exogenous mid.
Time-weighted RMS inventory integrates the inventory step function between
events, rather than averaging irregular fill observations.  One-second
inventory-direction markout is quantity weighted.

The three policies receive the same immutable generated event path within each
of 50 independent seed tuples.  Primary metrics are marked P&L and RMS
inventory.  Inference uses paired differences, 20,000 fixed-seed bootstrap
resamples, paired t-tests, and Holm correction across the four primary
comparisons.  This protocol is the evaluation contract to reuse when Phase 7
is specified; no Phase 7 regime code is included here.

The supported result is inventory-risk reduction, not P&L dominance.  Relative
to fixed quoting, A--S changed mean RMS inventory by `-23.495` with paired 95%
bootstrap interval `[-29.027, -18.669]`, while its P&L change of `+0.313` had
interval `[-0.893, 1.400]`.  Against the linear heuristic, A--S changed RMS
inventory by `-0.833` (`[-1.439, -0.214]`) and P&L by `-0.111`
(`[-0.387, 0.174]`).  The raw study and all limitations are recorded in
`results/experiments/phase6_baseline_mm_report.md`.

## Phase 7 — Experimental design and statistics

### OFAT construction and reuse

The grid contains fee, added-latency, volatility, and flow-toxicity sweeps with
three levels each.  The common zero-fee/zero-latency/medium-volatility/non-toxic
baseline is simulated once and reused in each dimension, giving twelve
displayed cells from nine unique execution scenarios.  This prevents identical
cells from acquiring different Monte Carlo noise or different bootstrap
intervals merely because they were rerun.

Toxicity is varied while expected mid-move variance is held approximately
constant.  With eight base market arrivals per second, toxic probabilities
`0`, `0.05`, and `0.15` add expected predictive move rates `0`, `0.4`, and
`1.2`; independent mid-move rates are reduced from `2.0` to `1.6` and `0.8`.
The resulting long-path sigma estimates differ by less than 1.3%.

### Latency and fee semantics

At each refresh, a quote is passive relative to the decision-time book.  The
old quote remains live until the delayed cancel/replace reaches the engine.
The replacement keeps its decided price rather than being reclamped on
arrival, so a sufficiently stale order can cross, execute as taker, and incur
taker fees.  A deterministic test forces this path.  Latency must remain below
the refresh interval so pending replacements do not overtake one another.

Maker fees are charged on maker execution notional; negative values are
rebates.  Taker fees apply to stale crossing execution and to a terminal hedge
of residual inventory at the final reference mid.  The latter deliberately
isolates inventory-dependent fee exposure but omits hedge spread and impact.

### Metric and inference definitions

Cash remains integer ticks while percentage fees are accumulated in price
units.  Event-time marked equity produces maximum drawdown.  Exact integrals of
`q` and `q^2` between events produce time-weighted inventory variance.  The
reward-to-variance ratio is mean one-second marked-P&L increment divided by its
sample variance; it is neither annualized nor labeled a Sharpe ratio.  Signed
markout compares fill price to the reference mid exactly one second later and
excludes right-censored terminal fills.

Each cell retains 30 matched seeds per strategy.  Every metric mean gets a
10,000-resample percentile bootstrap interval.  A--S versus each control uses
a two-sided Wilcoxon signed-rank test on paired seeds; Holm correction covers
the two comparisons within each cell/metric.  Raw runs, not only aggregates,
are versioned.

### Supported and unsupported conclusions

In the high-volatility cell, A--S inventory variance is distinguishably below
fixed by `157.954` units squared (paired 95% interval
`[97.233, 232.912]` in magnitude, Holm `p=3.73e-9`) and below linear skew by
`32.425` (`[23.772, 41.439]`, Holm `p=8.01e-8`).  It earns lower mean P&L in
exchange for that risk reduction.

Under heavy toxic flow, A--S has no distinguishable advantage over linear skew
on P&L, reward-to-variance, drawdown, inventory variance, or markout.  Its
signed markout falls from `0.011234` to `0.008938` as toxicity increases even
though extra burst fills raise P&L.  The experiment therefore supports a
regime-dependent inventory-risk claim, not general superiority.  Complete
tables, plots, tests, and limitations are in
`results/experiments/phase7_experimental_design_report.md`.

## Phase 8 — Learned inventory-aware correction

### Residual-policy boundary

The learned component is deliberately restricted to a correction on top of the
scenario-calibrated A--S quote.  Its Cartesian action grid contains three
reservation-price shifts (`-3`, `0`, and `+3` ticks) and three total-spread
offsets (`-1`, `0`, and `+2` ticks).  The continuous spread is floored at one
tick before the existing execution adapter.  This preserves an interpretable
model prior, bounds exploratory quotes, and makes every action auditable.

A compact DQN fits the discrete action surface better than introducing a
continuous-policy method.  The network is a `5 -> 32 -> 32 -> 9` tanh MLP.
PyTorch provides tensor operations, autodifferentiation, and Adam only; the
replay ring buffer, epsilon-greedy action selection, target-network updates,
Bellman targets, Huber loss, gradient clipping, and checkpoint validation are
implemented locally.  No second RL algorithm or RL framework is included.

The final layer initially selects the exact neutral correction.  Consequently,
the episode-zero greedy checkpoint is A--S rather than an arbitrary random
residual, and held-out validation can honestly retain it if training fails.

### Causal state and reward accounting

At decision time the evaluator constructs inventory, remaining horizon,
five-second trailing realized volatility, displayed best-level imbalance, and
five-second trailing signed own-fill rate.  Mid moves and fills enter these
deques only after their simulator event is processed.  No future markout,
internal toxic label, burst id, regime name, fee schedule, or latency value is
part of the state.

Optional reward callbacks partition the existing exact event-time accounting
between quote decisions.  Each reward is the marked-equity change after maker
and taker fees minus `0.0001 * integral(q^2 dt)` for that interval.  The terminal
callback includes the declared terminal hedge fee.  The reward sequence
therefore telescopes to terminal net P&L minus the full integrated inventory
penalty; an integration test asserts this identity.  Classical policies do not
implement the callback and retain identical behavior.

### Training, selection, and evaluation separation

Training uses 720 unique seeds from `200000` through `200719`, balanced over
the nine unique OFAT scenarios with a fixed shuffled schedule.  Every 120
episodes, a greedy checkpoint is evaluated on seeds `300000` and `300001` in
all nine scenarios.  The evaluation seeds remain the frozen Phase 7 set
`10000` through `10029`.  The three sets are disjoint and written into the
checkpoint.

Episode 600 maximized the 18-path validation objective at `2.46660`; episode
720 declined to `2.40267` and was not selected.  The run produced 86,400
environment decisions and 85,401 gradient updates.  The checkpoint embeds the
SHA-256 hash of the Phase 7 input, and evaluation rejects a different input.

### Inference family and supported conclusion

The learned-versus-A--S study retains the same 30 matched seeds, six metrics,
10,000-resample bootstrap intervals, and paired Wilcoxon tests as Phase 7.
Holm correction spans the three levels within each dimension and metric.

The policy reduces inventory variance in all twelve displayed cells.  Under a
5 bp terminal taker fee, its mean absolute terminal inventory falls from
`21.6` to `6.9`, lowering mean hedge fee from `1.0798` to `0.3449`; this explains
the net P&L improvement of `+0.6429` without an unexplained alpha claim.  Under
high volatility it changes P&L by `+0.2373` with paired interval
`[+0.0653, +0.4303]` and within-dimension Holm `p=0.0477`, while also improving
drawdown, inventory variance, and markout.

Ordinary zero-fee P&L changes by `-0.0920` with interval
`[-0.3570, +0.1470]`; no latency or toxicity P&L comparison is distinguishable.
At low volatility, inventory variance drops from `336.6` to `37.7`, but P&L
changes by `-0.2730` and markout worsens.  The supported result is an
interpretable, regime-dependent inventory-control adjustment, not general
learned-policy dominance.

The 30 evaluation seeds condition on one selected training run and therefore
do not measure optimization uncertainty.  The validation sample is small, all
regimes share the same synthetic model family, terminal liquidation omits
spread and impact, and the action grid is coarse.  These limitations are
retained with the raw runs in
`results/experiments/phase8_learned_mm_report.md`.

## Future decision log

Later-phase design choices will be appended here when they are implemented and validated.
