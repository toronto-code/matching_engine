#pragma once

#include <cstdint>
#include <string_view>

namespace lob {

using OrderId = std::uint64_t;
using SeqNum = std::uint64_t;
using Price = std::int64_t;
using Qty = std::uint64_t;

enum class Side : std::uint8_t {
  Buy,
  Sell,
};

[[nodiscard]] constexpr Side opposite(Side side) noexcept {
  return side == Side::Buy ? Side::Sell : Side::Buy;
}

[[nodiscard]] std::string_view to_string(Side side) noexcept;

struct Order {
  OrderId id{};
  Side side{};
  Price price{};
  Qty original_quantity{};
  Qty remaining_quantity{};
  SeqNum arrival_sequence{};

  bool operator==(const Order &) const = default;
};

struct Trade {
  SeqNum sequence{};
  OrderId maker_order_id{};
  OrderId taker_order_id{};
  Price price{};
  Qty quantity{};

  bool operator==(const Trade &) const = default;
};

} // namespace lob
