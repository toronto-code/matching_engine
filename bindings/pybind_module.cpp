#include "engine.hpp"

#include <pybind11/pybind11.h>

#include <cstddef>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace py = pybind11;

namespace {

using lob::BookSnapshot;
using lob::Event;
using lob::EventType;
using lob::MatchingEngine;
using lob::Order;
using lob::OrderId;
using lob::Price;
using lob::PriceLevelSnapshot;
using lob::Qty;
using lob::SeqNum;
using lob::Side;
using lob::Trade;

[[nodiscard]] bool python_compare(py::handle lhs, py::handle rhs,
                                  int operation) {
  const int result = PyObject_RichCompareBool(lhs.ptr(), rhs.ptr(), operation);
  if (result < 0) {
    throw py::error_already_set();
  }
  return result != 0;
}

[[nodiscard]] py::object python_index(py::handle value,
                                      const char *argument_name) {
  if (py::isinstance<py::bool_>(value)) {
    throw py::type_error(std::string(argument_name) +
                         " must be an integer, not bool");
  }
  PyObject *index = PyNumber_Index(value.ptr());
  if (index == nullptr) {
    throw py::error_already_set();
  }
  return py::reinterpret_steal<py::object>(index);
}

[[nodiscard]] std::uint64_t unsigned_integer(py::handle value,
                                             const char *argument_name) {
  const py::object index = python_index(value, argument_name);
  const unsigned long long converted = PyLong_AsUnsignedLongLong(index.ptr());
  if (PyErr_Occurred() != nullptr) {
    throw py::error_already_set();
  }
  static_assert(std::numeric_limits<std::uint64_t>::max() <=
                std::numeric_limits<unsigned long long>::max());
  return static_cast<std::uint64_t>(converted);
}

[[nodiscard]] Qty positive_quantity(py::handle value) {
  const std::uint64_t quantity = unsigned_integer(value, "qty");
  if (quantity == 0) {
    throw py::value_error("qty must be positive");
  }
  return quantity;
}

[[nodiscard]] std::size_t depth_value(py::handle value) {
  const py::object index = python_index(value, "depth");
  const std::size_t depth = PyLong_AsSize_t(index.ptr());
  if (PyErr_Occurred() != nullptr) {
    throw py::error_already_set();
  }
  return depth;
}

[[nodiscard]] Side parse_side(py::handle value) {
  if (!py::isinstance<py::str>(value)) {
    throw py::type_error("side must be 'buy' or 'sell'");
  }
  const std::string side = py::cast<std::string>(value);
  if (side == "buy") {
    return Side::Buy;
  }
  if (side == "sell") {
    return Side::Sell;
  }
  throw py::value_error("side must be 'buy' or 'sell'");
}

[[nodiscard]] const char *side_name(Side side) {
  switch (side) {
  case Side::Buy:
    return "buy";
  case Side::Sell:
    return "sell";
  }
  throw std::logic_error("unknown order side");
}

[[nodiscard]] const char *event_type_name(EventType type) {
  switch (type) {
  case EventType::SubmitLimit:
    return "submit_limit";
  case EventType::SubmitMarket:
    return "submit_market";
  case EventType::Cancel:
    return "cancel";
  }
  throw std::logic_error("unknown event type");
}

class DecimalPrices {
public:
  explicit DecimalPrices(py::handle tick_size)
      : decimal_type_(py::module_::import("decimal").attr("Decimal")),
        zero_(decimal_type_("0")), tick_size_(to_decimal(tick_size)) {
    if (!tick_size_.attr("is_finite")().cast<bool>() ||
        !python_compare(tick_size_, zero_, Py_GT)) {
      throw py::value_error("tick_size must be finite and positive");
    }

    const py::tuple ratio = tick_size_.attr("as_integer_ratio")();
    tick_numerator_ = py::reinterpret_borrow<py::object>(ratio[0]);
    tick_denominator_ = py::reinterpret_borrow<py::object>(ratio[1]);

    const py::tuple parts = tick_size_.attr("as_tuple")();
    const py::tuple digits = py::reinterpret_borrow<py::tuple>(parts[1]);
    std::string coefficient_digits;
    coefficient_digits.reserve(digits.size());
    for (py::handle digit : digits) {
      coefficient_digits.push_back(
          static_cast<char>('0' + py::cast<unsigned int>(digit)));
    }
    tick_coefficient_ =
        py::module_::import("builtins").attr("int")(coefficient_digits);
    tick_exponent_ = py::cast<long long>(parts[2]);
  }

