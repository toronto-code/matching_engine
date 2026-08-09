#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

#include <vector>

namespace {

using lob::BookSnapshot;
using lob::Event;
using lob::EventType;
using lob::MatchingEngine;
using lob::Order;
using lob::PriceLevelSnapshot;
using lob::Side;
using lob::Trade;

TEST_CASE("golden hand-computed order sequence matches every observable",
          "[golden][matching][replay]") {
  MatchingEngine engine;

  CHECK(engine.submit_limit(Side::Buy, 100, 5) == 1);
  CHECK(engine.submit_limit(Side::Buy, 100, 3) == 2);
  CHECK(engine.submit_limit(Side::Buy, 99, 4) == 3);
  CHECK(engine.submit_limit(Side::Sell, 102, 6) == 4);
  CHECK(engine.submit_limit(Side::Sell, 103, 2) == 5);
  CHECK(engine.submit_limit(Side::Sell, 100, 6) == 6);
  CHECK(engine.submit_market(Side::Buy, 7) == 7);
  REQUIRE(engine.cancel(3));
  CHECK(engine.submit_limit(Side::Sell, 101, 5) == 8);
  CHECK(engine.submit_limit(Side::Buy, 103, 4) == 9);

  const std::vector<Trade> expected_trades{
      Trade{6, 1, 6, 100, 5}, Trade{6, 2, 6, 100, 1},  Trade{7, 4, 7, 102, 6},
      Trade{7, 5, 7, 103, 1}, Trade{10, 8, 9, 101, 4},
  };
  CHECK(engine.trades_since(0) == expected_trades);

  const std::vector<Event> expected_events{
      Event{1, EventType::SubmitLimit, 1, Side::Buy, 100, 5, 0, 5},
      Event{2, EventType::SubmitLimit, 2, Side::Buy, 100, 3, 0, 3},
      Event{3, EventType::SubmitLimit, 3, Side::Buy, 99, 4, 0, 4},
      Event{4, EventType::SubmitLimit, 4, Side::Sell, 102, 6, 0, 6},
      Event{5, EventType::SubmitLimit, 5, Side::Sell, 103, 2, 0, 2},
      Event{6, EventType::SubmitLimit, 6, Side::Sell, 100, 6, 6, 0},
      Event{7, EventType::SubmitMarket, 7, Side::Buy, 0, 7, 7, 0},
      Event{8, EventType::Cancel, 3, Side::Buy, 99, 4, 0, 0},
      Event{9, EventType::SubmitLimit, 8, Side::Sell, 101, 5, 0, 5},
      Event{10, EventType::SubmitLimit, 9, Side::Buy, 103, 4, 4, 0},
  };
  CHECK(engine.events_since(0) == expected_events);

  BookSnapshot expected_snapshot;
  expected_snapshot.sequence = 10;
  expected_snapshot.bids.push_back(
      PriceLevelSnapshot{100, 2, {Order{2, Side::Buy, 100, 3, 2, 2}}});
  expected_snapshot.asks.push_back(
      PriceLevelSnapshot{101, 1, {Order{8, Side::Sell, 101, 5, 1, 9}}});
  expected_snapshot.asks.push_back(
      PriceLevelSnapshot{103, 1, {Order{5, Side::Sell, 103, 2, 1, 5}}});

  CHECK(engine.snapshot(10) == expected_snapshot);
  CHECK(engine.resting_order_count() == 3);
  CHECK(expected_snapshot.bids.front().price <
        expected_snapshot.asks.front().price);

  const MatchingEngine replayed = MatchingEngine::replay(expected_events);
  CHECK(replayed.snapshot(10) == expected_snapshot);
  CHECK(replayed.trades_since(0) == expected_trades);
  CHECK(replayed.events_since(0) == expected_events);
  CHECK(replayed.state_hash() == engine.state_hash());
}

} // namespace
