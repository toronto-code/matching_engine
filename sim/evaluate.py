"""Latency-aware market-making evaluation and paired statistical inference."""

from __future__ import annotations

import bisect
import heapq
import math
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

import numpy as np
from scipy import stats

from sim.baseline_mm import MarketMakingPolicy, MarketState, Quote
from sim.order_flow import FlowConfig, FlowEvent, ResearchEngine, Side, SyntheticFlow
from sim.regimes import FeeSchedule

METRIC_FIELDS = (
    "net_pnl",
    "reward_to_variance_ratio",
    "max_drawdown",
    "inventory_variance",
    "fill_rate",
    "signed_markout",
)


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
    sign, digits, exponent = tick_size.as_tuple()
    coefficient = int("".join(str(digit) for digit in digits))
    product = coefficient * ticks
    return Decimal((sign, tuple(int(digit) for digit in str(product)), exponent))


@dataclass(slots=True)
class _RestingOrder:
    side: Side
    remaining: int


@dataclass(order=True, frozen=True, slots=True)
class _PendingQuote:
    arrival_time: float
    sequence: int
    bid_ticks: int
    ask_ticks: int


@dataclass(frozen=True, slots=True)
class EvaluationRun:
    """All predeclared per-run metrics plus auditable accounting fields."""

    strategy: str
    seed: int
    gross_marked_pnl: float
    net_pnl: float
    reward_to_variance_ratio: float
    pnl_increment_variance: float
    max_drawdown: float
    inventory_variance: float
    mean_inventory: float
    fill_rate: float
    signed_markout: float
    adverse_selection_cost: float
    filled_quantity: int
    markout_quantity: int
    maker_filled_quantity: int
    taker_filled_quantity: int
    maker_fees: float
    taker_fees: float
    terminal_hedge_fee: float
    terminal_inventory: int
    quote_decisions: int
    quote_arrivals: int
    final_mid_ticks: int
    inventory_penalty_cost: float
    learning_reward: float


@dataclass(frozen=True, slots=True)
class MetricSummary:
    mean: float
    median: float
    standard_deviation: float
    bootstrap_95pct_mean: tuple[float, float]


@dataclass(frozen=True, slots=True)
class PairedComparison:
    mean_difference: float
    median_difference: float
    bootstrap_95pct_mean_difference: tuple[float, float]
    wilcoxon_statistic: float
    wilcoxon_pvalue_two_sided: float


def calculate_signed_markout(
    fills: Sequence[tuple[float, Side, int, int]],
    mid_times: Sequence[float],
    mid_values: Sequence[int],
    *,
    tick_size: float,
    horizon_seconds: float,
    markout_seconds: float,
) -> tuple[float, int]:
    """Return quantity-weighted signed markout and the included quantity."""

    tick = _positive(tick_size, "tick_size")
    horizon = _positive(horizon_seconds, "horizon_seconds")
    markout = _positive(markout_seconds, "markout_seconds")
    if len(mid_times) != len(mid_values) or not mid_times:
        raise ValueError("mid_times and mid_values must have equal non-zero length")
    if any(right < left for left, right in zip(mid_times, mid_times[1:])):
        raise ValueError("mid_times must be monotonic")

    weighted_markout = 0.0
    included_quantity = 0
    for timestamp, side, quantity, price_ticks in fills:
        if side not in ("buy", "sell"):
            raise ValueError("fill side must be 'buy' or 'sell'")
        if quantity <= 0:
            raise ValueError("fill quantity must be positive")
        target = timestamp + markout
        if target > horizon:
            continue
        index = bisect.bisect_right(mid_times, target) - 1
        if index < 0:
            raise ValueError(
                "mid path must start no later than the first markout target"
            )
        direction = 1 if side == "buy" else -1
        weighted_markout += (
            direction * (mid_values[index] - price_ticks) * tick * quantity
        )
        included_quantity += quantity

    signed_markout = (
        weighted_markout / included_quantity if included_quantity else math.nan
    )
    return signed_markout, included_quantity


def _decrement(
    orders: dict[int, _RestingOrder], maker_id: int, quantity: int
) -> _RestingOrder | None:
    resting = orders.get(maker_id)
    if resting is None:
        return None
    resting.remaining -= quantity
    if resting.remaining < 0:
        raise RuntimeError("trade exceeded tracked maker remainder")
    if resting.remaining == 0:
        del orders[maker_id]
    return resting


def _decision_ticks(
    engine: ResearchEngine, quote: Quote, *, tick_size: float
) -> tuple[int, int]:
    """Make the decision passive now; latency may make it stale on arrival."""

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


