#include <benchmark/benchmark.h>

static void BM_Scaffold(benchmark::State &state) {
  for (auto _ : state) {
    (void)_;
    benchmark::DoNotOptimize(0);
  }
}

BENCHMARK(BM_Scaffold);
