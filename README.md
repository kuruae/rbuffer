# SPSC Ring Buffer Benchmarks (`rbuffer`)

Benchmarks of single-producer single-consumer (SPSC) ring buffers in C++23. 
The project compares lock-free and lock-based implementations, exploring different strategies and their behavior under different arrival rates.

## TL;DR

This project started as a training ground for lock-free programming. I decided to extend it after receiving a tip about shadow indices: keeping a local copy of the other thread's index to avoid repeatedly accessing its shared cache line.
Shadow indices aren't an automatic win across the board:

* On ping-pong latency, `shadow`, `padded`, and `boost` are within a few percent of each
  other (~204-212 ns median RTT); the mutex queue is ~3.4x slower.
* Saturated throughput is bimodal (with a few intermediate runs). Most runs end up either near
  empty (*lockstep*) or near full (*producer-ahead*). Medians over 15 runs hide this,
  so I report occupancy and per-regime splits next to every number.
* Under paced load (simulating a feed handler), `shadow` holds up to a higher
  arrival rate (keeping `p99` ~ 5 µs down to `48` ticks/item, ~`73 M items/s`, where
  `padded` and `boost` saturate around `65-80` ticks/item, ~`44-54 M items/s`).

## Implementations

1. **Naive (`includes/NaiveSpsc.hpp`)**: Lock-free, sequentially consistent atomics with
   both indices sharing a cache line, to expose false sharing.
2. **Padded indices (`includes/PaddedIndexSpsc.hpp`)**: Lock-free ring buffer with
   acquire/release ordering and producer/consumer indices padded onto separate cache
   lines.
3. **Shadow indices (`includes/ShadowIndexSpsc.hpp`)**: Same design, but each side keeps
   a local copy of the other's index on its own cache line to avoid reloading the shared
   cache line on every operation.
4. **Boost (`includes/BoostSpsc.hpp`)**: Wrapper around `boost::lockfree::spsc_queue`,
   used as a baseline.
5. **Lock (`includes/LockSpsc.hpp`)**: A `std::mutex`-protected queue.

## Setup

* **CPU**: 13th Gen Intel Core i5-13600KF (hybrid); pinned CPUs `0` (main), `2`
  (producer), and `4` (consumer/echo) verified via `lscpu -e` as three distinct physical
  P-cores (non-siblings).
* **TSC**: `3.4944 GHz` (`1 tick ~ 0.286 ns`).
* **OS / Kernel / Governor**: Arch Linux, kernel `7.3.6-arch1-2`, `powersave` governor.
* **Compiler**: `clang++ 23.1.5` (`-std=c++23 -pthread -O3 -DNDEBUG -march=native -g`;
  `make profile` adds `-fno-omit-frame-pointer` for `perf`).
* **Capacity & Warmup**: `65,536` items (`512 KiB` of `size_t` payload). Latency discards
  `50,000` round trips; throughput warms up `100,000` items and pre-fills half the ring;
  paced latency discards `50,000` items before recording `1,000,000` samples per rate.

## Metrics

* **Latency (ping-pong RTT)**: Two queues form a round trip between producer and echo
  threads. Each sample covers push -> echo -> pop, reported as p50/p99/p999 in TSC ticks.
* **Throughput (saturated)**: Producer pushes `10,100,000` items into a half-prefilled
  queue while consumer drains with tight spins (no `PAUSE` instruction, which measured
  `111.2` cycles/iteration on core 2). Consumer also samples `size_approx()` every
  `4,096` pops (`occ_p50`) to identify the occupancy regime.
* **Paced latency (open-loop load)**: Producer sends payloads at controlled intervals
  (`250` down to `36` TSC ticks/item) using the scheduled timestamp `next_t` as the
  payload (avoiding coordinated omission under backpressure), and consumer records
  one-way latency (`p50`/`p99`/`p999`).

All metrics use raw `rdtsc`/`rdtscp` deltas with no calibration subtraction.

## Key findings (medians over 15 runs, capacity = 65,536)

### 1. Ping-pong RTT & saturated throughput

| Impl | RTT p50 / p99 / p999 (ticks) | RTT p50 | Below half (<32k) | Above half (>=32k) | Cost min / med / max |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `shadow` | 714 / 784 / 871 | ~204 ns | 14/15 (med 28.3) | 1/15 (10.6) | 10.6 / 28.1 / 37.8 |
| `padded` | 724 / 802 / 938 | ~207 ns | 4/15 (med 51.3) | 11/15 (med 11.8) | 9.0 / 13.4 / 53.9 |
| `boost` | 742 / 819 / 924 | ~212 ns | 0/15 | 15/15 (med 45.9) | 41.3 / 45.9 / 54.2 |
| `naive` | 760 / 928 / 1025 | ~217 ns | 11/15 (med 224.2) | 4/15 (med 138.8) | 125.3 / 224.2 / 408.0 |
| `lock` | 2444 / 3452 / 6372 | ~699 ns | 11/15 (med 435.7) | 4/15 (med 426.1) | 302.2 / 435.7 / 1559.5 |

`Cost` is in TSC ticks/item (lower is better). `shadow`, `padded`, and `boost` are within
a few percent of each other on ping-pong RTT (`~204-212 ns p50`).

