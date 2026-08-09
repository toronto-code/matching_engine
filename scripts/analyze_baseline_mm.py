#!/usr/bin/env python3
"""Calibrate and compare the classical market-making policies."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import sys
from dataclasses import asdict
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
from sim.baseline_mm import (
    AvellanedaStoikovAgent,
    FixedSpreadAgent,
    LinearInventorySkewAgent,
    calibrate_fill_intensity,
    estimate_realized_volatility,
    run_market_maker,
)
from sim.order_flow import FlowConfig, SyntheticFlow


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiments",
    )
    parser.add_argument("--replications", type=int, default=50)
    parser.add_argument("--bootstrap-samples", type=int, default=20_000)
    return parser.parse_args()


def config_to_json(config: FlowConfig) -> dict[str, object]:
    return {
        key: str(value) if isinstance(value, Decimal) else value
        for key, value in asdict(config).items()
    }


def jsonable_dataclass(value: object) -> dict[str, object]:
    return {
        key: list(item) if isinstance(item, tuple) else item
        for key, item in asdict(value).items()
    }


def bootstrap_mean_interval(
    values: np.ndarray, *, rng: np.random.Generator, samples: int
) -> tuple[float, float]:
    indices = rng.integers(0, values.size, size=(samples, values.size))
    means = values[indices].mean(axis=1)
    lower, upper = np.quantile(means, (0.025, 0.975))
    return float(lower), float(upper)


def bootstrap_paired_interval(
    differences: np.ndarray, *, rng: np.random.Generator, samples: int
) -> tuple[float, float]:
    return bootstrap_mean_interval(differences, rng=rng, samples=samples)


def holm_adjust(pvalues: list[float]) -> list[float]:
    """Holm family-wise adjustment with monotonicity enforcement."""

    order = np.argsort(np.asarray(pvalues))
    adjusted = np.empty(len(pvalues), dtype=np.float64)
    running = 0.0
    count = len(pvalues)
    for rank, index in enumerate(order):
        candidate = min(1.0, (count - rank) * pvalues[int(index)])
        running = max(running, candidate)
        adjusted[int(index)] = running
    return adjusted.tolist()


def values_for(runs: list[dict[str, object]], metric: str) -> np.ndarray:
    values = []
    for run in runs:
        if metric == "abs_terminal_inventory":
            values.append(abs(float(run["terminal_inventory"])))
        else:
            values.append(float(run[metric]))
    return np.asarray(values, dtype=np.float64)


def main() -> None:
    args = parse_args()
    if args.replications < 10:
        raise ValueError("replications must be at least 10")
    if args.bootstrap_samples < 1_000:
        raise ValueError("bootstrap-samples must be at least 1000")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    calibration_config = FlowConfig(
        limit_arrival_rate=30.0,
        market_arrival_rate=8.0,
        cancel_rate=16.0,
        baseline_mid_move_rate=0.0,
        toxic_burst_prob=0.0,
        price_offset_dist="exponential",
        price_offset_scale=3.0,
        limit_qty_min=1,
        limit_qty_max=3,
        market_qty_min=1,
        market_qty_max=5,
        seed=1,
    )
    calibration_distances = (1, 2, 3, 4, 5, 6)
    calibration_seeds = tuple(range(1_200, 1_212))
    calibration_warmup = 30.0
    calibration_measurement = 120.0
    fill_study = calibrate_fill_intensity(
        lambda: lobsim.Engine(tick_size=calibration_config.tick_size, symbol="CAL"),
        calibration_config,
        distance_ticks=calibration_distances,
        seeds=calibration_seeds,
        warmup_seconds=calibration_warmup,
        measurement_seconds=calibration_measurement,
    )

    evaluation_config = FlowConfig(
        limit_arrival_rate=30.0,
        market_arrival_rate=8.0,
        cancel_rate=16.0,
        baseline_mid_move_rate=2.0,
        toxic_burst_prob=0.0,
        price_offset_dist="exponential",
        price_offset_scale=3.0,
        limit_qty_min=1,
        limit_qty_max=3,
        market_qty_min=1,
        market_qty_max=5,
        seed=1,
    )
    volatility_duration = 1_800.0
    volatility_seed = 2_608_080
    volatility_events = tuple(
        SyntheticFlow(evaluation_config).generate(
            volatility_duration, seed=volatility_seed
        )
    )
    volatility = estimate_realized_volatility(
        volatility_events,
        tick_size=evaluation_config.tick_size,
        elapsed_seconds=volatility_duration,
    )

    horizon = 120.0
    quote_interval = 0.5
    quote_quantity = 3
    markout_seconds = 1.0
    risk_aversion = 0.1
    liquidity_spread = (2.0 / risk_aversion) * math.log1p(
        risk_aversion / fill_study.fit.kappa
    )
    time_average_flat_spread = liquidity_spread + (
        risk_aversion * volatility.sigma**2 * horizon / 2.0
    )
    control_half_spread = time_average_flat_spread / 2.0
    naive_skew_per_unit = float(evaluation_config.tick_size) / 20.0
    policies = {
        "avellaneda_stoikov": AvellanedaStoikovAgent(
            risk_aversion, volatility.sigma, fill_study.fit.kappa
        ),
        "fixed_spread": FixedSpreadAgent(control_half_spread),
        "linear_inventory_skew": LinearInventorySkewAgent(
            control_half_spread, naive_skew_per_unit
        ),
    }

    evaluation_seeds = tuple(range(5_000, 5_000 + args.replications))
    runs_by_strategy: dict[str, list[dict[str, object]]] = {
        name: [] for name in policies
    }
    representative_paths: dict[str, list[list[float | int]]] = {}
    for seed in evaluation_seeds:
        for name, policy in policies.items():
            run = run_market_maker(
                lobsim.Engine(tick_size=evaluation_config.tick_size, symbol="SIM"),
                policy,
                evaluation_config,
                strategy=name,
                seed=seed,
                duration_seconds=horizon,
                quote_interval_seconds=quote_interval,
                quote_quantity=quote_quantity,
                markout_seconds=markout_seconds,
            )
            run_data = jsonable_dataclass(run)
            inventory_path = run_data.pop("inventory_path")
            runs_by_strategy[name].append(run_data)
            if seed == evaluation_seeds[0]:
                representative_paths[name] = inventory_path

    rng = np.random.default_rng(88_731)
    metrics = (
        "marked_pnl",
        "rms_inventory",
        "abs_terminal_inventory",
        "max_abs_inventory",
        "filled_quantity",
        "mean_inventory_direction_markout",
    )
    summaries: dict[str, dict[str, dict[str, object]]] = {}
    for name, runs in runs_by_strategy.items():
        summaries[name] = {}
        for metric in metrics:
            values = values_for(runs, metric)
            if np.isnan(values).any():
                raise RuntimeError(f"{name} produced an undefined {metric}")
            summaries[name][metric] = {
                "mean": float(values.mean()),
                "standard_deviation": float(values.std(ddof=1)),
                "median": float(np.median(values)),
                "bootstrap_95pct_mean": list(
                    bootstrap_mean_interval(
                        values, rng=rng, samples=args.bootstrap_samples
                    )
                ),
            }

    comparisons: list[dict[str, object]] = []
    raw_pvalues: list[float] = []
    primary_metrics = ("marked_pnl", "rms_inventory")
    for comparator in ("fixed_spread", "linear_inventory_skew"):
        for metric in primary_metrics:
            a_s = values_for(runs_by_strategy["avellaneda_stoikov"], metric)
            control = values_for(runs_by_strategy[comparator], metric)
            differences = a_s - control
            paired_test = stats.ttest_rel(a_s, control)
            raw_pvalue = float(paired_test.pvalue)
            raw_pvalues.append(raw_pvalue)
            comparisons.append(
                {
                    "comparison": f"avellaneda_stoikov-minus-{comparator}",
                    "metric": metric,
                    "mean_paired_difference": float(differences.mean()),
                    "bootstrap_95pct_paired_difference": list(
                        bootstrap_paired_interval(
                            differences, rng=rng, samples=args.bootstrap_samples
                        )
                    ),
                    "paired_t_statistic": float(paired_test.statistic),
                    "paired_t_pvalue_two_sided": raw_pvalue,
                }
            )
    for comparison, adjusted in zip(
        comparisons, holm_adjust(raw_pvalues), strict=True
    ):
        comparison["holm_adjusted_pvalue"] = adjusted

    result = {
        "versions": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "numpy": np.__version__,
            "scipy": __import__("scipy").__version__,
            "statsmodels": __import__("statsmodels").__version__,
            "matplotlib": matplotlib.__version__,
            "lobsim": lobsim.__version__,
        },
        "volatility_calibration": {
            "config": config_to_json(evaluation_config),
            "seed": volatility_seed,
            "duration_seconds": volatility_duration,
            **jsonable_dataclass(volatility),
        },
        "fill_intensity_calibration": {
            "config": config_to_json(calibration_config),
            "distance_ticks": list(calibration_distances),
            "seeds": list(calibration_seeds),
            "warmup_seconds": calibration_warmup,
            "measurement_seconds_per_replication": calibration_measurement,
            "observations": [
                {
                    **jsonable_dataclass(observation),
                    "empirical_rate": observation.empirical_rate,
                    "empirical_one_second_fill_probability": 1.0
                    - math.exp(-observation.empirical_rate),
                    "predicted_rate": predicted,
                    "predicted_one_second_fill_probability": 1.0
                    - math.exp(-predicted),
                }
                for observation, predicted in zip(
                    fill_study.observations,
                    fill_study.fit.predicted_rates,
                    strict=True,
                )
            ],
            "replications": [
                jsonable_dataclass(item) for item in fill_study.replications
            ],
            "fit": jsonable_dataclass(fill_study.fit),
        },
        "comparison": {
            "protocol": {
                "replications": args.replications,
                "common_random_number_seeds": list(evaluation_seeds),
                "duration_seconds": horizon,
                "quote_interval_seconds": quote_interval,
                "quote_quantity": quote_quantity,
                "markout_seconds": markout_seconds,
                "bootstrap_samples": args.bootstrap_samples,
                "bootstrap_seed": 88_731,
                "primary_metrics": list(primary_metrics),
                "paired_test": (
                    "two-sided paired t-test with Holm family-wise correction"
                ),
            },
            "flow_config": config_to_json(evaluation_config),
            "parameters": {
                "risk_aversion": risk_aversion,
                "sigma": volatility.sigma,
                "A": fill_study.fit.A,
                "kappa": fill_study.fit.kappa,
                "liquidity_spread": liquidity_spread,
                "time_average_flat_spread": time_average_flat_spread,
                "control_half_spread": control_half_spread,
                "naive_skew_per_unit": naive_skew_per_unit,
            },
            "summaries": summaries,
            "primary_paired_comparisons": comparisons,
            "runs": runs_by_strategy,
            "representative_inventory_paths": representative_paths,
        },
    }
    json_path = args.output_dir / "phase6_baseline_mm_diagnostics.json"
    json_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    names = list(policies)
    labels = ["A–S", "Fixed", "Linear skew"]
    colors = ["#356A8A", "#8B7355", "#A44A3F"]
    figure, axes = plt.subplots(2, 2, figsize=(11.5, 8.2))
    calibration_axis = axes[0, 0]
    distances_ticks_array = np.asarray(calibration_distances)
    empirical = np.asarray(
        [item.empirical_rate for item in fill_study.observations]
    )
    predicted = np.asarray(fill_study.fit.predicted_rates)
    calibration_axis.semilogy(
        distances_ticks_array, empirical, "o", color=colors[0], label="Observed"
    )
    calibration_axis.semilogy(
        distances_ticks_array,
        predicted,
        "-",
        color=colors[2],
        label=r"Poisson GLM: $A e^{-\kappa\delta}$",
    )
    calibration_axis.set(
        title="Simulator-native fill calibration",
        xlabel="Quote distance (ticks)",
        ylabel="Fills per live-quote second (log scale)",
        xticks=distances_ticks_array,
    )
    calibration_axis.grid(alpha=0.25, which="both")
    calibration_axis.legend(frameon=False)

    for axis, metric, title, ylabel in (
        (axes[0, 1], "marked_pnl", "Marked terminal P&L", "Price units"),
        (axes[1, 0], "rms_inventory", "Time-weighted RMS inventory", "Quantity"),
    ):
        metric_values = [values_for(runs_by_strategy[name], metric) for name in names]
        boxes = axis.boxplot(metric_values, tick_labels=labels, patch_artist=True)
        for patch, color in zip(boxes["boxes"], colors, strict=True):
            patch.set_facecolor(color)
            patch.set_alpha(0.45)
        jitter = np.random.default_rng(550 + len(metric)).normal(
            0, 0.035, size=(len(names), args.replications)
        )
        for index, (values, color) in enumerate(
            zip(metric_values, colors, strict=True)
        ):
            axis.scatter(
                index + 1 + jitter[index], values, s=11, alpha=0.5, color=color
            )
        axis.set(title=title, ylabel=ylabel)
        axis.grid(axis="y", alpha=0.25)

    inventory_axis = axes[1, 1]
    for name, label, color in zip(names, labels, colors, strict=True):
        path = representative_paths[name]
        times = [float(item[0]) for item in path]
        inventories = [int(item[1]) for item in path]
        inventory_axis.step(times, inventories, where="post", label=label, color=color)
    inventory_axis.axhline(0, color="#555555", linewidth=0.8, alpha=0.7)
    inventory_axis.set(
        title=f"Inventory path (common seed {evaluation_seeds[0]})",
        xlabel="Simulation time (seconds)",
        ylabel="Inventory",
    )
    inventory_axis.grid(alpha=0.25)
    inventory_axis.legend(frameon=False)
    figure.suptitle("Classical market-making calibration and controlled comparison")
    figure.tight_layout()
    plot_path = args.output_dir / "phase6_baseline_mm_diagnostics.png"
    figure.savefig(plot_path, dpi=180, bbox_inches="tight")
    plt.close(figure)

    print(f"sigma={volatility.sigma:.8f}")
    print(f"mid_moves={volatility.mid_move_count}")
    print(f"A={fill_study.fit.A:.8f}")
    print(f"kappa={fill_study.fit.kappa:.8f}")
    print(
        "fill_fit_deviance_per_df="
        f"{fill_study.fit.deviance / fill_study.fit.residual_degrees_of_freedom:.6f}"
    )
    for name in names:
        print(
            f"{name}_pnl_mean={summaries[name]['marked_pnl']['mean']:.6f} "
            f"rms_inventory_mean={summaries[name]['rms_inventory']['mean']:.6f}"
        )
    for comparison in comparisons:
        print(
            f"{comparison['comparison']}_{comparison['metric']}="
            f"{comparison['mean_paired_difference']:.6f} "
            f"ci={comparison['bootstrap_95pct_paired_difference']} "
            f"holm_p={comparison['holm_adjusted_pvalue']:.6e}"
        )
    print(f"json={json_path}")
    print(f"plot={plot_path}")


if __name__ == "__main__":
    main()
