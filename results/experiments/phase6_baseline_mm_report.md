# Classical market-making calibration and comparison

## Scope and model

This is a controlled research-simulator study, not evidence of a production
trading strategy.  The implementation follows the finite-horizon,
first-order approximation in equations (29)--(30) of Marco Avellaneda and
Sasha Stoikov, *High-frequency trading in a limit order book* (2008):

\[
r(s,q,t)=s-q\gamma\sigma^2(T-t)
\]

\[
\delta_a+\delta_b=\gamma\sigma^2(T-t)
  +\frac{2}{\gamma}\log\left(1+\frac{\gamma}{\kappa}\right).
\]

The continuous bid and ask are symmetric about the reservation price.  A
separate execution adapter rounds bids down and asks up to the `0.01` tick,
then clamps them one tick away from the live opposite best price if necessary.
The formula tests run before this adapter so exchange discretization cannot
mask a mathematical error.

Original source: [Avellaneda and Stoikov (2008), Quantitative Finance
8(3), 217--224](https://math.nyu.edu/inmemoriam/avellaneda/HighFrequencyTrading.pdf).

## Simulator-native calibration

### Volatility

The reference mid was observed for 1,800 simulated seconds under the same
non-toxic flow configuration used for evaluation.  There were 3,608 one-tick
mid moves.  The diffusion estimate was computed without annualization:

\[
\hat\sigma=\sqrt{\frac{\sum_i(\Delta S_i)^2}{1{,}800}}
  =0.01415784\ \text{price units}/\sqrt{\text{second}}.
\]

The corresponding realized variance rate was `0.0002004444` price-units
squared per second.

### Fill intensity

The calibration uses the actual C++ matching engine and Phase 5 order flow,
not direct draws from the assumed intensity curve.  For each distance from one
through six ticks:

1. Build the external book for a 30-second warm-up.
2. Post one-unit bid and ask probes at the selected distance.
3. Repost a side immediately after its probe fills.
4. Measure 120 seconds per seed across 12 common seeds.

Each distance therefore has 2,880 live-quote seconds of exposure.  A Poisson
GLM with `log(exposure)` as an offset fits
`log(E[fills]) = log(exposure) + log(A) - kappa * distance`.

| Distance | Fills | Empirical rate/s | Fitted rate/s |
|---:|---:|---:|---:|
| 1 tick | 6,505 | 2.258681 | 2.261095 |
| 2 ticks | 1,095 | 0.380208 | 0.375841 |
| 3 ticks | 178 | 0.061806 | 0.062473 |
| 4 ticks | 25 | 0.008681 | 0.010384 |
| 5 ticks | 5 | 0.001736 | 0.001726 |
| 6 ticks | 2 | 0.000694 | 0.000287 |

The fitted parameters are:

- `A = 13.60296 fills/second`, 95% model interval `[12.82591, 14.42708]`.
- `kappa = 179.44382 per price unit`, 95% model interval
  `[174.90105, 183.98659]`.
- Poisson deviance is `2.21519` on 4 residual degrees of freedom
  (`deviance/df = 0.55380`).

`A` scales the execution intensity but cancels from the approximate optimal
spread; `kappa` enters the quote formula directly.  Both are retained because
the calibration is also a goodness-of-fit check of the assumed arrival model.

## Controlled comparison protocol

The evaluation contract is frozen for reuse in Phase 7: independent
replications, common random numbers within each three-strategy tuple, raw
replication retention, paired differences, nonparametric bootstrap intervals,
and paired tests on predeclared primary metrics.

- 50 independent seeds, with the identical generated `FlowEvent` path sent to
  all three strategies for a given seed.
- 120 simulated seconds per replication; quotes refreshed every 0.5 seconds;
  quote quantity 3.
- Non-toxic order flow: 30 limit, 8 market, 16 cancel, and 2 mid-move base
  arrivals per second.
- Primary metrics declared before comparison: terminal marked P&L and
  time-weighted RMS inventory.
- 20,000 paired bootstrap resamples with fixed seed 88,731.
- Two-sided paired t-tests with Holm correction over the four primary
  comparisons.  Bootstrap intervals carry the main effect-size interpretation;
  p-values are supplementary.

Risk aversion was fixed ex ante at `gamma=0.1`.  The fixed-spread control uses
the time-average, zero-inventory A--S spread (`0.01234511`) but remains centered
on mid.  The naive control uses that same static width and a transparent
heuristic shift of `0.0005` price units per inventory unit (one tick per 20
units); it has no volatility, horizon, or risk-aversion derivation.

## Results

| Strategy | Mean marked P&L (bootstrap 95% CI) | Mean RMS inventory (bootstrap 95% CI) | Mean abs. terminal inventory | Mean filled quantity |
|---|---:|---:|---:|---:|
| A--S | 5.818 `[5.132, 6.596]` | 11.762 `[10.553, 13.071]` | 25.40 | 510.48 |
| Fixed spread | 5.505 `[4.048, 7.145]` | 35.258 `[30.117, 40.983]` | 51.02 | 529.98 |
| Linear skew | 5.929 `[5.316, 6.584]` | 12.595 `[11.523, 13.663]` | 13.86 | 493.58 |

Paired effects are reported as A--S minus comparator:

| Comparison | Metric | Mean paired difference | Paired bootstrap 95% CI | Holm p |
|---|---|---:|---:|---:|
| A--S - fixed | Marked P&L | +0.313 | `[-0.893, 1.400]` | 0.8928 |
| A--S - fixed | RMS inventory | -23.495 | `[-29.027, -18.669]` | 4.73e-11 |
| A--S - linear skew | Marked P&L | -0.111 | `[-0.387, 0.174]` | 0.8928 |
| A--S - linear skew | RMS inventory | -0.833 | `[-1.439, -0.214]` | 0.0347 |

The supported conclusion is narrow: in this configuration, inventory-aware
quoting substantially reduces pathwise inventory risk relative to symmetric
fixed quoting.  A--S also has modestly lower RMS inventory than the chosen
linear heuristic.  The experiment does **not** resolve a P&L difference among
the strategies, and the linear heuristic ends with lower absolute inventory
than A--S despite slightly higher pathwise RMS inventory.  No strategy is
claimed to dominate.

The one-second inventory-direction markout means are all close to zero
(`-0.000114`, `-0.000158`, and `-0.000174` respectively), as expected because
this Phase 6 comparison deliberately excludes toxic flow.  Adverse-selection
stress testing is deferred.

## Reproduction and artifacts

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
PYTHON=.venv/bin/python scripts/run_baseline_mm_diagnostics.sh
```

- Raw configuration, every calibration replication, every strategy
  replication, confidence intervals, and test statistics:
  `results/experiments/phase6_baseline_mm_diagnostics.json`
- Calibration and comparison figure:
  `results/experiments/phase6_baseline_mm_diagnostics.png`
- Formula, fit, engine-accounting, and determinism tests:
  `sim/tests/test_baseline_mm.py`

The final CI-equivalent run passed all four release CTest targets in 4.81
seconds, including 199 assertions across 20 C++ cases and all 8 focused Phase 6
Python cases.  The separate ASan/UBSan build passed its C++ target in 8.80
seconds with no sanitizer findings.

## Limitations

- The Phase 5 reference mid is a symmetric compound-Poisson tick process, so
  Brownian motion is an approximation at the experiment horizon.
- The empirical intensity fit pools bid and ask exposure and assumes a common
  exponential curve.  The two fills at six ticks make that tail estimate noisy.
- Common event paths reduce Monte Carlo noise, but strategies create different
  books after their decisions; common randomness is not identical endogenous
  state.
- Quotes have no latency, fees, rebates, or queue-position model beyond the
  matching engine's literal price-time priority.
- Terminal inventory is marked at the exogenous reference mid without forced
  liquidation cost.
- Results characterize this configured simulator only and should not be read
  as venue calibration or live-trading evidence.
