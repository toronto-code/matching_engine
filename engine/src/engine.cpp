#include "engine.hpp"

#include <limits>
#include <stdexcept>
#include <utility>

namespace lob {

OrderId MatchingEngine::submit_limit(Side side, Price price, Qty quantity) {
  validate_submission(side, price, quantity, false);
  ensure_identifiers_available();

  const OrderId order_id = next_order_id_;
  const SeqNum sequence = next_sequence_;
  Order order{order_id, side, price, quantity, quantity, sequence};
  MatchResult result = book_.submit_limit(order);

  event_log_.append(Event{sequence, EventType::SubmitLimit, order_id, side,
                          price, quantity, result.executed_quantity,
                          result.residual_quantity});
  event_log_.append_trades(std::move(result.trades));
  ++next_order_id_;
  ++next_sequence_;
  return order_id;
}

OrderId MatchingEngine::submit_market(Side side, Qty quantity) {
  validate_submission(side, 0, quantity, true);
  ensure_identifiers_available();

  const OrderId order_id = next_order_id_;
  const SeqNum sequence = next_sequence_;
  Order order{order_id, side, 0, quantity, quantity, sequence};
  MatchResult result = book_.submit_market(order);

  event_log_.append(Event{sequence, EventType::SubmitMarket, order_id, side, 0,
                          quantity, result.executed_quantity,
                          result.residual_quantity});
  event_log_.append_trades(std::move(result.trades));
  ++next_order_id_;
  ++next_sequence_;
  return order_id;
}

bool MatchingEngine::cancel(OrderId id) {
  ensure_sequence_available();
  const std::optional<Order> canceled = book_.cancel(id);
  if (!canceled.has_value()) {
    return false;
  }

  const SeqNum sequence = next_sequence_;
  event_log_.append(Event{sequence, EventType::Cancel, canceled->id,
                          canceled->side, canceled->price,
                          canceled->remaining_quantity, 0, 0});
  ++next_sequence_;
  return true;
}

BookSnapshot MatchingEngine::snapshot(std::size_t depth) const {
  BookSnapshot result = book_.snapshot(depth);
  result.sequence = event_log_.last_sequence();
  return result;
}

std::vector<Event> MatchingEngine::events_since(SeqNum sequence) const {
  return event_log_.events_since(sequence);
}

std::vector<Trade> MatchingEngine::trades_since(SeqNum sequence) const {
  return event_log_.trades_since(sequence);
}

std::uint64_t MatchingEngine::state_hash() const noexcept {
  return book_.state_hash();
}

std::size_t MatchingEngine::resting_order_count() const noexcept {
  return book_.resting_order_count();
}

MatchingEngine MatchingEngine::replay(const std::vector<Event> &events) {
  MatchingEngine replayed;
  replayed.event_log_.reserve_events(events.size());

  SeqNum expected_sequence = 1;
  for (const Event &event : events) {
    if (event.sequence != expected_sequence) {
      throw std::invalid_argument(
          "replay requires a contiguous log beginning at sequence 1");
    }

    switch (event.type) {
    case EventType::SubmitLimit: {
      const OrderId replayed_id =
          replayed.submit_limit(event.side, event.price, event.quantity);
      if (replayed_id != event.order_id) {
        throw std::invalid_argument(
            "replayed limit order id does not match event log");
      }
      break;
    }
    case EventType::SubmitMarket: {
      const OrderId replayed_id =
          replayed.submit_market(event.side, event.quantity);
      if (replayed_id != event.order_id) {
        throw std::invalid_argument(
            "replayed market order id does not match event log");
      }
      break;
    }
    case EventType::Cancel:
      if (!replayed.cancel(event.order_id)) {
        throw std::invalid_argument(
            "replayed cancel references a non-resting order");
      }
      break;
    default:
      throw std::invalid_argument("event log contains an unknown event type");
    }

    if (replayed.event_log_.last_event() != event) {
      throw std::invalid_argument(
          "replayed event outcome differs from recorded outcome");
    }
    ++expected_sequence;
  }
  return replayed;
}

void MatchingEngine::validate_submission(Side side, Price price, Qty quantity,
                                         bool is_market) const {
  if (side != Side::Buy && side != Side::Sell) {
    throw std::invalid_argument("order side is invalid");
  }
  if (quantity == 0) {
    throw std::invalid_argument("order quantity must be positive");
  }
  if (is_market) {
    if (price != 0) {
      throw std::invalid_argument("market orders do not have a limit price");
    }
  } else if (price <= 0) {
    throw std::invalid_argument("limit price must be positive");
  }
}

void MatchingEngine::ensure_identifiers_available() const {
  ensure_sequence_available();
  if (next_order_id_ == std::numeric_limits<OrderId>::max()) {
    throw std::overflow_error("order id space exhausted");
  }
}

void MatchingEngine::ensure_sequence_available() const {
  if (next_sequence_ == std::numeric_limits<SeqNum>::max()) {
    throw std::overflow_error("event sequence space exhausted");
  }
}

} // namespace lob
