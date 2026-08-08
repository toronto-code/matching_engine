#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

#include <vector>

namespace {

using lob::EventType;
using lob::MatchingEngine;
using lob::OrderId;
using lob::Side;

TEST_CASE("a crossing limit executes at the resting order price",
          "[matching][limit]") {
  MatchingEngine engine;
  const OrderId maker_id = engine.submit_limit(Side::Sell, 100, 10);
  const OrderId taker_id = engine.submit_limit(Side::Buy, 105, 4);

  const auto snapshot = engine.snapshot(10);
  REQUIRE(snapshot.bids.empty());
  REQUIRE(snapshot.asks.size() == 1);
  REQUIRE(snapshot.asks.front().price == 100);
  REQUIRE(snapshot.asks.front().total_quantity == 6);
  REQUIRE(snapshot.asks.front().orders.size() == 1);
  CHECK(snapshot.asks.front().orders.front().id == maker_id);
  CHECK(snapshot.asks.front().orders.front().remaining_quantity == 6);

  const auto trades = engine.trades_since(0);
  REQUIRE(trades.size() == 1);
  CHECK(trades.front().maker_order_id == maker_id);
  CHECK(trades.front().taker_order_id == taker_id);
  CHECK(trades.front().price == 100);
  CHECK(trades.front().quantity == 4);
  CHECK_FALSE(engine.cancel(taker_id));
}

TEST_CASE("partial fills preserve the maker's time priority",
          "[matching][partial][priority]") {
  MatchingEngine engine;
  const OrderId first = engine.submit_limit(Side::Sell, 100, 10);
  const OrderId second = engine.submit_limit(Side::Sell, 100, 10);

  static_cast<void>(engine.submit_market(Side::Buy, 4));
  auto snapshot = engine.snapshot(1);
  REQUIRE(snapshot.asks.size() == 1);
  REQUIRE(snapshot.asks.front().orders.size() == 2);
  CHECK(snapshot.asks.front().orders[0].id == first);
  CHECK(snapshot.asks.front().orders[0].remaining_quantity == 6);
  CHECK(snapshot.asks.front().orders[1].id == second);
  CHECK(snapshot.asks.front().orders[1].remaining_quantity == 10);

  static_cast<void>(engine.submit_market(Side::Buy, 7));
  snapshot = engine.snapshot(1);
  REQUIRE(snapshot.asks.size() == 1);
  REQUIRE(snapshot.asks.front().orders.size() == 1);
  CHECK(snapshot.asks.front().orders.front().id == second);
  CHECK(snapshot.asks.front().orders.front().remaining_quantity == 9);

  const auto second_sweep_trades = engine.trades_since(3);
  REQUIRE(second_sweep_trades.size() == 2);
  CHECK(second_sweep_trades[0].maker_order_id == first);
  CHECK(second_sweep_trades[0].quantity == 6);
  CHECK(second_sweep_trades[1].maker_order_id == second);
  CHECK(second_sweep_trades[1].quantity == 1);
}

TEST_CASE("FIFO is enforced within one price level",
          "[matching][fifo][priority]") {
  MatchingEngine engine;
  const OrderId first = engine.submit_limit(Side::Sell, 101, 2);
  const OrderId second = engine.submit_limit(Side::Sell, 101, 2);
  const OrderId third = engine.submit_limit(Side::Sell, 101, 2);

  static_cast<void>(engine.submit_market(Side::Buy, 4));

  const auto trades = engine.trades_since(3);
  REQUIRE(trades.size() == 2);
  CHECK(trades[0].maker_order_id == first);
  CHECK(trades[1].maker_order_id == second);

  const auto snapshot = engine.snapshot(1);
  REQUIRE(snapshot.asks.size() == 1);
  REQUIRE(snapshot.asks.front().orders.size() == 1);
  CHECK(snapshot.asks.front().orders.front().id == third);
}

TEST_CASE("a market order walks best prices then drops an exhausted remainder",
          "[matching][market]") {
  MatchingEngine engine;
  const OrderId worse_price = engine.submit_limit(Side::Sell, 101, 4);
  const OrderId best_price = engine.submit_limit(Side::Sell, 100, 3);
  const OrderId market_id = engine.submit_market(Side::Buy, 10);

  const auto trades = engine.trades_since(0);
  REQUIRE(trades.size() == 2);
  CHECK(trades[0].maker_order_id == best_price);
  CHECK(trades[0].price == 100);
  CHECK(trades[0].quantity == 3);
  CHECK(trades[1].maker_order_id == worse_price);
  CHECK(trades[1].price == 101);
  CHECK(trades[1].quantity == 4);

  const auto events = engine.events_since(2);
  REQUIRE(events.size() == 1);
  CHECK(events.front().type == EventType::SubmitMarket);
  CHECK(events.front().order_id == market_id);
  CHECK(events.front().quantity == 10);
  CHECK(events.front().executed_quantity == 7);
  CHECK(events.front().residual_quantity == 3);
  CHECK(engine.snapshot(10).asks.empty());
  CHECK(engine.resting_order_count() == 0);
  CHECK_FALSE(engine.cancel(best_price));
  CHECK_FALSE(engine.cancel(worse_price));
  CHECK_FALSE(engine.cancel(market_id));
}

TEST_CASE("cancel removes exactly one order without perturbing its neighbors",
          "[matching][cancel]") {
  MatchingEngine engine;
  const OrderId first = engine.submit_limit(Side::Buy, 99, 2);
  const OrderId middle = engine.submit_limit(Side::Buy, 99, 2);
  const OrderId last = engine.submit_limit(Side::Buy, 99, 2);

  REQUIRE(engine.cancel(middle));
  auto snapshot = engine.snapshot(1);
  REQUIRE(snapshot.bids.size() == 1);
  REQUIRE(snapshot.bids.front().orders.size() == 2);
  CHECK(snapshot.bids.front().orders[0].id == first);
  CHECK(snapshot.bids.front().orders[1].id == last);
  CHECK(snapshot.bids.front().total_quantity == 4);

  static_cast<void>(engine.submit_market(Side::Sell, 3));
  const auto trades = engine.trades_since(4);
  REQUIRE(trades.size() == 2);
  CHECK(trades[0].maker_order_id == first);
  CHECK(trades[1].maker_order_id == last);

  snapshot = engine.snapshot(1);
  REQUIRE(snapshot.bids.front().orders.size() == 1);
  CHECK(snapshot.bids.front().orders.front().id == last);
  CHECK(snapshot.bids.front().orders.front().remaining_quantity == 1);

  CHECK_FALSE(engine.cancel(middle));
  CHECK_FALSE(engine.cancel(first));
  CHECK_FALSE(engine.cancel(999'999));
  CHECK(engine.events_since(0).size() == 5);
}

} // namespace
