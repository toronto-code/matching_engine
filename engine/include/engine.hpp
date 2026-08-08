#pragma once

#include "book.hpp"
#include "event_log.hpp"
#include "order.hpp"

#include <cstddef>
#include <cstdint>
#include <vector>

namespace lob {

class MatchingEngine {
public:
  MatchingEngine() = default;
  MatchingEngine(const MatchingEngine &) = delete;
  MatchingEngine &operator=(const MatchingEngine &) = delete;
  MatchingEngine(MatchingEngine &&) noexcept = default;
  MatchingEngine &operator=(MatchingEngine &&) noexcept = default;

  [[nodiscard]] OrderId submit_limit(Side side, Price price, Qty quantity);
  [[nodiscard]] OrderId submit_market(Side side, Qty quantity);
  [[nodiscard]] bool cancel(OrderId id);

  [[nodiscard]] BookSnapshot snapshot(std::size_t depth) const;
  [[nodiscard]] std::vector<Event> events_since(SeqNum sequence) const;
  [[nodiscard]] std::vector<Trade> trades_since(SeqNum sequence) const;
  [[nodiscard]] std::uint64_t state_hash() const noexcept;
  [[nodiscard]] std::size_t resting_order_count() const noexcept;

  [[nodiscard]] static MatchingEngine replay(const std::vector<Event> &events);

private:
  void validate_submission(Side side, Price price, Qty quantity,
                           bool is_market) const;
  void ensure_identifiers_available() const;
  void ensure_sequence_available() const;

  OrderBook book_;
  EventLog event_log_;
  OrderId next_order_id_{1};
  SeqNum next_sequence_{1};
};

} // namespace lob
