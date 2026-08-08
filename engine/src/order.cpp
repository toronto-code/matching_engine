#include "order.hpp"

namespace lob {

std::string_view to_string(Side side) noexcept {
  return side == Side::Buy ? "buy" : "sell";
}

} // namespace lob
