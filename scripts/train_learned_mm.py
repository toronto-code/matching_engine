#!/usr/bin/env python3
"""Train and select the compact DQN on seeds disjoint from evaluation."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import platform
import sys
import time
from dataclasses import asdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import torch

import lobsim
from sim.baseline_mm import AvellanedaStoikovAgent
from sim.evaluate import run_regime_simulation
from sim.learned_mm import DQNConfig, DQNTrainer, StateNormalization
from sim.regimes import RegimeCell, one_factor_regime_grid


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
        "--diagnostics",
        type=Path,
        default=PROJECT_ROOT / "results/experiments/learned_mm_training.json",
    )
    parser.add_argument("--episodes", type=int, default=720)
    parser.add_argument("--validation-interval", type=int, default=120)
    parser.add_argument("--validation-seeds-per-scenario", type=int, default=2)
    return parser.parse_args()


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def finite(value: float, name: str) -> float:
    converted = float(value)
    if not math.isfinite(converted):
        raise RuntimeError(f"non-finite {name}")
    return converted


def main() -> None:
    args = parse_args()
    if args.episodes < 120:
        raise ValueError("episodes must be at least 120")
    if args.validation_interval < 1:
        raise ValueError("validation-interval must be positive")
    if args.validation_seeds_per_scenario < 1:
        raise ValueError("validation-seeds-per-scenario must be positive")
    phase7 = json.loads(args.phase7_results.read_text(encoding="utf-8"))
    protocol = phase7["protocol"]
    if set(protocol["matched_seeds"]) & set(range(200_000, 400_000)):
        raise RuntimeError("training or validation seed ranges overlap evaluation")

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
    scenario_names = tuple(scenarios)

    kappa = float(phase7["phase6_calibration"]["kappa"])
    risk_aversion = 0.1
    inventory_penalty_rate = 0.0001
    lookback_seconds = 5.0
    dqn_config = DQNConfig()
    normalization = StateNormalization()
    first_scenario = scenarios[scenario_names[0]]
    first_baseline = AvellanedaStoikovAgent(
        risk_aversion, sigma_by_scenario[scenario_names[0]], kappa
    )
    trainer = DQNTrainer(
        first_baseline,
        tick_size=float(first_scenario.flow_config.tick_size),
        config=dqn_config,
        normalization=normalization,
    )

    duration = float(protocol["duration_seconds"])
    quote_interval = float(protocol["quote_interval_seconds"])
    quote_quantity = int(protocol["quote_quantity"])
    markout_seconds = float(protocol["markout_seconds"])
    pnl_sampling_seconds = float(protocol["pnl_sampling_seconds"])
    validation_seeds = tuple(
        range(300_000, 300_000 + args.validation_seeds_per_scenario)
    )
    schedule_rng = np.random.default_rng(20_260_808)
    schedule: list[str] = []
    while len(schedule) < args.episodes:
        schedule.extend(schedule_rng.permutation(scenario_names).tolist())
    schedule = schedule[: args.episodes]

    def baseline_for(scenario_name: str) -> AvellanedaStoikovAgent:
        return AvellanedaStoikovAgent(
            risk_aversion, sigma_by_scenario[scenario_name], kappa
        )

    def validate() -> tuple[float, list[dict[str, object]]]:
        runs: list[dict[str, object]] = []
        for scenario_name in scenario_names:
            cell = scenarios[scenario_name]
            baseline = baseline_for(scenario_name)
            for seed in validation_seeds:
                agent = trainer.inference_agent(baseline)
                run = run_regime_simulation(
                    lobsim.Engine(
                        tick_size=cell.flow_config.tick_size, symbol="VALIDATE"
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
                    inventory_penalty_rate=inventory_penalty_rate,
                )
                runs.append(
                    {
                        "scenario": scenario_name,
                        "seed": seed,
                        "learning_reward": finite(
                            run.learning_reward, "validation learning reward"
                        ),
                        "net_pnl": finite(run.net_pnl, "validation net PnL"),
                        "inventory_variance": finite(
                            run.inventory_variance,
                            "validation inventory variance",
                        ),
                    }
                )
        return float(np.mean([run["learning_reward"] for run in runs])), runs

    started = time.perf_counter()
    validation_history: list[dict[str, object]] = []
    best_score = -math.inf
    best_episode = 0
    best_state = copy.deepcopy(trainer.online.state_dict())

    initial_score, initial_runs = validate()
    best_score = initial_score
    validation_history.append(
        {"episode": 0, "mean_learning_reward": initial_score, "runs": initial_runs}
    )
    print(f"validation episode=0 mean_reward={initial_score:.6f}", flush=True)

    for episode, scenario_name in enumerate(schedule, 1):
        cell = scenarios[scenario_name]
        baseline = baseline_for(scenario_name)
        trainer.begin_episode(baseline)
        run_regime_simulation(
            lobsim.Engine(tick_size=cell.flow_config.tick_size, symbol="TRAIN"),
            trainer,
            cell.flow_config,
            strategy="dqn_training",
            seed=200_000 + episode - 1,
            duration_seconds=duration,
            quote_interval_seconds=quote_interval,
            quote_quantity=quote_quantity,
            quote_latency_seconds=cell.quote_latency_seconds,
            fees=cell.fees,
            markout_seconds=markout_seconds,
            pnl_sampling_seconds=pnl_sampling_seconds,
            observation_lookback_seconds=lookback_seconds,
            inventory_penalty_rate=inventory_penalty_rate,
        )
        if episode % args.validation_interval == 0 or episode == args.episodes:
            score, runs = validate()
            validation_history.append(
                {"episode": episode, "mean_learning_reward": score, "runs": runs}
            )
            if score > best_score:
                best_score = score
                best_episode = episode
                best_state = copy.deepcopy(trainer.online.state_dict())
            recent_loss = (
                float(np.mean(trainer.losses[-1_000:]))
                if trainer.losses
                else math.nan
            )
            print(
                f"validation episode={episode} mean_reward={score:.6f} "
                f"best_episode={best_episode} epsilon={trainer.epsilon:.4f} "
                f"recent_loss={recent_loss:.6f}",
                flush=True,
            )

    trainer.restore_online_state(best_state)
    elapsed = time.perf_counter() - started
    training_metadata = {
        "training_seed_range": [200_000, 200_000 + args.episodes - 1],
        "validation_seeds": list(validation_seeds),
        "evaluation_seeds": list(protocol["matched_seeds"]),
        "scenario_schedule_seed": 20_260_808,
        "episodes": args.episodes,
        "best_episode": best_episode,
        "best_validation_mean_learning_reward": best_score,
        "inventory_penalty_rate": inventory_penalty_rate,
        "observation_lookback_seconds": lookback_seconds,
        "duration_seconds": duration,
        "quote_interval_seconds": quote_interval,
        "quote_quantity": quote_quantity,
        "risk_aversion": risk_aversion,
        "kappa": kappa,
        "sigma_by_scenario": sigma_by_scenario,
        "scenario_names": list(scenario_names),
        "phase7_results_sha256": sha256(args.phase7_results),
    }
    trainer.save_checkpoint(args.checkpoint, training_metadata=training_metadata)

    diagnostics = {
        "versions": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "numpy": np.__version__,
            "torch": torch.__version__,
            "lobsim": lobsim.__version__,
        },
        "algorithm": "hand_written_dqn",
        "dqn_config": asdict(dqn_config),
        "normalization": asdict(normalization),
        "training_metadata": training_metadata,
        "validation_history": validation_history,
        "training": {
            "environment_steps": trainer.environment_steps,
            "optimization_steps": trainer.optimization_steps,
            "final_epsilon": trainer.epsilon,
            "replay_size": len(trainer.replay),
            "mean_last_1000_loss": (
                float(np.mean(trainer.losses[-1_000:]))
                if trainer.losses
                else None
            ),
            "mean_episode_reward": float(np.mean(trainer.episode_rewards)),
            "action_counts": trainer.action_counts.tolist(),
            "elapsed_wall_seconds": elapsed,
        },
    }
    args.diagnostics.parent.mkdir(parents=True, exist_ok=True)
    args.diagnostics.write_text(
        json.dumps(diagnostics, indent=2) + "\n", encoding="utf-8"
    )
    print(f"best_episode={best_episode}")
    print(f"best_validation_mean_reward={best_score:.6f}")
    print(f"checkpoint={args.checkpoint}")
    print(f"diagnostics={args.diagnostics}")


if __name__ == "__main__":
    main()
