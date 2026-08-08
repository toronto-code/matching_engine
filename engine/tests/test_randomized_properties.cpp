#include "engine.hpp"

#include <catch2/catch_test_macros.hpp>

#include <algorithm>
#include <array>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <random>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <vector>

namespace {

using lob::BookSnapshot;
using lob::Event;
using lob::EventType;
using lob::MatchingEngine;
using lob::Order;
using lob::OrderId;
using lob::Price;
using lob::PriceLevelSnapshot;
using lob::Qty;
using lob::SeqNum;
using lob::Side;
using lob::Trade;

struct ReferenceMatch {
  Qty executed_quantity{};
  Qty residual_quantity{};
  std::vector<Trade> trades;
};

class ReferenceBook {
public:
  ReferenceMatch submit_limit(OrderId id, Side side, Price price, Qty quantity,
                              SeqNum sequence) {
    Order taker{id, side, price, quantity, quantity, sequence};
    ReferenceMatch result = match(taker, true);
    if (taker.remaining_quantity != 0) {
      resting_.push_back(taker);
    }
    return result;
  }

  ReferenceMatch submit_market(OrderId id, Side side, Qty quantity,
                               SeqNum sequence) {
    Order taker{id, side, 0, quantity, quantity, sequence};
    return match(taker, false);
  }

  [[nodiscard]] std::pair<bool, Order> cancel(OrderId id) {
    const auto order_it =
        std::find_if(resting_.begin(), resting_.end(),
                     [id](const Order &order) { return order.id == id; });
    if (order_it == resting_.end()) {
      return {false, {}};
    }
    const Order canceled = *order_it;
    resting_.erase(order_it);
    return {true, canceled};
  }

  [[nodiscard]] Qty total_quantity() const {
    Qty total = 0;
    for (const Order &order : resting_) {
      total += order.remaining_quantity;
    }
    return total;
  }

  [[nodiscard]] std::size_t size() const noexcept { return resting_.size(); }

  [[nodiscard]] std::vector<OrderId> active_ids() const {
    std::vector<OrderId> result;
    result.reserve(resting_.size());
    for (const Order &order : resting_) {
      result.push_back(order.id);
    }
    return result;
  }

  [[nodiscard]] BookSnapshot snapshot(SeqNum sequence) const {
    BookSnapshot result;
    result.sequence = sequence;

    std::vector<Order> bids;
    std::vector<Order> asks;
    for (const Order &order : resting_) {
      (order.side == Side::Buy ? bids : asks).push_back(order);
    }

    std::sort(bids.begin(), bids.end(), [](const Order &lhs, const Order &rhs) {
      return lhs.price != rhs.price
                 ? lhs.price > rhs.price
                 : lhs.arrival_sequence < rhs.arrival_sequence;
    });
    std::sort(asks.begin(), asks.end(), [](const Order &lhs, const Order &rhs) {
      return lhs.price != rhs.price
                 ? lhs.price < rhs.price
                 : lhs.arrival_sequence < rhs.arrival_sequence;
    });

    append_levels(bids, result.bids);
    append_levels(asks, result.asks);
    return result;
  }

private:
  ReferenceMatch match(Order &taker, bool has_price_limit) {
    ReferenceMatch result;

    while (taker.remaining_quantity != 0) {
      auto best_maker = resting_.end();
      for (auto candidate = resting_.begin(); candidate != resting_.end();
           ++candidate) {
        if (candidate->side == taker.side ||
            !crosses(taker, *candidate, has_price_limit)) {
          continue;
        }
        if (best_maker == resting_.end() ||
            better_maker(taker.side, *candidate, *best_maker)) {
          best_maker = candidate;
        }
      }

      if (best_maker == resting_.end()) {
        break;
      }

      const Qty fill =
          std::min(taker.remaining_quantity, best_maker->remaining_quantity);
      result.trades.push_back(Trade{taker.arrival_sequence, best_maker->id,
                                    taker.id, best_maker->price, fill});
      taker.remaining_quantity -= fill;
      best_maker->remaining_quantity -= fill;
      if (best_maker->remaining_quantity == 0) {
        resting_.erase(best_maker);
      }
    }

    result.executed_quantity =
        taker.original_quantity - taker.remaining_quantity;
    result.residual_quantity = taker.remaining_quantity;
    return result;
  }

  static bool crosses(const Order &taker, const Order &maker,
                      bool has_price_limit) {
    if (!has_price_limit) {
      return true;
    }
    return taker.side == Side::Buy ? maker.price <= taker.price
                                   : maker.price >= taker.price;
  }

