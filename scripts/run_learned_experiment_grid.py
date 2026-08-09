#!/usr/bin/env python3
"""Evaluate the selected learned correction against the frozen Phase 7 A--S."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import sys
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
os.environ.setdefault("MPLCONFIGDIR", str(PROJECT_ROOT / "build" / "matplotlib"))
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import torch

import lobsim
from sim.baseline_mm import AvellanedaStoikovAgent, MarketState
from sim.evaluate import (
    METRIC_FIELDS,
    compare_paired,
    holm_adjust,
    run_regime_simulation,
    summarize_metric,
)
from sim.learned_mm import LearnedCorrectionAgent, load_checkpoint
from sim.regimes import RegimeCell, one_factor_regime_grid

STRATEGY_LABELS = {
    "avellaneda_stoikov": "A–S",
    "learned_correction": "Learned correction",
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
        "--phase7-results",
        type=Path,
        default=PROJECT_ROOT / "results/experiments/phase7_regime_grid.json",
    )
    parser.add_argument(
        "--checkpoint",
        type=Path,
        default=PROJECT_ROOT / "results/experiments/learned_mm_dqn.pt",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "results/experiments",
    )
    parser.add_argument("--replications", type=int, default=30)
    parser.add_argument("--bootstrap-samples", type=int, default=10_000)
    return parser.parse_args()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def finite_dataclass(value: object) -> dict[str, object]:
    converted = asdict(value)
    for key, item in converted.items():
        if isinstance(item, tuple):
            converted[key] = list(item)
        elif isinstance(item, float) and not math.isfinite(item):
            raise RuntimeError(f"non-finite result in {key}")
    return converted


def values_for(runs: list[dict[str, object]], metric: str) -> np.ndarray:
    values = np.asarray([float(run[metric]) for run in runs], dtype=np.float64)
    if not np.isfinite(values).all():
        raise RuntimeError(f"metric {metric} contains a non-finite run")
    return values


def main() -> None:
    args = parse_args()
    if args.replications < 30:
        raise ValueError("replications must be at least 30")
    if args.bootstrap_samples < 1_000:
        raise ValueError("bootstrap-samples must be at least 1000")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    phase7 = json.loads(args.phase7_results.read_text(encoding="utf-8"))
    checkpoint = load_checkpoint(args.checkpoint)
    training = checkpoint["training_metadata"]
    if training["phase7_results_sha256"] != sha256(args.phase7_results):
        raise RuntimeError("checkpoint was trained against a different Phase 7 input")
    phase7_seeds = tuple(int(seed) for seed in phase7["protocol"]["matched_seeds"])
    seeds = phase7_seeds[: args.replications]
    if len(seeds) < args.replications:
        raise ValueError("Phase 7 results do not contain enough matched seeds")
    training_start, training_end = training["training_seed_range"]
    if any(training_start <= seed <= training_end for seed in seeds):
        raise RuntimeError("training and evaluation seeds overlap")
    if set(seeds) & set(training["validation_seeds"]):
        raise RuntimeError("validation and evaluation seeds overlap")

    grid = one_factor_regime_grid()
    scenarios: dict[str, RegimeCell] = {}
    sigma_by_scenario: dict[str, float] = {}
    for cells in grid.values():
        for cell in cells:
            scenarios.setdefault(cell.scenario_key, cell)
            sigma_by_scenario.setdefault(
                cell.scenario_key,
                float(phase7["cells"][cell.cell_id]["parameters"]["sigma"]),
            )

    protocol = phase7["protocol"]
    duration = float(protocol["duration_seconds"])
    quote_interval = float(protocol["quote_interval_seconds"])
    quote_quantity = int(protocol["quote_quantity"])
    markout_seconds = float(protocol["markout_seconds"])
    pnl_sampling_seconds = float(protocol["pnl_sampling_seconds"])
    risk_aversion = float(training["risk_aversion"])
    kappa = float(training["kappa"])
    penalty_rate = float(training["inventory_penalty_rate"])
    lookback_seconds = float(training["observation_lookback_seconds"])

    learned_runs: dict[str, list[dict[str, object]]] = {}
    for scenario_index, (scenario_name, cell) in enumerate(scenarios.items(), 1):
        print(
            f"scenario={scenario_name} ({scenario_index}/{len(scenarios)})",
            flush=True,
        )
        baseline = AvellanedaStoikovAgent(
            risk_aversion, sigma_by_scenario[scenario_name], kappa
        )
        agent = LearnedCorrectionAgent.from_checkpoint(args.checkpoint, baseline)
        scenario_results: list[dict[str, object]] = []
        for seed in seeds:
            agent.action_counts.fill(0)
            run = run_regime_simulation(
                lobsim.Engine(
                    tick_size=cell.flow_config.tick_size, symbol="LEARNED"
                ),
                agent,
                cell.flow_config,
                strategy="learned_correction",
                seed=seed,
                duration_seconds=duration,
                quote_interval_seconds=quote_interval,
                quote_quantity=quote_quantity,
                quote_latency_seconds=cell.quote_latency_seconds,
                fees=cell.fees,
                markout_seconds=markout_seconds,
                pnl_sampling_seconds=pnl_sampling_seconds,
                observation_lookback_seconds=lookback_seconds,
                inventory_penalty_rate=penalty_rate,
            )
            serialized = finite_dataclass(run)
            serialized["action_counts"] = agent.action_counts.tolist()
            scenario_results.append(serialized)
        learned_runs[scenario_name] = scenario_results

    summaries: dict[str, dict[str, dict[str, object]]] = {}
    comparisons: dict[str, dict[str, object]] = {}
    action_summaries: dict[str, dict[str, object]] = {}
    learned_summary_cache: dict[tuple[str, str], dict[str, object]] = {}
    comparison_cache: dict[tuple[str, str], dict[str, object]] = {}
    bootstrap_counter = 0
    for cells in grid.values():
        for cell in cells:
            learned = learned_runs[cell.scenario_key]
            classical = phase7["scenario_runs"][cell.scenario_key][
                "avellaneda_stoikov"
            ][: args.replications]
            summaries[cell.cell_id] = {
                "avellaneda_stoikov": phase7["summaries"][cell.cell_id][
                    "avellaneda_stoikov"
                ],
                "learned_correction": {},
            }
            comparisons[cell.cell_id] = {}
            for metric in METRIC_FIELDS:
                summary_key = (cell.scenario_key, metric)
                if summary_key not in learned_summary_cache:
                    bootstrap_counter += 1
                    learned_summary_cache[summary_key] = finite_dataclass(
                        summarize_metric(
                            values_for(learned, metric),
                            bootstrap_samples=args.bootstrap_samples,
                            bootstrap_seed=700_000 + bootstrap_counter,
                        )
                    )
                summaries[cell.cell_id]["learned_correction"][metric] = (
                    learned_summary_cache[summary_key]
                )

                comparison_key = (cell.scenario_key, metric)
                if comparison_key not in comparison_cache:
                    bootstrap_counter += 1
                    comparison_cache[comparison_key] = finite_dataclass(
                        compare_paired(
                            values_for(learned, metric),
                            values_for(classical, metric),
                            bootstrap_samples=args.bootstrap_samples,
                            bootstrap_seed=700_000 + bootstrap_counter,
                        )
                    )
                comparisons[cell.cell_id][metric] = comparison_cache[
                    comparison_key
                ].copy()

            counts = np.sum(
                np.asarray(
                    [run["action_counts"] for run in learned], dtype=np.int64
                ),
                axis=0,
            )
            action_summaries[cell.cell_id] = {
                "counts": counts.tolist(),
                "fractions": (counts / counts.sum()).tolist(),
            }

    for dimension, cells in grid.items():
        for metric in METRIC_FIELDS:
            adjusted = holm_adjust(
                [
                    float(comparisons[cell.cell_id][metric][
                        "wilcoxon_pvalue_two_sided"
                    ])
                    for cell in cells
                ]
            )
            for cell, adjusted_pvalue in zip(cells, adjusted, strict=True):
                comparisons[cell.cell_id][metric][
                    "holm_pvalue_within_dimension_metric"
                ] = adjusted_pvalue

    medium_sigma = sigma_by_scenario["baseline"]
    probe_agent = LearnedCorrectionAgent.from_checkpoint(
        args.checkpoint,
        AvellanedaStoikovAgent(risk_aversion, medium_sigma, kappa),
    )
    inventory_probes = list(range(-40, 41))

    def probe_actions(*, volatility: float, remaining: float) -> list[int]:
        selected: list[int] = []
        for inventory in inventory_probes:
            probe_agent.action_counts.fill(0)
            probe_agent.quote_with_state(
                mid_price=100.0,
                inventory=inventory,
                time=duration - remaining,
                horizon=duration,
                state=MarketState(
                    inventory=inventory,
                    time_to_horizon=remaining,
                    short_term_volatility=volatility,
                    book_imbalance=0.0,
                    recent_fill_flow=0.0,
                ),
            )
            selected.append(int(np.argmax(probe_agent.action_counts)))
        return selected

    volatility_probes = {
        level: probe_actions(
            volatility=sigma_by_scenario[scenario], remaining=30.0
        )
        for level, scenario in (
            ("low", "volatility_low"),
            ("medium", "baseline"),
            ("high", "volatility_high"),
        )
    }
    time_probes = {
        str(remaining): probe_actions(
            volatility=medium_sigma, remaining=remaining
        )
        for remaining in (60.0, 30.0, 5.0)
    }

    result = {
        "versions": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "numpy": np.__version__,
            "torch": torch.__version__,
            "matplotlib": matplotlib.__version__,
            "lobsim": lobsim.__version__,
        },
        "protocol": {
            "design": phase7["protocol"]["design"],
            "replications_per_cell": args.replications,
            "matched_evaluation_seeds": list(seeds),
            "training_seed_range": training["training_seed_range"],
            "validation_seeds": training["validation_seeds"],
            "duration_seconds": duration,
            "quote_interval_seconds": quote_interval,
            "quote_quantity": quote_quantity,
            "markout_seconds": markout_seconds,
            "pnl_sampling_seconds": pnl_sampling_seconds,
            "bootstrap_samples": args.bootstrap_samples,
            "paired_test": "two-sided Wilcoxon signed-rank on matched seeds",
            "multiplicity": (
                "Holm correction across the three levels within each regime "
                "dimension and metric"
            ),
            "metric_fields": list(METRIC_FIELDS),
            "inventory_penalty_rate": penalty_rate,
            "observation_lookback_seconds": lookback_seconds,
        },
        "inputs": {
            "phase7_results_sha256": sha256(args.phase7_results),
            "checkpoint_sha256": sha256(args.checkpoint),
            "selected_training_episode": training["best_episode"],
        },
        "cells": phase7["cells"],
        "actions": checkpoint["actions"],
        "policy_probes": {
            "fixed_inputs": {"book_imbalance": 0.0, "recent_fill_flow": 0.0},
            "inventory": inventory_probes,
            "volatility_at_30_seconds_remaining": volatility_probes,
            "time_at_medium_volatility": time_probes,
        },
        "summaries": summaries,
        "comparisons": comparisons,
        "action_summaries": action_summaries,
        "learned_scenario_runs": learned_runs,
    }
    json_path = args.output_dir / "phase8_learned_regime_grid.json"
    json_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    plot_paths: list[Path] = []
    figure, axes = plt.subplots(2, 2, figsize=(12.5, 7.5), sharex=True)
    probe_sets = (
        (volatility_probes, "Volatility", "volatility"),
        (time_probes, "Seconds remaining", "time"),
    )
    probe_colors = ("#356A8A", "#A44A3F", "#6F7C52")
    for column, (probes, legend_title, probe_kind) in enumerate(probe_sets):
        for label, selected, color in zip(
            probes, probes.values(), probe_colors, strict=True
        ):
            corrections = [checkpoint["actions"][index] for index in selected]
            axes[0, column].plot(
                inventory_probes,
                [item["skew_ticks"] for item in corrections],
                label=label.title(),
                color=color,
                linewidth=1.8,
            )
            axes[1, column].plot(
                inventory_probes,
                [item["spread_width_ticks"] for item in corrections],
                label=label.title(),
                color=color,
                linewidth=1.8,
            )
        axes[0, column].set_title(
            "Volatility response at 30 seconds remaining"
            if probe_kind == "volatility"
            else "Horizon response at medium volatility"
        )
        axes[0, column].set_ylabel("Center skew correction (ticks)")
        axes[1, column].set_ylabel("Total spread correction (ticks)")
        axes[1, column].set_xlabel("Inventory q")
        axes[0, column].set_yticks((-3, 0, 3))
        axes[1, column].set_yticks((-1, 0, 2))
        for axis in axes[:, column]:
            axis.axvline(0.0, color="#555555", linewidth=0.8, alpha=0.5)
            axis.grid(axis="both", alpha=0.22)
        axes[0, column].legend(title=legend_title, frameon=False)
    figure.suptitle(
        "Selected DQN correction over controlled inventory states "
        "(imbalance = fill flow = 0)"
    )
    figure.tight_layout()
    policy_plot_path = args.output_dir / "phase8_policy_surface.png"
    figure.savefig(policy_plot_path, dpi=180, bbox_inches="tight")
    plt.close(figure)
    plot_paths.append(policy_plot_path)

    colors = ("#356A8A", "#A44A3F")
    markers = ("o", "^")
    for dimension, cells in grid.items():
        figure, axes = plt.subplots(2, 3, figsize=(13.2, 7.8))
        x_values = np.arange(len(cells), dtype=np.float64)
        for axis, metric in zip(axes.flat, METRIC_FIELDS, strict=True):
            for strategy, color, marker in zip(
                STRATEGY_LABELS, colors, markers, strict=True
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
                errors = np.vstack(
                    (means - intervals[:, 0], intervals[:, 1] - means)
                )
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
        axes[0, 0].legend(frameon=False, ncol=2)
        figure.suptitle(
            f"{dimension.title()} sweep — learned correction vs A–S, "
            "mean and bootstrap 95% CI"
        )
        figure.tight_layout()
        plot_path = args.output_dir / f"phase8_{dimension}_regimes.png"
        figure.savefig(plot_path, dpi=180, bbox_inches="tight")
        plt.close(figure)
        plot_paths.append(plot_path)

    print(f"unique_scenarios={len(scenarios)}")
    print(f"displayed_cells={sum(len(cells) for cells in grid.values())}")
    print(f"replications_per_cell={args.replications}")
    for dimension, cells in grid.items():
        print(f"dimension={dimension}")
        for cell in cells:
            pnl = comparisons[cell.cell_id]["net_pnl"]
            inventory = comparisons[cell.cell_id]["inventory_variance"]
            print(
                f"  {cell.level}: learned_minus_as_pnl="
                f"{pnl['mean_difference']:.6f} "
                f"pnl_holm_p="
                f"{pnl['holm_pvalue_within_dimension_metric']:.6e} "
                f"inventory_difference={inventory['mean_difference']:.6f} "
                f"inventory_holm_p="
                f"{inventory['holm_pvalue_within_dimension_metric']:.6e}"
            )
    print(f"json={json_path}")
    for plot_path in plot_paths:
        print(f"plot={plot_path}")


if __name__ == "__main__":
    main()
