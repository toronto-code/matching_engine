#!/usr/bin/env python3
"""Focused tests for the learned A--S correction policy."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import torch

import lobsim
from sim.baseline_mm import (
    AvellanedaStoikovAgent,
    FixedSpreadAgent,
    MarketState,
    Quote,
)
from sim.evaluate import run_regime_simulation
from sim.learned_mm import (
    DEFAULT_ACTIONS,
    DQNConfig,
    DQNTrainer,
    LearnedCorrectionAgent,
    QNetwork,
    QuoteCorrection,
    ReplayBuffer,
    StateNormalization,
    corrected_quote,
)
from sim.order_flow import FlowConfig
from sim.regimes import ZERO_FEES


def small_flow() -> FlowConfig:
    return FlowConfig(
        limit_arrival_rate=12.0,
        market_arrival_rate=7.0,
        cancel_rate=6.0,
        baseline_mid_move_rate=3.0,
        toxic_burst_prob=0.05,
        toxic_burst_size=3,
        limit_qty_min=1,
        limit_qty_max=2,
        market_qty_min=1,
        market_qty_max=2,
    )


def small_config(seed: int = 91) -> DQNConfig:
    return DQNConfig(
        hidden_size=8,
        replay_capacity=128,
        batch_size=4,
        warmup_transitions=4,
        target_update_interval=2,
        epsilon_start=0.5,
        epsilon_end=0.1,
        epsilon_decay_steps=10,
        seed=seed,
    )


class StateAndActionTests(unittest.TestCase):
    def test_normalization_contains_exact_declared_state(self) -> None:
        normalization = StateNormalization(
            inventory_scale=10,
            horizon_scale_seconds=20,
            volatility_scale=0.02,
            fill_flow_scale=4,
            clip=3,
        )
        state = MarketState(15, 10, 0.01, -0.25, 2)
        np.testing.assert_allclose(
            normalization.transform(state),
            np.asarray([1.5, 0.5, 0.5, -0.25, 0.5], dtype=np.float32),
        )

    def test_invalid_state_and_hyperparameters_fail_loudly(self) -> None:
        with self.assertRaises(ValueError):
            MarketState(0, 1.0, 0.1, 1.01, 0.0)
        with self.assertRaises(ValueError):
            StateNormalization(inventory_scale=0)
        with self.assertRaises(ValueError):
            DQNConfig(batch_size=64, warmup_transitions=32)

    def test_action_grid_is_nine_corrections_including_neutral(self) -> None:
        self.assertEqual(len(DEFAULT_ACTIONS), 9)
        self.assertIn(QuoteCorrection(0, 0), DEFAULT_ACTIONS)
        self.assertEqual(len(set(DEFAULT_ACTIONS)), len(DEFAULT_ACTIONS))

    def test_quote_correction_changes_center_and_width_in_ticks(self) -> None:
        base = Quote(100.0, 0.04, 99.98, 100.02)
        corrected = corrected_quote(
            base, QuoteCorrection(-3, 2), tick_size=0.01
        )
        self.assertAlmostEqual(corrected.reservation_price, 99.97)
        self.assertAlmostEqual(corrected.total_spread, 0.06)
        self.assertAlmostEqual(corrected.bid_price, 99.94)
        self.assertAlmostEqual(corrected.ask_price, 100.0)

    def test_q_network_has_expected_output_shape(self) -> None:
        network = QNetwork(hidden_size=8, action_count=9)
        output = network(torch.zeros((7, 5), dtype=torch.float32))
        self.assertEqual(tuple(output.shape), (7, 9))


class ReplayAndTrainingTests(unittest.TestCase):
    def test_replay_buffer_wraps_and_samples_deterministically(self) -> None:
        buffer = ReplayBuffer(4, 5)
        for index in range(6):
            state = np.full(5, index, dtype=np.float32)
            buffer.add(state, index, float(index), state + 1, index == 5)
        self.assertEqual(len(buffer), 4)
        left = buffer.sample(3, np.random.default_rng(17))
        right = buffer.sample(3, np.random.default_rng(17))
        for first, second in zip(left, right, strict=True):
            np.testing.assert_array_equal(first, second)

    def test_epsilon_schedule_reaches_floor(self) -> None:
        trainer = DQNTrainer(
            AvellanedaStoikovAgent(0.1, 0.014, 179.4),
            tick_size=0.01,
            config=small_config(),
        )
        self.assertEqual(trainer.epsilon, 0.5)
        trainer.environment_steps = 5
        self.assertAlmostEqual(trainer.epsilon, 0.3)
        trainer.environment_steps = 50
        self.assertAlmostEqual(trainer.epsilon, 0.1)

    def test_training_episode_is_deterministic_and_updates_network(self) -> None:
        def train_once() -> DQNTrainer:
            baseline = AvellanedaStoikovAgent(0.1, 0.014, 179.4)
            trainer = DQNTrainer(
                baseline, tick_size=0.01, config=small_config(seed=112)
            )
            initial = {
                name: value.detach().clone()
                for name, value in trainer.online.state_dict().items()
            }
            trainer.begin_episode(baseline)
            run_regime_simulation(
                lobsim.Engine(tick_size="0.01", symbol="LEARN"),
                trainer,
                small_flow(),
                strategy="training",
                seed=771,
                duration_seconds=3.0,
                quote_interval_seconds=0.25,
                quote_quantity=2,
                quote_latency_seconds=0.0,
                fees=ZERO_FEES,
                inventory_penalty_rate=0.0001,
            )
            self.assertEqual(trainer.episodes, 1)
            self.assertEqual(len(trainer.replay), 12)
            self.assertGreater(trainer.optimization_steps, 0)
            self.assertTrue(
                any(
                    not torch.equal(initial[name], value)
                    for name, value in trainer.online.state_dict().items()
                )
            )
            return trainer

        first = train_once()
        second = train_once()
        self.assertEqual(first.episode_rewards, second.episode_rewards)
        self.assertEqual(first.action_counts.tolist(), second.action_counts.tolist())
        for name, value in first.online.state_dict().items():
            self.assertTrue(torch.equal(value, second.online.state_dict()[name]))


class EvaluatorIntegrationTests(unittest.TestCase):
    class Recorder:
        def __init__(self) -> None:
            self.base = FixedSpreadAgent(0.01)
            self.states: list[tuple[float, MarketState]] = []
            self.rewards: list[tuple[float, bool]] = []

        def quote(
            self, *, mid_price: float, inventory: int, time: float, horizon: float
        ) -> Quote:
            return self.base.quote(
                mid_price=mid_price,
                inventory=inventory,
                time=time,
                horizon=horizon,
            )

        def quote_with_state(
            self,
            *,
            mid_price: float,
            inventory: int,
            time: float,
            horizon: float,
            state: MarketState,
        ) -> Quote:
            self.states.append((time, state))
            return self.quote(
                mid_price=mid_price,
                inventory=inventory,
                time=time,
                horizon=horizon,
            )

        def observe_reward(self, reward: float, *, terminal: bool) -> None:
            self.rewards.append((reward, terminal))

    def test_evaluator_emits_causal_state_and_exact_learning_reward(self) -> None:
        recorder = self.Recorder()
        run = run_regime_simulation(
            lobsim.Engine(tick_size="0.01", symbol="STATE"),
            recorder,
            small_flow(),
            strategy="recording",
            seed=9001,
            duration_seconds=4.0,
            quote_interval_seconds=0.5,
            quote_quantity=2,
            quote_latency_seconds=0.0,
            fees=ZERO_FEES,
            observation_lookback_seconds=2.0,
            inventory_penalty_rate=0.0002,
        )
        self.assertEqual(len(recorder.states), run.quote_decisions)
        self.assertEqual(len(recorder.rewards), run.quote_decisions)
        first_time, first_state = recorder.states[0]
        self.assertEqual(first_time, 0.0)
        self.assertEqual(first_state.short_term_volatility, 0.0)
        self.assertEqual(first_state.recent_fill_flow, 0.0)
        self.assertTrue(
            all(-1 <= state.book_imbalance <= 1 for _, state in recorder.states)
        )
        self.assertTrue(
            all(
                left[1].time_to_horizon > right[1].time_to_horizon
                for left, right in zip(recorder.states, recorder.states[1:])
            )
        )
        self.assertTrue(recorder.rewards[-1][1])
        self.assertTrue(all(not terminal for _, terminal in recorder.rewards[:-1]))
        self.assertAlmostEqual(
            sum(reward for reward, _ in recorder.rewards),
            run.learning_reward,
            places=12,
        )
        self.assertAlmostEqual(
            run.learning_reward,
            run.net_pnl - run.inventory_penalty_cost,
            places=12,
        )

    def test_checkpoint_round_trip_preserves_greedy_policy(self) -> None:
        baseline = AvellanedaStoikovAgent(0.1, 0.014, 179.4)
        trainer = DQNTrainer(
            baseline, tick_size=0.01, config=small_config(seed=44)
        )
        with torch.no_grad():
            for parameter in trainer.online.parameters():
                parameter.zero_()
            trainer.online.layers[-1].bias[7] = 2.0

        state = MarketState(4, 30.0, 0.02, 0.2, -1.0)
        expected = trainer.inference_agent().quote_with_state(
            mid_price=100.0,
            inventory=4,
            time=30.0,
            horizon=60.0,
            state=state,
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.pt"
            trainer.save_checkpoint(path, training_metadata={"episodes": 0})
            restored = LearnedCorrectionAgent.from_checkpoint(path, baseline)
            actual = restored.quote_with_state(
                mid_price=100.0,
                inventory=4,
                time=30.0,
                horizon=60.0,
                state=state,
            )
        self.assertEqual(expected, actual)
        self.assertEqual(restored.action_counts[7], 1)


if __name__ == "__main__":
    unittest.main()
