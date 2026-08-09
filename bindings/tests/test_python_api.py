from __future__ import annotations

import unittest
from decimal import Decimal, localcontext

import lobsim


class ReferenceBook:
    """Small independent FIFO oracle used only by the binding test."""

    def __init__(self, tick_size: Decimal) -> None:
        self.tick_size = tick_size
        self.bids: dict[int, list[dict[str, int | str]]] = {}
        self.asks: dict[int, list[dict[str, int | str]]] = {}
        self.next_order_id = 1
        self.next_sequence = 1

    def ticks(self, price: Decimal | str | float | int) -> int:
        decimal = Decimal(str(price))
        quotient, remainder = divmod(decimal, self.tick_size)
        if remainder:
            raise ValueError("off-tick oracle price")
        return int(quotient)

    def submit_limit(
        self, side: str, price: Decimal | str | float | int, qty: int
    ) -> tuple[int, list[dict[str, int | Decimal]]]:
        order_id, sequence = self._next_submission()
        price_ticks = self.ticks(price)
        remaining, trades = self._match(
            side, order_id, sequence, qty, price_ticks
        )
        if remaining:
            book = self.bids if side == "buy" else self.asks
            book.setdefault(price_ticks, []).append(
                {
                    "id": order_id,
                    "side": side,
                    "price_ticks": price_ticks,
                    "original_qty": qty,
                    "remaining_qty": remaining,
                    "arrival_sequence": sequence,
                }
            )
        return order_id, trades

    def submit_market(
        self, side: str, qty: int
    ) -> tuple[int, list[dict[str, int | Decimal]]]:
        order_id, sequence = self._next_submission()
        _, trades = self._match(side, order_id, sequence, qty, None)
        return order_id, trades

    def cancel(self, order_id: int) -> bool:
        for book in (self.bids, self.asks):
            for price_ticks, orders in list(book.items()):
                for index, order in enumerate(orders):
                    if order["id"] == order_id:
                        del orders[index]
                        if not orders:
                            del book[price_ticks]
                        self.next_sequence += 1
                        return True
        return False

    def snapshot(self, depth: int) -> dict[str, object]:
        return {
            "sequence": self.next_sequence - 1,
            "bids": self._levels(self.bids, reverse=True, depth=depth),
            "asks": self._levels(self.asks, reverse=False, depth=depth),
        }

    def _next_submission(self) -> tuple[int, int]:
        order_id = self.next_order_id
        sequence = self.next_sequence
        self.next_order_id += 1
        self.next_sequence += 1
        return order_id, sequence

    def _match(
        self,
        taker_side: str,
        taker_id: int,
        sequence: int,
        qty: int,
        limit_ticks: int | None,
    ) -> tuple[int, list[dict[str, int | Decimal]]]:
        opposite = self.asks if taker_side == "buy" else self.bids
        reverse = taker_side == "sell"
        remaining = qty
        trades: list[dict[str, int | Decimal]] = []

        while remaining and opposite:
            best_ticks = sorted(opposite, reverse=reverse)[0]
            if limit_ticks is not None:
                crosses = (
                    best_ticks <= limit_ticks
                    if taker_side == "buy"
                    else best_ticks >= limit_ticks
                )
                if not crosses:
                    break

            orders = opposite[best_ticks]
            maker = orders[0]
            executed = min(remaining, int(maker["remaining_qty"]))
            maker["remaining_qty"] = int(maker["remaining_qty"]) - executed
            remaining -= executed
            trades.append(
                {
                    "sequence": sequence,
                    "maker_order_id": int(maker["id"]),
                    "taker_order_id": taker_id,
                    "price": self.tick_size * best_ticks,
                    "price_ticks": best_ticks,
                    "qty": executed,
                }
            )
            if maker["remaining_qty"] == 0:
                orders.pop(0)
                if not orders:
                    del opposite[best_ticks]

        return remaining, trades

    def _levels(
        self,
        book: dict[int, list[dict[str, int | str]]],
        *,
        reverse: bool,
        depth: int,
    ) -> list[dict[str, object]]:
        levels = []
        for price_ticks in sorted(book, reverse=reverse)[:depth]:
            raw_orders = book[price_ticks]
            orders = []
            for raw in raw_orders:
                orders.append(
                    {
                        "id": raw["id"],
                        "side": raw["side"],
                        "price": self.tick_size * price_ticks,
                        "price_ticks": price_ticks,
                        "original_qty": raw["original_qty"],
                        "remaining_qty": raw["remaining_qty"],
                        "arrival_sequence": raw["arrival_sequence"],
                    }
                )
            levels.append(
                {
                    "price": self.tick_size * price_ticks,
                    "price_ticks": price_ticks,
                    "total_qty": sum(int(order["remaining_qty"]) for order in raw_orders),
                    "orders": orders,
                }
            )
        return levels


