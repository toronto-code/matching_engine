# Regime-grid experimental design and statistical results

## Scope

This study evaluates the Phase 6 Avellaneda--Stoikov policy and its two
controls inside the research simulator.  It is not a production execution
claim or a backtest on venue data.  The design is one-factor-at-a-time (OFAT),
not a full factorial: each sweep changes one conceptual factor around a shared
baseline, and the same 30 seeds are matched across all three strategies.

The four baseline aliases reuse the same simulated results rather than
silently spending compute on identical cells.  Twelve cells are displayed from
nine unique execution scenarios.

## Predeclared protocol

- 30 independent seeds per cell and strategy; 60 simulated seconds per run.
- Common generated `FlowEvent` paths within each seed/cell strategy tuple.
- Quotes refreshed every 500 ms with quantity 3.
- Phase 6 `kappa=179.44382` retained.  Each distinct flow configuration gets a
  separate 1,800-second realized-volatility estimate for the A--S policy.
- Every cell/strategy/metric reports a fixed-seed, 10,000-resample percentile
  bootstrap 95% interval for its mean.
- Strategy comparisons use two-sided Wilcoxon signed-rank tests across matched
  seeds.  P-values are Holm-adjusted across the two A--S comparisons within
  each cell and metric.
- Effect sizes remain paired mean differences with paired bootstrap intervals;
  p-values are supplementary.

The six per-run metrics are:

1. **Net P&L:** terminal cash plus inventory marked at reference mid, less
   execution fees and any terminal hedge fee.
2. **Reward-to-variance ratio:** mean one-second marked-P&L increment divided
   by the sample variance of those increments.  It is deliberately not called
   a Sharpe ratio and is not annualized.
3. **Maximum drawdown:** maximum peak-to-trough decline of event-time marked
   equity, including fees and terminal hedge cost.
4. **Inventory variance:** exact time-weighted
   `E[q^2] - E[q]^2`, integrated between events.
5. **Fill rate:** total agent filled quantity per simulated second.
6. **Signed markout:** quantity-weighted
   `direction * (mid(t + 1 second) - fill price)`, where direction is +1 for
   buys and -1 for sells.  Fills without a full forward second are excluded.
   Higher is better for the maker; its negative is reported as adverse-selection
   cost in the raw data.

## Regime construction

| Dimension | Levels | What changes |
|---|---|---|
| Fees | zero; 0.2 bp maker rebate; 5 bp taker fee | Maker cost on fills; taker cost on stale crossing quotes and a reference-mid terminal hedge |
| Added quote latency | 0 ms; 5 ms; 50 ms | Delayed cancel/replace; the old quote stays live and the replacement can arrive stale |
| Volatility | low; medium; high | Independent one-tick mid-move rate 0.5, 2, and 8 per second |
| Flow toxicity | none; moderate; heavy | Toxic burst probabilities 0, 0.05, and 0.15 with eight-child bursts |

The toxicity sweep reduces independent mid-move rates to 2.0, 1.6, and 0.8
per second.  Because toxic moves arrive at expected rates 0, 0.4, and 1.2 per
second, expected total mid-move variance stays approximately constant at two
one-tick moves per second.  The recorded realized sigmas are `0.014267`,
`0.014103`, and `0.014277`, so the toxicity comparison is not merely a hidden
volatility sweep.

The measured low/medium/high sigmas are `0.007184`, `0.014267`, and `0.028325`
price units per square-root second.

## Results by dimension

All six metrics and their bootstrap intervals appear in the linked plot for
each dimension.  The tables below retain the two headline metrics in text.

### Fees

