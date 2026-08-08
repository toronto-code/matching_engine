#pragma once

#include <cstdint>
#include <string>
#include <thread>

#if defined(__APPLE__)
#include <pthread.h>
#include <sys/sysctl.h>
#include <sys/utsname.h>
#elif defined(__linux__)
#include <sys/sysinfo.h>
#include <sys/utsname.h>
#include <unistd.h>
#endif

namespace lob::bench_support {

struct HardwareInfo {
  std::string cpu_model{"unknown"};
  std::uint64_t physical_cores{};
  std::uint64_t logical_cores{};
  std::uint64_t memory_bytes{};
  std::string operating_system{"unknown"};
  std::string compiler{"unknown"};
};

namespace detail {

#if defined(__APPLE__)
inline std::string sysctl_string(const char *name) {
  std::size_t size = 0;
  if (sysctlbyname(name, nullptr, &size, nullptr, 0) != 0 || size == 0) {
    return {};
  }
  std::string value(size, '\0');
  if (sysctlbyname(name, value.data(), &size, nullptr, 0) != 0) {
    return {};
  }
  while (!value.empty() && value.back() == '\0') {
    value.pop_back();
  }
  return value;
}

inline std::uint64_t sysctl_number(const char *name) {
  std::uint64_t value = 0;
  std::size_t size = sizeof(value);
  if (sysctlbyname(name, &value, &size, nullptr, 0) != 0) {
    return 0;
  }
  return value;
}
#endif

#if defined(__APPLE__) || defined(__linux__)
inline std::string operating_system() {
  utsname information{};
  if (uname(&information) != 0) {
    return "unknown";
  }
  return std::string(information.sysname) + " " + information.release + " (" +
         information.machine + ")";
}
#endif

inline std::string compiler() {
#if defined(__clang__)
  return std::string("Clang ") + __clang_version__;
#elif defined(__GNUC__)
  return std::string("GCC ") + __VERSION__;
#else
  return "unknown";
#endif
}

} // namespace detail

inline HardwareInfo detect_hardware() {
  HardwareInfo result;

#if defined(__APPLE__)
  result.cpu_model = detail::sysctl_string("machdep.cpu.brand_string");
  if (result.cpu_model.empty()) {
    result.cpu_model = detail::sysctl_string("hw.model");
  }
  result.physical_cores = detail::sysctl_number("hw.physicalcpu");
  result.logical_cores = detail::sysctl_number("hw.logicalcpu");
  result.memory_bytes = detail::sysctl_number("hw.memsize");
  result.operating_system = detail::operating_system();
#elif defined(__linux__)
  result.logical_cores = std::thread::hardware_concurrency();
  result.physical_cores = result.logical_cores;
  const long page_count = sysconf(_SC_PHYS_PAGES);
  const long page_size = sysconf(_SC_PAGESIZE);
  if (page_count > 0 && page_size > 0) {
    result.memory_bytes = static_cast<std::uint64_t>(page_count) *
                          static_cast<std::uint64_t>(page_size);
  }
  result.operating_system = detail::operating_system();
#else
  result.logical_cores = std::thread::hardware_concurrency();
  result.physical_cores = result.logical_cores;
#endif

  if (result.logical_cores == 0) {
    result.logical_cores = std::thread::hardware_concurrency();
  }
  if (result.physical_cores == 0) {
    result.physical_cores = result.logical_cores;
  }
  result.compiler = detail::compiler();
  return result;
}

inline bool configure_benchmark_thread() noexcept {
#if defined(__APPLE__)
  return pthread_set_qos_class_self_np(QOS_CLASS_USER_INITIATED, 0) == 0;
#else
  return true;
#endif
}

} // namespace lob::bench_support
