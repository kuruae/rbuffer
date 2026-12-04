#include <algorithm>
#include <array>
#include <atomic>
#include <barrier>
#include <bit>
#include <cstddef>
#include <cstdint>
#include <print>
#include <pthread.h>
#include <sched.h>
#include <string_view>
#include <system_error>
#include <thread>
#include <utility>
#include <vector>

#include "../includes/BoostSpsc.hpp"
#include "../includes/LockSpsc.hpp"
#include "../includes/NaiveSpsc.hpp"
#include "../includes/PaddedIndexSpsc.hpp"
#include "../includes/ShadowIndexSpsc.hpp"

static constexpr int main_core{0};
static constexpr int producer_core{2};
static constexpr int consumer_core{4};

static constexpr size_t buffer_size{65'536};

static constexpr size_t item_count{10'100'000};
static constexpr size_t ping_pong_rounds{2'000'000};

static constexpr size_t throughput_warmup{100'000};
static constexpr size_t pingpong_warmup{50'000};
static constexpr size_t verify_rounds{200'000};

static constexpr size_t paced_warmup{50'000};
static constexpr size_t paced_rounds{1'000'000};
static constexpr size_t occ_sample_stride{4'096};
static_assert(std::has_single_bit(occ_sample_stride),
              "occ_sample_stride must be a power of two for bitmasking");

inline void pin_thread(int core_id) {
    cpu_set_t cpuset;
    CPU_ZERO(&cpuset);
    CPU_SET(core_id, &cpuset);

    auto err = pthread_setaffinity_np(pthread_self(), sizeof(cpuset), &cpuset);

    if (err != 0)
        throw std::system_error(err, std::generic_category(), "pthread_setaffinity_np");
}

// Unserialized TSC read for high-rate sampling where lfence overhead would skew results
[[nodiscard]]
inline uint64_t rdtsc_now() noexcept {
    uint32_t lo, hi;
    asm volatile("rdtsc" : "=a"(lo), "=d"(hi));
    return (uint64_t{hi} << 32) | lo;
}

// Serialized TSC boundaries to prevent out-of-order execution
[[nodiscard]]
inline uint64_t rdtsc_start() noexcept {
    uint32_t lo, hi;

    asm volatile("lfence\n\t"
                 "rdtsc"
                 : "=a"(lo), "=d"(hi)
                 :
                 : "memory");

    return (uint64_t{hi} << 32) | lo;
}

[[nodiscard]]
inline uint64_t rdtsc_end() noexcept {
    uint32_t lo, hi, aux;

    asm volatile("rdtscp\n\t"
                 "lfence"
                 : "=a"(lo), "=d"(hi), "=c"(aux)
                 :
                 : "memory");

    return (uint64_t{hi} << 32) | lo;
}

template <typename Q>
int run_verify(std::string_view name) {
    Q queue;
    std::barrier sync(2);
    std::atomic<bool> ok{true};

    std::jthread prod([&] {
        pin_thread(producer_core);
        sync.arrive_and_wait();

        for (size_t i = 0; i < verify_rounds; ++i) {
            size_t v = i;
            while (!queue.push(std::move(v))) {
            }
        }
    });

    std::jthread cons([&] {
        pin_thread(consumer_core);
        sync.arrive_and_wait();

        for (size_t i = 0; i < verify_rounds; ++i) {
            size_t v{};
            while (!queue.pop(v)) {
            }
            if (v != i)
                ok.store(false, std::memory_order_relaxed);
        }
    });

    prod.join();
    cons.join();

    if (!ok.load(std::memory_order_relaxed)) {
        std::println(stderr, "[{}] FAIL: data did not arrive in order", name);
        return 1;
    }

    std::println(stderr, "[{}] PASS", name);
    return 0;
}

template <typename Q>
void run_pingpong(std::string_view name) {
    Q ab, ba;
    std::vector<uint64_t> rtt(ping_pong_rounds, 0);
    std::barrier sync(2);

    std::jthread echo([&] {
        pin_thread(consumer_core);
        sync.arrive_and_wait();

        size_t v{};
        for (size_t i = 0; i < pingpong_warmup + ping_pong_rounds; ++i) {
            while (!ab.pop(v)) {
            }
            while (!ba.push(std::move(v))) {
            }
        }
    });

    std::jthread ping([&] {
        pin_thread(producer_core);
        sync.arrive_and_wait();

        for (size_t i = 0; i < pingpong_warmup; ++i) {
            size_t v = i;
            while (!ab.push(std::move(v))) {
            }
            while (!ba.pop(v)) {
            }
        }

        for (size_t i = 0; i < ping_pong_rounds; ++i) {
            size_t v = i;
            const uint64_t t0 = rdtsc_start();
            while (!ab.push(std::move(v))) {
            }
            while (!ba.pop(v)) {
            }
            rtt[i] = rdtsc_end() - t0;
        }
    });

    ping.join();
    echo.join();

    std::ranges::sort(rtt);
    const auto p50 = rtt[ping_pong_rounds / 2];
    const auto p99 = rtt[ping_pong_rounds * 99 / 100];
    const auto p999 = rtt[ping_pong_rounds * 999 / 1000];

    std::println("{},latency,p50,{}", name, p50);
    std::println("{},latency,p99,{}", name, p99);
    std::println("{},latency,p999,{}", name, p999);
    std::println(stderr, "[{}] RTT p50 {} / p99 {} / p999 {} TSC ticks", name, p50, p99, p999);
}

template <typename Q>
void run_throughput(std::string_view name) {
    Q queue;
    std::barrier sync(2);
    constexpr size_t prefill = buffer_size / 2;
    constexpr size_t max_occ_samples = (prefill + item_count) / occ_sample_stride + 1;
    uint64_t t0{}, t1{};

    // Pre-allocate outside the timed loop, sampled at 1/occ_sample_stride to avoid perturbing the
    // hot path.
    std::vector<size_t> occ_samples;
    occ_samples.reserve(max_occ_samples);

    std::jthread prod([&] {
        auto prod_loop = [&](size_t iterations) {
            for (size_t i = 0; i < iterations; ++i) {
                size_t v = i;
                while (!queue.push(std::move(v))) {
                }
            }
        };

        pin_thread(producer_core);
        sync.arrive_and_wait();
        prod_loop(throughput_warmup);
        prod_loop(prefill);
        sync.arrive_and_wait();

        t0 = rdtsc_start();
        prod_loop(item_count);
        t1 = rdtsc_end();
    });

    std::jthread cons([&] {
        auto con_loop = [&](size_t iterations, bool sample) {
            size_t v{};
            for (size_t i = 0; i < iterations; ++i) {
                while (!queue.pop(v)) {
                }
                if (sample && ((i & (occ_sample_stride - 1)) == 0)) {
                    occ_samples.push_back(queue.size_approx());
                }
                // Prevent the compiler from optimizing away the loop
                asm volatile("" : "+r"(v));
            }
        };

        pin_thread(consumer_core);
        sync.arrive_and_wait();
        con_loop(throughput_warmup, false);
        sync.arrive_and_wait();
        con_loop(prefill + item_count, true);
    });

    prod.join();
    cons.join();

    const double ticks_per_item = double(t1 - t0) / item_count;
    std::ranges::sort(occ_samples);
    const size_t occ_p50 = occ_samples[occ_samples.size() / 2];

    std::println("{},throughput,ticks_per_item,{:.2f}", name, ticks_per_item);
    std::println("{},throughput,occ_p50,{}", name, occ_p50);
    std::println(stderr, "[{}] {:.2f} TSC ticks/item (occ_p50 {})", name, ticks_per_item, occ_p50);
}

template <typename Q>
void run_paced_interval(std::string_view name, uint64_t interval_ticks) {
    Q queue;
    std::vector<uint64_t> latencies(paced_rounds, 0);
    std::barrier sync(2);

    std::jthread prod([&] {
        pin_thread(producer_core);
        sync.arrive_and_wait();

        uint64_t next_t = rdtsc_start();
        for (size_t i = 0; i < paced_warmup + paced_rounds; ++i) {
            next_t += interval_ticks;
            while (rdtsc_now() < next_t) {
            }
            // Stamp the scheduled arrival time (not rdtsc_now) to avoid coordinated omission under
            // backpressure.
            size_t v = next_t;
            while (!queue.push(std::move(v))) {
            }
        }
    });

    std::jthread cons([&] {
        pin_thread(consumer_core);
        sync.arrive_and_wait();

        size_t v{};
        for (size_t i = 0; i < paced_warmup; ++i) {
            while (!queue.pop(v)) {
            }
        }
        for (size_t i = 0; i < paced_rounds; ++i) {
            while (!queue.pop(v)) {
            }
            const uint64_t now = rdtsc_now();
            latencies[i] = now > v ? (now - v) : 0;
        }
    });

    prod.join();
    cons.join();

    std::ranges::sort(latencies);
    const auto p50 = latencies[paced_rounds / 2];
    const auto p99 = latencies[paced_rounds * 99 / 100];
    const auto p999 = latencies[paced_rounds * 999 / 1000];

    std::println("{},paced_{},p50,{}", name, interval_ticks, p50);
    std::println("{},paced_{},p99,{}", name, interval_ticks, p99);
    std::println("{},paced_{},p999,{}", name, interval_ticks, p999);
    std::println(stderr,
                 "[{} @ {} ticks/item] one-way p50 {} / p99 {} / p999 {} TSC ticks",
                 name,
                 interval_ticks,
                 p50,
                 p99,
                 p999);
}

template <typename Q>
void run_paced(std::string_view name) {
    static constexpr std::array<uint64_t, 9> intervals{250, 160, 110, 80, 65, 55, 48, 42, 36};
    for (uint64_t interval : intervals) {
        run_paced_interval<Q>(name, interval);
    }
}

template <typename Q>
int run(std::string_view name, std::string_view mode) {
    if (mode == "latency") {
        run_pingpong<Q>(name);
        return 0;
    }

    if (mode == "throughput") {
        run_throughput<Q>(name);
        return 0;
    }

    if (mode == "paced") {
        run_paced<Q>(name);
        return 0;
    }

    if (mode == "verify") {
        return run_verify<Q>(name);
    }

    std::println(stderr, "unknown mode: {}", mode);
    return 2;
}

int main(int argc, char** argv) {
    if (argc < 3) {
        std::println(stderr,
                     "usage: {} <lock|naive|boost|padded|shadow> "
                     "<latency|throughput|paced|verify>",
                     argv[0]);
        return 2;
    }

    const std::string_view impl = argv[1];
    const std::string_view mode = argv[2];

    pin_thread(main_core);

    if (impl == "padded")
        return run<PaddedIndexSpsc<size_t, buffer_size>>(impl, mode);
    if (impl == "shadow")
        return run<ShadowIndexSpsc<size_t, buffer_size>>(impl, mode);
    if (impl == "boost")
        return run<BoostSpsc<size_t, buffer_size>>(impl, mode);
    if (impl == "naive")
        return run<NaiveSpsc<size_t, buffer_size>>(impl, mode);
    if (impl == "lock")
        return run<LockSpsc<size_t, buffer_size>>(impl, mode);

    std::println(stderr, "unknown impl: {}", impl);
    return 2;
}
