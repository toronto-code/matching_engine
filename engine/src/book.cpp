#include "book.hpp"

#include <algorithm>
#include <cassert>
#include <iterator>
#include <limits>
#include <new>
#include <stdexcept>
#include <utility>

namespace lob {
namespace {

constexpr std::uint64_t kFnvOffsetBasis = 14695981039346656037ULL;
constexpr std::uint64_t kFnvPrime = 1099511628211ULL;

void hash_u64(std::uint64_t &hash, std::uint64_t value) noexcept {
  for (unsigned int byte = 0; byte < 8; ++byte) {
    hash ^= value & 0xffU;
    hash *= kFnvPrime;
    value >>= 8U;
  }
}

void hash_order(std::uint64_t &hash, const Order &order) noexcept {
  hash_u64(hash, order.id);
  hash_u64(hash, static_cast<std::uint64_t>(order.side));
  hash_u64(hash, static_cast<std::uint64_t>(order.price));
  hash_u64(hash, order.original_quantity);
  hash_u64(hash, order.remaining_quantity);
  hash_u64(hash, order.arrival_sequence);
}

} // namespace

#if LOB_USE_PMR_BOOK

OrderBook::OrderBook()
    : book_memory_(std::make_shared<std::pmr::unsynchronized_pool_resource>()),
      bids_(std::greater<Price>{}, book_memory_.get()),
      asks_(std::less<Price>{}, book_memory_.get()),
      active_orders_(book_memory_.get()) {}

OrderBook::~OrderBook() = default;

OrderBook::OrderBook(OrderBook &&other) noexcept
    : book_memory_(other.book_memory_), bids_(std::move(other.bids_)),
      asks_(std::move(other.asks_)),
      active_orders_(std::move(other.active_orders_)) {}

OrderBook &OrderBook::operator=(OrderBook &&other) noexcept {
  if (this != &other) {
    this->~OrderBook();
    new (this) OrderBook(std::move(other));
  }
  return *this;
}

#else

OrderBook::OrderBook() = default;
OrderBook::~OrderBook() = default;
OrderBook::OrderBook(OrderBook &&other) noexcept = default;
OrderBook &OrderBook::operator=(OrderBook &&other) noexcept = default;

#endif

MatchResult OrderBook::submit_limit(Order order) {
  if ((order.side != Side::Buy && order.side != Side::Sell) ||
      order.price <= 0 || order.original_quantity == 0 ||
      order.original_quantity != order.remaining_quantity) {
    throw std::invalid_argument("invalid limit order");
  }

  Qty projected_residual = order.remaining_quantity;
  if (order.side == Side::Buy) {
    for (const auto &[price, level] : asks_) {
      if (price > order.price || projected_residual == 0) {
        break;
      }
      projected_residual -= std::min(projected_residual, level.total_quantity);
    }
  } else {
    for (const auto &[price, level] : bids_) {
      if (price < order.price || projected_residual == 0) {
        break;
      }
      projected_residual -= std::min(projected_residual, level.total_quantity);
    }
  }
  validate_resting_capacity(order.side, order.price, projected_residual);

  MatchResult result;
  if (order.side == Side::Buy) {
    match_buy(order, true, result);
  } else {
    match_sell(order, true, result);
  }

  result.executed_quantity = order.original_quantity - order.remaining_quantity;
  result.residual_quantity = order.remaining_quantity;
  if (order.remaining_quantity != 0) {
    rest(std::move(order));
  }
  debug_assert_uncrossed();
  return result;
}

MatchResult OrderBook::submit_market(Order order) {
  if ((order.side != Side::Buy && order.side != Side::Sell) ||
      order.price != 0 || order.original_quantity == 0 ||
      order.original_quantity != order.remaining_quantity) {
    throw std::invalid_argument("invalid market order");
  }

  MatchResult result;
  if (order.side == Side::Buy) {
    match_buy(order, false, result);
  } else {
    match_sell(order, false, result);
  }
  result.executed_quantity = order.original_quantity - order.remaining_quantity;
  result.residual_quantity = order.remaining_quantity;
  debug_assert_uncrossed();
  return result;
}

std::optional<Order> OrderBook::cancel(OrderId id) {
  const auto locator_it = active_orders_.find(id);
  if (locator_it == active_orders_.end()) {
    return std::nullopt;
  }

  const OrderLocator locator = locator_it->second;
  const Order canceled = *locator.iterator;

  if (locator.side == Side::Buy) {
    const auto level_it = bids_.find(locator.price);
    assert(level_it != bids_.end());
    PriceLevel &level = level_it->second;
    assert(level.total_quantity >= canceled.remaining_quantity);
    level.total_quantity -= canceled.remaining_quantity;
    debug_assert_uncrossed();
    level.orders.erase(locator.iterator);
    debug_assert_uncrossed();
    active_orders_.erase(locator_it);
    debug_assert_uncrossed();
    if (level.orders.empty()) {
      bids_.erase(level_it);
      debug_assert_uncrossed();
    }
  } else {
    const auto level_it = asks_.find(locator.price);
    assert(level_it != asks_.end());
    PriceLevel &level = level_it->second;
    assert(level.total_quantity >= canceled.remaining_quantity);
    level.total_quantity -= canceled.remaining_quantity;
    debug_assert_uncrossed();
    level.orders.erase(locator.iterator);
    debug_assert_uncrossed();
    active_orders_.erase(locator_it);
    debug_assert_uncrossed();
    if (level.orders.empty()) {
      asks_.erase(level_it);
      debug_assert_uncrossed();
    }
  }

  debug_assert_uncrossed();
  return canceled;
}

BookSnapshot OrderBook::snapshot(std::size_t depth) const {
  BookSnapshot result;
  result.bids.reserve(std::min(depth, bids_.size()));
  result.asks.reserve(std::min(depth, asks_.size()));

  std::size_t levels_copied = 0;
  for (const auto &[price, level] : bids_) {
    if (levels_copied == depth) {
      break;
    }
    PriceLevelSnapshot snapshot_level;
    snapshot_level.price = price;
    snapshot_level.total_quantity = level.total_quantity;
    snapshot_level.orders.assign(level.orders.begin(), level.orders.end());
    result.bids.push_back(std::move(snapshot_level));
    ++levels_copied;
  }

  levels_copied = 0;
  for (const auto &[price, level] : asks_) {
    if (levels_copied == depth) {
      break;
    }
    PriceLevelSnapshot snapshot_level;
    snapshot_level.price = price;
    snapshot_level.total_quantity = level.total_quantity;
    snapshot_level.orders.assign(level.orders.begin(), level.orders.end());
    result.asks.push_back(std::move(snapshot_level));
    ++levels_copied;
  }
  return result;
}

std::uint64_t OrderBook::state_hash() const noexcept {
  std::uint64_t hash = kFnvOffsetBasis;

  hash_u64(hash, 0x42494453U); // "BIDS"
  hash_u64(hash, static_cast<std::uint64_t>(bids_.size()));
  for (const auto &[price, level] : bids_) {
    hash_u64(hash, static_cast<std::uint64_t>(price));
    hash_u64(hash, level.total_quantity);
    hash_u64(hash, static_cast<std::uint64_t>(level.orders.size()));
    for (const Order &order : level.orders) {
      hash_order(hash, order);
    }
  }

  hash_u64(hash, 0x41534b53U); // "ASKS"
  hash_u64(hash, static_cast<std::uint64_t>(asks_.size()));
  for (const auto &[price, level] : asks_) {
    hash_u64(hash, static_cast<std::uint64_t>(price));
    hash_u64(hash, level.total_quantity);
    hash_u64(hash, static_cast<std::uint64_t>(level.orders.size()));
    for (const Order &order : level.orders) {
      hash_order(hash, order);
    }
  }
  return hash;
}

bool OrderBook::contains(OrderId id) const noexcept {
  return active_orders_.contains(id);
}

bool OrderBook::is_uncrossed() const noexcept {
  return bids_.empty() || asks_.empty() ||
         bids_.begin()->first < asks_.begin()->first;
}

std::size_t OrderBook::resting_order_count() const noexcept {
  return active_orders_.size();
}

void OrderBook::validate_resting_capacity(Side side, Price price,
                                          Qty quantity) const {
  if (quantity == 0) {
    return;
  }
  Qty current_quantity = 0;
  if (side == Side::Buy) {
    const auto level_it = bids_.find(price);
    if (level_it != bids_.end()) {
      current_quantity = level_it->second.total_quantity;
    }
  } else {
    const auto level_it = asks_.find(price);
    if (level_it != asks_.end()) {
      current_quantity = level_it->second.total_quantity;
    }
  }

  if (quantity > std::numeric_limits<Qty>::max() - current_quantity) {
    throw std::overflow_error("price-level quantity overflow");
  }
}

void OrderBook::rest(Order order) {
  assert(order.remaining_quantity != 0);
  if (active_orders_.contains(order.id)) {
    throw std::logic_error("duplicate active order id");
  }

  if (order.side == Side::Buy) {
#if LOB_USE_PMR_BOOK
    auto [level_it, inserted] =
        bids_.try_emplace(order.price, book_memory_.get());
#else
    auto [level_it, inserted] = bids_.try_emplace(order.price);
#endif
    (void)inserted;
    debug_assert_uncrossed();
    PriceLevel &level = level_it->second;
    level.orders.push_back(std::move(order));
    debug_assert_uncrossed();
    auto order_it = std::prev(level.orders.end());
    level.total_quantity += order_it->remaining_quantity;
    debug_assert_uncrossed();
    const auto [locator_it, locator_inserted] = active_orders_.emplace(
        order_it->id, OrderLocator{Side::Buy, level_it->first, order_it});
    (void)locator_it;
    (void)locator_inserted;
    assert(locator_inserted);
    debug_assert_uncrossed();
  } else {
#if LOB_USE_PMR_BOOK
    auto [level_it, inserted] =
        asks_.try_emplace(order.price, book_memory_.get());
#else
    auto [level_it, inserted] = asks_.try_emplace(order.price);
#endif
    (void)inserted;
    debug_assert_uncrossed();
    PriceLevel &level = level_it->second;
    level.orders.push_back(std::move(order));
    debug_assert_uncrossed();
    auto order_it = std::prev(level.orders.end());
    level.total_quantity += order_it->remaining_quantity;
    debug_assert_uncrossed();
    const auto [locator_it, locator_inserted] = active_orders_.emplace(
        order_it->id, OrderLocator{Side::Sell, level_it->first, order_it});
    (void)locator_it;
    (void)locator_inserted;
    assert(locator_inserted);
    debug_assert_uncrossed();
  }
}

void OrderBook::match_buy(Order &taker, bool has_price_limit,
                          MatchResult &result) {
  while (taker.remaining_quantity != 0 && !asks_.empty()) {
    auto level_it = asks_.begin();
    if (has_price_limit && level_it->first > taker.price) {
      break;
    }
    PriceLevel &level = level_it->second;

    while (taker.remaining_quantity != 0 && !level.orders.empty()) {
      Order &maker = level.orders.front();
      const Qty fill_quantity =
          std::min(taker.remaining_quantity, maker.remaining_quantity);
      result.trades.push_back(Trade{taker.arrival_sequence, maker.id, taker.id,
                                    maker.price, fill_quantity});

      taker.remaining_quantity -= fill_quantity;
      maker.remaining_quantity -= fill_quantity;
      level.total_quantity -= fill_quantity;
      debug_assert_uncrossed();

      if (maker.remaining_quantity == 0) {
        active_orders_.erase(maker.id);
        debug_assert_uncrossed();
        level.orders.pop_front();
        debug_assert_uncrossed();
      }
    }

    if (level.orders.empty()) {
      asks_.erase(level_it);
      debug_assert_uncrossed();
    }
  }
}

void OrderBook::match_sell(Order &taker, bool has_price_limit,
                           MatchResult &result) {
  while (taker.remaining_quantity != 0 && !bids_.empty()) {
    auto level_it = bids_.begin();
    if (has_price_limit && level_it->first < taker.price) {
      break;
    }
    PriceLevel &level = level_it->second;

    while (taker.remaining_quantity != 0 && !level.orders.empty()) {
      Order &maker = level.orders.front();
      const Qty fill_quantity =
          std::min(taker.remaining_quantity, maker.remaining_quantity);
      result.trades.push_back(Trade{taker.arrival_sequence, maker.id, taker.id,
                                    maker.price, fill_quantity});

      taker.remaining_quantity -= fill_quantity;
      maker.remaining_quantity -= fill_quantity;
      level.total_quantity -= fill_quantity;
      debug_assert_uncrossed();

      if (maker.remaining_quantity == 0) {
        active_orders_.erase(maker.id);
        debug_assert_uncrossed();
        level.orders.pop_front();
        debug_assert_uncrossed();
      }
    }

    if (level.orders.empty()) {
      bids_.erase(level_it);
      debug_assert_uncrossed();
    }
  }
}

void OrderBook::debug_assert_uncrossed() const noexcept {
#ifndef NDEBUG
  assert(is_uncrossed());
#endif
}

} // namespace lob