  static bool better_maker(Side taker_side, const Order &candidate,
                           const Order &current) {
    if (candidate.price == current.price) {
      return candidate.arrival_sequence < current.arrival_sequence;
    }
    return taker_side == Side::Buy ? candidate.price < current.price
                                   : candidate.price > current.price;
  }

  static void append_levels(const std::vector<Order> &orders,
                            std::vector<PriceLevelSnapshot> &levels) {
    for (const Order &order : orders) {
      if (levels.empty() || levels.back().price != order.price) {
        levels.push_back(PriceLevelSnapshot{order.price, 0, {}});
      }
      levels.back().total_quantity += order.remaining_quantity;
      levels.back().orders.push_back(order);
    }
  }

  std::vector<Order> resting_;
};

[[noreturn]] void property_failure(std::size_t operation,
                                   const std::string &reason) {
  throw std::runtime_error(reason + " after randomized operation " +
                           std::to_string(operation));
}

void require_property(bool condition, std::size_t operation,
                      const std::string &reason) {
  if (!condition) {
    property_failure(operation, reason);
  }
}

void verify_engine_state(const MatchingEngine &engine,
                         const ReferenceBook &reference,
                         SeqNum expected_sequence, Qty expected_total,
                         std::size_t operation) {
  const BookSnapshot actual =
      engine.snapshot(std::numeric_limits<std::size_t>::max());
  const BookSnapshot expected = reference.snapshot(expected_sequence);

  require_property(actual == expected, operation,
                   "engine state differs from reference model");
  require_property(engine.resting_order_count() == reference.size(), operation,
                   "resting order count is inconsistent");

  if (!actual.bids.empty() && !actual.asks.empty()) {
    require_property(actual.bids.front().price < actual.asks.front().price,
                     operation, "book is crossed");
  }

  Qty observed_total = 0;
  std::unordered_set<OrderId> observed_ids;
  const auto inspect_side = [&](const std::vector<PriceLevelSnapshot> &levels,
                                Side side) {
    for (const PriceLevelSnapshot &level : levels) {
      Qty level_total = 0;
      for (const Order &order : level.orders) {
        require_property(order.side == side, operation,
                         "order is stored on the wrong side");
        require_property(order.price == level.price, operation,
                         "order price differs from its level");
        require_property(order.remaining_quantity != 0 &&
                             order.remaining_quantity <=
                                 order.original_quantity,
                         operation, "resting quantity is invalid");
        require_property(observed_ids.insert(order.id).second, operation,
                         "resting order id appears more than once");
        level_total += order.remaining_quantity;
      }
      require_property(level_total == level.total_quantity, operation,
                       "price-level aggregate is inconsistent");
      observed_total += level_total;
    }
  };
  inspect_side(actual.bids, Side::Buy);
  inspect_side(actual.asks, Side::Sell);

  require_property(observed_total == expected_total, operation,
                   "resting quantity is not conserved");
  require_property(observed_total == reference.total_quantity(), operation,
                   "resting quantity differs from reference model");

  const auto active_ids = reference.active_ids();
  require_property(observed_ids.size() == active_ids.size(), operation,
                   "orphaned order-id count detected");
  for (OrderId id : active_ids) {
    require_property(observed_ids.contains(id), operation,
                     "reference-active order id is absent from book");
  }
}

void verify_event_and_trades(const MatchingEngine &engine,
                             SeqNum previous_sequence,
                             const Event &expected_event,
                             const std::vector<Trade> &expected_trades,
                             std::size_t operation) {
  const auto events = engine.events_since(previous_sequence);
  require_property(events.size() == 1, operation,
                   "accepted operation did not append one event");
  require_property(events.front() == expected_event, operation,
                   "event outcome differs from model");

  const auto trades = engine.trades_since(previous_sequence);
  require_property(trades == expected_trades, operation,
                   "trade sequence differs from model");
}

TEST_CASE("randomized commands agree with an independent reference model after "
          "every operation",
          "[property][randomized]") {
  constexpr std::size_t kOperationsPerSeed = 15'000;
  constexpr std::array<std::uint64_t, 4> kSeeds{
      0x0123'4567'89ab'cdefULL,
      0x5eed'f00d'cafe'babeULL,
      0xa11c'e55e'1020'3040ULL,
      0xffff'0000'1357'2468ULL,
  };

  std::size_t total_operations = 0;
  std::size_t limit_submissions = 0;
  std::size_t market_submissions = 0;
  std::size_t successful_cancels = 0;
  std::size_t failed_cancels = 0;

  for (std::uint64_t seed : kSeeds) {
    std::mt19937_64 random(seed);
    MatchingEngine engine;
    ReferenceBook reference;
    OrderId next_order_id = 1;
    SeqNum next_sequence = 1;

    for (std::size_t local_operation = 0; local_operation < kOperationsPerSeed;
         ++local_operation) {
      const std::size_t operation = total_operations + 1;
      const std::uint64_t command = random() % 100U;
      const Qty total_before = reference.total_quantity();
      Qty expected_total = total_before;

      if (command < 48U) {
        const Side side = (random() & 1U) == 0 ? Side::Buy : Side::Sell;
        const Price price = static_cast<Price>(970 + (random() % 61U));
        const Qty quantity = static_cast<Qty>(1 + (random() % 25U));
        const SeqNum sequence = next_sequence;
        const OrderId id = engine.submit_limit(side, price, quantity);
        require_property(id == next_order_id, operation,
                         "limit order id is not monotonic");

        const ReferenceMatch modeled =
            reference.submit_limit(id, side, price, quantity, sequence);
        const Event expected_event{sequence,
                                   EventType::SubmitLimit,
                                   id,
                                   side,
                                   price,
                                   quantity,
                                   modeled.executed_quantity,
                                   modeled.residual_quantity};
        verify_event_and_trades(engine, sequence - 1, expected_event,
                                modeled.trades, operation);

        expected_total = total_before - modeled.executed_quantity +
                         modeled.residual_quantity;
        ++next_order_id;
        ++next_sequence;
        ++limit_submissions;
      } else if (command < 73U) {
        const Side side = (random() & 1U) == 0 ? Side::Buy : Side::Sell;
        const Qty quantity = static_cast<Qty>(1 + (random() % 40U));
        const SeqNum sequence = next_sequence;
        const OrderId id = engine.submit_market(side, quantity);
        require_property(id == next_order_id, operation,
                         "market order id is not monotonic");

        const ReferenceMatch modeled =
            reference.submit_market(id, side, quantity, sequence);
        const Event expected_event{sequence,
                                   EventType::SubmitMarket,
                                   id,
                                   side,
                                   0,
                                   quantity,
                                   modeled.executed_quantity,
                                   modeled.residual_quantity};
        verify_event_and_trades(engine, sequence - 1, expected_event,
                                modeled.trades, operation);

        expected_total = total_before - modeled.executed_quantity;
        ++next_order_id;
        ++next_sequence;
        ++market_submissions;
      } else {
        const auto active_ids = reference.active_ids();
        const bool choose_existing =
            !active_ids.empty() && (random() % 5U != 0);
        const OrderId id = choose_existing
                               ? active_ids[static_cast<std::size_t>(
                                     random() % active_ids.size())]
                               : next_order_id + static_cast<OrderId>(
                                                     1 + (random() % 10'000U));

        const auto [modeled_success, canceled] = reference.cancel(id);
        const bool actual_success = engine.cancel(id);
        require_property(actual_success == modeled_success, operation,
                         "cancel result differs from model");

        if (modeled_success) {
          const SeqNum sequence = next_sequence;
          const Event expected_event{sequence,
                                     EventType::Cancel,
                                     canceled.id,
                                     canceled.side,
                                     canceled.price,
                                     canceled.remaining_quantity,
                                     0,
                                     0};
          verify_event_and_trades(engine, sequence - 1, expected_event, {},
                                  operation);
          expected_total = total_before - canceled.remaining_quantity;
          ++next_sequence;
          ++successful_cancels;
        } else {
          require_property(engine.events_since(next_sequence - 1).empty(),
                           operation, "failed cancel appended an event");
          require_property(engine.trades_since(next_sequence - 1).empty(),
                           operation, "failed cancel appended a trade");
          ++failed_cancels;
        }
      }

      verify_engine_state(engine, reference, next_sequence - 1, expected_total,
                          operation);
      ++total_operations;
    }
  }

  CHECK(total_operations == kOperationsPerSeed * kSeeds.size());
  CHECK(limit_submissions > 20'000);
  CHECK(market_submissions > 10'000);
  CHECK(successful_cancels > 5'000);
  CHECK(failed_cancels > 1'000);
}

} // namespace
