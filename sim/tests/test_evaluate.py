#!/usr/bin/env python3
"""Correctness tests for Phase 7 regimes, accounting, and inference."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np

import lobsim
from sim.baseline_mm import FixedSpreadAgent
from sim.evaluate import (
    bootstrap_mean_interval,
    compare_paired,
    holm_adjust,
    run_regime_simulation,
    summarize_metric,
)
from sim.order_flow import FlowConfig
from sim.regimes import FeeSchedule, one_factor_regime_grid


class RegimeGridTests(unittest.TestCase):
    def test_grid_is_three_level_ofat_with_reused_baseline(self) -> None:
        grid = one_factor_regime_grid()
        self.assertEqual(set(grid), {"fees", "latency", "volatility", "toxicity"})
        self.assertTrue(all(len(cells) == 3 for cells in grid.values()))
        baseline_cells = [
            cell
            for cells in grid.values()
            for cell in cells
            if cell.scenario_key == "baseline"
        ]
        self.assertEqual(len(baseline_cells), 4)
        self.assertTrue(
            all(
                cell.flow_config == baseline_cells[0].flow_config
                for cell in baseline_cells
            )
        )

    def test_toxicity_sweep_holds_expected_mid_move_rate_constant(self) -> None:
        toxicity = one_factor_regime_grid()["toxicity"]
        expected_rates = [
            cell.flow_config.baseline_mid_move_rate
            + cell.flow_config.market_arrival_rate
            * cell.flow_config.toxic_burst_prob
            for cell in toxicity
        ]
        np.testing.assert_allclose(expected_rates, [2.0, 2.0, 2.0])


class EvaluationIntegrationTests(unittest.TestCase):
    @staticmethod
    def _flow() -> FlowConfig:
        return FlowConfig(
            limit_arrival_rate=0.0,
            market_arrival_rate=10.0,
            cancel_rate=0.0,
            baseline_mid_move_rate=2.0,
            toxic_burst_prob=0.0,
            market_qty_min=1,
            market_qty_max=1,
        )

    def _run(self, fees: FeeSchedule, *, latency: float = 0.0):
        config = self._flow()
        return run_regime_simulation(
            lobsim.Engine(tick_size=config.tick_size, symbol="EVAL"),
            FixedSpreadAgent(0.01),
            config,
            strategy="fixed",
            seed=771,
            duration_seconds=8.0,
            quote_interval_seconds=0.1,
            quote_quantity=1,
            quote_latency_seconds=latency,
            fees=fees,
            markout_seconds=1.0,
        )

    def test_seeded_run_is_deterministic_and_metrics_are_consistent(self) -> None:
        first = self._run(FeeSchedule("zero"))
        second = self._run(FeeSchedule("zero"))
        self.assertEqual(first, second)
        self.assertGreater(first.filled_quantity, 0)
        self.assertEqual(
            first.filled_quantity,
            first.maker_filled_quantity + first.taker_filled_quantity,
        )
        self.assertAlmostEqual(first.fill_rate, first.filled_quantity / 8.0)
        self.assertGreaterEqual(first.inventory_variance, 0.0)
        self.assertGreaterEqual(first.max_drawdown, 0.0)
        self.assertTrue(math.isfinite(first.signed_markout))
        self.assertAlmostEqual(first.adverse_selection_cost, -first.signed_markout)

    def test_maker_rebate_changes_only_fee_adjusted_pnl(self) -> None:
        zero = self._run(FeeSchedule("zero"))
        rebate = self._run(FeeSchedule("rebate", maker_fee_rate=-0.00002))
        self.assertEqual(zero.gross_marked_pnl, rebate.gross_marked_pnl)
        self.assertEqual(zero.filled_quantity, rebate.filled_quantity)
        self.assertLess(rebate.maker_fees, 0.0)
        self.assertAlmostEqual(rebate.net_pnl - zero.net_pnl, -rebate.maker_fees)

    def test_taker_and_terminal_fees_reconcile_to_net_pnl(self) -> None:
        result = self._run(FeeSchedule("taker", taker_fee_rate=0.0005))
        self.assertAlmostEqual(
            result.net_pnl,
            result.gross_marked_pnl
            - result.maker_fees
            - result.taker_fees
            - result.terminal_hedge_fee,
        )
        self.assertGreaterEqual(result.terminal_hedge_fee, 0.0)

    def test_latency_is_deterministic_and_delays_all_quote_arrivals(self) -> None:
        first = self._run(FeeSchedule("zero"), latency=0.05)
        second = self._run(FeeSchedule("zero"), latency=0.05)
        self.assertEqual(first, second)
        self.assertEqual(first.quote_decisions, first.quote_arrivals)
        self.assertEqual(first.final_mid_ticks, second.final_mid_ticks)

    def test_stale_delayed_quote_can_cross_and_pay_taker_fee(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=50.0,
            market_arrival_rate=1.0,
            cancel_rate=5.0,
            baseline_mid_move_rate=50.0,
            toxic_burst_prob=0.0,
            price_offset_scale=1.0,
            limit_qty_min=1,
            limit_qty_max=3,
            market_qty_min=1,
            market_qty_max=1,
        )
        result = run_regime_simulation(
            lobsim.Engine(tick_size=config.tick_size, symbol="STALE"),
            FixedSpreadAgent(0.01),
            config,
            strategy="fixed",
            seed=1,
            duration_seconds=2.0,
            quote_interval_seconds=0.1,
            quote_quantity=2,
            quote_latency_seconds=0.09,
            fees=FeeSchedule("taker", taker_fee_rate=0.0005),
            markout_seconds=0.2,
            pnl_sampling_seconds=0.1,
        )
        self.assertGreater(result.taker_filled_quantity, 0)
        self.assertGreater(result.taker_fees, 0.0)
        self.assertEqual(result.quote_decisions, result.quote_arrivals)

    def test_latency_cannot_overlap_refresh_interval(self) -> None:
        config = self._flow()
        with self.assertRaises(ValueError):
            run_regime_simulation(
                lobsim.Engine(tick_size=config.tick_size, symbol="INVALID"),
                FixedSpreadAgent(0.01),
                config,
                strategy="fixed",
                seed=1,
                duration_seconds=1.0,
                quote_interval_seconds=0.1,
                quote_quantity=1,
                quote_latency_seconds=0.1,
                fees=FeeSchedule("zero"),
            )


class StatisticalTests(unittest.TestCase):
    def test_bootstrap_and_summary_are_seeded(self) -> None:
        values = np.arange(1.0, 11.0)
        first = bootstrap_mean_interval(values, samples=5_000, seed=42)
        second = bootstrap_mean_interval(values, samples=5_000, seed=42)
        self.assertEqual(first, second)
        self.assertLess(first[0], values.mean())
        self.assertGreater(first[1], values.mean())
        summary = summarize_metric(
            values, bootstrap_samples=5_000, bootstrap_seed=42
        )
        self.assertEqual(summary.mean, 5.5)
        self.assertEqual(summary.median, 5.5)

    def test_paired_wilcoxon_preserves_matching(self) -> None:
        control = np.arange(10.0)
        treatment = control + 1.0
        comparison = compare_paired(
            treatment,
            control,
            bootstrap_samples=5_000,
            bootstrap_seed=19,
        )
        self.assertEqual(comparison.mean_difference, 1.0)
        self.assertEqual(comparison.bootstrap_95pct_mean_difference, (1.0, 1.0))
        self.assertLess(comparison.wilcoxon_pvalue_two_sided, 0.01)

    def test_holm_adjustment_is_monotone_in_sorted_order(self) -> None:
        adjusted = holm_adjust((0.01, 0.04, 0.03))
        self.assertEqual(adjusted, (0.03, 0.06, 0.06))


if __name__ == "__main__":
    unittest.main()