  [[nodiscard]] Price to_ticks(py::handle value) const {
    const py::object decimal = to_decimal(value);
    if (!decimal.attr("is_finite")().cast<bool>()) {
      throw py::value_error("price must be finite");
    }

    const py::tuple price_ratio = decimal.attr("as_integer_ratio")();
    const py::object numerator =
        price_ratio[0].attr("__mul__")(tick_denominator_);
    const py::object denominator =
        price_ratio[1].attr("__mul__")(tick_numerator_);
    const py::tuple quotient_and_remainder =
        py::module_::import("builtins").attr("divmod")(numerator, denominator);
    if (!python_compare(quotient_and_remainder[1], py::int_(0), Py_EQ)) {
      throw py::value_error("price must be an exact multiple of tick_size");
    }

    const long long converted =
        PyLong_AsLongLong(quotient_and_remainder[0].ptr());
    if (PyErr_Occurred() != nullptr) {
      throw py::error_already_set();
    }
    static_assert(std::numeric_limits<Price>::min() >=
                  std::numeric_limits<long long>::min());
    static_assert(std::numeric_limits<Price>::max() <=
                  std::numeric_limits<long long>::max());
    return static_cast<Price>(converted);
  }

  [[nodiscard]] py::object from_ticks(Price ticks) const {
    const py::object product =
        tick_coefficient_.attr("__mul__")(py::int_(ticks));
    std::string digits_text = py::cast<std::string>(py::str(product));
    int sign = 0;
    if (!digits_text.empty() && digits_text.front() == '-') {
      sign = 1;
      digits_text.erase(0, 1);
    }

    py::tuple digits(digits_text.size());
    for (std::size_t index = 0; index < digits_text.size(); ++index) {
      digits[index] = py::int_(digits_text[index] - '0');
    }
    py::tuple parts(3);
    parts[0] = py::int_(sign);
    parts[1] = std::move(digits);
    parts[2] = py::int_(tick_exponent_);
    return decimal_type_(parts);
  }

  [[nodiscard]] py::object tick_size() const { return tick_size_; }

private:
  [[nodiscard]] py::object to_decimal(py::handle value) const {
    if (py::isinstance<py::bool_>(value)) {
      throw py::type_error("price values must not be bool");
    }
    const bool supported =
        py::isinstance<py::int_>(value) || py::isinstance<py::float_>(value) ||
        py::isinstance<py::str>(value) || py::isinstance(value, decimal_type_);
    if (!supported) {
      throw py::type_error(
          "price values must be int, float, str, or decimal.Decimal");
    }
    return decimal_type_(py::str(value));
  }

  py::object decimal_type_;
  py::object zero_;
  py::object tick_size_;
  py::object tick_numerator_;
  py::object tick_denominator_;
  py::object tick_coefficient_;
  long long tick_exponent_{};
};

class PythonEngine {
public:
  PythonEngine(py::handle tick_size, std::string symbol)
      : prices_(tick_size), symbol_(std::move(symbol)) {
    if (symbol_.empty()) {
      throw py::value_error("symbol must not be empty");
    }
  }

  [[nodiscard]] OrderId submit_limit(py::handle side, py::handle price,
                                     py::handle quantity) {
    return engine_.submit_limit(parse_side(side), prices_.to_ticks(price),
                                positive_quantity(quantity));
  }

  [[nodiscard]] py::list submit_market(py::handle side, py::handle quantity) {
    const SeqNum previous_sequence = engine_.snapshot(0).sequence;
    static_cast<void>(
        engine_.submit_market(parse_side(side), positive_quantity(quantity)));
    return trades_to_python(engine_.trades_since(previous_sequence));
  }

  [[nodiscard]] bool cancel(py::handle order_id) {
    return engine_.cancel(unsigned_integer(order_id, "order_id"));
  }

  [[nodiscard]] py::dict book_snapshot(py::handle depth) const {
    return snapshot_to_python(engine_.snapshot(depth_value(depth)));
  }

  [[nodiscard]] py::list events_since(py::handle sequence) const {
    const auto value = unsigned_integer(sequence, "seq");
    return events_to_python(engine_.events_since(value));
  }

  [[nodiscard]] py::list trades_since(py::handle sequence) const {
    const auto value = unsigned_integer(sequence, "seq");
    return trades_to_python(engine_.trades_since(value));
  }

  void reset(py::handle seed) {
    seed_ = unsigned_integer(seed, "seed");
    engine_ = MatchingEngine{};
  }

  [[nodiscard]] py::object tick_size() const { return prices_.tick_size(); }
  [[nodiscard]] const std::string &symbol() const noexcept { return symbol_; }
  [[nodiscard]] std::uint64_t seed() const noexcept { return seed_; }
  [[nodiscard]] std::uint64_t state_hash() const noexcept {
    return engine_.state_hash();
  }
  [[nodiscard]] std::size_t resting_order_count() const noexcept {
    return engine_.resting_order_count();
  }

private:
  [[nodiscard]] py::dict order_to_python(const Order &order) const {
    py::dict result;
    result["id"] = py::int_(order.id);
    result["side"] = py::str(side_name(order.side));
    result["price"] = prices_.from_ticks(order.price);
    result["price_ticks"] = py::int_(order.price);
    result["original_qty"] = py::int_(order.original_quantity);
    result["remaining_qty"] = py::int_(order.remaining_quantity);
    result["arrival_sequence"] = py::int_(order.arrival_sequence);
    return result;
  }

