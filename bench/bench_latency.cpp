#include "benchmark_support.hpp"
#include "workload.hpp"

#include <algorithm>
#include <charconv>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#ifndef LOB_BENCH_VARIANT
#define LOB_BENCH_VARIANT "unspecified"
#endif

namespace {

using Clock = std::chrono::steady_clock;

struct Config {
  std::size_t warmup_events{200'000};
  std::size_t samples_per_trial{1'000'000};
  std::size_t trials{10};
};

struct TrialResult {
  std::uint64_t elapsed_ns{};
  std::uint64_t checksum{};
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

Config parse_config(int argc, char **argv) {
  Config config;
  for (int index = 1; index < argc; ++index) {
    const std::string_view argument(argv[index]);
    const auto parse_option = [&](std::string_view prefix,
                                  std::size_t &destination) {
      if (!argument.starts_with(prefix)) {
        return false;
      }
      destination = parse_size(argument.substr(prefix.size()), prefix);
      return true;
    };
    if (parse_option("--warmup=", config.warmup_events) ||
        parse_option("--samples=", config.samples_per_trial) ||
        parse_option("--trials=", config.trials)) {
      continue;
    }
    throw std::invalid_argument("unknown argument: " + std::string(argument));
  }

  if (config.samples_per_trial >
      std::numeric_limits<std::size_t>::max() / config.trials) {
    throw std::invalid_argument("sample count overflows size_t");
  }
  const std::size_t total_samples = config.samples_per_trial * config.trials;
  if (total_samples >
      std::numeric_limits<std::uint64_t>::max() / 1'000'000ULL) {
    throw std::invalid_argument("sample count overflows percentile rank");
  }
  return config;
}

std::uint64_t elapsed_ns(Clock::time_point start, Clock::time_point end) {
  const auto elapsed =
      std::chrono::duration_cast<std::chrono::nanoseconds>(end - start).count();
  if (elapsed < 0) {
    throw std::logic_error("steady_clock moved backwards");
  }
  return static_cast<std::uint64_t>(elapsed);
}

std::uint64_t percentile(const std::vector<std::uint64_t> &sorted,
                         std::uint64_t millionths) {
  if (sorted.empty() || millionths == 0 || millionths > 1'000'000) {
    throw std::invalid_argument("invalid percentile request");
  }
  const std::uint64_t count = static_cast<std::uint64_t>(sorted.size());
  const std::uint64_t rank = (count * millionths + 1'000'000 - 1) / 1'000'000;
  return sorted[static_cast<std::size_t>(rank - 1)];
}

void print_hardware(const lob::bench_support::HardwareInfo &hardware) {
  std::cout << "variant=" << LOB_BENCH_VARIANT << '\n'
            << "cpu_model=" << hardware.cpu_model << '\n'
            << "physical_cores=" << hardware.physical_cores << '\n'
            << "logical_cores=" << hardware.logical_cores << '\n'
            << "memory_bytes=" << hardware.memory_bytes << '\n'
            << "operating_system=" << hardware.operating_system << '\n'
            << "compiler=" << hardware.compiler << '\n';
}

std::vector<std::uint64_t> measure_timer_overhead() {
  constexpr std::size_t kSamples = 100'000;
  std::vector<std::uint64_t> samples;
  samples.reserve(kSamples);
  for (std::size_t sample = 0; sample < kSamples; ++sample) {
    const auto start = Clock::now();
    const auto end = Clock::now();
    samples.push_back(elapsed_ns(start, end));
  }
  std::sort(samples.begin(), samples.end());
  return samples;
}

} // namespace

int main(int argc, char **argv) {
  static_assert(Clock::is_steady,
                "latency benchmark requires a monotonic steady_clock");

  try {
    const Config config = parse_config(argc, argv);
    const lob::bench_support::HardwareInfo hardware =
        lob::bench_support::detect_hardware();
    if (!lob::bench_support::configure_benchmark_thread()) {
      throw std::runtime_error("failed to set benchmark thread QoS");
    }
    print_hardware(hardware);
    std::cout << "clock=std::chrono::steady_clock\n"
              << "warmup_events=" << config.warmup_events << '\n'
              << "samples_per_trial=" << config.samples_per_trial << '\n'
              << "trials=" << config.trials << '\n'
              << "thread_qos=user_initiated on macOS\n"
              << "workload=50% limit, 25% market, 25% cancel; 64 levels\n";

    const auto timer_samples = measure_timer_overhead();
    std::cout << "timer_overhead_p50_ns=" << percentile(timer_samples, 500'000)
              << '\n'
              << "timer_overhead_p99_ns=" << percentile(timer_samples, 990'000)
              << '\n';

    std::vector<std::uint64_t> pooled_latencies;
    pooled_latencies.reserve(config.samples_per_trial * config.trials);
    std::vector<TrialResult> trial_results;
    trial_results.reserve(config.trials);

    for (std::size_t trial = 0; trial < config.trials; ++trial) {
      lob::bench_support::MixedSteadyStateWorkload workload;
      workload.run(config.warmup_events);

      std::vector<std::uint64_t> trial_latencies;
      trial_latencies.reserve(config.samples_per_trial);
      const auto trial_start = Clock::now();
      for (std::size_t sample = 0; sample < config.samples_per_trial;
           ++sample) {
        const auto start = Clock::now();
        workload.step();
        const auto end = Clock::now();
        trial_latencies.push_back(elapsed_ns(start, end));
      }
      const auto trial_end = Clock::now();
      trial_results.push_back(
          TrialResult{elapsed_ns(trial_start, trial_end), workload.checksum()});
      pooled_latencies.insert(pooled_latencies.end(), trial_latencies.begin(),
                              trial_latencies.end());
    }

    std::sort(pooled_latencies.begin(), pooled_latencies.end());
    std::uint64_t aggregate_checksum = 0;
    std::cout << "trial,elapsed_ns,instrumented_events_per_second\n";
    for (std::size_t trial = 0; trial < trial_results.size(); ++trial) {
      const TrialResult &result = trial_results[trial];
      aggregate_checksum += result.checksum;
      const double events_per_second =
          static_cast<double>(config.samples_per_trial) * 1'000'000'000.0 /
          static_cast<double>(result.elapsed_ns);
      std::cout << trial << ',' << result.elapsed_ns << ',' << std::fixed
                << std::setprecision(2) << events_per_second << '\n';
    }

    std::cout << "pooled_samples=" << pooled_latencies.size() << '\n'
              << "latency_p50_ns=" << percentile(pooled_latencies, 500'000)
              << '\n'
              << "latency_p90_ns=" << percentile(pooled_latencies, 900'000)
              << '\n'
              << "latency_p99_ns=" << percentile(pooled_latencies, 990'000)
              << '\n'
              << "latency_p999_ns=" << percentile(pooled_latencies, 999'000)
              << '\n'
              << "checksum=" << aggregate_checksum << '\n';
  } catch (const std::exception &error) {
    std::cerr << "latency benchmark failed: " << error.what() << '\n';
    return EXIT_FAILURE;
  }
  return EXIT_SUCCESS;
}
