#pragma once

#include "engine.hpp"

#include <cstddef>
#include <cstdint>
#include <stdexcept>

namespace lob::bench_support {

class MixedSteadyStateWorkload {
public:
  static constexpr std::size_t kPriceLevelsPerSide = 32;
  static constexpr std::size_t kSeedOrdersPerLevel = 4;
  static constexpr std::size_t kEventsPerCycle = 8;

  MixedSteadyStateWorkload() { seed_book(); }

  void step() {
    switch (next_event_) {
    case 0:
      require_cancel(tracked_bid_);
      observable_ ^= tracked_bid_;
      break;
    case 1:
      tracked_bid_ = engine_.submit_limit(Side::Buy, kDeepBid, 1);
      observable_ ^= tracked_bid_;
      break;
    case 2:
      require_cancel(tracked_ask_);
      observable_ ^= tracked_ask_;
      break;
    case 3:
      tracked_ask_ = engine_.submit_limit(Side::Sell, kDeepAsk, 1);
      observable_ ^= tracked_ask_;
      break;
    case 4:
      observable_ ^= engine_.submit_market(Side::Buy, 1);
      break;
    case 5:
      observable_ ^= engine_.submit_limit(Side::Sell, kBestAsk, 1);
      break;
    case 6:
      observable_ ^= engine_.submit_market(Side::Sell, 1);
      break;
    case 7:
      observable_ ^= engine_.submit_limit(Side::Buy, kBestBid, 1);
      break;
    default:
      throw std::logic_error("invalid benchmark workload position");
    }
    next_event_ = (next_event_ + 1) % kEventsPerCycle;
  }

  void run(std::size_t event_count) {
    for (std::size_t event = 0; event < event_count; ++event) {
      step();
    }
  }

  [[nodiscard]] std::uint64_t checksum() const noexcept {
    return observable_ ^ engine_.state_hash();
  }

private:
  static constexpr Price kBestBid = 10'000;
  static constexpr Price kBestAsk = 10'002;
  static constexpr Price kDeepBid =
      kBestBid - static_cast<Price>(kPriceLevelsPerSide - 1);
  static constexpr Price kDeepAsk =
      kBestAsk + static_cast<Price>(kPriceLevelsPerSide - 1);

  void seed_book() {
    for (std::size_t level = 0; level < kPriceLevelsPerSide; ++level) {
      const Price bid_price = kBestBid - static_cast<Price>(level);
      const Price ask_price = kBestAsk + static_cast<Price>(level);
      for (std::size_t order = 0; order < kSeedOrdersPerLevel; ++order) {
        const OrderId bid = engine_.submit_limit(Side::Buy, bid_price, 1);
        const OrderId ask = engine_.submit_limit(Side::Sell, ask_price, 1);
        if (level + 1 == kPriceLevelsPerSide && order == 0) {
          tracked_bid_ = bid;
          tracked_ask_ = ask;
        }
      }
    }
    if (tracked_bid_ == 0 || tracked_ask_ == 0) {
      throw std::logic_error(
          "benchmark workload failed to seed tracked orders");
    }
  }

  void require_cancel(OrderId id) {
    if (!engine_.cancel(id)) {
      throw std::logic_error("benchmark workload cancel unexpectedly failed");
    }
  }

  MatchingEngine engine_;
  OrderId tracked_bid_{};
  OrderId tracked_ask_{};
  std::uint64_t observable_{};
  std::size_t next_event_{};
};

} // namespace lob::bench_support
