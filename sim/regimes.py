"""One-factor-at-a-time market-making regime definitions."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal

from sim.order_flow import FlowConfig

RegimeDimension = Literal["fees", "latency", "volatility", "toxicity"]


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Execution-cost convention; positive rates are costs, negative rebates."""

    name: str
    maker_fee_rate: float = 0.0
    taker_fee_rate: float = 0.0
    charge_terminal_hedge: bool = True

    def __post_init__(self) -> None:
        for field_name in ("maker_fee_rate", "taker_fee_rate"):
            value = float(getattr(self, field_name))
            if not math.isfinite(value) or value <= -0.01 or value >= 0.01:
                raise ValueError(f"{field_name} must be finite and in (-0.01, 0.01)")
            object.__setattr__(self, field_name, value)
        if self.taker_fee_rate < 0:
            raise ValueError("taker_fee_rate must be non-negative")


ZERO_FEES = FeeSchedule("zero")


@dataclass(frozen=True, slots=True)
class RegimeCell:
    """One displayed cell and its reusable execution scenario key."""

    cell_id: str
    scenario_key: str
    dimension: RegimeDimension
    level: str
    label: str
    flow_config: FlowConfig
    quote_latency_seconds: float = 0.0
    fees: FeeSchedule = ZERO_FEES

    def __post_init__(self) -> None:
        latency = float(self.quote_latency_seconds)
        if not math.isfinite(latency) or latency < 0:
            raise ValueError("quote_latency_seconds must be finite and non-negative")
        object.__setattr__(self, "quote_latency_seconds", latency)


def baseline_flow_config() -> FlowConfig:
    """Phase 7 baseline around which every OFAT sweep changes one factor."""

    return FlowConfig(
        limit_arrival_rate=30.0,
        market_arrival_rate=8.0,
        cancel_rate=16.0,
        baseline_mid_move_rate=2.0,
        toxic_burst_prob=0.0,
        toxic_burst_size=8,
        price_offset_dist="exponential",
        price_offset_scale=3.0,
        limit_qty_min=1,
        limit_qty_max=3,
        market_qty_min=1,
        market_qty_max=5,
        seed=1,
    )


def one_factor_regime_grid() -> dict[RegimeDimension, tuple[RegimeCell, ...]]:
    """Return four ordered three-level sweeps with a shared baseline scenario."""

    baseline = baseline_flow_config()
    return {
        "fees": (
            RegimeCell(
                "fees_zero",
                "baseline",
                "fees",
                "zero",
                "Zero",
                baseline,
            ),
            RegimeCell(
                "fees_maker_rebate",
                "maker_rebate",
                "fees",
                "maker_rebate",
                "Maker rebate\n0.2 bps",
                baseline,
                fees=FeeSchedule("maker_rebate_0.2bps", maker_fee_rate=-0.00002),
            ),
            RegimeCell(
                "fees_taker_fee",
                "taker_fee",
                "fees",
                "taker_fee",
                "Taker fee\n5 bps",
                baseline,
                fees=FeeSchedule("taker_fee_5bps", taker_fee_rate=0.0005),
            ),
        ),
        "latency": (
            RegimeCell(
                "latency_0ms",
                "baseline",
                "latency",
                "0ms",
                "0 ms",
                baseline,
            ),
            RegimeCell(
                "latency_5ms",
                "latency_5ms",
                "latency",
                "5ms",
                "5 ms",
                baseline,
                quote_latency_seconds=0.005,
            ),
            RegimeCell(
                "latency_50ms",
                "latency_50ms",
                "latency",
                "50ms",
                "50 ms",
                baseline,
                quote_latency_seconds=0.05,
            ),
        ),
        "volatility": (
            RegimeCell(
                "volatility_low",
                "volatility_low",
                "volatility",
                "low",
                "Low",
                replace(baseline, baseline_mid_move_rate=0.5),
            ),
            RegimeCell(
                "volatility_medium",
                "baseline",
                "volatility",
                "medium",
                "Medium",
                baseline,
            ),
            RegimeCell(
                "volatility_high",
                "volatility_high",
                "volatility",
                "high",
                "High",
                replace(baseline, baseline_mid_move_rate=8.0),
            ),
        ),
        "toxicity": (
            RegimeCell(
                "toxicity_none",
                "baseline",
                "toxicity",
                "none",
                "None",
                baseline,
            ),
            RegimeCell(
                "toxicity_moderate",
                "toxicity_moderate",
                "toxicity",
                "moderate",
                "Moderate",
                replace(
                    baseline,
                    baseline_mid_move_rate=1.6,
                    toxic_burst_prob=0.05,
                ),
            ),
            RegimeCell(
                "toxicity_heavy",
                "toxicity_heavy",
                "toxicity",
                "heavy",
                "Heavy",
                replace(
                    baseline,
                    baseline_mid_move_rate=0.8,
                    toxic_burst_prob=0.15,
                ),
            ),
        ),
    }
