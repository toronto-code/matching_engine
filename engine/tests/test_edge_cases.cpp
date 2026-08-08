#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

namespace {

using lob::EventType;
using lob::MatchingEngine;
using lob::OrderId;
using lob::Side;

TEST_CASE("cancel on an empty book is a clean no-op", "[cancel][edge]") {
  MatchingEngine engine;
  const auto empty_hash = engine.state_hash();

  CHECK_FALSE(engine.cancel(1));
  CHECK_FALSE(engine.cancel(0));
  CHECK(engine.events_since(0).empty());
  CHECK(engine.trades_since(0).empty());
  CHECK(engine.resting_order_count() == 0);
  CHECK(engine.state_hash() == empty_hash);
}

TEST_CASE("a partially filled resting order can be canceled for its remainder",
          "[cancel][partial][edge]") {
  MatchingEngine engine;
  const OrderId maker = engine.submit_limit(Side::Sell, 100, 10);
  static_cast<void>(engine.submit_market(Side::Buy, 4));

  auto snapshot = engine.snapshot(1);
  REQUIRE(snapshot.asks.size() == 1);
  REQUIRE(snapshot.asks.front().orders.size() == 1);
  CHECK(snapshot.asks.front().orders.front().id == maker);
  CHECK(snapshot.asks.front().orders.front().remaining_quantity == 6);

  REQUIRE(engine.cancel(maker));
  CHECK(engine.snapshot(1).asks.empty());
  CHECK(engine.resting_order_count() == 0);
  CHECK_FALSE(engine.cancel(maker));

  const auto events = engine.events_since(2);
  REQUIRE(events.size() == 1);
  CHECK(events.front().type == EventType::Cancel);
  CHECK(events.front().order_id == maker);
  CHECK(events.front().quantity == 6);
  CHECK(events.front().executed_quantity == 0);
  CHECK(events.front().residual_quantity == 0);
}

TEST_CASE(
    "one limit order consumes several price levels and rests its remainder",
    "[limit][multi-level][edge]") {
  MatchingEngine engine;
  const OrderId first = engine.submit_limit(Side::Sell, 100, 2);
  const OrderId second = engine.submit_limit(Side::Sell, 101, 3);
  const OrderId third = engine.submit_limit(Side::Sell, 102, 4);
  const OrderId aggressor = engine.submit_limit(Side::Buy, 102, 12);

  const auto trades = engine.trades_since(3);
  REQUIRE(trades.size() == 3);
  CHECK(trades[0].maker_order_id == first);
  CHECK(trades[0].price == 100);
  CHECK(trades[0].quantity == 2);
  CHECK(trades[1].maker_order_id == second);
  CHECK(trades[1].price == 101);
  CHECK(trades[1].quantity == 3);
  CHECK(trades[2].maker_order_id == third);
  CHECK(trades[2].price == 102);
  CHECK(trades[2].quantity == 4);

  const auto snapshot = engine.snapshot(10);
  REQUIRE(snapshot.asks.empty());
  REQUIRE(snapshot.bids.size() == 1);
  REQUIRE(snapshot.bids.front().orders.size() == 1);
  CHECK(snapshot.bids.front().orders.front().id == aggressor);
  CHECK(snapshot.bids.front().orders.front().original_quantity == 12);
  CHECK(snapshot.bids.front().orders.front().remaining_quantity == 3);
  CHECK(snapshot.bids.front().total_quantity == 3);

  const auto events = engine.events_since(3);
  REQUIRE(events.size() == 1);
  CHECK(events.front().executed_quantity == 9);
  CHECK(events.front().residual_quantity == 3);
  CHECK_FALSE(engine.cancel(first));
  CHECK_FALSE(engine.cancel(second));
  CHECK_FALSE(engine.cancel(third));
  CHECK(engine.cancel(aggressor));
}

TEST_CASE("a market order exactly exhausts every resting level",
          "[market][exact][edge]") {
  MatchingEngine engine;
  const OrderId first = engine.submit_limit(Side::Buy, 102, 2);
  const OrderId second = engine.submit_limit(Side::Buy, 101, 3);
  const OrderId third = engine.submit_limit(Side::Buy, 100, 4);
  const OrderId market = engine.submit_market(Side::Sell, 9);

  const auto trades = engine.trades_since(3);
  REQUIRE(trades.size() == 3);
  CHECK(trades[0].maker_order_id == first);
  CHECK(trades[0].price == 102);
  CHECK(trades[1].maker_order_id == second);
  CHECK(trades[1].price == 101);
  CHECK(trades[2].maker_order_id == third);
  CHECK(trades[2].price == 100);

  const auto snapshot = engine.snapshot(10);
  CHECK(snapshot.bids.empty());
  CHECK(snapshot.asks.empty());
  CHECK(engine.resting_order_count() == 0);

  const auto events = engine.events_since(3);
  REQUIRE(events.size() == 1);
  CHECK(events.front().order_id == market);
  CHECK(events.front().quantity == 9);
  CHECK(events.front().executed_quantity == 9);
  CHECK(events.front().residual_quantity == 0);
  CHECK_FALSE(engine.cancel(market));
}

TEST_CASE("a market order on an empty book is logged and dropped",
          "[market][empty][edge]") {
  MatchingEngine engine;
  const OrderId market = engine.submit_market(Side::Buy, 7);

  CHECK(engine.snapshot(10).bids.empty());
  CHECK(engine.snapshot(10).asks.empty());
  CHECK(engine.trades_since(0).empty());
  CHECK_FALSE(engine.cancel(market));

  const auto events = engine.events_since(0);
  REQUIRE(events.size() == 1);
  CHECK(events.front().type == EventType::SubmitMarket);
  CHECK(events.front().quantity == 7);
  CHECK(events.front().executed_quantity == 0);
  CHECK(events.front().residual_quantity == 7);
}

} // namespace
