#!/usr/bin/env python3
"""Focused tests for the Phase 6 classical market-making study."""

from __future__ import annotations

import math
import sys
import unittest
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np

import lobsim
from sim.baseline_mm import (
    AvellanedaStoikovAgent,
    FixedSpreadAgent,
    IntensityObservation,
    LinearInventorySkewAgent,
    estimate_realized_volatility,
    fit_exponential_intensity,
    run_market_maker,
)
from sim.order_flow import FlowConfig, FlowEvent


class FormulaTests(unittest.TestCase):
    def test_avellaneda_stoikov_matches_closed_form(self) -> None:
        gamma = 0.2
        sigma = 0.35
        kappa = 1.7
        mid = 101.25
        inventory = 3
        now = 2.0
        horizon = 7.0
        agent = AvellanedaStoikovAgent(gamma, sigma, kappa)

        quote = agent.quote(
            mid_price=mid, inventory=inventory, time=now, horizon=horizon
        )
        expected_reservation = mid - inventory * gamma * sigma**2 * (horizon - now)
        expected_spread = gamma * sigma**2 * (horizon - now) + (
            2.0 / gamma
        ) * math.log1p(gamma / kappa)

        self.assertAlmostEqual(quote.reservation_price, expected_reservation, places=14)
        self.assertAlmostEqual(quote.total_spread, expected_spread, places=14)
        self.assertAlmostEqual(
            quote.bid_price, expected_reservation - expected_spread / 2.0, places=14
        )
        self.assertAlmostEqual(
            quote.ask_price, expected_reservation + expected_spread / 2.0, places=14
        )

    def test_inventory_direction_and_terminal_limit(self) -> None:
        agent = AvellanedaStoikovAgent(0.1, 0.4, 2.0)
        flat = agent.quote(mid_price=100.0, inventory=0, time=1.0, horizon=5.0)
        long = agent.quote(mid_price=100.0, inventory=4, time=1.0, horizon=5.0)
        short = agent.quote(mid_price=100.0, inventory=-4, time=1.0, horizon=5.0)
        terminal = agent.quote(mid_price=100.0, inventory=9, time=5.0, horizon=5.0)

        self.assertEqual(flat.reservation_price, 100.0)
        self.assertLess(long.reservation_price, 100.0)
        self.assertGreater(short.reservation_price, 100.0)
        self.assertEqual(terminal.reservation_price, 100.0)
        self.assertAlmostEqual(
            terminal.total_spread, 20.0 * math.log1p(0.1 / 2.0), places=14
        )

    def test_spread_monotonicity_in_risk_volatility_and_liquidity(self) -> None:
        def spread(gamma: float, sigma: float, kappa: float) -> float:
            return AvellanedaStoikovAgent(gamma, sigma, kappa).quote(
                mid_price=100.0, inventory=0, time=0.0, horizon=10.0
            ).total_spread

        gamma_sweep = [
            spread(gamma, 0.5, 2.0) for gamma in (0.05, 0.1, 0.2, 0.4)
        ]
        sigma_sweep = [
            spread(0.2, sigma, 2.0) for sigma in (0.1, 0.3, 0.5, 0.8)
        ]
        kappa_sweep = [
            spread(0.2, 0.5, kappa) for kappa in (0.5, 1.0, 2.0, 5.0)
        ]

        self.assertTrue(
            all(left < right for left, right in zip(gamma_sweep, gamma_sweep[1:]))
        )
        self.assertTrue(
            all(left < right for left, right in zip(sigma_sweep, sigma_sweep[1:]))
        )
        self.assertTrue(
            all(left > right for left, right in zip(kappa_sweep, kappa_sweep[1:]))
        )

    def test_control_policies_are_structurally_distinct(self) -> None:
        fixed = FixedSpreadAgent(0.03).quote(
            mid_price=100.0, inventory=8, time=2.0, horizon=5.0
        )
        naive = LinearInventorySkewAgent(0.03, 0.002).quote(
            mid_price=100.0, inventory=8, time=2.0, horizon=5.0
        )
        self.assertEqual(fixed.reservation_price, 100.0)
        self.assertEqual(fixed.total_spread, 0.06)
        self.assertAlmostEqual(naive.reservation_price, 99.984)
        self.assertEqual(naive.total_spread, 0.06)

    def test_invalid_parameters_fail_loudly(self) -> None:
        for arguments in ((0.0, 1.0, 1.0), (1.0, -0.1, 1.0), (1.0, 1.0, 0.0)):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                AvellanedaStoikovAgent(*arguments)
        with self.assertRaises(ValueError):
            FixedSpreadAgent(0.0)
        with self.assertRaises(ValueError):
            LinearInventorySkewAgent(0.01, -0.1)


