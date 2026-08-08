#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

#include <cstddef>
#include <stdexcept>
#include <utility>

namespace {

using lob::MatchingEngine;
using lob::Side;

void check_uncrossed(const MatchingEngine &engine) {
  const auto snapshot = engine.snapshot(100);
  if (!snapshot.bids.empty() && !snapshot.asks.empty()) {
    CHECK(snapshot.bids.front().price < snapshot.asks.front().price);
  }
}

TEST_CASE("the visible book remains uncrossed after every operation",
          "[invariant]") {
  MatchingEngine engine;

  static_cast<void>(engine.submit_limit(Side::Buy, 100, 8));
  check_uncrossed(engine);
  static_cast<void>(engine.submit_limit(Side::Buy, 99, 4));
  check_uncrossed(engine);
  static_cast<void>(engine.submit_limit(Side::Sell, 103, 7));
  check_uncrossed(engine);
  static_cast<void>(engine.submit_limit(Side::Sell, 102, 5));
  check_uncrossed(engine);
  static_cast<void>(engine.submit_limit(Side::Buy, 104, 10));
  check_uncrossed(engine);
  static_cast<void>(engine.submit_market(Side::Sell, 3));
  check_uncrossed(engine);

  const auto snapshot = engine.snapshot(10);
  for (std::size_t index = 1; index < snapshot.bids.size(); ++index) {
    CHECK(snapshot.bids[index - 1].price > snapshot.bids[index].price);
  }
  for (std::size_t index = 1; index < snapshot.asks.size(); ++index) {
    CHECK(snapshot.asks[index - 1].price < snapshot.asks[index].price);
  }
}

TEST_CASE("invalid submissions fail without consuming identifiers or sequences",
          "[validation][invariant]") {
  MatchingEngine engine;

  REQUIRE_THROWS_AS(engine.submit_limit(Side::Buy, 0, 1),
                    std::invalid_argument);
  REQUIRE_THROWS_AS(engine.submit_limit(Side::Sell, -1, 1),
                    std::invalid_argument);
  REQUIRE_THROWS_AS(engine.submit_limit(Side::Buy, 100, 0),
                    std::invalid_argument);
  REQUIRE_THROWS_AS(engine.submit_market(Side::Sell, 0), std::invalid_argument);
  CHECK(engine.events_since(0).empty());

  const auto first_id = engine.submit_limit(Side::Buy, 100, 1);
  CHECK(first_id == 1);
  REQUIRE(engine.events_since(0).size() == 1);
  CHECK(engine.events_since(0).front().sequence == 1);
}

TEST_CASE("snapshots aggregate levels while preserving order detail",
          "[snapshot]") {
  MatchingEngine engine;
  static_cast<void>(engine.submit_limit(Side::Buy, 99, 3));
  static_cast<void>(engine.submit_limit(Side::Buy, 100, 4));
  static_cast<void>(engine.submit_limit(Side::Buy, 100, 5));
  static_cast<void>(engine.submit_limit(Side::Sell, 102, 6));

  const auto snapshot = engine.snapshot(1);
  CHECK(snapshot.sequence == 4);
  REQUIRE(snapshot.bids.size() == 1);
  CHECK(snapshot.bids.front().price == 100);
  CHECK(snapshot.bids.front().total_quantity == 9);
  REQUIRE(snapshot.bids.front().orders.size() == 2);
  CHECK(snapshot.bids.front().orders[0].remaining_quantity == 4);
  CHECK(snapshot.bids.front().orders[1].remaining_quantity == 5);
  REQUIRE(snapshot.asks.size() == 1);
  CHECK(snapshot.asks.front().price == 102);
}

TEST_CASE("the canonical state hash covers per-order priority state",
          "[hash][invariant]") {
  MatchingEngine first;
  MatchingEngine identical;

  static_cast<void>(first.submit_limit(Side::Buy, 100, 4));
  static_cast<void>(first.submit_limit(Side::Sell, 102, 5));
  static_cast<void>(identical.submit_limit(Side::Buy, 100, 4));
  static_cast<void>(identical.submit_limit(Side::Sell, 102, 5));

  CHECK(first.state_hash() == identical.state_hash());
  CHECK(first.snapshot(10) == identical.snapshot(10));

  REQUIRE(identical.cancel(1));
  static_cast<void>(identical.submit_limit(Side::Buy, 100, 4));
  CHECK(first.snapshot(10).bids.front().total_quantity ==
        identical.snapshot(10).bids.front().total_quantity);
  CHECK(first.state_hash() != identical.state_hash());
}

TEST_CASE("events_since is exclusive and failed cancels are not logged",
          "[event-log]") {
  MatchingEngine engine;
  static_cast<void>(engine.submit_limit(Side::Buy, 100, 2));
  static_cast<void>(engine.submit_limit(Side::Sell, 102, 3));
  CHECK_FALSE(engine.cancel(12345));
  REQUIRE(engine.cancel(1));

  const auto tail = engine.events_since(1);
  REQUIRE(tail.size() == 2);
  CHECK(tail[0].sequence == 2);
  CHECK(tail[1].sequence == 3);
  CHECK(engine.events_since(3).empty());
}

TEST_CASE("moved engines retain valid independent book state",
          "[move][invariant]") {
  MatchingEngine source;
  static_cast<void>(source.submit_limit(Side::Buy, 100, 3));
  static_cast<void>(source.submit_limit(Side::Sell, 102, 4));
  const auto expected_snapshot = source.snapshot(10);

  MatchingEngine moved(std::move(source));
  CHECK(moved.snapshot(10) == expected_snapshot);
  CHECK(source.snapshot(10).bids.empty());
  CHECK(source.snapshot(10).asks.empty());
  static_cast<void>(source.submit_limit(Side::Buy, 99, 1));
  CHECK(source.resting_order_count() == 1);

  MatchingEngine assigned;
  static_cast<void>(assigned.submit_limit(Side::Sell, 200, 2));
  assigned = std::move(moved);
  CHECK(assigned.snapshot(10) == expected_snapshot);
  CHECK(moved.snapshot(10).bids.empty());
  CHECK(moved.snapshot(10).asks.empty());
  static_cast<void>(moved.submit_limit(Side::Sell, 201, 1));
  CHECK(moved.resting_order_count() == 1);
}

} // namespace