![Ping-pong RTT](plot/pingpong_rtt.png)
*Figure 1: Median round-trip latency and min-max range across n=15 runs (linear scale; `lock` off-scale at 2,444 / 3,452 / 6,372 ticks).*

Each saturated throughput run lands in one of two regimes (plus a few intermediate
runs at `1.9k`, `5k`, `9k`, `44k`, `47k`), and I don't control which:
* **Lockstep** (`occ_p50` near 0): the consumer is right behind the producer, so they
  work on neighbouring slots (often on the same 64-byte line) and the consumer's reload
  of `tail_` pulls that line away from the producer. 
  Here, `shadow` costs ~18-38 ticks/item across 14/15 runs. `padded` costs ~50-54 ticks/item
  in its 3 near-empty runs, with one intermediate run at 15.5 ticks/item (occ_p50 = 9,004).
  Caching does help when the consumer stays close to the producer.
* **Producer-ahead** (`occ_p50` near `65k`): the threads are 100+ slots apart and never
  touch the same payload line at the same time. Here `padded` is `9-22` ticks/item
  (mostly `10-13`, `11/15` runs) and `shadow` is `10.6` (`1/15` run).

Why `padded` lands in the fast producer-ahead regime more often than `shadow` (`11/15` vs `1/15`)
isn't established here. With only `3` lockstep runs for `padded` and `1`
producer-ahead run for `shadow`, I wouldn't read too much into the per-regime medians.

A full queue isn't automatically fast, though. `boost` runs at full occupancy
in all 15 runs but takes `45.94` ticks/item. `perf stat` on core 2 shows `boost` executing
~2.9x more instructions (`440M` vs `151M`) \~with 4.6x more L1d load misses and \~6.9x more branch
misses than `padded`.

On `naive`, `perf c2c` (`14,697` records) isolates the false-sharing part from `seq_cst`:
81.65% of all HITMs (`356` of `436` local HITMs) concentrate on a single shared cache
line (`6,545` records).

![Saturated Throughput](plot/saturated_throughput.png)
*Figure 2: Shared log Y-axis across n=15 runs per implementation. Left: per-run producer cost with median bar. Right: same runs plotted against per-run median occupancy (`occ_p50`, symlog X-axis with slight visual jitter).*

### 2. Paced one-way latency (medians over 15 runs)

| Interval (ticks/item) | `shadow` p50 / p99 | `padded` p50 / p99 | `boost` p50 / p99 |
| :--- | :---: | :---: | :---: |
| `250` (~71.5 ns) | 277 / 590 (~79 / 169 ns) | 385 / 727 (~110 / 208 ns) | 392 / 775 (~112 / 222 ns) |
| `80` (~22.9 ns) | 473 / 1,731 (~135 / 495 ns) | 1,184 / 366k (~339 ns / 105 µs) | 4,379 / 274k (~1.25 µs / 78 µs) |
| `48` (~13.7 ns) | 588 / 17.7k (~168 ns / 5.06 µs) | 11.2M / 20.6M (~3.21 / 5.90 ms) | 19.0M / 33.0M (~5.44 / 9.43 ms) |

![Paced Latency](plot/paced_latency.png)
*Figure 3: Median and IQR one-way latency across n=15 runs (log Y-axis, TSC 3.494 GHz). Top axis shows inter-arrival interval in ns.*

The lockstep results in Figure 2 help explain the saturation points in Figure 3. 
`padded` costs `~50-54` ticks/item when the consumer stays close to the producer,
matching its breakdown around `65-80` ticks/item under paced load. 
`shadow` costs `~18-38` ticks/item in the same regime and holds up until `42-48` ticks/item (`~73-83` M items/s).

This explains why `padded`'s saturated median is misleading: most of that performance comes from draining a large backlog, not steady traffic.

(p99.9 in paced tests seemed too affected by OS scheduling so I did not include it on the chart)

### 3. Discarded approach (periodic index refresh)


I also tried refreshing the cached index every `N` operations (`32`, `256`, `4096`). It
moved some runs between the two regimes on this CPU, but only indirectly: whether a `push`
or `pop` succeeds depends on the true indices, so refreshing can't limit how far ahead the
producer gets. It only changes how often a thread touches the other's cache line. It
didn't help under paced load and hurt ping-pong tails, so I removed it.

## Limitations

* 8-byte `size_t` payload, single capacity (`65,536`), single machine, single compiler.
* Timings are raw TSC ticks and include `lfence`/`rdtsc` overhead, so compare ratios
  rather than treating numbers as bare operation costs.
* `naive` differs from `padded` in two ways (`seq_cst` and false sharing); `perf c2c` is
  the evidence for the false-sharing part.
* `size_approx()` in `throughput` reads a remote atomic index once every `4,096` pops
  (negligible, <0.03% of operations, but non-zero).

## Building and Running

Requires a C++23 compiler, Boost, and an x86-64 Linux system.

```bash
make
./rbuf <impl> <mode>
```

where `<impl>` is one of `lock`, `naive`, `boost`, `padded`, `shadow`, and `<mode>` is
`latency`, `throughput`, `paced`, or `verify`. Results are written as CSV to stdout while
human summaries go to stderr.

```bash
make verify
make bench
make bench-paced
make profile   # adds -fno-omit-frame-pointer for perf
cd plot && uv run plot_benchmarks.py
``
