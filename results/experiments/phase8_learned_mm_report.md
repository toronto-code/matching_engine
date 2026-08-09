# Learned inventory-aware quote corrections

## Scope and claim boundary

This study asks whether a small learned residual policy can improve the
closed-form Avellaneda--Stoikov (A--S) baseline inside the same research
simulator used in Phase 7.  It is not evidence of deployable trading alpha, a
venue-data backtest, or production exchange behavior.  The learned policy is
evaluated conditionally on one selected training run; the 30-seed intervals
measure environment-path uncertainty, not training-seed uncertainty.

The result is regime dependent.  The learned correction consistently reduces
inventory risk and drawdown.  It improves net P&L when terminal inventory is
expensive and modestly under high volatility, but it does not improve ordinary
zero-fee P&L, added-latency P&L, or toxic-flow P&L.

## Policy and implementation

The DQN never quotes from scratch.  At each 500 ms decision it observes exactly
five causal fields:

1. signed inventory `q`;
2. seconds remaining in the 60-second horizon;
3. realized volatility from squared reference-mid moves in the trailing five
   seconds;
4. top-level book imbalance `(bid_qty - ask_qty) / (bid_qty + ask_qty)`; and
5. signed own-fill quantity per second over the trailing five seconds.

At time zero the history-dependent fields are zero.  At later decisions the
lookback contains only events already processed by the simulator.  Fixed scales
normalize the state; no evaluation observation is used to fit a scaler.

The action is one of nine corrections to the scenario-calibrated A--S quote:

| Component | Discrete values |
|---|---|
| Reservation-price/center skew | `-3`, `0`, or `+3` ticks |
| Total spread-width offset | `-1`, `0`, or `+2` ticks |

The corrected spread is floored at one tick before the existing passive-order
adapter rounds and clamps it.  A positive center skew raises both quotes and
helps cover a short position; a negative skew lowers both and helps liquidate a
long position.

The network is a `5 -> 32 -> 32 -> 9` tanh MLP.  The output layer is initialized
to select the neutral `(0, 0)` residual.  PyTorch supplies tensors,
autodifferentiation, and Adam, while `sim/learned_mm.py` implements the replay
ring buffer, epsilon-greedy schedule, target network, one-step Bellman targets,
Huber loss, gradient clipping, and checkpoint format directly.  No RL library
is used.

The per-step training reward is

`change in marked P&L net of fees - 0.0001 * integral(q^2 dt)`.

The event-time inventory integral is exact between simulator mutations.  The
reward callbacks telescope to terminal net P&L less the full episode inventory
penalty; a deterministic integration test checks this identity.

## Leakage controls and training protocol

- Training: 720 episodes on seeds `200000` through `200719`, balanced across
  the nine unique Phase 7 scenarios by a fixed shuffled schedule.
- Validation: two fixed seeds, `300000` and `300001`, in every scenario at
  episodes 0, 120, 240, 360, 480, 600, and 720.
- Evaluation: the untouched Phase 7 seeds `10000` through `10029`.
- Selection criterion: mean validation reward across all 18 scenario/seed
  paths; episode 600 was selected at `2.46660`.  Episode 720 was lower at
  `2.40267` and was rejected.
- Training volume: 86,400 decisions and 85,401 gradient updates.  Replay
  capacity is 50,000, batch size 64, discount 0.99, learning rate `3e-4`, and
  target synchronization every 250 updates.  Epsilon decays from 1.0 to 0.05
  over 40,000 decisions.

Training, validation, and evaluation seed sets are disjoint and recorded in
the checkpoint.  The checkpoint also stores the SHA-256 hash of the frozen
Phase 7 results; evaluation refuses a mismatched input.

## Evaluation and inference

The learned policy and frozen Phase 7 A--S policy receive the same generated
flow path for each regime and seed.  There are 30 independent matched seeds per
cell, 12 displayed OFAT cells, and nine unique execution scenarios.  The six
Phase 7 metrics and definitions are unchanged.