class PythonApiRoundTripTest(unittest.TestCase):
    def test_round_trip_matches_independent_fifo_oracle(self) -> None:
        tick_size = Decimal("0.0001")
        engine = lobsim.Engine(tick_size=tick_size, symbol="SIM")
        oracle = ReferenceBook(tick_size)
        awkward_qty = 2**53 + 1

        bid_one = engine.submit_limit(
            side="buy", price=Decimal("123.4567"), qty=awkward_qty
        )
        expected_bid_one, _ = oracle.submit_limit(
            "buy", Decimal("123.4567"), awkward_qty
        )
        self.assertEqual(bid_one, expected_bid_one)

        bid_two = engine.submit_limit(side="buy", price="123.4567", qty=17)
        expected_bid_two, _ = oracle.submit_limit("buy", "123.4567", 17)
        self.assertEqual(bid_two, expected_bid_two)

        self.assertEqual(
            engine.submit_limit(side="sell", price=123.4571, qty=11),
            oracle.submit_limit("sell", 123.4571, 11)[0],
        )
        self.assertEqual(
            engine.submit_limit(side="sell", price=Decimal("123.4570"), qty=13),
            oracle.submit_limit("sell", Decimal("123.4570"), 13)[0],
        )

        previous_sequence = engine.book_snapshot(depth=0)["sequence"]
        crossing_id = engine.submit_limit(
            side="buy", price=Decimal("123.4571"), qty=20
        )
        expected_crossing_id, expected_crossing_trades = oracle.submit_limit(
            "buy", Decimal("123.4571"), 20
        )
        self.assertEqual(crossing_id, expected_crossing_id)
        self.assertEqual(
            engine.trades_since(seq=previous_sequence), expected_crossing_trades
        )

        market_trades = engine.submit_market(side="sell", qty=5)
        _, expected_market_trades = oracle.submit_market("sell", 5)
        self.assertEqual(market_trades, expected_market_trades)

        self.assertTrue(engine.cancel(bid_two))
        self.assertTrue(oracle.cancel(expected_bid_two))
        self.assertFalse(engine.cancel(bid_two))
        self.assertFalse(oracle.cancel(expected_bid_two))

        self.assertEqual(engine.book_snapshot(depth=10), oracle.snapshot(depth=10))
        self.assertEqual(
            engine.events_since(seq=4),
            [
                {
                    "sequence": 5,
                    "type": "submit_limit",
                    "order_id": 5,
                    "side": "buy",
                    "price": Decimal("123.4571"),
                    "price_ticks": 1_234_571,
                    "qty": 20,
                    "executed_qty": 20,
                    "residual_qty": 0,
                },
                {
                    "sequence": 6,
                    "type": "submit_market",
                    "order_id": 6,
                    "side": "sell",
                    "price": None,
                    "price_ticks": None,
                    "qty": 5,
                    "executed_qty": 5,
                    "residual_qty": 0,
                },
                {
                    "sequence": 7,
                    "type": "cancel",
                    "order_id": 2,
                    "side": "buy",
                    "price": Decimal("123.4567"),
                    "price_ticks": 1_234_567,
                    "qty": 17,
                    "executed_qty": 0,
                    "residual_qty": 0,
                },
            ],
        )
        self.assertEqual(engine.events_since(seq=0)[0]["qty"], awkward_qty)
        self.assertEqual(engine.events_since(seq=7), [])

    def test_prices_and_quantities_cross_without_silent_loss(self) -> None:
        tick_size = Decimal("0.00000001")
        price = Decimal("12345678.12345678")
        qty = 2**53 + 123
        engine = lobsim.Engine(tick_size=tick_size, symbol="PRECISION")

        engine.submit_limit(side="buy", price=price, qty=qty)
        level = engine.book_snapshot(depth=1)["bids"][0]
        self.assertIsInstance(level["price"], Decimal)
        self.assertEqual(level["price"], price)
        self.assertEqual(level["price_ticks"], 1_234_567_812_345_678)
        self.assertEqual(level["total_qty"], qty)
        self.assertEqual(level["orders"][0]["remaining_qty"], qty)

        with self.assertRaisesRegex(ValueError, "exact multiple"):
            engine.submit_limit(
                side="buy", price=Decimal("12345678.123456789"), qty=1
            )
        with self.assertRaisesRegex(ValueError, "exact multiple"):
            lobsim.Engine(tick_size=0.01, symbol="FLOAT").submit_limit(
                side="buy", price=0.1 + 0.2, qty=1
            )
        with self.assertRaises(OverflowError):
            engine.submit_limit(side="buy", price=price, qty=2**64)
        with self.assertRaises(TypeError):
            engine.submit_limit(side="buy", price=price, qty=1.5)
        with self.assertRaises(TypeError):
            engine.submit_limit(side="buy", price=price, qty=True)

        boundary = lobsim.Engine(tick_size=Decimal("0.01"), symbol="BOUNDARY")
        max_price = Decimal(2**63 - 1) * Decimal("0.01")
        boundary.submit_limit(side="buy", price=max_price, qty=1)
        self.assertEqual(
            boundary.book_snapshot(depth=1)["bids"][0]["price_ticks"],
            2**63 - 1,
        )
        with self.assertRaises(OverflowError):
            boundary.submit_limit(
                side="buy", price=max_price + Decimal("0.01"), qty=1
            )

        with localcontext() as context:
            context.prec = 6
            precise_tick = Decimal("0.1234567890123456789012345678")
            precise_price = Decimal("0.8641975230864197523086419746")
            context_engine = lobsim.Engine(
                tick_size=precise_tick, symbol="DECIMAL_CONTEXT"
            )
            context_engine.submit_limit(side="buy", price=precise_price, qty=1)
            context_level = context_engine.book_snapshot(depth=1)["bids"][0]
            self.assertEqual(context_level["price_ticks"], 7)
            self.assertEqual(context_level["price"], precise_price)

    def test_invalid_python_inputs_raise_and_leave_engine_usable(self) -> None:
        engine = lobsim.Engine(tick_size="0.01", symbol="INVALID")

        for price in (0, -1, Decimal("-0.01")):
            with self.subTest(price=price), self.assertRaisesRegex(
                ValueError, "price must be positive"
            ):
                engine.submit_limit(side="buy", price=price, qty=1)
        with self.assertRaisesRegex(ValueError, "qty must be positive"):
            engine.submit_limit(side="buy", price=1, qty=0)
        with self.assertRaises(OverflowError):
            engine.submit_limit(side="buy", price=1, qty=-1)
        with self.assertRaisesRegex(ValueError, "qty must be positive"):
            engine.submit_market(side="sell", qty=0)
        with self.assertRaisesRegex(ValueError, "side must be"):
            engine.submit_market(side="BUY", qty=1)

        self.assertEqual(engine.events_since(seq=0), [])
        self.assertEqual(
            engine.submit_limit(side="buy", price="1.00", qty=1), 1
        )
        self.assertEqual(engine.book_snapshot(depth=0)["sequence"], 1)

    def test_target_api_and_deterministic_reset(self) -> None:
        engine = lobsim.Engine(tick_size=0.01, symbol="SIM")
        order_id = engine.submit_limit(side="buy", price=100.02, qty=500)
        self.assertEqual(order_id, 1)
        self.assertTrue(engine.cancel(order_id))
        self.assertEqual(engine.submit_market(side="sell", qty=200), [])

        engine.reset(seed=42)
        self.assertEqual(engine.seed, 42)
        self.assertEqual(engine.symbol, "SIM")
        self.assertEqual(engine.tick_size, Decimal("0.01"))
        self.assertEqual(
            engine.book_snapshot(depth=10),
            {"sequence": 0, "bids": [], "asks": []},
        )
        self.assertEqual(engine.events_since(seq=0), [])
        first_id = engine.submit_limit(side="buy", price=100.02, qty=500)
        first_hash = engine.state_hash

        engine.reset(seed=42)
        second_id = engine.submit_limit(side="buy", price=100.02, qty=500)
        self.assertEqual((first_id, first_hash), (second_id, engine.state_hash))


if __name__ == "__main__":
    unittest.main()
