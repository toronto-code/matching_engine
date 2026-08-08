#include "event_log.hpp"

#include <algorithm>
#include <iterator>
#include <stdexcept>
#include <utility>

namespace lob {

void EventLog::append(Event event) {
  if (!events_.empty() && event.sequence <= events_.back().sequence) {
    throw std::logic_error("event sequences must be strictly increasing");
  }
  events_.push_back(event);
}

void EventLog::append_trades(std::vector<Trade> trades) {
  if (trades.empty()) {
    return;
  }
  if (!trades_.empty() && trades.front().sequence < trades_.back().sequence) {
    throw std::logic_error("trade sequences must be non-decreasing");
  }
  if (!std::is_sorted(trades.begin(), trades.end(),
                      [](const Trade &lhs, const Trade &rhs) {
                        return lhs.sequence < rhs.sequence;
                      })) {
    throw std::logic_error("trade sequences must be non-decreasing");
  }
  trades_.insert(trades_.end(), std::make_move_iterator(trades.begin()),
                 std::make_move_iterator(trades.end()));
}

std::vector<Event> EventLog::events_since(SeqNum sequence) const {
  const auto first = std::upper_bound(
      events_.begin(), events_.end(), sequence,
      [](SeqNum value, const Event &event) { return value < event.sequence; });
  return {first, events_.end()};
}

std::vector<Trade> EventLog::trades_since(SeqNum sequence) const {
  const auto first = std::upper_bound(
      trades_.begin(), trades_.end(), sequence,
      [](SeqNum value, const Trade &trade) { return value < trade.sequence; });
  return {first, trades_.end()};
}

const Event &EventLog::last_event() const {
  if (events_.empty()) {
    throw std::logic_error("event log is empty");
  }
  return events_.back();
}

SeqNum EventLog::last_sequence() const noexcept {
  return events_.empty() ? 0 : events_.back().sequence;
}

const std::vector<Event> &EventLog::events() const noexcept { return events_; }

const std::vector<Trade> &EventLog::trades() const noexcept { return trades_; }

void EventLog::reserve_events(std::size_t count) { events_.reserve(count); }

} // namespace lob