def run_regime_simulation(
    engine: ResearchEngine,
    policy: MarketMakingPolicy,
    flow_config: FlowConfig,
    *,
    strategy: str,
    seed: int,
    duration_seconds: float,
    quote_interval_seconds: float,
    quote_quantity: int,
    quote_latency_seconds: float,
    fees: FeeSchedule,
    markout_seconds: float = 1.0,
    pnl_sampling_seconds: float = 1.0,
    observation_lookback_seconds: float = 5.0,
    inventory_penalty_rate: float = 0.0,
) -> EvaluationRun:
    """Run one delayed cancel/replace strategy against one generated flow path.

    A decision is passive when formed.  Until its delayed arrival, the prior
    quote remains live.  The delayed replacement is submitted at its original
    price and may therefore execute as a taker if the book moved through it.
    """

    duration = _positive(duration_seconds, "duration_seconds")
    quote_interval = _positive(quote_interval_seconds, "quote_interval_seconds")
    latency = _finite(quote_latency_seconds, "quote_latency_seconds")
    markout = _positive(markout_seconds, "markout_seconds")
    sampling = _positive(pnl_sampling_seconds, "pnl_sampling_seconds")
    observation_lookback = _positive(
        observation_lookback_seconds, "observation_lookback_seconds"
    )
    penalty_rate = _finite(inventory_penalty_rate, "inventory_penalty_rate")
    if penalty_rate < 0:
        raise ValueError("inventory_penalty_rate must be non-negative")
    if latency < 0 or latency >= quote_interval:
        raise ValueError("quote latency must be in [0, quote_interval_seconds)")
    if isinstance(quote_quantity, bool) or not isinstance(quote_quantity, int):
        raise TypeError("quote_quantity must be an integer")
    if quote_quantity <= 0:
        raise ValueError("quote_quantity must be positive")
    if engine.resting_order_count != 0 or engine.events_since(seq=0):
        raise ValueError("run_regime_simulation requires an empty engine")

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
    own_resting: dict[int, _RestingOrder] = {}
    pending: list[_PendingQuote] = []
    event_index = 0
    decision_index = 0
    next_decision = 0.0
    decision_sequence = 0
    current_time = 0.0
    current_mid_ticks = initial_mid_ticks
    cash_ticks = 0
    inventory = 0
    inventory_integral = 0.0
    inventory_square_integral = 0.0
    maker_filled_quantity = 0
    taker_filled_quantity = 0
    maker_fees = 0.0
    taker_fees = 0.0
    quote_decisions = 0
    quote_arrivals = 0
    fills: list[tuple[float, Side, int, int]] = []
    recent_mid_moves: deque[tuple[float, float]] = deque()
    recent_signed_fills: deque[tuple[float, int]] = deque()
    equity_times = [0.0]
    equity_values = [0.0]
    reward_started = False
    reward_equity = 0.0
    reward_inventory_square_integral = 0.0

    def advance(timestamp: float) -> None:
        nonlocal current_time, inventory_integral, inventory_square_integral
        if timestamp < current_time:
            raise RuntimeError("simulation timestamps are not monotonic")
        elapsed = timestamp - current_time
        inventory_integral += inventory * elapsed
        inventory_square_integral += inventory * inventory * elapsed
        current_time = timestamp

    def current_equity() -> float:
        return (
            cash_ticks * tick
            + inventory * current_mid_ticks * tick
            - maker_fees
            - taker_fees
        )

    def record_equity() -> None:
        equity_times.append(current_time)
        equity_values.append(current_equity())

    def account_fill(
        *, side: Side, quantity: int, price_ticks: int, liquidity: str
    ) -> None:
        nonlocal cash_ticks, inventory, maker_filled_quantity
        nonlocal taker_filled_quantity, maker_fees, taker_fees
        direction = 1 if side == "buy" else -1
        inventory += direction * quantity
        cash_ticks -= direction * price_ticks * quantity
        notional = price_ticks * tick * quantity
        if liquidity == "maker":
            maker_filled_quantity += quantity
            maker_fees += notional * fees.maker_fee_rate
        elif liquidity == "taker":
            taker_filled_quantity += quantity
            taker_fees += notional * fees.taker_fee_rate
        else:
            raise RuntimeError(f"unknown liquidity role: {liquidity}")
        fills.append((current_time, side, quantity, price_ticks))
        recent_signed_fills.append((current_time, direction * quantity))

    def apply_external_trades(trades: Sequence[dict[str, object]]) -> None:
        for trade in trades:
            maker_id = int(trade["maker_order_id"])
            quantity = int(trade["qty"])
            if _decrement(external, maker_id, quantity) is not None:
                continue
            own = own_resting.get(maker_id)
            if own is None:
                raise RuntimeError("trade maker is absent from all trackers")
            side = own.side
            _decrement(own_resting, maker_id, quantity)
            account_fill(
                side=side,
                quantity=quantity,
                price_ticks=int(trade["price_ticks"]),
                liquidity="maker",
            )

    def apply_external_event(event: FlowEvent) -> None:
        nonlocal current_mid_ticks
        if event.kind == "mid_move":
            price_change = (
                event.mid_ticks_after - event.mid_ticks_before
            ) * tick
            recent_mid_moves.append((event.timestamp, price_change**2))
            current_mid_ticks = event.mid_ticks_after
            return
        if event.kind == "cancel":
            if not external:
                return
            selector = event.cancel_selector
            if selector is None:
                raise RuntimeError("cancel event is missing its selector")
            active_ids = sorted(external)
            selected = active_ids[
                min(int(selector * len(active_ids)), len(active_ids) - 1)
            ]
            if not engine.cancel(selected):
                raise RuntimeError("tracked external order could not be canceled")
            del external[selected]
            return
        previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
        if event.kind == "limit":
            if event.side is None or event.price is None:
                raise RuntimeError("limit event is incomplete")
            order_id = engine.submit_limit(
                side=event.side, price=event.price, qty=event.qty
            )
            outcome = engine.events_since(seq=previous_sequence)[0]
            apply_external_trades(engine.trades_since(seq=previous_sequence))
            residual = int(outcome["residual_qty"])
            if residual:
                external[order_id] = _RestingOrder(event.side, residual)
            return
        if event.kind == "market":
            if event.side is None:
                raise RuntimeError("market event is missing its side")
            apply_external_trades(
                engine.submit_market(side=event.side, qty=event.qty)
            )
            return
        raise RuntimeError(f"unknown flow event kind: {event.kind}")

    def market_state(timestamp: float) -> MarketState:
        cutoff = timestamp - observation_lookback
        while recent_mid_moves and recent_mid_moves[0][0] < cutoff:
            recent_mid_moves.popleft()
        while recent_signed_fills and recent_signed_fills[0][0] < cutoff:
            recent_signed_fills.popleft()

        elapsed = min(timestamp, observation_lookback)
        realized_volatility = (
            math.sqrt(
                math.fsum(value for _, value in recent_mid_moves) / elapsed
            )
            if elapsed > 0
            else 0.0
        )
        recent_flow = (
            math.fsum(value for _, value in recent_signed_fills) / elapsed
            if elapsed > 0
            else 0.0
        )
        snapshot = engine.book_snapshot(depth=1)
        bid_quantity = (
            int(snapshot["bids"][0]["total_qty"]) if snapshot["bids"] else 0
        )
        ask_quantity = (
            int(snapshot["asks"][0]["total_qty"]) if snapshot["asks"] else 0
        )
        displayed_quantity = bid_quantity + ask_quantity
        imbalance = (
            (bid_quantity - ask_quantity) / displayed_quantity
            if displayed_quantity
            else 0.0
        )
        return MarketState(
            inventory=inventory,
            time_to_horizon=duration - timestamp,
            short_term_volatility=realized_volatility,
            book_imbalance=imbalance,
            recent_fill_flow=recent_flow,
        )

    def emit_reward(*, terminal_equity: float, terminal: bool) -> None:
        if not reward_started:
            return
        callback = getattr(policy, "observe_reward", None)
        if callback is None:
            return
        inventory_cost = penalty_rate * (
            inventory_square_integral - reward_inventory_square_integral
        )
        callback(
            terminal_equity - reward_equity - inventory_cost,
            terminal=terminal,
        )

    def form_quote_decision(timestamp: float) -> None:
        nonlocal decision_sequence, quote_decisions, reward_started
        nonlocal reward_equity, reward_inventory_square_integral
        emit_reward(terminal_equity=current_equity(), terminal=False)
        state = market_state(timestamp)
        quote_with_state = getattr(policy, "quote_with_state", None)
        if quote_with_state is None:
            decision = policy.quote(
                mid_price=current_mid_ticks * tick,
                inventory=inventory,
                time=timestamp,
                horizon=duration,
            )
        else:
            decision = quote_with_state(
                mid_price=current_mid_ticks * tick,
                inventory=inventory,
                time=timestamp,
                horizon=duration,
                state=state,
            )
        bid_ticks, ask_ticks = _decision_ticks(engine, decision, tick_size=tick)
        decision_sequence += 1
        heapq.heappush(
            pending,
            _PendingQuote(
                timestamp + latency,
                decision_sequence,
                bid_ticks,
                ask_ticks,
            ),
        )
        quote_decisions += 1
        reward_started = True
        reward_equity = current_equity()
        reward_inventory_square_integral = inventory_square_integral

    def arrive_quote(pending_quote: _PendingQuote) -> None:
        nonlocal quote_arrivals
        for order_id in tuple(own_resting):
            if not engine.cancel(order_id):
                raise RuntimeError("tracked delayed quote could not be canceled")
        own_resting.clear()

        for side, price_ticks in (
            ("buy", pending_quote.bid_ticks),
            ("sell", pending_quote.ask_ticks),
        ):
            previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
            order_id = engine.submit_limit(
                side=side,
                price=_ticks_to_price(price_ticks, tick_decimal),
                qty=quote_quantity,
            )
            outcome = engine.events_since(seq=previous_sequence)[0]
            trades = engine.trades_since(seq=previous_sequence)
            for trade in trades:
                maker_id = int(trade["maker_order_id"])
                quantity = int(trade["qty"])
                if _decrement(external, maker_id, quantity) is None:
                    raise RuntimeError("stale taker quote hit a non-external maker")
                account_fill(
                    side=side,
                    quantity=quantity,
                    price_ticks=int(trade["price_ticks"]),
                    liquidity="taker",
                )
            residual = int(outcome["residual_qty"])
            if residual:
                own_resting[order_id] = _RestingOrder(side, residual)
        quote_arrivals += 1

    while True:
        next_event_time = (
            events[event_index].timestamp if event_index < len(events) else math.inf
        )
        next_arrival_time = pending[0].arrival_time if pending else math.inf
        decision_time = (
            next_decision if next_decision < duration - 1e-12 else math.inf
        )
        timestamp = min(next_event_time, next_arrival_time, decision_time, duration)
        advance(timestamp)

        if decision_time == timestamp:
            form_quote_decision(timestamp)
            decision_index += 1
            next_decision = decision_index * quote_interval
        while pending and pending[0].arrival_time == timestamp:
            arrive_quote(heapq.heappop(pending))
        while event_index < len(events) and events[event_index].timestamp == timestamp:
            apply_external_event(events[event_index])
            event_index += 1
        record_equity()
        if timestamp == duration:
            break

    mean_inventory = inventory_integral / duration
    inventory_variance = max(
        0.0, inventory_square_integral / duration - mean_inventory**2
    )
    final_mid_ticks = current_mid_ticks
    gross_marked_pnl = cash_ticks * tick + inventory * final_mid_ticks * tick
    terminal_hedge_fee = (
        abs(inventory) * final_mid_ticks * tick * fees.taker_fee_rate
        if fees.charge_terminal_hedge
        else 0.0
    )
    net_pnl = (
        gross_marked_pnl - maker_fees - taker_fees - terminal_hedge_fee
    )
    inventory_penalty_cost = penalty_rate * inventory_square_integral
    learning_reward = net_pnl - inventory_penalty_cost
    emit_reward(terminal_equity=net_pnl, terminal=True)

    equity_values[-1] = net_pnl
    equity_array = np.asarray(equity_values, dtype=np.float64)
    running_peak = np.maximum.accumulate(equity_array)
    max_drawdown = float(np.max(running_peak - equity_array))

    sample_times = list(np.arange(0.0, duration, sampling, dtype=np.float64))
    if not sample_times or sample_times[-1] != duration:
        sample_times.append(duration)
    sampled_equity = []
    for timestamp in sample_times:
        index = bisect.bisect_right(equity_times, timestamp) - 1
        sampled_equity.append(equity_values[index])
    sampled_equity[-1] = net_pnl
    increments = np.diff(np.asarray(sampled_equity, dtype=np.float64))
    increment_variance = (
        float(np.var(increments, ddof=1)) if increments.size > 1 else 0.0
    )
    reward_to_variance = (
        float(np.mean(increments) / increment_variance)
        if increment_variance > 0
        else 0.0
    )

    signed_markout, markout_quantity = calculate_signed_markout(
        fills,
        mid_times,
        mid_values,
        tick_size=tick,
        horizon_seconds=duration,
        markout_seconds=markout,
    )
    filled_quantity = maker_filled_quantity + taker_filled_quantity
    return EvaluationRun(
        strategy=strategy,
        seed=seed,
        gross_marked_pnl=gross_marked_pnl,
        net_pnl=net_pnl,
        reward_to_variance_ratio=reward_to_variance,
        pnl_increment_variance=increment_variance,
        max_drawdown=max_drawdown,
        inventory_variance=inventory_variance,
        mean_inventory=mean_inventory,
        fill_rate=filled_quantity / duration,
        signed_markout=signed_markout,
        adverse_selection_cost=-signed_markout,
        filled_quantity=filled_quantity,
        markout_quantity=markout_quantity,
        maker_filled_quantity=maker_filled_quantity,
        taker_filled_quantity=taker_filled_quantity,
        maker_fees=maker_fees,
        taker_fees=taker_fees,
        terminal_hedge_fee=terminal_hedge_fee,
        terminal_inventory=inventory,
        quote_decisions=quote_decisions,
        quote_arrivals=quote_arrivals,
        final_mid_ticks=final_mid_ticks,
        inventory_penalty_cost=inventory_penalty_cost,
        learning_reward=learning_reward,
    )