| Level | Strategy | Net P&L, mean [95% CI] | Inventory variance, mean [95% CI] |
|---|---|---:|---:|
| Zero | A--S | 2.685 `[2.338, 3.056]` | 111.0 `[90.2, 133.7]` |
| Zero | Fixed | 2.684 `[1.989, 3.435]` | 367.2 `[271.6, 471.7]` |
| Zero | Linear | 2.651 `[2.325, 3.005]` | 85.9 `[70.9, 103.2]` |
| Maker rebate 0.2 bps | A--S | 3.223 `[2.867, 3.593]` | 111.0 `[90.4, 133.5]` |
| Maker rebate 0.2 bps | Fixed | 3.245 `[2.546, 3.980]` | 367.2 `[271.9, 476.8]` |
| Maker rebate 0.2 bps | Linear | 3.178 `[2.841, 3.536]` | 85.9 `[70.7, 103.2]` |
| Taker fee 5 bps | A--S | 1.605 `[1.302, 1.929]` | 111.0 `[90.0, 133.2]` |
| Taker fee 5 bps | Fixed | 0.838 `[0.338, 1.362]` | 367.2 `[272.0, 478.7]` |
| Taker fee 5 bps | Linear | 2.152 `[1.815, 2.519]` | 85.9 `[70.6, 103.1]` |

[Fees plot](phase7_fees_regimes.png)

Fees do not alter order decisions, so fill, inventory, and markout metrics are
identical across fee levels by construction.  The maker rebate raises P&L in
proportion to executed notional.  Under the terminal taker fee, A--S beats
fixed P&L by `+0.767` (`[0.426, 1.149]`, Holm `p=0.000137`) because fixed
quoting carries more terminal inventory.  A--S loses to the linear heuristic by
`-0.548` (`[-0.739, -0.382]`, Holm `p=9.31e-8`).  This is a risk-management
result, not universal strategy dominance.

### Added quote latency

| Level | Strategy | Net P&L, mean [95% CI] | Inventory variance, mean [95% CI] |
|---|---|---:|---:|
| 0 ms | A--S | 2.685 `[2.338, 3.056]` | 111.0 `[90.2, 133.7]` |
| 0 ms | Fixed | 2.684 `[1.989, 3.435]` | 367.2 `[271.6, 471.7]` |
| 0 ms | Linear | 2.651 `[2.325, 3.005]` | 85.9 `[70.9, 103.2]` |
| 5 ms | A--S | 2.692 `[2.353, 3.042]` | 108.6 `[88.1, 131.3]` |
| 5 ms | Fixed | 2.786 `[2.082, 3.521]` | 379.2 `[274.8, 495.6]` |
| 5 ms | Linear | 2.660 `[2.317, 3.015]` | 87.2 `[72.5, 104.0]` |
| 50 ms | A--S | 2.619 `[2.274, 2.969]` | 101.3 `[81.3, 124.3]` |
| 50 ms | Fixed | 2.545 `[1.922, 3.196]` | 333.6 `[251.0, 423.0]` |
| 50 ms | Linear | 2.609 `[2.314, 2.909]` | 82.3 `[67.1, 100.0]` |

[Latency plot](phase7_latency_regimes.png)

No paired A--S P&L contrast is distinguishable at any latency level.  Only one
unit of unintended taker volume occurred per strategy across all 30 recorded
50 ms runs, so this particular flow rate and 60-second horizon do not create a
strong latency stress.  The implementation demonstrably supports stale
crossing quotes, but the result is reported as weak rather than exaggerated.

### Volatility

| Level | Strategy | Net P&L, mean [95% CI] | Inventory variance, mean [95% CI] |
|---|---|---:|---:|
| Low | A--S | 2.379 `[2.048, 2.728]` | 336.6 `[239.4, 453.4]` |
| Low | Fixed | 2.315 `[1.865, 2.815]` | 469.6 `[319.2, 659.6]` |
| Low | Linear | 2.290 `[2.067, 2.524]` | 65.8 `[55.3, 77.4]` |
| Medium | A--S | 2.685 `[2.338, 3.056]` | 111.0 `[90.2, 133.7]` |
| Medium | Fixed | 2.684 `[1.989, 3.435]` | 367.2 `[271.6, 471.7]` |
| Medium | Linear | 2.651 `[2.325, 3.005]` | 85.9 `[70.9, 103.2]` |
| High | A--S | 3.468 `[2.962, 4.009]` | 28.5 `[24.8, 32.2]` |
| High | Fixed | 5.499 `[3.464, 7.750]` | 186.4 `[123.6, 262.8]` |
| High | Linear | 4.114 `[3.236, 5.028]` | 60.9 `[51.7, 70.4]` |

[Volatility plot](phase7_volatility_regimes.png)

