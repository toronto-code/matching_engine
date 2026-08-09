#!/usr/bin/env python3
"""Commit-gating full-pipeline smoke test over one simulated hour."""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

import lobsim
from sim.baseline_mm import AvellanedaStoikovAgent
from sim.evaluate import METRIC_FIELDS, run_regime_simulation
from sim.regimes import FeeSchedule, one_factor_regime_grid


class FullPipelineSmokeTest(unittest.TestCase):
    def test_one_simulated_hour_produces_finite_research_metrics(self) -> None:
        cell = one_factor_regime_grid()["volatility"][1]
        policy = AvellanedaStoikovAgent(
            risk_aversion=0.1,
            sigma=0.0141578403877302,
            kappa=179.4438204145867,
        )
        result = run_regime_simulation(
            lobsim.Engine(tick_size=cell.flow_config.tick_size, symbol="SMOKE"),
            policy,
            cell.flow_config,
            strategy="avellaneda_stoikov",
            seed=26_080_800,
            duration_seconds=3_600.0,
            quote_interval_seconds=0.5,
            quote_quantity=3,
            quote_latency_seconds=cell.quote_latency_seconds,
            fees=FeeSchedule("zero"),
            markout_seconds=1.0,
            pnl_sampling_seconds=1.0,
        )

        self.assertEqual(result.quote_decisions, 7_200)
        self.assertEqual(result.quote_arrivals, 7_200)
        self.assertGreater(result.filled_quantity, 0)
        self.assertGreater(result.markout_quantity, 0)
        self.assertGreater(result.inventory_variance, 0.0)
        self.assertGreater(result.final_mid_ticks, 0)
        for metric in METRIC_FIELDS:
            self.assertTrue(math.isfinite(float(getattr(result, metric))), metric)


if __name__ == "__main__":
    unittest.main()