class CalibrationTests(unittest.TestCase):
    def test_realized_volatility_uses_elapsed_time_and_squared_mid_moves(self) -> None:
        events = (
            FlowEvent(0.5, "mid_move", 10_000, 10_002, side="buy"),
            FlowEvent(
                1.0,
                "limit",
                10_002,
                10_002,
                side="buy",
                price=Decimal("99"),
                price_ticks=9_900,
                qty=1,
            ),
            FlowEvent(1.5, "mid_move", 10_002, 9_999, side="sell"),
        )
        estimate = estimate_realized_volatility(
            events, tick_size=Decimal("0.01"), elapsed_seconds=2.0
        )
        expected_variance = ((0.02**2) + (0.03**2)) / 2.0
        self.assertAlmostEqual(estimate.realized_variance_per_second, expected_variance)
        self.assertAlmostEqual(estimate.sigma, math.sqrt(expected_variance))
        self.assertEqual(estimate.mid_move_count, 2)

    def test_poisson_offset_fit_recovers_exponential_curve(self) -> None:
        expected_a = 7.0
        expected_kappa = 35.0
        exposure = 200_000.0
        distances = (0.01, 0.02, 0.04, 0.06, 0.08)
        observations = tuple(
            IntensityObservation(
                distance,
                int(
                    round(
                        exposure * expected_a * math.exp(-expected_kappa * distance)
                    )
                ),
                exposure,
            )
            for distance in distances
        )
        fit = fit_exponential_intensity(observations)
        self.assertAlmostEqual(fit.A, expected_a, delta=0.001)
        self.assertAlmostEqual(fit.kappa, expected_kappa, delta=0.01)
        self.assertTrue(
            all(
                left > right
                for left, right in zip(
                    fit.predicted_rates, fit.predicted_rates[1:]
                )
            )
        )


class EngineIntegrationTests(unittest.TestCase):
    def test_seeded_run_is_deterministic_and_accounting_is_consistent(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=0.0,
            market_arrival_rate=10.0,
            cancel_rate=0.0,
            baseline_mid_move_rate=0.0,
            toxic_burst_prob=0.0,
            market_qty_min=1,
            market_qty_max=1,
            seed=99,
        )
        policy = FixedSpreadAgent(0.01)

        def one_run():
            return run_market_maker(
                lobsim.Engine(tick_size=config.tick_size, symbol="TEST"),
                policy,
                config,
                strategy="fixed",
                seed=771,
                duration_seconds=8.0,
                quote_interval_seconds=0.1,
                quote_quantity=1,
                markout_seconds=1.0,
            )

        first = one_run()
        second = one_run()
        self.assertEqual(first, second)
        self.assertGreater(first.fill_count, 0)
        self.assertEqual(
            first.filled_quantity,
            first.bid_filled_quantity + first.ask_filled_quantity,
        )
        self.assertEqual(first.max_abs_inventory >= abs(first.terminal_inventory), True)
        expected_pnl = (
            first.cash_ticks + first.terminal_inventory * first.final_mid_ticks
        ) * 0.01
        self.assertAlmostEqual(first.marked_pnl, expected_pnl, places=12)
        self.assertTrue(np.isfinite(first.rms_inventory))

    def test_common_seed_produces_common_reference_mid_path(self) -> None:
        config = FlowConfig(
            limit_arrival_rate=8.0,
            market_arrival_rate=4.0,
            cancel_rate=6.0,
            baseline_mid_move_rate=2.0,
            toxic_burst_prob=0.0,
            limit_qty_min=1,
            limit_qty_max=3,
            market_qty_min=1,
            market_qty_max=3,
        )
        policies = (
            FixedSpreadAgent(0.02),
            LinearInventorySkewAgent(0.02, 0.001),
        )
        runs = [
            run_market_maker(
                lobsim.Engine(tick_size=config.tick_size, symbol="COMMON"),
                policy,
                config,
                strategy=str(index),
                seed=12345,
                duration_seconds=5.0,
                quote_interval_seconds=0.5,
                quote_quantity=2,
            )
            for index, policy in enumerate(policies)
        ]
        self.assertEqual(runs[0].final_mid_ticks, runs[1].final_mid_ticks)
        self.assertEqual(runs[0].quote_updates, runs[1].quote_updates)


if __name__ == "__main__":
    unittest.main()
