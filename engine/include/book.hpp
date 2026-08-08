#pragma once

#include "order.hpp"

#include <cstddef>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <optional>
#include <unordered_map>
#include <vector>

namespace lob {

struct PriceLevelSnapshot {
  Price price{};
  Qty total_quantity{};
  std::vector<Order> orders;

  bool operator==(const PriceLevelSnapshot &) const = default;
};

struct BookSnapshot {
  SeqNum sequence{};
  std::vector<PriceLevelSnapshot> bids;
  std::vector<PriceLevelSnapshot> asks;

  bool operator==(const BookSnapshot &) const = default;
};

struct MatchResult {
  Qty executed_quantity{};
  Qty residual_quantity{};
  std::vector<Trade> trades;
};

class OrderBook {
public:
  [[nodiscard]] MatchResult submit_limit(Order order);
  [[nodiscard]] MatchResult submit_market(Order order);
  [[nodiscard]] std::optional<Order> cancel(OrderId id);

  [[nodiscard]] BookSnapshot snapshot(std::size_t depth) const;
  [[nodiscard]] std::uint64_t state_hash() const noexcept;
  [[nodiscard]] bool contains(OrderId id) const noexcept;
  [[nodiscard]] bool is_uncrossed() const noexcept;
  [[nodiscard]] std::size_t resting_order_count() const noexcept;

private:
  using OrderQueue = std::list<Order>;

  struct PriceLevel {
    Qty total_quantity{};
    OrderQueue orders;
  };

  struct OrderLocator {
    Side side{};
    Price price{};
    OrderQueue::iterator iterator;
  };

  using BidLevels = std::map<Price, PriceLevel, std::greater<Price>>;
  using AskLevels = std::map<Price, PriceLevel, std::less<Price>>;

  void validate_resting_capacity(Side side, Price price, Qty quantity) const;
  void rest(Order order);
  void match_buy(Order &taker, bool has_price_limit, MatchResult &result);
  void match_sell(Order &taker, bool has_price_limit, MatchResult &result);
  void debug_assert_uncrossed() const noexcept;

  BidLevels bids_;
  AskLevels asks_;
  std::unordered_map<OrderId, OrderLocator> active_orders_;
};

} // namespace lob
