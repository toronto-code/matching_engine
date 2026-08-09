#!/usr/bin/env python3
"""Run the Phase 7 OFAT grid with matched seeds and paired inference."""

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

import lobsim
from sim.baseline_mm import (
    AvellanedaStoikovAgent,
    FixedSpreadAgent,
    LinearInventorySkewAgent,
    estimate_realized_volatility,
)
from sim.evaluate import (
    METRIC_FIELDS,
    compare_paired,
    holm_adjust,
    run_regime_simulation,
    summarize_metric,
)
from sim.order_flow import FlowConfig, SyntheticFlow
from sim.regimes import RegimeCell, one_factor_regime_grid


STRATEGY_LABELS = {
    "avellaneda_stoikov": "A–S",
    "fixed_spread": "Fixed",
    "linear_inventory_skew": "Linear skew",
}
METRIC_LABELS = {
    "net_pnl": "Net terminal P&L",
    "reward_to_variance_ratio": "Reward-to-variance ratio",
    "max_drawdown": "Maximum drawdown",
    "inventory_variance": "Time-weighted inventory variance",
    "fill_rate": "Filled quantity per second",
    "signed_markout": "1-second signed markout",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "results" / "experiments",
    )
    parser.add_argument("--replications", type=int, default=30)
    parser.add_argument("--duration-seconds", type=float, default=60.0)
    parser.add_argument("--bootstrap-samples", type=int, default=10_000)
    return parser.parse_args()


def config_to_json(config: FlowConfig) -> dict[str, object]:
    return {
        key: str(value) if isinstance(value, Decimal) else value
        for key, value in asdict(config).items()
    }


