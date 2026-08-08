#include "engine.hpp"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <limits>
#include <unordered_set>
#include <vector>

namespace {

using lob::BookSnapshot;
using lob::Event;
using lob::EventType;
using lob::MatchingEngine;
using lob::Order;
using lob::OrderId;
using lob::PriceLevelSnapshot;
using lob::Qty;
using lob::Side;
using lob::Trade;

class ByteStream {
public:
  ByteStream(const std::uint8_t *data, std::size_t size)
      : data_(data), size_(size) {}

  [[nodiscard]] bool has_command() const noexcept {
    return size_ - position_ >= 8;
  }

  std::uint8_t take_byte() noexcept { return data_[position_++]; }

  std::uint16_t take_u16() noexcept {
    const std::uint16_t low = take_byte();
    const std::uint16_t high = take_byte();
    return static_cast<std::uint16_t>(low |
                                      static_cast<std::uint16_t>(high << 8U));
  }

private:
  const std::uint8_t *data_;
  std::size_t size_;
  std::size_t position_{};
};

[[noreturn]] void fail() { std::abort(); }

void fuzz_require(bool condition) {
  if (!condition) {
    fail();
  }
}

std::vector<OrderId> collect_resting_ids(const BookSnapshot &snapshot) {
  std::vector<OrderId> result;
  for (const PriceLevelSnapshot &level : snapshot.bids) {
    for (const Order &order : level.orders) {
      result.push_back(order.id);
    }
  }
  for (const PriceLevelSnapshot &level : snapshot.asks) {
    for (const Order &order : level.orders) {
      result.push_back(order.id);
    }
  }
  return result;
}

void validate_level_side(const std::vector<PriceLevelSnapshot> &levels,
                         Side side, bool descending,
                         std::unordered_set<OrderId> &ids,
                         Qty &total_quantity) {
  for (std::size_t level_index = 0; level_index < levels.size();
       ++level_index) {
    const PriceLevelSnapshot &level = levels[level_index];
    fuzz_require(level.price > 0);
    fuzz_require(!level.orders.empty());
    if (level_index != 0) {
      fuzz_require(descending ? levels[level_index - 1].price > level.price
                              : levels[level_index - 1].price < level.price);
    }

    Qty observed_level_quantity = 0;
    lob::SeqNum previous_arrival = 0;
    for (const Order &order : level.orders) {
      fuzz_require(order.id != 0);
      fuzz_require(order.side == side);
      fuzz_require(order.price == level.price);
      fuzz_require(order.original_quantity != 0);
      fuzz_require(order.remaining_quantity != 0);
      fuzz_require(order.remaining_quantity <= order.original_quantity);
      fuzz_require(order.arrival_sequence > previous_arrival);
      fuzz_require(ids.insert(order.id).second);
      observed_level_quantity += order.remaining_quantity;
      previous_arrival = order.arrival_sequence;
    }
    fuzz_require(observed_level_quantity == level.total_quantity);
    total_quantity += observed_level_quantity;
  }
}

void validate_engine(const MatchingEngine &engine) {
  const BookSnapshot snapshot =
      engine.snapshot(std::numeric_limits<std::size_t>::max());
  fuzz_require(snapshot.bids.empty() || snapshot.asks.empty() ||
               snapshot.bids.front().price < snapshot.asks.front().price);

  std::unordered_set<OrderId> ids;
  Qty total_quantity = 0;
  validate_level_side(snapshot.bids, Side::Buy, true, ids, total_quantity);
  validate_level_side(snapshot.asks, Side::Sell, false, ids, total_quantity);
  fuzz_require(ids.size() == engine.resting_order_count());
  (void)total_quantity;

  const std::vector<Event> events = engine.events_since(0);
  fuzz_require(snapshot.sequence == events.size());
  for (std::size_t index = 0; index < events.size(); ++index) {
    const Event &event = events[index];
    fuzz_require(event.sequence == index + 1);
    fuzz_require(event.order_id != 0);
    switch (event.type) {
    case EventType::SubmitLimit:
      fuzz_require(event.price > 0);
      fuzz_require(event.quantity != 0);
      fuzz_require(event.executed_quantity + event.residual_quantity ==
                   event.quantity);
      break;
    case EventType::SubmitMarket:
      fuzz_require(event.price == 0);
      fuzz_require(event.quantity != 0);
      fuzz_require(event.executed_quantity + event.residual_quantity ==
                   event.quantity);
      break;
    case EventType::Cancel:
      fuzz_require(event.price > 0);
      fuzz_require(event.quantity != 0);
      fuzz_require(event.executed_quantity == 0);
      fuzz_require(event.residual_quantity == 0);
      break;
    default:
      fail();
    }
  }

  const std::vector<Trade> trades = engine.trades_since(0);
  lob::SeqNum previous_trade_sequence = 0;
  for (const Trade &trade : trades) {
    fuzz_require(trade.sequence >= previous_trade_sequence);
    fuzz_require(trade.sequence != 0 && trade.sequence <= snapshot.sequence);
    fuzz_require(trade.maker_order_id != 0);
    fuzz_require(trade.taker_order_id != 0);
    fuzz_require(trade.maker_order_id != trade.taker_order_id);
    fuzz_require(trade.price > 0);
    fuzz_require(trade.quantity != 0);
    previous_trade_sequence = trade.sequence;
  }
}

} // namespace

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t *data,
                                      std::size_t size) {
  ByteStream bytes(data, size);
  MatchingEngine engine;

  while (bytes.has_command()) {
    const std::uint8_t opcode = bytes.take_byte();
    const Side side = (bytes.take_byte() & 1U) == 0 ? Side::Buy : Side::Sell;
    const auto raw_price = bytes.take_u16();
    const auto raw_quantity = bytes.take_u16();
    const auto selector = bytes.take_u16();

    const auto price = static_cast<lob::Price>(1 + (raw_price % 4'096U));
    const Qty quantity = static_cast<Qty>(1 + (raw_quantity % 256U));

    switch (opcode % 3U) {
    case 0:
      static_cast<void>(engine.submit_limit(side, price, quantity));
      break;
    case 1:
      static_cast<void>(engine.submit_market(side, quantity));
      break;
    case 2: {
      const BookSnapshot snapshot =
          engine.snapshot(std::numeric_limits<std::size_t>::max());
      const std::vector<OrderId> active_ids = collect_resting_ids(snapshot);
      const bool choose_active = !active_ids.empty() && (selector & 1U) != 0;
      const OrderId id = choose_active
                             ? active_ids[selector % active_ids.size()]
                             : static_cast<OrderId>(selector);
      static_cast<void>(engine.cancel(id));
      break;
    }
    default:
      fail();
    }
    validate_engine(engine);
  }

  const std::vector<Event> events = engine.events_since(0);
  MatchingEngine replayed = MatchingEngine::replay(events);
  fuzz_require(replayed.state_hash() == engine.state_hash());
  fuzz_require(replayed.snapshot(std::numeric_limits<std::size_t>::max()) ==
               engine.snapshot(std::numeric_limits<std::size_t>::max()));
  fuzz_require(replayed.events_since(0) == events);
  fuzz_require(replayed.trades_since(0) == engine.trades_since(0));
  return 0;
}
