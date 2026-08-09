"""Deterministic synthetic order flow for matching-engine research.

The three command streams use independent Poisson clocks. Toxic flow is an
explicit deviation from the baseline process: selected market arrivals start a
short same-direction burst whose final child is followed by a same-direction
move in the exogenous reference mid.
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterator, Literal, Protocol, Sequence

import numpy as np

Side = Literal["buy", "sell"]
EventKind = Literal["limit", "market", "cancel", "mid_move"]
OffsetDistribution = Literal["exponential", "geometric"]

_MAX_SIGNED_TICKS = 2**63 - 1
_MAX_QUANTITY = 2**64 - 1


def _decimal(value: Decimal | str | float | int, name: str) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a decimal number, not bool")
    try:
        result = Decimal(str(value))
    except Exception as exc:
        raise ValueError(f"{name} must be a decimal number") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def _price_ticks(price: Decimal, tick_size: Decimal, name: str) -> int:
    price_numerator, price_denominator = price.as_integer_ratio()
    tick_numerator, tick_denominator = tick_size.as_integer_ratio()
    quotient, remainder = divmod(
        price_numerator * tick_denominator,
        price_denominator * tick_numerator,
    )
    if remainder:
        raise ValueError(f"{name} must be an exact multiple of tick_size")
    ticks = int(quotient)
    if ticks <= 0 or ticks > _MAX_SIGNED_TICKS:
        raise ValueError(f"{name} is outside the positive signed-64-bit tick range")
    return ticks


def _ticks_to_price(ticks: int, tick_size: Decimal) -> Decimal:
    """Multiply ticks by a finite Decimal without using context precision."""

    sign, digits, exponent = tick_size.as_tuple()
    coefficient = int("".join(str(digit) for digit in digits))
    product = coefficient * ticks
    product_digits = tuple(int(digit) for digit in str(product))
    return Decimal((sign, product_digits, exponent))


def _validate_rate(value: float, name: str) -> None:
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and non-negative")


def _validate_integer(value: int, name: str, lower: int, upper: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    if value < lower or value > upper:
        raise ValueError(f"{name} must be in [{lower}, {upper}]")


@dataclass(frozen=True, slots=True)
class FlowConfig:
    """Parameters for one synthetic single-symbol order-flow process."""

    limit_arrival_rate: float = 50.0
    market_arrival_rate: float = 5.0
    cancel_rate: float = 40.0
    price_offset_dist: OffsetDistribution = "exponential"
    price_offset_scale: float = 3.0
    toxic_burst_prob: float = 0.02
    toxic_burst_size: int = 20
    seed: int = 123
    tick_size: Decimal | str | float = Decimal("0.01")
    initial_mid_price: Decimal | str | float = Decimal("100.00")
    baseline_mid_move_rate: float = 1.0
    baseline_mid_move_ticks: int = 1
    toxic_mid_move_ticks: int = 1
    toxic_burst_spacing_seconds: float = 0.0001
    limit_qty_min: int = 10
    limit_qty_max: int = 50
    market_qty_min: int = 5
    market_qty_max: int = 20

    def __post_init__(self) -> None:
        for name in (
            "limit_arrival_rate",
            "market_arrival_rate",
            "cancel_rate",
            "baseline_mid_move_rate",
        ):
            _validate_rate(float(getattr(self, name)), name)
        if (
            self.limit_arrival_rate
            + self.market_arrival_rate
            + self.cancel_rate
            <= 0
        ):
            raise ValueError("at least one order-command arrival rate must be positive")
        if self.price_offset_dist not in ("exponential", "geometric"):
            raise ValueError("price_offset_dist must be 'exponential' or 'geometric'")
        if not math.isfinite(self.price_offset_scale) or self.price_offset_scale <= 0:
            raise ValueError("price_offset_scale must be finite and positive")
        if self.price_offset_dist == "geometric" and self.price_offset_scale < 1:
            raise ValueError("geometric price_offset_scale must be at least one")
        if not math.isfinite(self.toxic_burst_prob) or not (
            0 <= self.toxic_burst_prob <= 1
        ):
            raise ValueError("toxic_burst_prob must be in [0, 1]")
        if (
            not math.isfinite(self.toxic_burst_spacing_seconds)
            or self.toxic_burst_spacing_seconds <= 0
        ):
            raise ValueError("toxic_burst_spacing_seconds must be finite and positive")

        _validate_integer(self.toxic_burst_size, "toxic_burst_size", 1, 1_000_000)
        _validate_integer(
            self.baseline_mid_move_ticks,
            "baseline_mid_move_ticks",
            1,
            _MAX_SIGNED_TICKS,
        )
        _validate_integer(
            self.toxic_mid_move_ticks,
            "toxic_mid_move_ticks",
            1,
            _MAX_SIGNED_TICKS,
        )
        _validate_integer(self.limit_qty_min, "limit_qty_min", 1, _MAX_QUANTITY)
        _validate_integer(self.limit_qty_max, "limit_qty_max", 1, _MAX_QUANTITY)
        _validate_integer(self.market_qty_min, "market_qty_min", 1, _MAX_QUANTITY)
        _validate_integer(self.market_qty_max, "market_qty_max", 1, _MAX_QUANTITY)
        if self.limit_qty_min > self.limit_qty_max:
            raise ValueError("limit_qty_min must not exceed limit_qty_max")
        if self.market_qty_min > self.market_qty_max:
            raise ValueError("market_qty_min must not exceed market_qty_max")
        if self.limit_qty_max > np.iinfo(np.int64).max:
            raise ValueError("limit_qty_max exceeds the generator's signed-64-bit range")
        if self.market_qty_max > np.iinfo(np.int64).max:
            raise ValueError("market_qty_max exceeds the generator's signed-64-bit range")
        _validate_integer(self.seed, "seed", 0, _MAX_QUANTITY)

        tick_size = _decimal(self.tick_size, "tick_size")
        if tick_size <= 0:
            raise ValueError("tick_size must be positive")
        initial_mid_price = _decimal(self.initial_mid_price, "initial_mid_price")
        _price_ticks(initial_mid_price, tick_size, "initial_mid_price")
        object.__setattr__(self, "tick_size", tick_size)
        object.__setattr__(self, "initial_mid_price", initial_mid_price)


@dataclass(frozen=True, slots=True)
class FlowEvent:
    """One generated command or exogenous reference-mid move."""

    timestamp: float
    kind: EventKind
    mid_ticks_before: int
    mid_ticks_after: int
    side: Side | None = None
    price: Decimal | None = None
    price_ticks: int | None = None
    qty: int = 0
    toxic: bool = False
    burst_id: int | None = None
    burst_index: int | None = None
    cancel_selector: float | None = None


@dataclass(frozen=True, slots=True)
class AppliedFlowEvent:
    """A generated event plus its observed engine outcome."""

    event: FlowEvent
    order_id: int | None
    accepted: bool
    executed_qty: int
    residual_qty: int
    trades: tuple[dict[str, object], ...]
    engine_sequence: int | None


@dataclass(frozen=True, slots=True)
class BookObservation:
    """Compact level-quantity snapshot used for shape diagnostics."""

    timestamp: float
    mid_ticks: int
    bids: tuple[tuple[int, int], ...]
    asks: tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class FlowRun:
    """Record of one flow path applied to an empty engine."""

    records: tuple[AppliedFlowEvent, ...]
    observations: tuple[BookObservation, ...]
    final_snapshot: dict[str, object]
    final_state_hash: int
    final_mid_ticks: int
    active_order_count: int
    successful_cancels: int


class ResearchEngine(Protocol):
    """Structural type required by :meth:`SyntheticFlow.run`."""

    @property
    def state_hash(self) -> int: ...

    @property
    def resting_order_count(self) -> int: ...

    def submit_limit(self, *, side: Side, price: Decimal, qty: int) -> int: ...

    def submit_market(self, *, side: Side, qty: int) -> list[dict[str, object]]: ...

    def cancel(self, order_id: int) -> bool: ...

    def book_snapshot(self, *, depth: int) -> dict[str, object]: ...

    def events_since(self, *, seq: int) -> list[dict[str, object]]: ...

    def trades_since(self, *, seq: int) -> list[dict[str, object]]: ...


@dataclass(order=True, slots=True)
class _ScheduledEvent:
    timestamp: float
    insertion_sequence: int
    kind: str
    side: Side | None = None
    toxic: bool = False
    burst_id: int | None = None
    burst_index: int | None = None


class SyntheticFlow:
    """Generate reproducible event paths and optionally drive ``lobsim.Engine``."""

    def __init__(self, config: FlowConfig) -> None:
        self.config = config
        self._tick_size = _decimal(config.tick_size, "tick_size")
        self._initial_mid_ticks = _price_ticks(
            _decimal(config.initial_mid_price, "initial_mid_price"),
            self._tick_size,
            "initial_mid_price",
        )

    def generate(
        self, duration_seconds: float, *, seed: int | None = None
    ) -> Iterator[FlowEvent]:
        """Yield one deterministic path in timestamp order.

        Limit, market, and cancel base arrivals are independent Poisson
        processes. Calling this method again with the same seed regenerates the
        same path; no hidden generator state is retained between calls.
        """

        if not math.isfinite(duration_seconds) or duration_seconds <= 0:
            raise ValueError("duration_seconds must be finite and positive")
        resolved_seed = self.config.seed if seed is None else seed
        _validate_integer(resolved_seed, "seed", 0, _MAX_QUANTITY)
        rng = np.random.default_rng(resolved_seed)
        scheduled: list[_ScheduledEvent] = []
        insertion_sequence = 0

        rates = {
            "limit": self.config.limit_arrival_rate,
            "market": self.config.market_arrival_rate,
            "cancel": self.config.cancel_rate,
            "baseline_mid_move": self.config.baseline_mid_move_rate,
        }

        def schedule(
            timestamp: float,
            kind: str,
            *,
            side: Side | None = None,
            toxic: bool = False,
            burst_id: int | None = None,
            burst_index: int | None = None,
        ) -> None:
            nonlocal insertion_sequence
            insertion_sequence += 1
            heapq.heappush(
                scheduled,
                _ScheduledEvent(
                    timestamp,
                    insertion_sequence,
                    kind,
                    side,
                    toxic,
                    burst_id,
                    burst_index,
                ),
            )

        for kind, rate in rates.items():
            if rate > 0:
                schedule(float(rng.exponential(1.0 / rate)), kind)

        mid_ticks = self._initial_mid_ticks
        next_burst_id = 1
        while scheduled:
            item = heapq.heappop(scheduled)
            if item.timestamp > duration_seconds:
                break

            if item.kind in rates:
                rate = rates[item.kind]
                schedule(item.timestamp + float(rng.exponential(1.0 / rate)), item.kind)

            if item.kind == "limit":
                side = self._random_side(rng)
                offset_ticks = self._price_offset(rng)
                price_ticks = (
                    max(1, mid_ticks - offset_ticks)
                    if side == "buy"
                    else mid_ticks + offset_ticks
                )
                if price_ticks > _MAX_SIGNED_TICKS:
                    raise OverflowError("generated price exceeds signed-64-bit ticks")
                quantity = self._quantity(
                    rng, self.config.limit_qty_min, self.config.limit_qty_max
                )
                yield FlowEvent(
                    item.timestamp,
                    "limit",
                    mid_ticks,
                    mid_ticks,
                    side=side,
                    price=_ticks_to_price(price_ticks, self._tick_size),
                    price_ticks=price_ticks,
                    qty=quantity,
                )
                continue

            if item.kind == "market":
                if rng.random() < self.config.toxic_burst_prob:
                    side = self._random_side(rng)
                    burst_id = next_burst_id
                    next_burst_id += 1
                    for index in range(1, self.config.toxic_burst_size):
                        schedule(
                            item.timestamp
                            + index * self.config.toxic_burst_spacing_seconds,
                            "toxic_market",
                            side=side,
                            toxic=True,
                            burst_id=burst_id,
                            burst_index=index,
                        )
                    schedule(
                        item.timestamp
                        + self.config.toxic_burst_size
                        * self.config.toxic_burst_spacing_seconds,
                        "toxic_mid_move",
                        side=side,
                        toxic=True,
                        burst_id=burst_id,
                    )
                    item.side = side
                    item.toxic = True
                    item.burst_id = burst_id
                    item.burst_index = 0
                else:
                    item.side = self._random_side(rng)

            if item.kind in ("market", "toxic_market"):
                quantity = self._quantity(
                    rng, self.config.market_qty_min, self.config.market_qty_max
                )
                yield FlowEvent(
                    item.timestamp,
                    "market",
                    mid_ticks,
                    mid_ticks,
                    side=item.side,
                    qty=quantity,
                    toxic=item.toxic,
                    burst_id=item.burst_id,
                    burst_index=item.burst_index,
                )
                continue

            if item.kind == "cancel":
                yield FlowEvent(
                    item.timestamp,
                    "cancel",
                    mid_ticks,
                    mid_ticks,
                    cancel_selector=float(rng.random()),
                )
                continue

            if item.kind in ("baseline_mid_move", "toxic_mid_move"):
                side = item.side if item.side is not None else self._random_side(rng)
                direction = 1 if side == "buy" else -1
                magnitude = (
                    self.config.toxic_mid_move_ticks
                    if item.kind == "toxic_mid_move"
                    else self.config.baseline_mid_move_ticks
                )
                if direction < 0 and mid_ticks - magnitude <= 1:
                    direction = 1
                    side = "buy"
                new_mid_ticks = mid_ticks + direction * magnitude
                if new_mid_ticks > _MAX_SIGNED_TICKS:
                    raise OverflowError("reference mid exceeds signed-64-bit ticks")
                yield FlowEvent(
                    item.timestamp,
                    "mid_move",
                    mid_ticks,
                    new_mid_ticks,
                    side=side,
                    toxic=item.toxic,
                    burst_id=item.burst_id,
                )
                mid_ticks = new_mid_ticks
                continue

            raise RuntimeError(f"unknown scheduled event kind: {item.kind}")

    def run(
        self,
        engine: ResearchEngine,
        duration_seconds: float,
        *,
        seed: int | None = None,
        snapshot_interval_seconds: float | None = None,
        snapshot_depth: int = 1_000_000,
    ) -> FlowRun:
        """Apply a generated path to a fresh engine and retain exact outcomes."""

        if engine.resting_order_count != 0 or engine.events_since(seq=0):
            raise ValueError("run requires an empty, reset engine")
        if snapshot_interval_seconds is not None and (
            not math.isfinite(snapshot_interval_seconds)
            or snapshot_interval_seconds <= 0
        ):
            raise ValueError("snapshot_interval_seconds must be positive")
        _validate_integer(snapshot_depth, "snapshot_depth", 1, _MAX_SIGNED_TICKS)

        records: list[AppliedFlowEvent] = []
        observations: list[BookObservation] = []
        active_quantities: dict[int, int] = {}
        successful_cancels = 0
        snapshot_interval = snapshot_interval_seconds
        next_snapshot = snapshot_interval
        current_mid_ticks = self._initial_mid_ticks

        for event in self.generate(duration_seconds, seed=seed):
            if next_snapshot is not None:
                while next_snapshot < event.timestamp:
                    observations.append(
                        self._observe(
                            engine, next_snapshot, current_mid_ticks, snapshot_depth
                        )
                    )
                    next_snapshot += snapshot_interval

            if event.kind == "mid_move":
                current_mid_ticks = event.mid_ticks_after
                records.append(AppliedFlowEvent(event, None, True, 0, 0, (), None))
                continue

            previous_sequence = int(engine.book_snapshot(depth=0)["sequence"])
            order_id: int | None = None
            accepted = True
            trades: list[dict[str, object]] = []
            outcome: dict[str, object] | None = None

            if event.kind == "limit":
                if event.side is None or event.price is None:
                    raise RuntimeError("limit event is missing side or price")
                order_id = engine.submit_limit(
                    side=event.side, price=event.price, qty=event.qty
                )
                outcome = engine.events_since(seq=previous_sequence)[0]
                trades = engine.trades_since(seq=previous_sequence)
                self._apply_trades(active_quantities, trades)
                residual = int(outcome["residual_qty"])
                if residual:
                    active_quantities[order_id] = residual
            elif event.kind == "market":
                if event.side is None:
                    raise RuntimeError("market event is missing side")
                trades = engine.submit_market(side=event.side, qty=event.qty)
                outcome = engine.events_since(seq=previous_sequence)[0]
                order_id = int(outcome["order_id"])
                self._apply_trades(active_quantities, trades)
            elif event.kind == "cancel":
                if active_quantities:
                    active_ids = sorted(active_quantities)
                    selector = event.cancel_selector
                    if selector is None:
                        raise RuntimeError("cancel event is missing its selector")
                    selected_index = min(int(selector * len(active_ids)), len(active_ids) - 1)
                    order_id = active_ids[selected_index]
                    accepted = engine.cancel(order_id)
                    if not accepted:
                        raise RuntimeError("tracked resting order could not be canceled")
                    successful_cancels += 1
                    del active_quantities[order_id]
                    outcome = engine.events_since(seq=previous_sequence)[0]
                else:
                    accepted = False
            else:
                raise RuntimeError(f"unknown flow event kind: {event.kind}")

            records.append(
                AppliedFlowEvent(
                    event,
                    order_id,
                    accepted,
                    0 if outcome is None else int(outcome["executed_qty"]),
                    0 if outcome is None else int(outcome["residual_qty"]),
                    tuple(trades),
                    None if outcome is None else int(outcome["sequence"]),
                )
            )
            current_mid_ticks = event.mid_ticks_after

        if next_snapshot is not None:
            while next_snapshot <= duration_seconds:
                observations.append(
                    self._observe(engine, next_snapshot, current_mid_ticks, snapshot_depth)
                )
                next_snapshot += snapshot_interval

        final_snapshot = engine.book_snapshot(depth=snapshot_depth)
        if len(active_quantities) != engine.resting_order_count:
            raise RuntimeError("flow order tracker diverged from engine state")
        return FlowRun(
            tuple(records),
            tuple(observations),
            final_snapshot,
            engine.state_hash,
            current_mid_ticks,
            len(active_quantities),
            successful_cancels,
        )

    def _price_offset(self, rng: np.random.Generator) -> int:
        if self.config.price_offset_dist == "exponential":
            return max(1, int(math.ceil(rng.exponential(self.config.price_offset_scale))))
        probability = 1.0 / self.config.price_offset_scale
        return int(rng.geometric(probability))

    @staticmethod
    def _random_side(rng: np.random.Generator) -> Side:
        return "buy" if int(rng.integers(0, 2)) == 0 else "sell"

    @staticmethod
    def _quantity(rng: np.random.Generator, lower: int, upper: int) -> int:
        return int(rng.integers(lower, upper, endpoint=True))

    @staticmethod
    def _apply_trades(
        active_quantities: dict[int, int], trades: Sequence[dict[str, object]]
    ) -> None:
        for trade in trades:
            maker_id = int(trade["maker_order_id"])
            quantity = int(trade["qty"])
            remaining = active_quantities[maker_id] - quantity
            if remaining < 0:
                raise RuntimeError("trade quantity exceeds tracked maker remainder")
            if remaining == 0:
                del active_quantities[maker_id]
            else:
                active_quantities[maker_id] = remaining

    @staticmethod
    def _observe(
        engine: ResearchEngine, timestamp: float, mid_ticks: int, depth: int
    ) -> BookObservation:
        snapshot = engine.book_snapshot(depth=depth)
        bids = tuple(
            (int(level["price_ticks"]), int(level["total_qty"]))
            for level in snapshot["bids"]
        )
        asks = tuple(
            (int(level["price_ticks"]), int(level["total_qty"]))
            for level in snapshot["asks"]
        )
        return BookObservation(timestamp, mid_ticks, bids, asks)


def predictive_flow_score(
    events: Sequence[FlowEvent], *, lookback_seconds: float = 0.01
) -> float:
    """Mean signed market quantity preceding each reference-mid move.

    The score uses only observable event side, size, timestamp, and subsequent
    mid direction. It intentionally ignores the ``toxic`` and ``burst_id``
    labels so it can be computed identically for baseline and toxic paths.
    """

    if not math.isfinite(lookback_seconds) or lookback_seconds <= 0:
        raise ValueError("lookback_seconds must be finite and positive")
    recent_markets: deque[tuple[float, int]] = deque()
    recent_signed_quantity = 0
    aligned_flows: list[float] = []

    for event in events:
        cutoff = event.timestamp - lookback_seconds
        while recent_markets and recent_markets[0][0] < cutoff:
            _, signed_quantity = recent_markets.popleft()
            recent_signed_quantity -= signed_quantity
        if event.kind == "market":
            signed_quantity = event.qty if event.side == "buy" else -event.qty
            recent_markets.append((event.timestamp, signed_quantity))
            recent_signed_quantity += signed_quantity
        elif event.kind == "mid_move":
            direction = 1 if event.mid_ticks_after > event.mid_ticks_before else -1
            aligned_flows.append(float(direction * recent_signed_quantity))

    if not aligned_flows:
        raise ValueError("the event path contains no mid moves")
    return float(np.mean(aligned_flows))