def finite_dataclass(value: object) -> dict[str, object]:
    converted = asdict(value)
    for key, item in converted.items():
        if isinstance(item, tuple):
            converted[key] = list(item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise RuntimeError(f"non-finite result in {key}")
    return converted


def flow_signature(config: FlowConfig) -> str:
    return json.dumps(config_to_json(config), sort_keys=True)


def values_for(runs: list[dict[str, object]], metric: str) -> np.ndarray:
    values = np.asarray([float(run[metric]) for run in runs], dtype=np.float64)
    if not np.isfinite(values).all():
        raise RuntimeError(f"metric {metric} contains a non-finite run")
    return values


def main() -> None:
    args = parse_args()
    if args.replications < 30:
        raise ValueError("replications must be at least 30")
    if not math.isfinite(args.duration_seconds) or args.duration_seconds <= 0:
        raise ValueError("duration-seconds must be finite and positive")
    if args.bootstrap_samples < 1_000:
        raise ValueError("bootstrap-samples must be at least 1000")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    phase6_path = args.output_dir / "phase6_baseline_mm_diagnostics.json"
    if not phase6_path.exists():
        raise FileNotFoundError(
            "Phase 6 calibration is required before the Phase 7 grid"
        )
    phase6 = json.loads(phase6_path.read_text(encoding="utf-8"))
    kappa = float(phase6["fill_intensity_calibration"]["fit"]["kappa"])
    intensity_a = float(phase6["fill_intensity_calibration"]["fit"]["A"])

    grid = one_factor_regime_grid()
    scenario_cells: dict[str, RegimeCell] = {}
    for cells in grid.values():
        for cell in cells:
            scenario_cells.setdefault(cell.scenario_key, cell)

    volatility_duration = 1_800.0
    volatility_by_flow: dict[str, dict[str, object]] = {}
    for index, cell in enumerate(scenario_cells.values()):
        signature = flow_signature(cell.flow_config)
        if signature in volatility_by_flow:
            continue
        seed = 7_000_000 + index
        events = tuple(
            SyntheticFlow(cell.flow_config).generate(volatility_duration, seed=seed)
        )
        estimate = estimate_realized_volatility(
            events,
            tick_size=cell.flow_config.tick_size,
            elapsed_seconds=volatility_duration,
        )
        volatility_by_flow[signature] = {
            "seed": seed,
            "duration_seconds": volatility_duration,
            **finite_dataclass(estimate),
        }

    risk_aversion = 0.1
    quote_interval = 0.5
    quote_quantity = 3
    markout_seconds = 1.0
    pnl_sampling_seconds = 1.0
    naive_skew_per_unit = 0.0005
    seeds = tuple(range(10_000, 10_000 + args.replications))
    scenario_runs: dict[str, dict[str, list[dict[str, object]]]] = {}
    scenario_parameters: dict[str, dict[str, float]] = {}

    for scenario_index, (scenario_key, cell) in enumerate(scenario_cells.items(), 1):
        sigma = float(
            volatility_by_flow[flow_signature(cell.flow_config)]["sigma"]
        )
        liquidity_spread = (2.0 / risk_aversion) * math.log1p(
            risk_aversion / kappa
        )
        average_flat_spread = liquidity_spread + (
            risk_aversion * sigma**2 * args.duration_seconds / 2.0
        )
        control_half_spread = average_flat_spread / 2.0
        policies = {
            "avellaneda_stoikov": AvellanedaStoikovAgent(
                risk_aversion, sigma, kappa
            ),
            "fixed_spread": FixedSpreadAgent(control_half_spread),
            "linear_inventory_skew": LinearInventorySkewAgent(
                control_half_spread, naive_skew_per_unit
            ),
        }
        scenario_parameters[scenario_key] = {
            "sigma": sigma,
            "liquidity_spread": liquidity_spread,
            "time_average_flat_spread": average_flat_spread,
            "control_half_spread": control_half_spread,
        }
        scenario_runs[scenario_key] = {name: [] for name in policies}
        print(
            f"scenario={scenario_key} ({scenario_index}/{len(scenario_cells)})",
            flush=True,
        )
        for seed in seeds:
            for name, policy in policies.items():
                run = run_regime_simulation(
                    lobsim.Engine(tick_size=cell.flow_config.tick_size, symbol="SIM"),
                    policy,
                    cell.flow_config,
                    strategy=name,
                    seed=seed,
                    duration_seconds=args.duration_seconds,
                    quote_interval_seconds=quote_interval,
                    quote_quantity=quote_quantity,
                    quote_latency_seconds=cell.quote_latency_seconds,
                    fees=cell.fees,
                    markout_seconds=markout_seconds,
                    pnl_sampling_seconds=pnl_sampling_seconds,
                )
                scenario_runs[scenario_key][name].append(finite_dataclass(run))

    summaries: dict[str, dict[str, dict[str, object]]] = {}
    comparisons: dict[str, dict[str, dict[str, object]]] = {}
    summary_cache: dict[tuple[str, str, str], dict[str, object]] = {}
    comparison_cache: dict[tuple[str, str, str], dict[str, object]] = {}
    bootstrap_counter = 0
    for cells in grid.values():
        for cell in cells:
            cell_runs = scenario_runs[cell.scenario_key]
            summaries[cell.cell_id] = {}
            for strategy, runs in cell_runs.items():
                summaries[cell.cell_id][strategy] = {}
                for metric in METRIC_FIELDS:
                    cache_key = (cell.scenario_key, strategy, metric)
                    if cache_key not in summary_cache:
                        bootstrap_counter += 1
                        summary = summarize_metric(
                            values_for(runs, metric),
                            bootstrap_samples=args.bootstrap_samples,
                            bootstrap_seed=90_000 + bootstrap_counter,
                        )
                        summary_cache[cache_key] = finite_dataclass(summary)
                    summaries[cell.cell_id][strategy][metric] = summary_cache[
                        cache_key
                    ]

            comparisons[cell.cell_id] = {}
            for comparator in ("fixed_spread", "linear_inventory_skew"):
                comparisons[cell.cell_id][comparator] = {}
                for metric in METRIC_FIELDS:
                    cache_key = (cell.scenario_key, comparator, metric)
                    if cache_key not in comparison_cache:
                        bootstrap_counter += 1
                        paired = compare_paired(
                            values_for(
                                cell_runs["avellaneda_stoikov"], metric
                            ),
                            values_for(cell_runs[comparator], metric),
                            bootstrap_samples=args.bootstrap_samples,
                            bootstrap_seed=90_000 + bootstrap_counter,
                        )
                        comparison_cache[cache_key] = finite_dataclass(paired)
                    comparisons[cell.cell_id][comparator][metric] = (
                        comparison_cache[cache_key]
                    )

            for metric in METRIC_FIELDS:
                raw = [
                    float(comparisons[cell.cell_id][comparator][metric][
                        "wilcoxon_pvalue_two_sided"
                    ])
                    for comparator in ("fixed_spread", "linear_inventory_skew")
                ]
                adjusted = holm_adjust(raw)
                for comparator, adjusted_pvalue in zip(
                    ("fixed_spread", "linear_inventory_skew"),
                    adjusted,
                    strict=True,
                ):
                    comparisons[cell.cell_id][comparator][metric][
                        "holm_pvalue_within_cell_metric"
                    ] = adjusted_pvalue

    cell_manifest = {
        cell.cell_id: {
            "scenario_key": cell.scenario_key,
            "dimension": cell.dimension,
            "level": cell.level,
            "label": cell.label,
            "flow_config": config_to_json(cell.flow_config),
            "quote_latency_seconds": cell.quote_latency_seconds,
            "fees": finite_dataclass(cell.fees),
            "parameters": scenario_parameters[cell.scenario_key],
        }
        for cells in grid.values()
        for cell in cells
    }
    result = {
        "versions": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "numpy": np.__version__,
            "scipy": __import__("scipy").__version__,
            "matplotlib": matplotlib.__version__,
            "lobsim": lobsim.__version__,
        },
        "protocol": {
            "design": "one-factor-at-a-time around a reused baseline scenario",
            "replications_per_cell": args.replications,
            "matched_seeds": list(seeds),
            "duration_seconds": args.duration_seconds,
            "quote_interval_seconds": quote_interval,
            "quote_quantity": quote_quantity,
            "markout_seconds": markout_seconds,
            "pnl_sampling_seconds": pnl_sampling_seconds,
            "bootstrap_samples": args.bootstrap_samples,
            "paired_test": "two-sided Wilcoxon signed-rank on matched seeds",
            "multiplicity": (
                "Holm correction across the two A-S comparisons within each "
                "regime cell and metric"
            ),
            "metric_fields": list(METRIC_FIELDS),
            "reward_to_variance_definition": (
                "mean 1-second marked-PnL increment divided by the sample "
                "variance of 1-second marked-PnL increments; not annualized"
            ),
            "fill_rate_definition": "agent filled quantity per simulated second",
            "signed_markout_definition": (
                "inventory direction times (mid at t+1s minus fill price), "
                "quantity weighted; final-second fills excluded"
            ),
            "taker_fee_definition": (
                "charged on stale quotes that cross on arrival and on a terminal "
                "reference-mid hedge; terminal hedge has no spread or impact"
            ),
        },
        "phase6_calibration": {"A": intensity_a, "kappa": kappa},
        "volatility_calibrations": volatility_by_flow,
        "cells": cell_manifest,
        "summaries": summaries,
        "comparisons": comparisons,
        "scenario_runs": scenario_runs,
    }
    json_path = args.output_dir / "phase7_regime_grid.json"
    json_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    strategy_names = tuple(STRATEGY_LABELS)
    colors = ("#356A8A", "#8B7355", "#A44A3F")
    markers = ("o", "s", "^")
    plot_paths = []
    for dimension, cells in grid.items():
        figure, axes = plt.subplots(2, 3, figsize=(13.2, 7.8))
        x_values = np.arange(len(cells), dtype=np.float64)
        for axis, metric in zip(axes.flat, METRIC_FIELDS, strict=True):
            for strategy, color, marker in zip(
                strategy_names, colors, markers, strict=True
            ):
                means = np.asarray(
                    [
                        summaries[cell.cell_id][strategy][metric]["mean"]
                        for cell in cells
                    ],
                    dtype=np.float64,
                )
                intervals = np.asarray(
                    [
                        summaries[cell.cell_id][strategy][metric][
                            "bootstrap_95pct_mean"
                        ]
                        for cell in cells
                    ],
                    dtype=np.float64,
                )
                errors = np.vstack((means - intervals[:, 0], intervals[:, 1] - means))
                axis.errorbar(
                    x_values,
                    means,
                    yerr=errors,
                    marker=marker,
                    markersize=4.5,
                    capsize=3,
                    linewidth=1.5,
                    color=color,
                    label=STRATEGY_LABELS[strategy],
                )
            axis.set_title(METRIC_LABELS[metric])
            axis.set_xticks(x_values, [cell.label for cell in cells])
            axis.grid(axis="y", alpha=0.25)
            if metric == "signed_markout":
                axis.axhline(0.0, color="#555555", linewidth=0.8, alpha=0.65)
        axes[0, 0].legend(frameon=False, ncol=3)
        figure.suptitle(f"{dimension.title()} sweep — mean and bootstrap 95% CI")
        figure.tight_layout()
        plot_path = args.output_dir / f"phase7_{dimension}_regimes.png"
        figure.savefig(plot_path, dpi=180, bbox_inches="tight")
        plt.close(figure)
        plot_paths.append(plot_path)

    print(f"unique_scenarios={len(scenario_cells)}")
    print(f"displayed_cells={sum(len(cells) for cells in grid.values())}")
    print(f"replications_per_cell={args.replications}")
    for dimension, cells in grid.items():
        print(f"dimension={dimension}")
        for cell in cells:
            pnl = summaries[cell.cell_id]["avellaneda_stoikov"]["net_pnl"]
            inventory = summaries[cell.cell_id]["avellaneda_stoikov"][
                "inventory_variance"
            ]
            heavy_pnl_test = comparisons[cell.cell_id]["linear_inventory_skew"][
                "net_pnl"
            ]
            print(
                f"  {cell.level}: as_pnl={pnl['mean']:.6f} "
                f"as_inventory_var={inventory['mean']:.6f} "
                f"as_vs_linear_pnl_holm_p="
                f"{heavy_pnl_test['holm_pvalue_within_cell_metric']:.6e}"
            )
    print(f"json={json_path}")
    for plot_path in plot_paths:
        print(f"plot={plot_path}")


if __name__ == "__main__":
    main()