def bootstrap_mean_interval(
    values: Sequence[float], *, samples: int, seed: int
) -> tuple[float, float]:
    """Percentile bootstrap interval for a population mean."""

    array = np.asarray(values, dtype=np.float64)
    if array.ndim != 1 or array.size < 2 or not np.isfinite(array).all():
        raise ValueError("values must contain at least two finite observations")
    if isinstance(samples, bool) or not isinstance(samples, int) or samples < 1_000:
        raise ValueError("samples must be an integer of at least 1000")
    rng = np.random.default_rng(seed)
    indices = rng.integers(0, array.size, size=(samples, array.size))
    means = array[indices].mean(axis=1)
    lower, upper = np.quantile(means, (0.025, 0.975))
    return float(lower), float(upper)


def summarize_metric(
    values: Sequence[float], *, bootstrap_samples: int, bootstrap_seed: int
) -> MetricSummary:
    array = np.asarray(values, dtype=np.float64)
    return MetricSummary(
        mean=float(array.mean()),
        median=float(np.median(array)),
        standard_deviation=float(array.std(ddof=1)),
        bootstrap_95pct_mean=bootstrap_mean_interval(
            array, samples=bootstrap_samples, seed=bootstrap_seed
        ),
    )


def compare_paired(
    treatment: Sequence[float],
    control: Sequence[float],
    *,
    bootstrap_samples: int,
    bootstrap_seed: int,
) -> PairedComparison:
    """Compare matched seeds with a paired bootstrap and signed-rank test."""

    treatment_array = np.asarray(treatment, dtype=np.float64)
    control_array = np.asarray(control, dtype=np.float64)
    if treatment_array.shape != control_array.shape or treatment_array.ndim != 1:
        raise ValueError("paired samples must be one-dimensional and equal length")
    differences = treatment_array - control_array
    if not np.isfinite(differences).all() or differences.size < 2:
        raise ValueError("paired differences must contain at least two finite values")
    if np.all(differences == 0):
        statistic, pvalue = 0.0, 1.0
    else:
        test = stats.wilcoxon(
            treatment_array,
            control_array,
            alternative="two-sided",
            zero_method="wilcox",
            method="auto",
        )
        statistic, pvalue = float(test.statistic), float(test.pvalue)
    return PairedComparison(
        mean_difference=float(differences.mean()),
        median_difference=float(np.median(differences)),
        bootstrap_95pct_mean_difference=bootstrap_mean_interval(
            differences, samples=bootstrap_samples, seed=bootstrap_seed
        ),
        wilcoxon_statistic=statistic,
        wilcoxon_pvalue_two_sided=pvalue,
    )


def holm_adjust(pvalues: Sequence[float]) -> tuple[float, ...]:
    """Holm family-wise correction with monotonic adjusted p-values."""

    values = np.asarray(pvalues, dtype=np.float64)
    if values.ndim != 1 or values.size == 0 or np.any((values < 0) | (values > 1)):
        raise ValueError("pvalues must be a non-empty one-dimensional sample in [0, 1]")
    order = np.argsort(values)
    adjusted = np.empty(values.size, dtype=np.float64)
    running = 0.0
    for rank, index in enumerate(order):
        candidate = min(1.0, (values.size - rank) * values[index])
        running = max(running, candidate)
        adjusted[index] = running
    return tuple(float(value) for value in adjusted)
