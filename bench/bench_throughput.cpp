#include "benchmark_support.hpp"
#include "workload.hpp"

#include <benchmark/benchmark.h>

#include <cstdint>
#include <string>

#ifndef LOB_BENCH_VARIANT
#define LOB_BENCH_VARIANT "unspecified"
#endif

namespace {

constexpr std::int64_t kEventsPerBatch = 1'048'576;

void BM_MixedSteadyState(benchmark::State &state) {
  if (!lob::bench_support::configure_benchmark_thread()) {
    state.SkipWithError("failed to set benchmark thread QoS");
    return;
  }
  std::uint64_t aggregate_checksum = 0;
  for (auto _ : state) {
    (void)_;
    lob::bench_support::MixedSteadyStateWorkload workload;
    workload.run(static_cast<std::size_t>(kEventsPerBatch));
    aggregate_checksum += workload.checksum();
    benchmark::DoNotOptimize(aggregate_checksum);
  }
  state.SetItemsProcessed(state.iterations() * kEventsPerBatch);
}

BENCHMARK(BM_MixedSteadyState)->UseRealTime();

} // namespace

int main(int argc, char **argv) {
  const lob::bench_support::HardwareInfo hardware =
      lob::bench_support::detect_hardware();
  benchmark::AddCustomContext("variant", LOB_BENCH_VARIANT);
  benchmark::AddCustomContext("cpu_model", hardware.cpu_model);
  benchmark::AddCustomContext("physical_cores",
                              std::to_string(hardware.physical_cores));
  benchmark::AddCustomContext("logical_cores",
                              std::to_string(hardware.logical_cores));
  benchmark::AddCustomContext("memory_bytes",
                              std::to_string(hardware.memory_bytes));
  benchmark::AddCustomContext("operating_system", hardware.operating_system);
  benchmark::AddCustomContext("compiler", hardware.compiler);
  benchmark::AddCustomContext("workload",
                              "50% limit, 25% market, 25% cancel; 64 levels");
  benchmark::AddCustomContext("thread_qos", "user_initiated on macOS");
  benchmark::AddCustomContext("batch_events", std::to_string(kEventsPerBatch));

  benchmark::Initialize(&argc, argv);
  if (benchmark::ReportUnrecognizedArguments(argc, argv)) {
    return 1;
  }
  benchmark::RunSpecifiedBenchmarks();
  benchmark::Shutdown();
  return 0;
}
