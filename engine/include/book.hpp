#pragma once

#include "order.hpp"

#include <cstddef>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <memory_resource>
#include <optional>
#include <unordered_map>
#include <vector>

#ifndef LOB_USE_PMR_BOOK
#define LOB_USE_PMR_BOOK 0
#endif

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
  OrderBook();
  ~OrderBook();
  OrderBook(const OrderBook &) = delete;
  OrderBook &operator=(const OrderBook &) = delete;
  OrderBook(OrderBook &&other) noexcept;
  OrderBook &operator=(OrderBook &&other) noexcept;

  [[nodiscard]] MatchResult submit_limit(Order order);
  [[nodiscard]] MatchResult submit_market(Order order);
  [[nodiscard]] std::optional<Order> cancel(OrderId id);

  [[nodiscard]] BookSnapshot snapshot(std::size_t depth) const;
  [[nodiscard]] std::uint64_t state_hash() const noexcept;
  [[nodiscard]] bool contains(OrderId id) const noexcept;
  [[nodiscard]] bool is_uncrossed() const noexcept;
  [[nodiscard]] std::size_t resting_order_count() const noexcept;

private:
#if LOB_USE_PMR_BOOK
  using OrderQueue = std::pmr::list<Order>;
#else
  using OrderQueue = std::list<Order>;
#endif

  struct PriceLevel {
#if LOB_USE_PMR_BOOK
    explicit PriceLevel(std::pmr::memory_resource *memory) : orders(memory) {}
#endif

    Qty total_quantity{};
    OrderQueue orders;
  };

  struct OrderLocator {
    Side side{};
    Price price{};
    OrderQueue::iterator iterator;
  };

#if LOB_USE_PMR_BOOK
  using BidLevels = std::pmr::map<Price, PriceLevel, std::greater<Price>>;
  using AskLevels = std::pmr::map<Price, PriceLevel, std::less<Price>>;
  using ActiveOrders = std::pmr::unordered_map<OrderId, OrderLocator>;
#else
  using BidLevels = std::map<Price, PriceLevel, std::greater<Price>>;
  using AskLevels = std::map<Price, PriceLevel, std::less<Price>>;
  using ActiveOrders = std::unordered_map<OrderId, OrderLocator>;
#endif

  void validate_resting_capacity(Side side, Price price, Qty quantity) const;
  void rest(Order order);
  void match_buy(Order &taker, bool has_price_limit, MatchResult &result);
  void match_sell(Order &taker, bool has_price_limit, MatchResult &result);
  void debug_assert_uncrossed() const noexcept;

#if LOB_USE_PMR_BOOK
  std::shared_ptr<std::pmr::unsynchronized_pool_resource> book_memory_;
#endif
  BidLevels bids_;
  AskLevels asks_;
  ActiveOrders active_orders_;
};

} // namespace lob
