#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <random>
#include <stdexcept>
#include <vector>

namespace {

using lob::Event;
using lob::MatchingEngine;
using lob::opposite;
using lob::OrderId;
using lob::Price;
using lob::Qty;
using lob::Side;

MatchingEngine run_seeded_log(std::uint64_t seed, std::size_t cycles) {
  std::mt19937_64 random(seed);
  MatchingEngine engine;
  for (std::size_t cycle = 0; cycle < cycles; ++cycle) {
    const Side resting_side = (random() & 1U) == 0 ? Side::Buy : Side::Sell;
    const Price price = static_cast<Price>(100 + (random() % 2'000U));
    const Qty first_quantity = static_cast<Qty>(1 + (random() % 31U));
    const Qty second_quantity = static_cast<Qty>(2 + (random() % 30U));
    const Qty partial_second =
        static_cast<Qty>(1 + (random() % (second_quantity - 1)));

    static_cast<void>(engine.submit_limit(resting_side, price, first_quantity));
    const OrderId second =
        engine.submit_limit(resting_side, price, second_quantity);
    static_cast<void>(engine.submit_market(opposite(resting_side),
                                           first_quantity + partial_second));
    if (!engine.cancel(second)) {
      throw std::logic_error("deterministic log cancel unexpectedly failed");
    }
  }
  return engine;
}

TEST_CASE("replay reproduces events, trades, snapshot, and full-state hash",
          "[replay]") {
  MatchingEngine live;
  const OrderId bid = live.submit_limit(Side::Buy, 100, 7);
  static_cast<void>(live.submit_limit(Side::Sell, 103, 4));
  static_cast<void>(live.submit_limit(Side::Sell, 102, 6));
  static_cast<void>(live.submit_market(Side::Buy, 8));
  REQUIRE(live.cancel(bid));
  static_cast<void>(live.submit_limit(Side::Buy, 99, 5));

  const std::vector<Event> events = live.events_since(0);
  MatchingEngine replayed = MatchingEngine::replay(events);

  CHECK(replayed.state_hash() == live.state_hash());
  CHECK(replayed.snapshot(100) == live.snapshot(100));
  CHECK(replayed.events_since(0) == events);
  CHECK(replayed.trades_since(0) == live.trades_since(0));
}

TEST_CASE("replay rejects gaps and tampered derived outcomes",
          "[replay][validation]") {
  MatchingEngine live;
  static_cast<void>(live.submit_limit(Side::Sell, 100, 5));
  static_cast<void>(live.submit_market(Side::Buy, 2));

  auto events = live.events_since(0);
  events[1].sequence = 3;
  REQUIRE_THROWS_AS(MatchingEngine::replay(events), std::invalid_argument);

  events = live.events_since(0);
  ++events[1].executed_quantity;
  REQUIRE_THROWS_AS(MatchingEngine::replay(events), std::invalid_argument);
}

TEST_CASE("replay matches several non-terminal intermediate checkpoints",
          "[replay][checkpoint]") {
  constexpr std::array<std::size_t, 8> kCheckpoints{1,  2,   3,     4,
                                                    39, 402, 1'003, 4'999};
  std::size_t next_checkpoint = 0;
  std::mt19937_64 random(0x91a7'5eed'1234'9876ULL);
  MatchingEngine live;

  const auto check_if_due = [&] {
    const auto sequence = live.snapshot(0).sequence;
    if (next_checkpoint == kCheckpoints.size() ||
        sequence != kCheckpoints[next_checkpoint]) {
      return;
    }
    const std::vector<Event> prefix = live.events_since(0);
    const MatchingEngine replayed = MatchingEngine::replay(prefix);
    CHECK(replayed.state_hash() == live.state_hash());
    CHECK(replayed.snapshot(100) == live.snapshot(100));
    CHECK(replayed.events_since(0) == prefix);
    CHECK(replayed.trades_since(0) == live.trades_since(0));
    ++next_checkpoint;
  };

  for (std::size_t cycle = 0; cycle < 1'250; ++cycle) {
    const Side side = (random() & 1U) == 0 ? Side::Buy : Side::Sell;
    const Price price = static_cast<Price>(500 + (random() % 2'000U));
    const Qty first_quantity = static_cast<Qty>(1 + (random() % 20U));
    const Qty second_quantity = static_cast<Qty>(2 + (random() % 20U));
    const Qty partial =
        static_cast<Qty>(1 + (random() % (second_quantity - 1)));

    static_cast<void>(live.submit_limit(side, price, first_quantity));
    check_if_due();
    const OrderId second = live.submit_limit(side, price, second_quantity);
    check_if_due();
    static_cast<void>(
        live.submit_market(opposite(side), first_quantity + partial));
    check_if_due();
    REQUIRE(live.cancel(second));
    check_if_due();
  }
  CHECK(next_checkpoint == kCheckpoints.size());
}

TEST_CASE("identical seeded live runs produce identical complete logs",
          "[replay][determinism]") {
  const MatchingEngine first = run_seeded_log(0xdecaf'bad5'eedULL, 2'500);
  const MatchingEngine second = run_seeded_log(0xdecaf'bad5'eedULL, 2'500);

  CHECK(first.events_since(0) == second.events_since(0));
  CHECK(first.trades_since(0) == second.trades_since(0));
  CHECK(first.snapshot(10) == second.snapshot(10));
  CHECK(first.state_hash() == second.state_hash());
}

TEST_CASE("one million randomized events replay bit-identically",
          "[replay][stress][million-events]") {
  constexpr std::size_t kCycles = 250'000;
  constexpr std::size_t kExpectedEvents = 1'000'000;
  constexpr std::uint64_t kSeed = 0x5eed'c0de'1234'5678ULL;

  std::mt19937_64 random(kSeed);
  MatchingEngine live;

  for (std::size_t cycle = 0; cycle < kCycles; ++cycle) {
    const Side resting_side = (random() & 1U) == 0 ? Side::Buy : Side::Sell;
    const Price price = static_cast<Price>(100 + (random() % 10'000U));
    const Qty first_quantity = static_cast<Qty>(1 + (random() % 31U));
    const Qty second_quantity = static_cast<Qty>(2 + (random() % 30U));
    const Qty partial_second =
        static_cast<Qty>(1 + (random() % (second_quantity - 1)));

    static_cast<void>(live.submit_limit(resting_side, price, first_quantity));
    const OrderId second =
        live.submit_limit(resting_side, price, second_quantity);
    static_cast<void>(live.submit_market(opposite(resting_side),
                                         first_quantity + partial_second));

    if (cycle + 1 < kCycles) {
      if (!live.cancel(second)) {
        throw std::logic_error("constructed stress cancel unexpectedly failed");
      }
    } else {
      const Price non_crossing_price =
          resting_side == Side::Sell ? price - 1 : price + 1;
      static_cast<void>(
          live.submit_limit(opposite(resting_side), non_crossing_price,
                            static_cast<Qty>(1 + (random() % 32U))));
    }
  }

  const std::vector<Event> events = live.events_since(0);
  const auto live_trades = live.trades_since(0);
  REQUIRE(events.size() == kExpectedEvents);
  REQUIRE(live_trades.size() == kCycles * 2);
  REQUIRE(live.resting_order_count() == 2);

  MatchingEngine replayed = MatchingEngine::replay(events);
  CHECK(replayed.state_hash() == live.state_hash());
  CHECK(replayed.snapshot(8) == live.snapshot(8));

  const auto replayed_events = replayed.events_since(0);
  REQUIRE(replayed_events.size() == events.size());
  CHECK(std::equal(replayed_events.begin(), replayed_events.end(),
                   events.begin()));

  const auto replayed_trades = replayed.trades_since(0);
  REQUIRE(replayed_trades.size() == live_trades.size());
  CHECK(std::equal(replayed_trades.begin(), replayed_trades.end(),
                   live_trades.begin()));
}

} // namespace
