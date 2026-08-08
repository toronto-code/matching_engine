#pragma once

#include "order.hpp"

#include <cstddef>
#include <cstdint>
#include <vector>

namespace lob {

enum class EventType : std::uint8_t {
  SubmitLimit,
  SubmitMarket,
  Cancel,
};

struct Event {
  SeqNum sequence{};
  EventType type{};
  OrderId order_id{};
  Side side{};
  Price price{};
  Qty quantity{};
  Qty executed_quantity{};
  Qty residual_quantity{};

  bool operator==(const Event &) const = default;
};

class EventLog {
public:
  void append(Event event);
  void append_trades(std::vector<Trade> trades);

  [[nodiscard]] std::vector<Event> events_since(SeqNum sequence) const;
  [[nodiscard]] std::vector<Trade> trades_since(SeqNum sequence) const;
  [[nodiscard]] const Event &last_event() const;
  [[nodiscard]] SeqNum last_sequence() const noexcept;
  [[nodiscard]] const std::vector<Event> &events() const noexcept;
  [[nodiscard]] const std::vector<Trade> &trades() const noexcept;

  void reserve_events(std::size_t count);

private:
  std::vector<Event> events_;
  std::vector<Trade> trades_;
};

} // namespace lob