This sweep supplies the clearest A--S inventory-risk advantage.  In the high
volatility cell, paired A--S-minus-control inventory-variance effects are:

- Versus fixed: `-157.954`, 95% CI `[-232.912, -97.233]`, Holm
  `p=3.73e-9`.
- Versus linear: `-32.425`, 95% CI `[-41.439, -23.772]`, Holm
  `p=8.01e-8`.

A--S also has lower maximum drawdown than both controls in that cell.  This
does not translate into higher mean P&L: it earns less by quoting more
defensively.  At low volatility the hand-set linear skew has much lower
inventory variance than A--S (`65.8` versus `336.6`), another explicit failure
of universal dominance.

### Flow toxicity

| Level | Strategy | Net P&L, mean [95% CI] | Inventory variance, mean [95% CI] |
|---|---|---:|---:|
| None | A--S | 2.685 `[2.338, 3.056]` | 111.0 `[90.2, 133.7]` |
| None | Fixed | 2.684 `[1.989, 3.435]` | 367.2 `[271.6, 471.7]` |
| None | Linear | 2.651 `[2.325, 3.005]` | 85.9 `[70.9, 103.2]` |
| Moderate | A--S | 3.913 `[3.583, 4.250]` | 62.7 `[49.3, 77.2]` |
| Moderate | Fixed | 4.130 `[3.581, 4.693]` | 179.9 `[133.1, 234.7]` |
| Moderate | Linear | 3.945 `[3.665, 4.236]` | 49.4 `[41.2, 57.7]` |
| Heavy | A--S | 4.652 `[4.365, 4.964]` | 31.8 `[24.6, 40.0]` |
| Heavy | Fixed | 4.818 `[4.131, 5.720]` | 85.1 `[51.0, 133.0]` |
| Heavy | Linear | 4.698 `[4.403, 4.989]` | 26.8 `[22.4, 31.8]` |

[Toxicity plot](phase7_toxicity_regimes.png)

Heavy toxic flow is the required honest non-result.  A--S is not statistically
distinguishable from the linear heuristic on P&L (Holm `p=1.0`),
reward-to-variance (`p=0.299`), drawdown (`p=0.829`), inventory variance
(`p=0.229`), or signed markout (`p=0.477`).  Its inventory-variance point
estimate is actually higher (`31.8` versus `26.8`).

A--S signed markout falls from `0.011234` without toxicity to `0.008938` under
heavy toxicity.  It remains positive because the metric includes earned
spread, but the `0.002296` decline is worse post-fill selection.  P&L rises at
the same time because bursts raise A--S fill rate from `4.48` to `8.32` units
per second; the extra spread capture masks part of the selection loss.  This is
why both P&L and markout are required.

## Reproduction and artifacts

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
PYTHON=.venv/bin/python scripts/run_experiment_grid.sh
```

- Raw per-seed runs, all bootstrap summaries, all paired effects/tests, exact
  configs, volatility calibrations, and package versions:
  `results/experiments/phase7_regime_grid.json`.
- Four six-metric plots:
  `results/experiments/phase7_{fees,latency,volatility,toxicity}_regimes.png`.

The final CI-equivalent workflow passed all five release CTest targets in 5.92
seconds, including 199 assertions across 20 C++ cases and all 11 focused Phase
7 Python cases.  The separate ASan/UBSan C++ target passed in 8.46 seconds with
no sanitizer findings.

## Limitations

- OFAT identifies marginal behavior around this baseline but cannot estimate
  interactions such as latency times toxicity.  A full factorial remains a
  deliberate stretch goal.
- The terminal hedge is priced at reference mid plus the configured taker fee;
  it has no spread, market impact, or hedge latency.
- A delayed order is passive when decided but may cross when it reaches the
  book.  Network jitter, exchange processing variance, and cancel races are not
  modeled.
- The maker rebate and taker fee are illustrative simulator regimes, not a
  claim about any venue's fee schedule.
- Markout includes spread relative to the future mid.  The raw output also
  records its negative as adverse-selection cost, but does not decompose spread
  capture and subsequent mid movement into separate causal estimates.
- Confidence intervals and tests describe this synthetic generator and these
  fixed policy hyperparameters.  They do not establish external validity.
