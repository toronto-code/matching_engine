#!/usr/bin/env python3
"""Generate the recorded Phase 5 book-shape and toxic-flow diagnostics."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("MPLCONFIGDIR", str(PROJECT_ROOT / "build" / "matplotlib"))
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import stats

import lobsim
from sim.order_flow import (
    BookObservation,
    FlowConfig,
    SyntheticFlow,
    predictive_flow_score,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiments",
    )
    return parser.parse_args()


def config_to_json(config: FlowConfig) -> dict[str, object]:
    return {
        key: str(value) if isinstance(value, Decimal) else value
        for key, value in asdict(config).items()
    }


def average_shape(
    observations: tuple[BookObservation, ...],
    *,
    burn_in_seconds: float,
    max_offset_ticks: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
    retained = [
        observation
        for observation in observations
        if observation.timestamp > burn_in_seconds
    ]
    if not retained:
        raise RuntimeError("no post-burn-in observations")
    bid_depth = np.zeros((len(retained), max_offset_ticks), dtype=np.float64)
    ask_depth = np.zeros_like(bid_depth)
    for row, observation in enumerate(retained):
        for price_ticks, quantity in observation.bids:
            offset = observation.mid_ticks - price_ticks
            if 1 <= offset <= max_offset_ticks:
                bid_depth[row, offset - 1] += quantity
        for price_ticks, quantity in observation.asks:
            offset = price_ticks - observation.mid_ticks
            if 1 <= offset <= max_offset_ticks:
                ask_depth[row, offset - 1] += quantity
    offsets = np.arange(1, max_offset_ticks + 1, dtype=np.int64)
    return offsets, bid_depth.mean(axis=0), ask_depth.mean(axis=0), len(retained)


def hedges_g(treatment: np.ndarray, control: np.ndarray) -> float:
    treatment_variance = treatment.var(ddof=1)
    control_variance = control.var(ddof=1)
    degrees_of_freedom = treatment.size + control.size - 2
    pooled = np.sqrt(
        ((treatment.size - 1) * treatment_variance + (control.size - 1) * control_variance)
        / degrees_of_freedom
    )
    correction = 1 - 3 / (4 * degrees_of_freedom - 1)
    return float(correction * (treatment.mean() - control.mean()) / pooled)


def bootstrap_mean_difference(
    treatment: np.ndarray,
    control: np.ndarray,
    *,
    seed: int,
    samples: int = 20_000,
) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    treatment_indices = rng.integers(
        0, treatment.size, size=(samples, treatment.size)
    )
    control_indices = rng.integers(0, control.size, size=(samples, control.size))
    differences = treatment[treatment_indices].mean(axis=1) - control[
        control_indices
    ].mean(axis=1)
    lower, upper = np.quantile(differences, (0.025, 0.975))
    return float(lower), float(upper)


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)

    poisson_duration = 500.0
    poisson_rates = {"limit": 12.0, "market": 4.0, "cancel": 8.0}
    poisson_config = FlowConfig(
        limit_arrival_rate=poisson_rates["limit"],
        market_arrival_rate=poisson_rates["market"],
        cancel_rate=poisson_rates["cancel"],
        baseline_mid_move_rate=0,
        toxic_burst_prob=0,
        seed=1207,
    )
    poisson_events = list(SyntheticFlow(poisson_config).generate(poisson_duration))
    poisson_counts = Counter(event.kind for event in poisson_events)
    poisson_times: dict[str, list[float]] = defaultdict(list)
    for event in poisson_events:
        poisson_times[event.kind].append(event.timestamp)
    poisson_diagnostics = {}
    for kind, rate in poisson_rates.items():
        interarrivals = np.diff(np.asarray([0.0, *poisson_times[kind]]))
        exponential_fit = stats.kstest(
            interarrivals, "expon", args=(0, 1.0 / rate)
        )
        expectation = rate * poisson_duration
        poisson_diagnostics[kind] = {
            "configured_rate_per_second": rate,
            "count": poisson_counts[kind],
            "expected_count": expectation,
            "count_z_score": float((poisson_counts[kind] - expectation) / np.sqrt(expectation)),
            "mean_interarrival_seconds": float(interarrivals.mean()),
            "expected_mean_interarrival_seconds": 1.0 / rate,
            "ks_exponential_statistic": float(exponential_fit.statistic),
            "ks_exponential_pvalue": float(exponential_fit.pvalue),
        }

    shape_config = FlowConfig(
        limit_arrival_rate=60.0,
        market_arrival_rate=4.0,
        cancel_rate=45.0,
        price_offset_dist="exponential",
        price_offset_scale=3.0,
        toxic_burst_prob=0.0,
        baseline_mid_move_rate=0.0,
        seed=20260808,
    )
    engine = lobsim.Engine(tick_size=shape_config.tick_size, symbol="SHAPE")
    shape_run = SyntheticFlow(shape_config).run(
        engine,
        180.0,
        snapshot_interval_seconds=1.0,
        snapshot_depth=10_000,
    )
    offsets, bid_depth, ask_depth, observation_count = average_shape(
        shape_run.observations,
        burn_in_seconds=60.0,
        max_offset_ticks=12,
    )
    bid_shape_test = stats.spearmanr(offsets, bid_depth, alternative="less")
    ask_shape_test = stats.spearmanr(offsets, ask_depth, alternative="less")
    bid_near_mean = float(bid_depth[:3].mean())
    ask_near_mean = float(ask_depth[:3].mean())
    bid_far_mean = float(bid_depth[8:12].mean())
    ask_far_mean = float(ask_depth[8:12].mean())

    baseline_config = FlowConfig(
        limit_arrival_rate=40.0,
        market_arrival_rate=5.0,
        cancel_rate=30.0,
        baseline_mid_move_rate=0.8,
        toxic_burst_prob=0.0,
        toxic_burst_size=16,
        seed=1,
    )
    toxic_config = replace(baseline_config, toxic_burst_prob=0.15)
    baseline_seeds = list(range(400, 440))
    toxic_seeds = list(range(1_400, 1_440))
    baseline_scores = np.asarray(
        [
            predictive_flow_score(
                list(SyntheticFlow(baseline_config).generate(120.0, seed=seed))
            )
            for seed in baseline_seeds
        ],
        dtype=np.float64,
    )
    toxic_scores = np.asarray(
        [
            predictive_flow_score(
                list(SyntheticFlow(toxic_config).generate(120.0, seed=seed))
            )
            for seed in toxic_seeds
        ],
        dtype=np.float64,
    )
    welch = stats.ttest_ind(
        toxic_scores,
        baseline_scores,
        equal_var=False,
        alternative="greater",
    )
    mean_difference = float(toxic_scores.mean() - baseline_scores.mean())
    confidence_interval = bootstrap_mean_difference(
        toxic_scores, baseline_scores, seed=9917
    )
    effect_size = hedges_g(toxic_scores, baseline_scores)

    results = {
        "versions": {
            "python": sys.version.split()[0],
            "numpy": np.__version__,
            "scipy": __import__("scipy").__version__,
            "matplotlib": matplotlib.__version__,
        },
        "poisson_calibration": {
            "config": config_to_json(poisson_config),
            "duration_seconds": poisson_duration,
            "processes": poisson_diagnostics,
        },
        "shape": {
            "config": config_to_json(shape_config),
            "duration_seconds": 180.0,
            "burn_in_seconds": 60.0,
            "observation_count": observation_count,
            "offset_ticks": offsets.tolist(),
            "mean_bid_quantity": bid_depth.tolist(),
            "mean_ask_quantity": ask_depth.tolist(),
            "bid_spearman_rho": float(bid_shape_test.statistic),
            "bid_one_sided_pvalue": float(bid_shape_test.pvalue),
            "ask_spearman_rho": float(ask_shape_test.statistic),
            "ask_one_sided_pvalue": float(ask_shape_test.pvalue),
            "bid_near_mean_ticks_1_to_3": bid_near_mean,
            "ask_near_mean_ticks_1_to_3": ask_near_mean,
            "bid_far_mean_ticks_9_to_12": bid_far_mean,
            "ask_far_mean_ticks_9_to_12": ask_far_mean,
            "bid_near_far_ratio": bid_near_mean / bid_far_mean,
            "ask_near_far_ratio": ask_near_mean / ask_far_mean,
            "final_resting_orders": shape_run.active_order_count,
            "successful_cancels": shape_run.successful_cancels,
        },
        "toxic_comparison": {
            "baseline_config": config_to_json(baseline_config),
            "toxic_config": config_to_json(toxic_config),
            "replications_per_group": len(baseline_seeds),
            "duration_seconds_per_replication": 120.0,
            "lookback_seconds": 0.01,
            "baseline_seeds": baseline_seeds,
            "toxic_seeds": toxic_seeds,
            "baseline_scores": baseline_scores.tolist(),
            "toxic_scores": toxic_scores.tolist(),
            "baseline_mean": float(baseline_scores.mean()),
            "toxic_mean": float(toxic_scores.mean()),
            "mean_difference": mean_difference,
            "bootstrap_95pct_mean_difference": list(confidence_interval),
            "welch_t_statistic": float(welch.statistic),
            "welch_one_sided_pvalue": float(welch.pvalue),
            "hedges_g": effect_size,
        },
    }
    json_path = args.output_dir / "phase5_order_flow_diagnostics.json"
    json_path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")

    figure, axes = plt.subplots(1, 2, figsize=(11.5, 4.4))
    axes[0].plot(offsets, bid_depth, marker="o", label="Bid quantity")
    axes[0].plot(offsets, ask_depth, marker="s", label="Ask quantity")
    axes[0].set(
        title="Time-averaged resting-book shape",
        xlabel="Distance from reference mid (ticks)",
        ylabel="Mean resting quantity",
        xticks=offsets,
    )
    axes[0].grid(alpha=0.25)
    axes[0].legend(frameon=False)

    boxes = axes[1].boxplot(
        [baseline_scores, toxic_scores],
        tick_labels=["Baseline", "Toxic bursts"],
        patch_artist=True,
        widths=0.5,
    )
    for patch, color in zip(boxes["boxes"], ("#7A8B99", "#C05A3D"), strict=True):
        patch.set_facecolor(color)
        patch.set_alpha(0.55)
    jitter_rng = np.random.default_rng(720)
    axes[1].scatter(
        1 + jitter_rng.normal(0, 0.035, baseline_scores.size),
        baseline_scores,
        s=15,
        alpha=0.65,
        color="#4D6475",
    )
    axes[1].scatter(
        2 + jitter_rng.normal(0, 0.035, toxic_scores.size),
        toxic_scores,
        s=15,
        alpha=0.65,
        color="#9D3E29",
    )
    axes[1].set(
        title="Market flow before the next mid move",
        ylabel="Predictive flow score (signed quantity)",
    )
    axes[1].grid(axis="y", alpha=0.25)
    axes[1].text(
        0.04,
        0.96,
        f"Welch one-sided p={welch.pvalue:.2e}\nHedges' g={effect_size:.2f}",
        transform=axes[1].transAxes,
        va="top",
    )
    figure.tight_layout()
    plot_path = args.output_dir / "phase5_order_flow_diagnostics.png"
    figure.savefig(plot_path, dpi=180, bbox_inches="tight")
    plt.close(figure)

    print(f"shape_bid_rho={bid_shape_test.statistic:.6f}")
    print(f"shape_ask_rho={ask_shape_test.statistic:.6f}")
    for kind, diagnostics in poisson_diagnostics.items():
        print(
            f"{kind}_count={diagnostics['count']} "
            f"ks_pvalue={diagnostics['ks_exponential_pvalue']:.6f}"
        )
    print(f"baseline_score_mean={baseline_scores.mean():.6f}")
    print(f"toxic_score_mean={toxic_scores.mean():.6f}")
    print(f"mean_difference={mean_difference:.6f}")
    print(f"bootstrap_95pct_ci={confidence_interval}")
    print(f"welch_one_sided_pvalue={welch.pvalue:.6e}")
    print(f"hedges_g={effect_size:.6f}")
    print(f"json={json_path}")
    print(f"plot={plot_path}")


if __name__ == "__main__":
    main()