Each strategy/metric/cell mean has a fixed-seed 10,000-resample percentile
bootstrap 95% interval.  Learned-minus-A--S effects use paired bootstrap
intervals and two-sided Wilcoxon signed-rank tests.  P-values are Holm-adjusted
across the three levels within each regime dimension and metric.  Effect sizes
and intervals remain primary; adjusted p-values are supplementary.

The following tables show the two headline metrics.  Deltas are learned minus
A--S.

### Fees

| Level | A--S P&L | Learned P&L | Delta P&L [95% CI], Holm p | A--S inv. var. | Learned inv. var. | Delta inv. var. [95% CI], Holm p |
|---|---:|---:|---:|---:|---:|---:|
| Zero | 2.685 | 2.593 | -0.092 `[-0.357, +0.147]`, `1.0` | 111.0 | 42.0 | -69.031 `[-90.361, -49.643]`, `1.12e-8` |
| Maker rebate | 3.223 | 3.121 | -0.102 `[-0.363, +0.145]`, `1.0` | 111.0 | 42.0 | -69.031 `[-91.136, -49.964]`, `1.12e-8` |
| Taker fee | 1.605 | 2.248 | +0.643 `[+0.434, +0.888]`, `3.91e-7` | 111.0 | 42.0 | -69.031 `[-90.797, -49.524]`, `1.12e-8` |

[All fee metrics and bootstrap intervals](phase8_fees_regimes.png)

### Added quote latency

| Level | A--S P&L | Learned P&L | Delta P&L [95% CI], Holm p | A--S inv. var. | Learned inv. var. | Delta inv. var. [95% CI], Holm p |
|---|---:|---:|---:|---:|---:|---:|
| 0 ms | 2.685 | 2.593 | -0.092 `[-0.357, +0.147]`, `1.0` | 111.0 | 42.0 | -69.031 `[-90.361, -49.643]`, `7.45e-9` |
| 5 ms | 2.692 | 2.554 | -0.138 `[-0.384, +0.101]`, `1.0` | 108.6 | 41.3 | -67.273 `[-88.578, -48.032]`, `5.59e-9` |
| 50 ms | 2.619 | 2.510 | -0.108 `[-0.366, +0.144]`, `1.0` | 101.3 | 39.2 | -62.082 `[-82.457, -44.129]`, `3.54e-8` |

[All latency metrics and bootstrap intervals](phase8_latency_regimes.png)

### Volatility

| Level | A--S P&L | Learned P&L | Delta P&L [95% CI], Holm p | A--S inv. var. | Learned inv. var. | Delta inv. var. [95% CI], Holm p |
|---|---:|---:|---:|---:|---:|---:|
| Low | 2.379 | 2.106 | -0.273 `[-0.592, +0.020]`, `0.542` | 336.6 | 37.7 | -298.927 `[-415.423, -200.970]`, `5.59e-9` |
| Medium | 2.685 | 2.593 | -0.092 `[-0.357, +0.147]`, `0.855` | 111.0 | 42.0 | -69.031 `[-90.361, -49.643]`, `7.45e-9` |
| High | 3.468 | 3.705 | +0.237 `[+0.065, +0.430]`, `0.0477` | 28.5 | 24.3 | -4.158 `[-6.406, -2.087]`, `0.00109` |

[All volatility metrics and bootstrap intervals](phase8_volatility_regimes.png)

### Flow toxicity

| Level | A--S P&L | Learned P&L | Delta P&L [95% CI], Holm p | A--S inv. var. | Learned inv. var. | Delta inv. var. [95% CI], Holm p |
|---|---:|---:|---:|---:|---:|---:|
| None | 2.685 | 2.593 | -0.092 `[-0.357, +0.147]`, `1.0` | 111.0 | 42.0 | -69.031 `[-90.361, -49.643]`, `1.12e-8` |
| Moderate | 3.913 | 3.741 | -0.172 `[-0.386, +0.025]`, `0.618` | 62.7 | 28.7 | -34.021 `[-47.035, -22.640]`, `5.10e-7` |
| Heavy | 4.652 | 4.649 | -0.003 `[-0.250, +0.234]`, `1.0` | 31.8 | 20.2 | -11.606 `[-18.444, -5.701]`, `0.000256` |

