cmake_minimum_required(VERSION 3.24)

project(
  lob_sim
  VERSION 0.1.0
  DESCRIPTION "Limit order book research and benchmarking simulator"
  LANGUAGES CXX
)

option(LOB_BUILD_TESTS "Build the C++ test suite" ON)
option(LOB_BUILD_BENCHMARKS "Build benchmark executables" ON)
option(LOB_BUILD_PYTHON_BINDINGS "Build the pybind11 research module" ON)
option(LOB_BUILD_FUZZERS "Build libFuzzer targets (Clang only)" OFF)
option(LOB_BUILD_SOAK "Build the periodic long-running soak harness" OFF)
option(LOB_ENABLE_SANITIZERS "Enable AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(LOB_USE_PMR_BOOK "Pool allocations for order-book container nodes" ON)
set(LOB_BENCH_VARIANT "unspecified" CACHE STRING "Benchmark variant label")

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

add_library(lob_project_options INTERFACE)
target_compile_features(lob_project_options INTERFACE cxx_std_20)

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang|GNU")
  target_compile_options(
    lob_project_options
    INTERFACE
      -Wall
      -Wextra
      -Wpedantic
      -Wconversion
      -Wsign-conversion
  )
endif()

if(CMAKE_CXX_COMPILER_ID MATCHES "Clang" AND
   CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 22)
  # Catch2 and Google Benchmark expand __COUNTER__ in consumer translation
  # units; LLVM 22 classifies the extension under -Wpedantic.
  target_compile_options(lob_project_options INTERFACE -Wno-c2y-extensions)
endif()

if(LOB_ENABLE_SANITIZERS)
  if(NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang|GNU")
    message(FATAL_ERROR "LOB_ENABLE_SANITIZERS currently supports Clang and GCC only")
  endif()

  target_compile_options(
    lob_project_options
    INTERFACE
      -fsanitize=address,undefined
      -fno-omit-frame-pointer
  )
  target_link_options(
    lob_project_options
    INTERFACE
      -fsanitize=address,undefined
      -fno-omit-frame-pointer
  )
endif()

add_library(
  lob_engine
  STATIC
    engine/src/order.cpp
    engine/src/book.cpp
    engine/src/engine.cpp
    engine/src/event_log.cpp
)
add_library(lob::engine ALIAS lob_engine)
if(LOB_BUILD_PYTHON_BINDINGS)
  set_target_properties(lob_engine PROPERTIES POSITION_INDEPENDENT_CODE ON)
endif()
target_include_directories(
  lob_engine
  PUBLIC
    $<BUILD_INTERFACE:${CMAKE_CURRENT_SOURCE_DIR}/engine/include>
)
target_link_libraries(lob_engine PUBLIC lob_project_options)
if(LOB_USE_PMR_BOOK)
  target_compile_definitions(lob_engine PUBLIC LOB_USE_PMR_BOOK=1)
else()
  target_compile_definitions(lob_engine PUBLIC LOB_USE_PMR_BOOK=0)
endif()

add_executable(lob_replay engine/src/replay.cpp)
target_link_libraries(lob_replay PRIVATE lob::engine lob_project_options)

if(LOB_BUILD_TESTS)
  include(CTest)
  include(FetchContent)

  find_package(Catch2 3 CONFIG QUIET)
  if(NOT Catch2_FOUND)
    FetchContent_Declare(
      Catch2
      GIT_REPOSITORY https://github.com/catchorg/Catch2.git
      GIT_TAG v3.8.1
      GIT_SHALLOW TRUE
    )
    FetchContent_MakeAvailable(Catch2)
  endif()

  add_executable(
    lob_tests
      engine/tests/test_matching.cpp
      engine/tests/test_book_invariants.cpp
      engine/tests/test_edge_cases.cpp
      engine/tests/test_golden_scenario.cpp
      engine/tests/test_randomized_properties.cpp
      engine/tests/test_replay.cpp
  )
  target_link_libraries(
    lob_tests
    PRIVATE
      lob::engine
      lob_project_options
      Catch2::Catch2WithMain
  )
  add_test(NAME lob_tests COMMAND lob_tests)
endif()

if(LOB_BUILD_BENCHMARKS)
  include(FetchContent)

  find_package(benchmark CONFIG QUIET)
  if(NOT benchmark_FOUND)
    set(BENCHMARK_ENABLE_TESTING OFF CACHE BOOL "" FORCE)
    set(BENCHMARK_ENABLE_INSTALL OFF CACHE BOOL "" FORCE)
    set(BENCHMARK_ENABLE_GTEST_TESTS OFF CACHE BOOL "" FORCE)
    set(BENCHMARK_ENABLE_WERROR OFF CACHE BOOL "" FORCE)
    FetchContent_Declare(
      google_benchmark
      GIT_REPOSITORY https://github.com/google/benchmark.git
      GIT_TAG v1.9.1
      GIT_SHALLOW TRUE
    )
    FetchContent_MakeAvailable(google_benchmark)

    # LLVM 22 diagnoses Google Benchmark 1.9.1's __COUNTER__ feature probe as
    # a C2y extension; the dependency enables -pedantic-errors internally.
    if(CMAKE_CXX_COMPILER_ID MATCHES "Clang" AND
       CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 22)
      foreach(benchmark_target benchmark benchmark_main)
        if(TARGET ${benchmark_target})
          target_compile_options(${benchmark_target} PRIVATE -Wno-c2y-extensions)
        endif()
      endforeach()
    endif()
  endif()

  add_executable(lob_bench_throughput bench/bench_throughput.cpp)
  target_link_libraries(
    lob_bench_throughput
    PRIVATE
      lob::engine
      lob_project_options
      benchmark::benchmark
  )
  target_compile_definitions(
    lob_bench_throughput
    PRIVATE LOB_BENCH_VARIANT="${LOB_BENCH_VARIANT}"
  )
  add_executable(lob_bench_latency bench/bench_latency.cpp)
  target_link_libraries(lob_bench_latency PRIVATE lob::engine lob_project_options)
  target_compile_definitions(
    lob_bench_latency
    PRIVATE LOB_BENCH_VARIANT="${LOB_BENCH_VARIANT}"
  )
endif()

if(LOB_BUILD_SOAK)
  add_executable(lob_soak bench/soak_engine.cpp)
  target_link_libraries(lob_soak PRIVATE lob::engine lob_project_options)
endif()

if(LOB_BUILD_PYTHON_BINDINGS)
  include(FetchContent)
  set(PYBIND11_FINDPYTHON ON)
  find_package(
    Python 3.11
    COMPONENTS Interpreter Development.Module
    REQUIRED
  )
  find_package(pybind11 3.0 CONFIG QUIET)
  if(NOT pybind11_FOUND)
    FetchContent_Declare(
      pybind11
      GIT_REPOSITORY https://github.com/pybind/pybind11.git
      GIT_TAG v3.0.2
      GIT_SHALLOW TRUE
    )
    FetchContent_MakeAvailable(pybind11)
  endif()

  pybind11_add_module(lobsim MODULE bindings/pybind_module.cpp)
  target_link_libraries(lobsim PRIVATE lob::engine lob_project_options)

  if(LOB_BUILD_TESTS)
    add_test(
      NAME lobsim_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/bindings/tests/test_python_api.py"
    )
    set_tests_properties(
      lobsim_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
    add_test(
      NAME order_flow_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/sim/tests/test_order_flow.py"
    )
    set_tests_properties(
      order_flow_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
    add_test(
      NAME baseline_mm_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/sim/tests/test_baseline_mm.py"
    )
    set_tests_properties(
      baseline_mm_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
    add_test(
      NAME evaluation_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/sim/tests/test_evaluate.py"
    )
    set_tests_properties(
      evaluation_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
    add_test(
      NAME learned_mm_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/sim/tests/test_learned_mm.py"
    )
    set_tests_properties(
      learned_mm_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
    add_test(
      NAME full_pipeline_python_tests
      COMMAND
        "${Python_EXECUTABLE}"
        "${CMAKE_CURRENT_SOURCE_DIR}/sim/tests/test_pipeline.py"
    )
    set_tests_properties(
      full_pipeline_python_tests
      PROPERTIES ENVIRONMENT "PYTHONPATH=$<TARGET_FILE_DIR:lobsim>"
    )
  endif()
endif()

if(LOB_BUILD_FUZZERS)
  if(NOT CMAKE_CXX_COMPILER_ID MATCHES "Clang")
    message(FATAL_ERROR "LOB_BUILD_FUZZERS requires Clang with libFuzzer support")
  endif()

  target_compile_options(lob_engine PRIVATE -fsanitize=fuzzer-no-link)

  add_executable(fuzz_book engine/tests/fuzz_book.cpp)
  target_link_libraries(fuzz_book PRIVATE lob::engine lob_project_options)
  target_compile_options(fuzz_book PRIVATE -fsanitize=fuzzer)
  target_link_options(fuzz_book PRIVATE -fsanitize=fuzzer)

  if(APPLE AND CMAKE_CXX_COMPILER_ID MATCHES "Clang" AND
     CMAKE_CXX_COMPILER_VERSION VERSION_GREATER_EQUAL 19 AND
     CMAKE_SYSTEM_PROCESSOR MATCHES "^(arm64|aarch64)$")
    # Newer upstream Clang emits a sanitizer PC table that Apple's ld cannot
    # consume ("invalid r_symbolnum") on arm64. Counter-based libFuzzer
    # guidance remains enabled; only the optional PC-address table is omitted.
    target_compile_options(
      lob_engine
      PRIVATE -fno-sanitize-coverage=pc-table
    )
    target_compile_options(
      fuzz_book
      PRIVATE -fno-sanitize-coverage=pc-table
    )
  endif()
endif()
