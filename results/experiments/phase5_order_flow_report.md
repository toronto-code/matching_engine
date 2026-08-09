# Synthetic Order-Flow Validation Report

## Scope

This report validates a configurable synthetic process for controlled market-making experiments. It is not a claim that the parameters reproduce a particular exchange. Public tick-data replay remains optional and was not implemented because synthetic-flow validation is sufficient for this phase.

The raw machine-readable results are committed in [`phase5_order_flow_diagnostics.json`](phase5_order_flow_diagnostics.json), and the generated two-panel check is [`phase5_order_flow_diagnostics.png`](phase5_order_flow_diagnostics.png).

## Environment and reproduction

The recorded run used Python 3.14.6, NumPy 2.5.1, SciPy 1.18.0, and Matplotlib 3.11.1. Reproduce it from an environment containing `requirements.txt` with:

```bash
PYTHON=.venv/bin/python scripts/run_order_flow_diagnostics.sh
```

The script performs a fresh release build of `lobsim`, runs the deterministic simulations, writes the complete configurations and replication scores to JSON, and regenerates the PNG.

## Arrival-process calibration

Limit, market, and cancel processes were generated independently for 500 simulated seconds with configured rates of 12, 4, and 8 events/second. Observed counts are compared with their Poisson expectations using `(count - rate × duration) / sqrt(rate × duration)`. Interarrival samples are compared with the fully specified exponential distribution using a one-sample Kolmogorov–Smirnov diagnostic.

| Process | Expected | Observed | Count z | Mean gap | Expected gap | KS p-value |
|---|---:|---:|---:|---:|---:|---:|
| Limit | 6,000 | 6,051 | 0.658 | 0.08263 s | 0.08333 s | 0.430 |
| Market | 2,000 | 2,026 | 0.581 | 0.24656 s | 0.25000 s | 0.914 |
| Cancel | 4,000 | 4,034 | 0.538 | 0.12394 s | 0.12500 s | 0.642 |

These are seeded diagnostics rather than repeated hypothesis searches. The implementation itself maintains one separately rescheduled exponential clock per base process.

## Resting-book shape

The shape run uses 60 limit, 4 market, and 45 cancel arrivals/second; exponential offset scale 3 ticks; no toxic bursts; and a fixed reference mid. It runs for 180 simulated seconds. The first 60 seconds are discarded, after which 120 one-second snapshots are averaged by tick distance from the reference mid. Quantities and matching outcomes come from the actual C++ engine, not from placement counts alone.

Bid and ask mean resting quantity decline sharply with distance. The one-sided Spearman results over offsets 1–12 are identical after rounding:

| Side | Spearman rho | One-sided p-value | Mean depth, ticks 1–3 | Mean depth, ticks 9–12 | Near/far ratio |
|---|---:|---:|---:|---:|---:|
| Bid | -0.993 | 6.51e-11 | 5,343.34 | 360.08 | 14.84× |
| Ask | -0.993 | 6.51e-11 | 5,144.43 | 309.09 | 16.64× |

The final engine held 2,484 resting orders after 8,029 successful generated cancels. This is the intended qualitative shape—dense near the reference mid and progressively thinner farther away—under one disclosed configuration, not a universal calibration result.

## Toxic-flow distinction

The baseline and treatment each use 40 independent, disjoint seeds and 120 simulated seconds per replication. Both have base rates of 40 limit, 5 market, and 30 cancel events/second plus 0.8 baseline reference-mid moves/second. The treatment changes only `toxic_burst_prob` from 0 to 0.15; burst size is 16.

For each mid move, the observable score sums signed market quantity over the preceding 10 ms and aligns its sign with the subsequent move. Internal `toxic` and `burst_id` labels are not used. Higher scores therefore mean recent order-flow imbalance predicts the next simulated mid direction.

| Statistic | Recorded value |
|---|---:|
| Baseline mean | -0.0548 |
| Toxic mean | 95.0405 |
| Mean difference | 95.0953 |
| Bootstrap 95% CI for mean difference | [92.5538, 97.6711] |
| Welch t statistic | 72.570 |
| One-sided Welch p-value | 1.30e-43 |
| Hedges' g | 16.071 |

The large effect is expected because this is a deliberately strong adverse-selection stress mode. It demonstrates that toxic mode is mechanically and statistically distinct from independent noise flow; it should not be interpreted as an empirical effect-size estimate.

## Limitations

- Arrival rates and size bounds are user-selected rather than estimated from venue data.
- Cancellation chooses uniformly among active generated orders instead of using queue position, age, or distance-dependent hazards.
- The reference mid follows an exogenous random walk and does not automatically reprice resting orders.
- Toxic bursts may interleave with independent arrivals and may be right-censored at the simulation horizon.
- The KS values are diagnostics for one fixed seeded path, not evidence that synthetic data validates real-market assumptions.