[All toxicity metrics and bootstrap intervals](phase8_toxicity_regimes.png)

## Where the policy helps, and why

### Inventory risk

At medium volatility, the learned policy uses the exact neutral A--S action for
51.5% of decisions.  Controlled probes show that it adds a `+3` tick center
skew when substantially short and a `-3` tick skew when substantially long,
usually widening by two ticks at the same extremes.  These directions are
economically coherent: both quotes move toward reducing the signed position.

The correction matters most at low volatility.  Classical A--S inventory skew
is proportional to `gamma * sigma^2 * (T-t)`, so it becomes weak when sigma is
small.  The discrete learned correction supplies a stronger inventory response,
reducing mean inventory variance from `336.6` to `37.7`.  The price is a
non-significant `-0.273` P&L effect and a worse one-second markout of `-0.00206`.
This is risk control, not free alpha.

At high volatility the A--S formula already reacts strongly.  The learned
policy therefore leaves the quote neutral for 91.2% of decisions and intervenes
selectively.  It improves P&L by `+0.237`, reward-to-variance by `+0.318`,
drawdown by `-0.170`, inventory variance by `-4.158`, and signed markout by
`+0.000374`; all paired intervals exclude zero, and the within-dimension Holm
P&L p-value is `0.0477`.  This is the clearest regime where a residual learner
adds value without replacing the model.

[Controlled inventory/volatility/horizon policy probes](phase8_policy_surface.png)

### Transaction costs

With zero fees, the learner's P&L effect is `-0.092` and not distinguishable
from zero.  Under the 5 bp terminal taker fee, mean absolute terminal inventory
falls from `21.6` units for A--S to `6.9` for the learner.  Mean terminal hedge
cost correspondingly falls from `1.0798` to `0.3449`.  The `0.7349` fee saving
more than offsets the `0.092` zero-fee P&L shortfall, explaining the observed
`+0.6429` net P&L effect without invoking an unexplained learned edge.

### Toxicity and latency non-results

The learned policy does not improve P&L under moderate toxicity
(`-0.172`, interval includes zero) or heavy toxicity (`-0.003`, interval
includes zero).  Under heavy toxicity it still reduces inventory variance by
`11.606`, drawdown by `0.085`, and improves signed markout by `0.000330`, while
fill rate falls by `0.120` units per second.  The defensible conclusion is that
it trades a little participation for risk control; it does not solve adverse
selection or create toxic-flow alpha.

No latency cell shows distinguishable P&L improvement.  Explicit latency is not
in the declared state, and the Phase 7 environment itself produced little stale
taker volume.  The learned policy retains its inventory-risk advantage, but a
latency-specific performance claim is unsupported.

## Limitations

- Training and evaluation seeds are independent, but both come from the same
  synthetic regime families.  Generalization to a new data-generating process
  is untested.
- One network-training seed is selected.  Repeated training seeds would be
  required to quantify optimization uncertainty separately from environment
  uncertainty.
- Validation contains only 18 paths per checkpoint, so checkpoint selection can
  be noisy.
- The nine-action grid is intentionally coarse.  It makes behavior auditable but
  cannot represent small continuous corrections.
- The mid is exogenous, fill dynamics are simulator-specific, and terminal
  liquidation omits spread and impact.  Results must not be read as live-market
  performance.
- No hyperparameter sweep, model ensemble, recurrent state, second RL algorithm,
  or full-factorial regime search was added.

## Reproduction and artifacts

Install `requirements.txt`, including PyTorch, then run:

```bash
CXX=/opt/homebrew/opt/llvm/bin/clang++ \
AR=/usr/bin/ar RANLIB=/usr/bin/ranlib \
PYTHON=.venv/bin/python scripts/run_learned_study.sh
```

The selected checkpoint is `learned_mm_dqn.pt`; training diagnostics are in
`learned_mm_training.json`; raw evaluation replications, summaries, paired
effects, adjusted p-values, policy probes, input hashes, and action counts are
in `phase8_learned_regime_grid.json`.
