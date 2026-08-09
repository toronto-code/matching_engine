#include "workload.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/resource.h>
#include <vector>

namespace {

using Clock = std::chrono::steady_clock;

struct Config {
  std::size_t operations{10'000'000};
  std::size_t warmup_operations{200'000};
  std::size_t windows{10};
  double maximum_creep_ratio{2.0};
};

std::size_t parse_size(std::string_view value, std::string_view option) {
  std::size_t result = 0;
  const auto [end, error] =
      std::from_chars(value.data(), value.data() + value.size(), result);
  if (error != std::errc{} || end != value.data() + value.size() ||
      result == 0) {
    throw std::invalid_argument(std::string(option) +
                                " must be a positive integer");
  }
  return result;
}

double parse_ratio(std::string_view value, std::string_view option) {
  std::string input(value);
  std::size_t consumed = 0;
  const double result = std::stod(input, &consumed);
  if (consumed != input.size() || !std::isfinite(result) || result <= 1.0) {
    throw std::invalid_argument(std::string(option) +
                                " must be a finite number greater than one");
  }
  return result;
}

Config parse_config(int argc, char **argv) {
  Config config;
  for (int index = 1; index < argc; ++index) {
    const std::string_view argument(argv[index]);
    constexpr std::string_view kOperations = "--operations=";
    constexpr std::string_view kWarmup = "--warmup=";
    constexpr std::string_view kWindows = "--windows=";
    constexpr std::string_view kMaximumCreep = "--maximum-creep-ratio=";
    if (argument.starts_with(kOperations)) {
      config.operations =
          parse_size(argument.substr(kOperations.size()), kOperations);
    } else if (argument.starts_with(kWarmup)) {
      config.warmup_operations =
          parse_size(argument.substr(kWarmup.size()), kWarmup);
    } else if (argument.starts_with(kWindows)) {
      config.windows = parse_size(argument.substr(kWindows.size()), kWindows);
    } else if (argument.starts_with(kMaximumCreep)) {
      config.maximum_creep_ratio =
          parse_ratio(argument.substr(kMaximumCreep.size()), kMaximumCreep);
    } else {
      throw std::invalid_argument("unknown argument: " + std::string(argument));
    }
  }
  if (config.operations < 10'000'000) {
    throw std::invalid_argument("operations must be at least 10,000,000");
  }
  if (config.windows < 6 || config.operations % config.windows != 0) {
    throw std::invalid_argument(
        "windows must be at least six and divide operations exactly");
  }
  return config;
}

std::uint64_t elapsed_nanoseconds(Clock::time_point start,
                                  Clock::time_point end) {
  const auto elapsed =
      std::chrono::duration_cast<std::chrono::nanoseconds>(end - start).count();
  if (elapsed < 0) {
    throw std::runtime_error("steady_clock moved backwards");
  }
  return static_cast<std::uint64_t>(elapsed);
}

double median(std::vector<double> values) {
  if (values.empty()) {
    throw std::invalid_argument("cannot compute an empty median");
  }
  std::sort(values.begin(), values.end());
  const std::size_t midpoint = values.size() / 2;
  if (values.size() % 2 == 1) {
    return values[midpoint];
  }
  return (values[midpoint - 1] + values[midpoint]) / 2.0;
}

std::uint64_t peak_resident_bytes() {
  rusage usage{};
  if (getrusage(RUSAGE_SELF, &usage) != 0) {
    throw std::runtime_error("getrusage failed");
  }
#if defined(__APPLE__)
  return static_cast<std::uint64_t>(usage.ru_maxrss);
#else
  return static_cast<std::uint64_t>(usage.ru_maxrss) * 1'024ULL;
#endif
}

} // namespace

int main(int argc, char **argv) {
  static_assert(Clock::is_steady, "soak timing requires a monotonic clock");
  try {
    const Config config = parse_config(argc, argv);
    {
      lob::bench_support::MixedSteadyStateWorkload warmup;
      warmup.run(config.warmup_operations);
      std::cout << "warmup_checksum=" << warmup.checksum() << '\n';
    }

    lob::bench_support::MixedSteadyStateWorkload workload;
    const std::size_t operations_per_window =
        config.operations / config.windows;
    std::vector<double> nanoseconds_per_operation;
    nanoseconds_per_operation.reserve(config.windows);
    const auto overall_start = Clock::now();

    std::cout << "operations=" << config.operations << '\n'
              << "warmup_operations=" << config.warmup_operations << '\n'
              << "windows=" << config.windows << '\n'
              << "operations_per_window=" << operations_per_window << '\n'
              << "clock=std::chrono::steady_clock\n"
              << "window,elapsed_ns,ns_per_operation\n";
    for (std::size_t window = 0; window < config.windows; ++window) {
      const auto start = Clock::now();
      workload.run(operations_per_window);
      const auto end = Clock::now();
      const std::uint64_t elapsed = elapsed_nanoseconds(start, end);
      const double per_operation = static_cast<double>(elapsed) /
                                   static_cast<double>(operations_per_window);
      nanoseconds_per_operation.push_back(per_operation);
      std::cout << window << ',' << elapsed << ',' << std::fixed
                << std::setprecision(3) << per_operation << '\n';
    }
    const std::uint64_t overall_elapsed =
        elapsed_nanoseconds(overall_start, Clock::now());

    const std::size_t comparison_windows =
        std::min<std::size_t>(3, config.windows / 2);
    const double early_median = median(std::vector<double>(
        nanoseconds_per_operation.begin(),
        nanoseconds_per_operation.begin() +
            static_cast<std::ptrdiff_t>(comparison_windows)));
    const double late_median = median(
        std::vector<double>(nanoseconds_per_operation.end() -
                                static_cast<std::ptrdiff_t>(comparison_windows),
                            nanoseconds_per_operation.end()));
    const double creep_ratio = late_median / early_median;
    const bool creep_detected = creep_ratio > config.maximum_creep_ratio;

    std::cout << "early_window_median_ns_per_operation=" << early_median << '\n'
              << "late_window_median_ns_per_operation=" << late_median << '\n'
              << "latency_creep_ratio=" << creep_ratio << '\n'
              << "maximum_creep_ratio=" << config.maximum_creep_ratio << '\n'
              << "latency_creep_detected=" << std::boolalpha << creep_detected
              << '\n'
              << "throughput_operations_per_second="
              << static_cast<double>(config.operations) * 1'000'000'000.0 /
                     static_cast<double>(overall_elapsed)
              << '\n'
              << "peak_resident_bytes=" << peak_resident_bytes() << '\n'
              << "checksum=" << workload.checksum() << '\n';
    if (creep_detected) {
      std::cerr << "latency creep exceeded the configured guardrail\n";
      return EXIT_FAILURE;
    }
  } catch (const std::exception &error) {
    std::cerr << "soak run failed: " << error.what() << '\n';
    return EXIT_FAILURE;
  }
  return EXIT_SUCCESS;
}
