from __future__ import annotations

import math
import sys
import unittest
from bisect import bisect_right
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import lobsim
from sim.order_flow import FlowConfig, SyntheticFlow, predictive_flow_score


class SyntheticFlowTest(unittest.TestCase):
    def test_fixed_seed_is_reproducible_and_configuration_is_validated(self) -> None:
        config = FlowConfig(seed=91, toxic_burst_prob=0.1)
        flow = SyntheticFlow(config)
        first = list(flow.generate(5.0))
        second = list(flow.generate(5.0))
        self.assertEqual(first, second)
        self.assertNotEqual(first, list(flow.generate(5.0, seed=92)))

        with self.assertRaises(ValueError):
            FlowConfig(limit_arrival_rate=-1)
        with self.assertRaises(ValueError):
            FlowConfig(price_offset_dist="uniform")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            FlowConfig(tick_size="0.01", initial_mid_price="100.005")

    def test_independent_poisson_stream_counts_match_configured_rates(self) -> None:
        duration = 500.0
        rates = {"limit": 12.0, "market": 4.0, "cancel": 8.0}
        config = FlowConfig(
            limit_arrival_rate=rates["limit"],
            market_arrival_rate=rates["market"],
            cancel_rate=rates["cancel"],
            baseline_mid_move_rate=0,
            toxic_burst_prob=0,
            seed=1207,
        )
        events = list(SyntheticFlow(config).generate(duration))
        counts = Counter(event.kind for event in events)
        event_times: dict[str, list[float]] = {kind: [] for kind in rates}
        for event in events:
            event_times[event.kind].append(event.timestamp)
        for kind, rate in rates.items():
            expectation = rate * duration
            poisson_z = abs(counts[kind] - expectation) / np.sqrt(expectation)
            self.assertLess(poisson_z, 4.5, (kind, counts[kind], poisson_z))
            interarrivals = np.diff(np.asarray([0.0, *event_times[kind]]))
            exponential_fit = stats.kstest(
                interarrivals, "expon", args=(0, 1.0 / rate)
            )
            self.assertGreater(
                float(exponential_fit.pvalue),
                0.01,
                (kind, exponential_fit.statistic, exponential_fit.pvalue),
            )

    def test_limit_offsets_are_concentrated_near_the_mid(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=100,
            market_arrival_rate=0,
            cancel_rate=0,
            baseline_mid_move_rate=0,
            toxic_burst_prob=0,
            price_offset_dist="exponential",
            price_offset_scale=3,
            seed=44,
        )
        events = list(SyntheticFlow(config).generate(200.0))
        offsets = np.asarray(
            [abs(event.price_ticks - event.mid_ticks_before) for event in events],
            dtype=np.int64,
        )
        self.assertGreater(offsets.size, 19_000)
        self.assertGreater(float(np.mean(offsets <= 3)), 0.60)
        histogram = np.bincount(offsets, minlength=13)[1:13]
        correlation = stats.spearmanr(np.arange(1, 13), histogram).statistic
        self.assertLess(float(correlation), -0.95)

        geometric_config = replace(
            config,
            price_offset_dist="geometric",
            price_offset_scale=4,
            seed=45,
        )
        geometric_offsets = np.asarray(
            [
                abs(event.price_ticks - event.mid_ticks_before)
                for event in SyntheticFlow(geometric_config).generate(100.0)
            ],
            dtype=np.int64,
        )
        self.assertTrue(np.all(geometric_offsets >= 1))
        self.assertAlmostEqual(float(geometric_offsets.mean()), 4.0, delta=0.15)

    def test_toxic_burst_is_one_directional_and_strictly_precedes_its_move(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=1,
            market_arrival_rate=3,
            cancel_rate=1,
            baseline_mid_move_rate=0,
            toxic_burst_prob=1,
            toxic_burst_size=7,
            toxic_burst_spacing_seconds=0.001,
            seed=67,
        )
        events = list(SyntheticFlow(config).generate(10.0))
        burst_ids = {event.burst_id for event in events if event.burst_id is not None}
        self.assertGreater(len(burst_ids), 10)
        for burst_id in burst_ids:
            burst_markets = [
                event
                for event in events
                if event.burst_id == burst_id and event.kind == "market"
            ]
            moves = [
                event
                for event in events
                if event.burst_id == burst_id and event.kind == "mid_move"
            ]
            if not moves:
                continue  # A burst may be right-censored by the run horizon.
            self.assertEqual(len(burst_markets), config.toxic_burst_size)
            self.assertEqual([event.burst_index for event in burst_markets], list(range(7)))
            self.assertEqual(len({event.side for event in burst_markets}), 1)
            self.assertTrue(all(event.toxic for event in burst_markets))
            self.assertLess(max(event.timestamp for event in burst_markets), moves[0].timestamp)
            self.assertEqual(moves[0].side, burst_markets[0].side)
            direction = 1 if moves[0].side == "buy" else -1
            self.assertEqual(
                moves[0].mid_ticks_after - moves[0].mid_ticks_before,
                direction * config.toxic_mid_move_ticks,
            )

    def test_engine_run_tracks_cancels_fills_and_replays_deterministically(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=35,
            market_arrival_rate=6,
            cancel_rate=24,
            baseline_mid_move_rate=0.5,
            toxic_burst_prob=0.04,
            toxic_burst_size=8,
            seed=712,
        )
        flow = SyntheticFlow(config)
        first_engine = lobsim.Engine(tick_size=config.tick_size, symbol="FLOW")
        first = flow.run(
            first_engine,
            30.0,
            snapshot_interval_seconds=1.0,
            snapshot_depth=10_000,
        )
        second_engine = lobsim.Engine(tick_size=config.tick_size, symbol="FLOW")
        second = flow.run(
            second_engine,
            30.0,
            snapshot_interval_seconds=1.0,
            snapshot_depth=10_000,
        )

        self.assertEqual(first.records, second.records)
        self.assertEqual(first.final_snapshot, second.final_snapshot)
        self.assertEqual(first.final_state_hash, second.final_state_hash)
        self.assertEqual(first.active_order_count, first_engine.resting_order_count)
        self.assertGreater(first.successful_cancels, 0)
        self.assertEqual(len(first.observations), 30)
        self.assertEqual(first.final_snapshot, first_engine.book_snapshot(depth=10_000))
        self.assertTrue(
            all(
                observation.bids[0][0] < observation.asks[0][0]
                for observation in first.observations
                if observation.bids and observation.asks
            )
        )

        with self.assertRaisesRegex(ValueError, "empty, reset engine"):
            flow.run(first_engine, 1.0)

    def test_toxic_flow_has_significantly_stronger_predictive_imbalance(self) -> None:
        base = FlowConfig(
            limit_arrival_rate=40,
            market_arrival_rate=5,
            cancel_rate=30,
            baseline_mid_move_rate=0.8,
            toxic_burst_prob=0,
            toxic_burst_size=16,
            seed=1,
        )
        toxic = replace(base, toxic_burst_prob=0.15)
        baseline_scores = []
        toxic_scores = []
        for seed in range(200, 224):
            baseline_scores.append(
                predictive_flow_score(
                    list(SyntheticFlow(base).generate(60.0, seed=seed))
                )
            )
            toxic_scores.append(
                predictive_flow_score(
                    list(SyntheticFlow(toxic).generate(60.0, seed=seed + 1_000))
                )
            )

        test = stats.ttest_ind(
            toxic_scores,
            baseline_scores,
            equal_var=False,
            alternative="greater",
        )
        self.assertGreater(float(np.mean(toxic_scores)), 5 * float(np.std(baseline_scores)))
        self.assertLess(float(test.pvalue), 1e-8)

    def test_toxic_probability_and_post_burst_drift_match_the_model(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=1.0,
            market_arrival_rate=8.0,
            cancel_rate=1.0,
            baseline_mid_move_rate=0.8,
            toxic_burst_prob=0.12,
            toxic_burst_size=12,
            toxic_burst_spacing_seconds=0.0002,
            seed=123,
        )
        events = list(SyntheticFlow(config).generate(500.0))
        base_market_arrivals = [
            event
            for event in events
            if event.kind == "market"
            and (event.burst_id is None or event.burst_index == 0)
        ]
        toxic_arrivals = [event for event in base_market_arrivals if event.toxic]
        quiet_arrivals = [event for event in base_market_arrivals if not event.toxic]

        observed_probability = len(toxic_arrivals) / len(base_market_arrivals)
        standard_error = math.sqrt(
            config.toxic_burst_prob
            * (1.0 - config.toxic_burst_prob)
            / len(base_market_arrivals)
        )
        self.assertLess(
            abs(observed_probability - config.toxic_burst_prob),
            4.5 * standard_error,
        )

        mid_moves = [event for event in events if event.kind == "mid_move"]
        move_times = [event.timestamp for event in mid_moves]
        move_values = [event.mid_ticks_after for event in mid_moves]
        initial_mid_ticks = int(config.initial_mid_price / config.tick_size)

        def aligned_drift(event) -> float:
            index = bisect_right(move_times, event.timestamp + 0.01) - 1
            future_mid = move_values[index] if index >= 0 else initial_mid_ticks
            direction = 1 if event.side == "buy" else -1
            return float(direction * (future_mid - event.mid_ticks_before))

        toxic_drift = np.asarray(
            [aligned_drift(event) for event in toxic_arrivals], dtype=np.float64
        )
        quiet_drift = np.asarray(
            [aligned_drift(event) for event in quiet_arrivals], dtype=np.float64
        )
        drift_test = stats.ttest_ind(
            toxic_drift, quiet_drift, equal_var=False, alternative="greater"
        )
        self.assertGreater(float(toxic_drift.mean()), 0.9)
        self.assertLess(abs(float(quiet_drift.mean())), 0.02)
        self.assertLess(float(drift_test.pvalue), 1e-12)


if __name__ == "__main__":
    unittest.main()