  [[nodiscard]] py::dict
  level_to_python(const PriceLevelSnapshot &level) const {
    py::list orders;
    for (const Order &order : level.orders) {
      orders.append(order_to_python(order));
    }

    py::dict result;
    result["price"] = prices_.from_ticks(level.price);
    result["price_ticks"] = py::int_(level.price);
    result["total_qty"] = py::int_(level.total_quantity);
    result["orders"] = std::move(orders);
    return result;
  }

  [[nodiscard]] py::dict
  snapshot_to_python(const BookSnapshot &snapshot) const {
    py::list bids;
    for (const PriceLevelSnapshot &level : snapshot.bids) {
      bids.append(level_to_python(level));
    }
    py::list asks;
    for (const PriceLevelSnapshot &level : snapshot.asks) {
      asks.append(level_to_python(level));
    }

    py::dict result;
    result["sequence"] = py::int_(snapshot.sequence);
    result["bids"] = std::move(bids);
    result["asks"] = std::move(asks);
    return result;
  }

  [[nodiscard]] py::dict event_to_python(const Event &event) const {
    py::dict result;
    result["sequence"] = py::int_(event.sequence);
    result["type"] = py::str(event_type_name(event.type));
    result["order_id"] = py::int_(event.order_id);
    result["side"] = py::str(side_name(event.side));
    if (event.type == EventType::SubmitMarket) {
      result["price"] = py::none();
      result["price_ticks"] = py::none();
    } else {
      result["price"] = prices_.from_ticks(event.price);
      result["price_ticks"] = py::int_(event.price);
    }
    result["qty"] = py::int_(event.quantity);
    result["executed_qty"] = py::int_(event.executed_quantity);
    result["residual_qty"] = py::int_(event.residual_quantity);
    return result;
  }

  [[nodiscard]] py::list
  events_to_python(const std::vector<Event> &events) const {
    py::list result;
    for (const Event &event : events) {
      result.append(event_to_python(event));
    }
    return result;
  }

  [[nodiscard]] py::dict trade_to_python(const Trade &trade) const {
    py::dict result;
    result["sequence"] = py::int_(trade.sequence);
    result["maker_order_id"] = py::int_(trade.maker_order_id);
    result["taker_order_id"] = py::int_(trade.taker_order_id);
    result["price"] = prices_.from_ticks(trade.price);
    result["price_ticks"] = py::int_(trade.price);
    result["qty"] = py::int_(trade.quantity);
    return result;
  }

  [[nodiscard]] py::list
  trades_to_python(const std::vector<Trade> &trades) const {
    py::list result;
    for (const Trade &trade : trades) {
      result.append(trade_to_python(trade));
    }
    return result;
  }

  DecimalPrices prices_;
  std::string symbol_;
  MatchingEngine engine_;
  std::uint64_t seed_{};
};

} // namespace

PYBIND11_MODULE(lobsim, module) {
  module.doc() = "Exact-price Python research API for the C++ limit order book";
  module.attr("__version__") = "0.1.0";

  py::class_<PythonEngine>(module, "Engine")
      .def(py::init<py::handle, std::string>(), py::arg("tick_size"),
           py::arg("symbol"))
      .def("submit_limit", &PythonEngine::submit_limit, py::arg("side"),
           py::arg("price"), py::arg("qty"),
           "Submit a limit order and return its integer order id.")
      .def("submit_market", &PythonEngine::submit_market, py::arg("side"),
           py::arg("qty"),
           "Submit a market order and return the trades it generated.")
      .def("cancel", &PythonEngine::cancel, py::arg("order_id"),
           "Cancel a resting order by id; return whether it existed.")
      .def("book_snapshot", &PythonEngine::book_snapshot, py::arg("depth"),
           "Return the top depth price levels on both sides.")
      .def("events_since", &PythonEngine::events_since, py::arg("seq"),
           "Return state-changing events with sequence strictly above seq.")
      .def("trades_since", &PythonEngine::trades_since, py::arg("seq"),
           "Return trades with sequence strictly above seq.")
      .def("reset", &PythonEngine::reset, py::arg("seed") = 0,
           "Reset ids, sequences, logs, and book state deterministically.")
      .def_property_readonly("tick_size", &PythonEngine::tick_size)
      .def_property_readonly("symbol", &PythonEngine::symbol)
      .def_property_readonly("seed", &PythonEngine::seed)
      .def_property_readonly("state_hash", &PythonEngine::state_hash)
      .def_property_readonly("resting_order_count",
                             &PythonEngine::resting_order_count);
}
