"""Classical market-making policies, calibration, and controlled simulation.

The Avellaneda--Stoikov policy below implements the finite-horizon,
first-order approximation from equations (29)--(30) of Avellaneda and
Stoikov (2008).  Formula evaluation is deliberately separate from tick
rounding and passive-order constraints imposed by the matching engine.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Protocol, Sequence

import numpy as np
import statsmodels.api as sm

from sim.order_flow import FlowConfig, FlowEvent, ResearchEngine, Side, SyntheticFlow


def _finite(value: float, name: str) -> float:
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError(f"{name} must be finite")
    return converted


def _positive(value: float, name: str) -> float:
    converted = _finite(value, name)
    if converted <= 0:
        raise ValueError(f"{name} must be positive")
    return converted


def _ticks_to_price(ticks: int, tick_size: Decimal) -> Decimal:
    """Multiply without depending on the active Decimal context precision."""

    sign, digits, exponent = tick_size.as_tuple()
    coefficient = int("".join(str(digit) for digit in digits))
    product = coefficient * ticks
    return Decimal((sign, tuple(int(digit) for digit in str(product)), exponent))


@dataclass(frozen=True, slots=True)
class Quote:
    """One continuous-price policy decision before exchange adaptation."""

    reservation_price: float
    total_spread: float
    bid_price: float
    ask_price: float


class MarketMakingPolicy(Protocol):
    """Interface shared by the classical policy and its two controls."""

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote: ...


@dataclass(frozen=True, slots=True)
class MarketState:
    """Causal state observed immediately before a quote decision."""

    inventory: int
    time_to_horizon: float
    short_term_volatility: float
    book_imbalance: float
    recent_fill_flow: float

    def __post_init__(self) -> None:
        if isinstance(self.inventory, bool) or not isinstance(self.inventory, int):
            raise TypeError("inventory must be an integer")
        remaining = _finite(self.time_to_horizon, "time_to_horizon")
        volatility = _finite(
            self.short_term_volatility, "short_term_volatility"
        )
        imbalance = _finite(self.book_imbalance, "book_imbalance")
        fill_flow = _finite(self.recent_fill_flow, "recent_fill_flow")
        if remaining < 0:
            raise ValueError("time_to_horizon must be non-negative")
        if volatility < 0:
            raise ValueError("short_term_volatility must be non-negative")
        if imbalance < -1 or imbalance > 1:
            raise ValueError("book_imbalance must be in [-1, 1]")
        object.__setattr__(self, "time_to_horizon", remaining)
        object.__setattr__(self, "short_term_volatility", volatility)
        object.__setattr__(self, "book_imbalance", imbalance)
        object.__setattr__(self, "recent_fill_flow", fill_flow)


class StateAwareMarketMakingPolicy(MarketMakingPolicy, Protocol):
    """Optional richer policy surface used by the learned correction agent."""

    def quote_with_state(
        self,
        *,
        mid_price: float,
        inventory: int,
        time: float,
        horizon: float,
        state: MarketState,
    ) -> Quote: ...

    def observe_reward(self, reward: float, *, terminal: bool) -> None: ...


def _validate_quote_inputs(
    *, mid_price: float, inventory: int, time: float, horizon: float
) -> tuple[float, float, float]:
    mid = _positive(mid_price, "mid_price")
    if isinstance(inventory, bool) or not isinstance(inventory, int):
        raise TypeError("inventory must be an integer")
    now = _finite(time, "time")
    terminal = _positive(horizon, "horizon")
    if now < 0 or now > terminal:
        raise ValueError("time must be in [0, horizon]")
    return mid, now, terminal


@dataclass(frozen=True, slots=True)
class AvellanedaStoikovAgent:
    """Finite-horizon A--S approximation with exponential fill intensity."""

    risk_aversion: float
    sigma: float
    kappa: float

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "risk_aversion", _positive(self.risk_aversion, "risk_aversion")
        )
        sigma = _finite(self.sigma, "sigma")
        if sigma < 0:
            raise ValueError("sigma must be non-negative")
        object.__setattr__(self, "sigma", sigma)
        object.__setattr__(self, "kappa", _positive(self.kappa, "kappa"))

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote:
        mid, now, terminal = _validate_quote_inputs(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
        )
        remaining = terminal - now
        variance_penalty = self.risk_aversion * self.sigma**2 * remaining
        reservation = mid - inventory * variance_penalty
        spread = variance_penalty + (2.0 / self.risk_aversion) * math.log1p(
            self.risk_aversion / self.kappa
        )
        return Quote(
            reservation,
            spread,
            reservation - spread / 2.0,
            reservation + spread / 2.0,
        )


@dataclass(frozen=True, slots=True)
class FixedSpreadAgent:
    """Static symmetric quotes with no inventory response."""

    half_spread: float

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "half_spread", _positive(self.half_spread, "half_spread")
        )

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote:
        mid, _, _ = _validate_quote_inputs(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
        )
        return Quote(
            mid,
            2.0 * self.half_spread,
            mid - self.half_spread,
            mid + self.half_spread,
        )


@dataclass(frozen=True, slots=True)
class LinearInventorySkewAgent:
    """Heuristic static spread with a constant linear inventory shift."""

    half_spread: float
    skew_per_unit: float

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "half_spread", _positive(self.half_spread, "half_spread")
        )
        object.__setattr__(
            self, "skew_per_unit", _positive(self.skew_per_unit, "skew_per_unit")
        )

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote:
        mid, _, _ = _validate_quote_inputs(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
        )
        center = mid - inventory * self.skew_per_unit
        return Quote(
            center,
            2.0 * self.half_spread,
            center - self.half_spread,
            center + self.half_spread,
        )


@dataclass(frozen=True, slots=True)
class VolatilityEstimate:
    """Realized diffusion estimate in price units per square-root second."""

    sigma: float
    realized_variance_per_second: float
    squared_price_change_sum: float
    elapsed_seconds: float
    mid_move_count: int


def estimate_realized_volatility(
    events: Sequence[FlowEvent],
    *,
    tick_size: Decimal | str | float,
    elapsed_seconds: float,
) -> VolatilityEstimate:
    """Estimate ``sigma`` as sqrt(sum(dS^2) / elapsed time)."""

    elapsed = _positive(elapsed_seconds, "elapsed_seconds")
    tick = _positive(float(Decimal(str(tick_size))), "tick_size")
    squared_changes = [
        ((event.mid_ticks_after - event.mid_ticks_before) * tick) ** 2
        for event in events
        if event.kind == "mid_move"
    ]
    squared_sum = math.fsum(squared_changes)
    variance_rate = squared_sum / elapsed
    return VolatilityEstimate(
        math.sqrt(variance_rate),
        variance_rate,
        squared_sum,
        elapsed,
        len(squared_changes),
    )


@dataclass(frozen=True, slots=True)
class IntensityObservation:
    """Observed fills and at-risk quote time for one distance."""

    distance: float
    fills: int
    exposure_seconds: float

    def __post_init__(self) -> None:
        distance = _finite(self.distance, "distance")
        if distance < 0:
            raise ValueError("distance must be non-negative")
        if isinstance(self.fills, bool) or not isinstance(self.fills, int):
            raise TypeError("fills must be an integer")
        if self.fills < 0:
            raise ValueError("fills must be non-negative")
        exposure = _positive(self.exposure_seconds, "exposure_seconds")
        object.__setattr__(self, "distance", distance)
        object.__setattr__(self, "exposure_seconds", exposure)

    @property
    def empirical_rate(self) -> float:
        return self.fills / self.exposure_seconds


@dataclass(frozen=True, slots=True)
class IntensityCalibration:
    """Poisson-GLM fit of lambda(delta) = A exp(-kappa delta)."""

    A: float
    kappa: float
    log_A_standard_error: float
    kappa_standard_error: float
    A_confidence_interval: tuple[float, float]
    kappa_confidence_interval: tuple[float, float]
    deviance: float
    residual_degrees_of_freedom: float
    predicted_rates: tuple[float, ...]


def fit_exponential_intensity(
    observations: Sequence[IntensityObservation],
) -> IntensityCalibration:
    """Fit an exposure-offset Poisson GLM to simulator fill counts."""

    if len(observations) < 3:
        raise ValueError("at least three intensity observations are required")
    distances = np.asarray([item.distance for item in observations], dtype=np.float64)
    if np.unique(distances).size < 3:
        raise ValueError("at least three distinct quote distances are required")
    fills = np.asarray([item.fills for item in observations], dtype=np.float64)
    if fills.sum() <= 0:
        raise ValueError("at least one observed fill is required")
    exposure = np.asarray(
        [item.exposure_seconds for item in observations], dtype=np.float64
    )
    design = sm.add_constant(distances, has_constant="add")
    fit = sm.GLM(
        fills,
        design,
        family=sm.families.Poisson(),
        offset=np.log(exposure),
    ).fit()
    log_a, slope = (float(value) for value in fit.params)
    if slope >= 0:
        raise RuntimeError("observed fill intensity did not decay with quote distance")
    intervals = np.asarray(fit.conf_int(alpha=0.05), dtype=np.float64)
    predicted = np.exp(log_a + slope * distances)
    return IntensityCalibration(
        A=math.exp(log_a),
        kappa=-slope,
        log_A_standard_error=float(fit.bse[0]),
        kappa_standard_error=float(fit.bse[1]),
        A_confidence_interval=(math.exp(intervals[0, 0]), math.exp(intervals[0, 1])),
        kappa_confidence_interval=(-intervals[1, 1], -intervals[1, 0]),
        deviance=float(fit.deviance),
        residual_degrees_of_freedom=float(fit.df_resid),
        predicted_rates=tuple(float(value) for value in predicted),
    )


@dataclass(frozen=True, slots=True)
class ProbeReplication:
    distance_ticks: int
    seed: int
    bid_fills: int
    ask_fills: int
    exposure_seconds_per_side: float


@dataclass(frozen=True, slots=True)
class FillCalibrationStudy:
    observations: tuple[IntensityObservation, ...]
    replications: tuple[ProbeReplication, ...]
    fit: IntensityCalibration


@dataclass(slots=True)
class _RestingOrder:
    side: Side
    remaining: int


def _decrement_resting(
    orders: dict[int, _RestingOrder], maker_id: int, quantity: int
) -> _RestingOrder | None:
    resting = orders.get(maker_id)
    if resting is None:
        return None
    resting.remaining -= quantity
    if resting.remaining < 0:
        raise RuntimeError("trade exceeded tracked maker quantity")
    if resting.remaining == 0:
        del orders[maker_id]
    return resting


def _external_event(
    engine: ResearchEngine,
    event: FlowEvent,
    external_orders: dict[int, _RestingOrder],
    on_trades: Callable[[Sequence[dict[str, object]]], None],
) -> None:
    """Apply one generated command while preserving external-order ownership."""

    if event.kind == "mid_move":
        return
    if event.kind == "cancel":
        if not external_orders:
            return
        selector = event.cancel_selector
        if selector is None:
            raise RuntimeError("cancel event is missing its selector")
        active_ids = sorted(external_orders)
        selected = active_ids[min(int(selector * len(active_ids)), len(active_ids) - 1)]
        if not engine.cancel(selected):
            raise RuntimeError("tracked external order could not be canceled")
        del external_orders[selected]
        return

    previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
    if event.kind == "limit":
        if event.side is None or event.price is None:
            raise RuntimeError("limit event is incomplete")
        order_id = engine.submit_limit(
            side=event.side, price=event.price, qty=event.qty
        )
        outcome = engine.events_since(seq=previous_sequence)[0]
        trades = engine.trades_since(seq=previous_sequence)
        on_trades(trades)
        residual = int(outcome["residual_qty"])
        if residual:
            external_orders[order_id] = _RestingOrder(event.side, residual)
        return
    if event.kind == "market":
        if event.side is None:
            raise RuntimeError("market event is missing its side")
        on_trades(engine.submit_market(side=event.side, qty=event.qty))
        return
    raise RuntimeError(f"unknown flow event kind: {event.kind}")


def _submit_passive_pair(
    engine: ResearchEngine,
    *,
    bid_ticks: int,
    ask_ticks: int,
    quantity: int,
    tick_size: Decimal,
) -> dict[int, _RestingOrder]:
    if bid_ticks <= 0 or bid_ticks >= ask_ticks:
        raise ValueError("passive quotes require 0 < bid_ticks < ask_ticks")
    orders: dict[int, _RestingOrder] = {}
    for side, ticks in (("buy", bid_ticks), ("sell", ask_ticks)):
        previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
        order_id = engine.submit_limit(
            side=side,
            price=_ticks_to_price(ticks, tick_size),
            qty=quantity,
        )
        outcome = engine.events_since(seq=previous_sequence)[0]
        if (
            int(outcome["executed_qty"]) != 0
            or int(outcome["residual_qty"]) != quantity
        ):
            raise RuntimeError("quote adapter submitted an aggressive order")
        orders[order_id] = _RestingOrder(side, quantity)
    return orders


def _run_probe_replication(
    engine: ResearchEngine,
    events: Sequence[FlowEvent],
    *,
    initial_mid_ticks: int,
    tick_size: Decimal,
    distance_ticks: int,
    warmup_seconds: float,
    measurement_seconds: float,
) -> tuple[int, int]:
    external: dict[int, _RestingOrder] = {}
    probes: dict[int, _RestingOrder] = {}
    fills = {"buy": 0, "sell": 0}
    activated = False
    current_mid_ticks = initial_mid_ticks

    def apply_trades(trades: Sequence[dict[str, object]]) -> None:
        for trade in trades:
            maker_id = int(trade["maker_order_id"])
            quantity = int(trade["qty"])
            if _decrement_resting(external, maker_id, quantity) is not None:
                continue
            probe = _decrement_resting(probes, maker_id, quantity)
            if probe is None:
                raise RuntimeError("trade maker is absent from all order trackers")
            if probe.remaining == 0:
                fills[probe.side] += 1

    def place_missing() -> None:
        nonlocal probes
        present_sides = {order.side for order in probes.values()}
        bid_ticks = current_mid_ticks - distance_ticks
        ask_ticks = current_mid_ticks + distance_ticks
        if bid_ticks <= 0:
            raise RuntimeError("probe bid is outside the positive price domain")
        for side, ticks in (("buy", bid_ticks), ("sell", ask_ticks)):
            if side in present_sides:
                continue
            submitted = _submit_passive_pair_single(
                engine,
                side=side,
                ticks=ticks,
                quantity=1,
                tick_size=tick_size,
            )
            probes.update(submitted)

    end_time = warmup_seconds + measurement_seconds
    for event in events:
        if event.timestamp > end_time:
            break
        if not activated and event.timestamp >= warmup_seconds:
            activated = True
            place_missing()
        _external_event(engine, event, external, apply_trades)
        if event.kind == "mid_move":
            current_mid_ticks = event.mid_ticks_after
        if activated:
            place_missing()
    if not activated:
        place_missing()
    return fills["buy"], fills["sell"]


def _submit_passive_pair_single(
    engine: ResearchEngine,
    *,
    side: Side,
    ticks: int,
    quantity: int,
    tick_size: Decimal,
) -> dict[int, _RestingOrder]:
    if ticks <= 0:
        raise ValueError("quote ticks must be positive")
    previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
    order_id = engine.submit_limit(
        side=side, price=_ticks_to_price(ticks, tick_size), qty=quantity
    )
    outcome = engine.events_since(seq=previous_sequence)[0]
    if int(outcome["executed_qty"]) != 0 or int(outcome["residual_qty"]) != quantity:
        raise RuntimeError("probe quote was not passive")
    return {order_id: _RestingOrder(side, quantity)}


def calibrate_fill_intensity(
    engine_factory: Callable[[], ResearchEngine],
    flow_config: FlowConfig,
    *,
    distance_ticks: Sequence[int],
    seeds: Sequence[int],
    warmup_seconds: float,
    measurement_seconds: float,
) -> FillCalibrationStudy:
    """Measure simulator fills at quote depths and fit ``A`` and ``kappa``.

    The calibration requires a fixed reference mid.  Each one-unit quote is
    replaced immediately after a full fill, so exposure is the same on both
    sides and observed fill counts estimate a per-live-quote Poisson rate.
    """

    warmup = _finite(warmup_seconds, "warmup_seconds")
    if warmup < 0:
        raise ValueError("warmup_seconds must be non-negative")
    measurement = _positive(measurement_seconds, "measurement_seconds")
    if flow_config.baseline_mid_move_rate != 0 or flow_config.toxic_burst_prob != 0:
        raise ValueError("fill calibration requires a fixed-mid, non-toxic flow")
    if not distance_ticks or not seeds:
        raise ValueError("distance_ticks and seeds must be non-empty")
    distances = tuple(int(value) for value in distance_ticks)
    if any(value <= 0 for value in distances) or len(set(distances)) != len(distances):
        raise ValueError("distance_ticks must contain unique positive integers")
    resolved_seeds = tuple(int(value) for value in seeds)
    tick_size = Decimal(str(flow_config.tick_size))
    initial_mid_ticks = int(Decimal(str(flow_config.initial_mid_price)) / tick_size)
    duration = warmup + measurement
    paths = {
        seed: tuple(SyntheticFlow(flow_config).generate(duration, seed=seed))
        for seed in resolved_seeds
    }
    replications: list[ProbeReplication] = []
    observations: list[IntensityObservation] = []
    for distance in distances:
        bid_total = 0
        ask_total = 0
        for seed in resolved_seeds:
            bid_fills, ask_fills = _run_probe_replication(
                engine_factory(),
                paths[seed],
                initial_mid_ticks=initial_mid_ticks,
                tick_size=tick_size,
                distance_ticks=distance,
                warmup_seconds=warmup,
                measurement_seconds=measurement,
            )
            bid_total += bid_fills
            ask_total += ask_fills
            replications.append(
                ProbeReplication(distance, seed, bid_fills, ask_fills, measurement)
            )
        observations.append(
            IntensityObservation(
                distance * float(tick_size),
                bid_total + ask_total,
                2.0 * measurement * len(resolved_seeds),
            )
        )
    observation_tuple = tuple(observations)
    return FillCalibrationStudy(
        observation_tuple,
        tuple(replications),
        fit_exponential_intensity(observation_tuple),
    )


@dataclass(frozen=True, slots=True)
class MarketMakerRun:
    strategy: str
    seed: int
    cash_ticks: int
    terminal_inventory: int
    marked_pnl: float
    filled_quantity: int
    fill_count: int
    bid_filled_quantity: int
    ask_filled_quantity: int
    rms_inventory: float
    max_abs_inventory: int
    mean_inventory_direction_markout: float
    quote_updates: int
    final_mid_ticks: int
    inventory_path: tuple[tuple[float, int], ...]


def _adapt_quote_to_book(
    engine: ResearchEngine,
    quote: Quote,
    *,
    tick_size: float,
) -> tuple[int, int]:
    """Round outward to ticks, then clamp to remain passive to the live book."""

    bid_ticks = max(1, math.floor(quote.bid_price / tick_size + 1e-12))
    ask_ticks = max(2, math.ceil(quote.ask_price / tick_size - 1e-12))
    snapshot = engine.book_snapshot(depth=1)
    if snapshot["asks"]:
        bid_ticks = min(bid_ticks, int(snapshot["asks"][0]["price_ticks"]) - 1)
    if snapshot["bids"]:
        ask_ticks = max(ask_ticks, int(snapshot["bids"][0]["price_ticks"]) + 1)
    bid_ticks = max(1, bid_ticks)
    ask_ticks = max(bid_ticks + 1, ask_ticks)
    return bid_ticks, ask_ticks


def run_market_maker(
    engine: ResearchEngine,
    policy: MarketMakingPolicy,
    flow_config: FlowConfig,
    *,
    strategy: str,
    seed: int,
    duration_seconds: float,
    quote_interval_seconds: float,
    quote_quantity: int,
    markout_seconds: float = 1.0,
) -> MarketMakerRun:
    """Run one policy against one immutable synthetic order-flow path."""

    duration = _positive(duration_seconds, "duration_seconds")
    quote_interval = _positive(quote_interval_seconds, "quote_interval_seconds")
    markout = _positive(markout_seconds, "markout_seconds")
    if isinstance(quote_quantity, bool) or not isinstance(quote_quantity, int):
        raise TypeError("quote_quantity must be an integer")
    if quote_quantity <= 0:
        raise ValueError("quote_quantity must be positive")
    if engine.resting_order_count != 0 or engine.events_since(seq=0):
        raise ValueError("run_market_maker requires an empty, reset engine")

    tick_decimal = Decimal(str(flow_config.tick_size))
    tick = float(tick_decimal)
    initial_mid_ticks = int(Decimal(str(flow_config.initial_mid_price)) / tick_decimal)
    events = tuple(SyntheticFlow(flow_config).generate(duration, seed=seed))
    mid_times = [0.0]
    mid_values = [initial_mid_ticks]
    for event in events:
        if event.kind == "mid_move":
            mid_times.append(event.timestamp)
            mid_values.append(event.mid_ticks_after)

    external: dict[int, _RestingOrder] = {}
    maker: dict[int, _RestingOrder] = {}
    current_mid_ticks = initial_mid_ticks
    cash_ticks = 0
    inventory = 0
    filled_quantity = 0
    fill_count = 0
    bid_filled_quantity = 0
    ask_filled_quantity = 0
    max_abs_inventory = 0
    inventory_square_integral = 0.0
    last_time = 0.0
    quote_updates = 0
    inventory_path: list[tuple[float, int]] = [(0.0, 0)]
    fills_for_markout: list[tuple[float, Side, int, int]] = []

    def advance(timestamp: float) -> None:
        nonlocal inventory_square_integral, last_time
        if timestamp < last_time:
            raise RuntimeError("simulation timestamps are not monotonic")
        inventory_square_integral += inventory * inventory * (timestamp - last_time)
        last_time = timestamp

    current_timestamp = 0.0

    def apply_trades(trades: Sequence[dict[str, object]]) -> None:
        nonlocal cash_ticks, inventory, filled_quantity, fill_count
        nonlocal bid_filled_quantity, ask_filled_quantity, max_abs_inventory
        for trade in trades:
            maker_id = int(trade["maker_order_id"])
            quantity = int(trade["qty"])
            if _decrement_resting(external, maker_id, quantity) is not None:
                continue
            own_order = maker.get(maker_id)
            if own_order is None:
                raise RuntimeError("trade maker is absent from all order trackers")
            own_side = own_order.side
            _decrement_resting(maker, maker_id, quantity)
            price_ticks = int(trade["price_ticks"])
            direction = 1 if own_side == "buy" else -1
            inventory += direction * quantity
            cash_ticks -= direction * price_ticks * quantity
            filled_quantity += quantity
            fill_count += 1
            if own_side == "buy":
                bid_filled_quantity += quantity
            else:
                ask_filled_quantity += quantity
            max_abs_inventory = max(max_abs_inventory, abs(inventory))
            inventory_path.append((current_timestamp, inventory))
            fills_for_markout.append(
                (current_timestamp, own_side, quantity, current_mid_ticks)
            )

    def refresh_quotes(timestamp: float) -> None:
        nonlocal maker, quote_updates
        for order_id in tuple(maker):
            if not engine.cancel(order_id):
                raise RuntimeError("tracked market-maker quote could not be canceled")
        maker.clear()
        decision = policy.quote(
            mid_price=current_mid_ticks * tick,
            inventory=inventory,
            time=timestamp,
            horizon=duration,
        )
        bid_ticks, ask_ticks = _adapt_quote_to_book(engine, decision, tick_size=tick)
        maker = _submit_passive_pair(
            engine,
            bid_ticks=bid_ticks,
            ask_ticks=ask_ticks,
            quantity=quote_quantity,
            tick_size=tick_decimal,
        )
        quote_updates += 1

    refresh_quotes(0.0)
    next_quote = quote_interval
    for event in events:
        while next_quote < duration and next_quote <= event.timestamp:
            advance(next_quote)
            current_timestamp = next_quote
            refresh_quotes(next_quote)
            next_quote += quote_interval
        advance(event.timestamp)
        current_timestamp = event.timestamp
        _external_event(engine, event, external, apply_trades)
        if event.kind == "mid_move":
            current_mid_ticks = event.mid_ticks_after
    while next_quote < duration:
        advance(next_quote)
        current_timestamp = next_quote
        refresh_quotes(next_quote)
        next_quote += quote_interval
    advance(duration)

    weighted_markout_ticks = 0.0
    markout_quantity = 0
    for timestamp, side, quantity, mid_at_fill in fills_for_markout:
        target = min(duration, timestamp + markout)
        index = bisect.bisect_right(mid_times, target) - 1
        future_mid = mid_values[index]
        direction = 1 if side == "buy" else -1
        weighted_markout_ticks += direction * (future_mid - mid_at_fill) * quantity
        markout_quantity += quantity
    mean_markout = (
        weighted_markout_ticks * tick / markout_quantity
        if markout_quantity
        else math.nan
    )
    final_mid_ticks = mid_values[-1]
    marked_pnl_ticks = cash_ticks + inventory * final_mid_ticks
    return MarketMakerRun(
        strategy=strategy,
        seed=seed,
        cash_ticks=cash_ticks,
        terminal_inventory=inventory,
        marked_pnl=marked_pnl_ticks * tick,
        filled_quantity=filled_quantity,
        fill_count=fill_count,
        bid_filled_quantity=bid_filled_quantity,
        ask_filled_quantity=ask_filled_quantity,
        rms_inventory=math.sqrt(inventory_square_integral / duration),
        max_abs_inventory=max_abs_inventory,
        mean_inventory_direction_markout=mean_markout,
        quote_updates=quote_updates,
        final_mid_ticks=final_mid_ticks,
        inventory_path=tuple(inventory_path),
    )
