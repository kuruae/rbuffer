from __future__ import annotations

import csv
from pathlib import Path
from statistics import median

import matplotlib.pyplot as plt
from matplotlib.ticker import ScalarFormatter
import numpy as np

IMPLS = ["lock", "naive", "boost", "padded", "shadow"]
LOCKFREE_IMPLS = ["naive", "boost", "padded", "shadow"]
FAST_IMPLS = ["boost", "padded", "shadow"]

TSC_MHZ = 3494.4  # Detected invariant TSC frequency (dmesg): 1 tick = 0.28617 ns

LABELS = {
    "lock": "Lock-based",
    "naive": "Naive lock-free",
    "boost": "Boost SPSC",
    "padded": "Padded indices",
    "shadow": "Shadow indices",
}

COLORS = {
    "lock": "#BA5A5A",
    "naive": "#4FA6A8",
    "boost": "#D4A017",
    "padded": "#5B9E47",
    "shadow": "#4B72B0",
}

MARKERS = {
    "boost": "s",
    "padded": "o",
    "shadow": "^",
}

LATENCY_METRICS = ["p50", "p99", "p999"]
LATENCY_TICKS = ["p50", "p99", "p99.9"]
THROUGHPUT_METRIC = "ticks_per_item"
PACED_INTERVALS = [250, 160, 110, 80, 65, 55, 48, 42, 36]

BASE = Path(__file__).resolve().parent
CSV_PATH = BASE.parent / "results" / "bench.csv"
PACED_PATH = BASE.parent / "results" / "paced.csv"

RTT_OUT_PATH = BASE / "pingpong_rtt.png"
SAT_OUT_PATH = BASE / "saturated_throughput.png"
PACED_OUT_PATH = BASE / "paced_latency.png"


def load(path: Path) -> dict[tuple[str, str], dict[str, list[float]]]:
    data: dict[tuple[str, str], dict[str, list[float]]] = {}

    with path.open(newline="") as handle:
        for row in csv.reader(handle):
            if not row or row[0] == "trial":
                continue
            if len(row) == 5:
                _, impl, mode, metric, value = row
            else:
                impl, mode, metric, value = row
            data.setdefault((mode, metric), {}).setdefault(impl, []).append(float(value))

    return data


def load_by_trial(path: Path) -> dict[tuple[str, str, str], dict[str, float]]:
    data: dict[tuple[str, str, str], dict[str, float]] = {}

    with path.open(newline="") as handle:
        for row in csv.reader(handle):
            if not row or row[0] == "trial":
                continue
            if len(row) == 5:
                trial, impl, mode, metric, value = row
                data.setdefault((impl, mode, metric), {})[trial] = float(value)

    return data


def summarize(values: list[float]) -> tuple[float, float, float]:
    center = median(values)
    return center, min(values), max(values)


def style(ax: plt.Axes, both_axes: bool = False) -> None:
    ax.grid(True if both_axes else "y", which="major", linestyle="--", alpha=0.45)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)


def apply_plain_log_y(ax: plt.Axes, ticks: list[int] | None = None) -> None:
    ax.set_yscale("log")
    if ticks is not None:
        ax.set_yticks(ticks)
    formatter = ScalarFormatter()
    formatter.set_scientific(False)
    ax.yaxis.set_major_formatter(formatter)
    ax.yaxis.set_minor_formatter(plt.NullFormatter())


def plot_rtt() -> None:
    if not CSV_PATH.exists():
        raise SystemExit(f"missing {CSV_PATH}; run `make bench` first")

    data = load(CSV_PATH)
    fig, ax = plt.subplots(figsize=(9.5, 4.6))

    x = np.arange(len(LATENCY_METRICS))
    offsets = np.linspace(-0.24, 0.24, len(LOCKFREE_IMPLS))

    for idx, impl in enumerate(LOCKFREE_IMPLS):
        centers, lower, upper = [], [], []
        for metric in LATENCY_METRICS:
            center, lo, hi = summarize(data[("latency", metric)][impl])
            centers.append(center)
            lower.append(center - lo)
            upper.append(hi - center)

        ax.errorbar(
            x + offsets[idx],
            centers,
            yerr=[lower, upper],
            fmt="o",
            color=COLORS[impl],
            ecolor=COLORS[impl],
            markersize=7.5,
            markeredgecolor="black",
            markeredgewidth=0.6,
            elinewidth=1.6,
            capsize=4,
            label=LABELS[impl],
        )

    lock_meds = [int(median(data[("latency", m)]["lock"])) for m in LATENCY_METRICS]
    ax.text(
        0.02,
        0.96,
        f"Lock-based (off-scale): p50={lock_meds[0]}, p99={lock_meds[1]}, p99.9={lock_meds[2]} ticks",
        transform=ax.transAxes,
        va="top",
        fontsize=8.5,
        color="#7A2E2E",
        bbox=dict(boxstyle="round,pad=0.3", facecolor="#FDF2F2", edgecolor="#D9A7A7", alpha=0.9),
    )

    ax.set_xticks(x)
    ax.set_xticklabels(LATENCY_TICKS, fontsize=11.5)
    ax.set_ylim(500, 1400)
    ax.set_ylabel("Latency (ticks)", fontsize=11, fontweight="bold")
    ax.set_title("Ping-pong RTT: lock-free queues are within ~10%", fontsize=13, fontweight="bold", pad=12)
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=4, fontsize=9.5, frameon=True)
    style(ax)

    fig.tight_layout()
    fig.savefig(RTT_OUT_PATH, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"Chart successfully saved as {RTT_OUT_PATH}")


def plot_saturated() -> None:
    if not CSV_PATH.exists():
        return

    data = load(CSV_PATH)
    by_trial = load_by_trial(CSV_PATH)
    rng_strip = np.random.default_rng(42)
    rng_scat = np.random.default_rng(7)

    fig, (ax_strip, ax_scat) = plt.subplots(1, 2, sharey=True, figsize=(13.5, 4.8))
    fig.suptitle(
        "Saturated throughput: bimodal for padded and shadow",
        fontsize=13.5,
        fontweight="bold",
        y=0.99,
    )

    # Left: strip plot (all 5 impls)
    thr_x = np.arange(len(IMPLS))
    for idx, impl in enumerate(IMPLS):
        vals = data[("throughput", THROUGHPUT_METRIC)][impl]
        med = median(vals)
        jitter = rng_strip.uniform(-0.14, 0.14, size=len(vals))
        ax_strip.scatter(
            np.full(len(vals), idx) + jitter,
            vals,
            color=COLORS[impl],
            s=42,
            alpha=0.75,
            edgecolors="black",
            linewidth=0.5,
            zorder=3,
        )
        ax_strip.hlines(med, idx - 0.24, idx + 0.24, colors="black", linewidth=2.3, zorder=4)
        ax_strip.annotate(
            f"{med:.1f}",
            xy=(idx + 0.26, med),
            va="center",
            ha="left",
            fontsize=8.5,
            fontweight="bold",
            color="#222222",
        )

    ax_strip.set_xticks(thr_x)
    ax_strip.set_xticklabels([LABELS[impl] for impl in IMPLS], rotation=18, ha="right", fontsize=9.5)
    ax_strip.set_xlim(-0.5, len(IMPLS) - 0.15)
    ax_strip.set_ylabel("Cost (ticks/item)", fontsize=11, fontweight="bold")
    ax_strip.set_title("Per-run cost distribution", fontsize=11.5, fontweight="bold", pad=10)
    apply_plain_log_y(ax_strip, [10, 20, 50, 100, 200, 500, 1000, 2000])
    ax_strip.set_ylim(6, 2200)
    style(ax_strip)

    # Right: occupancy scatter (boost, padded, shadow) with distinct markers
    for impl in FAST_IMPLS:
        occ_map = by_trial.get((impl, "throughput", "occ_p50"), {})
        thr_map = by_trial.get((impl, "throughput", THROUGHPUT_METRIC), {})
        if occ_map and thr_map:
            trials = sorted(set(occ_map) & set(thr_map), key=int)
            occ = np.array([occ_map[t] for t in trials], dtype=float)
            thr = np.array([thr_map[t] for t in trials], dtype=float)
        else:
            occ = np.array(data[("throughput", "occ_p50")][impl], dtype=float)
            thr = np.array(data[("throughput", THROUGHPUT_METRIC)][impl], dtype=float)

        occ_plot = np.where(
            occ > 200,
            occ * rng_scat.uniform(0.94, 1.06, size=len(occ)),
            occ + rng_scat.uniform(-6, 6, size=len(occ)),
        )
        occ_plot = np.clip(occ_plot, 0, None)

        ax_scat.scatter(
            occ_plot,
            thr,
            label=LABELS[impl],
            color=COLORS[impl],
            marker=MARKERS[impl],
            s=75,
            alpha=0.75,
            edgecolors="black",
            linewidth=0.6,
            zorder=3 if impl != "shadow" else 4,
        )

    ax_scat.set_xscale("symlog", linthresh=100)
    ax_scat.set_xticks([0, 50, 100, 1000, 10000, 65536])
    ax_scat.set_xticklabels(["0", "50", "100", "1k", "10k", "65k"])
    ax_scat.set_xlim(-15, 115000)
    ax_scat.set_xlabel("Median occupancy (occ_p50)", fontsize=11, fontweight="bold")
    ax_scat.set_title("Cost vs queue occupancy", fontsize=11.5, fontweight="bold", pad=10)
    ax_scat.text(25, 110, "lockstep", fontsize=9.5, fontweight="bold", color="#444444", ha="center")
    ax_scat.text(65536, 110, "producer ahead", fontsize=9.5, fontweight="bold", color="#444444", ha="center")
    ax_scat.legend(loc="upper left", bbox_to_anchor=(1.02, 1), fontsize=9.5, frameon=True)
    style(ax_scat, both_axes=True)

    fig.tight_layout(rect=[0, 0, 1, 0.94])
    fig.savefig(SAT_OUT_PATH, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"Chart successfully saved as {SAT_OUT_PATH}")


def plot_paced() -> None:
    if not PACED_PATH.exists():
        return

    data = load(PACED_PATH)
    rates = np.array([TSC_MHZ / iv for iv in PACED_INTERVALS])  # M items/s

    fig, (ax_p50, ax_p99) = plt.subplots(1, 2, figsize=(14.5, 5.2), sharey=True)
    fig.suptitle(
        "Paced load: shadow sustains ~73 M items/s vs ~44 M items/s for padded",
        fontsize=13,
        fontweight="bold",
        y=0.99,
    )

    y_sat_threshold = 2e5
    for ax, metric, title in [
        (ax_p50, "p50", "p50 Latency"),
        (ax_p99, "p99", "p99 Latency"),
    ]:
        ax.axhspan(y_sat_threshold, 5e5, color="#F4E6E6", alpha=0.65, zorder=1)
        ax.axhline(y_sat_threshold, color="#B06060", linestyle="--", linewidth=1, zorder=2)
        ax.text(
            rates[0] + 1.5,
            2.35e5,
            "off-scale: queue full (latency ≈ capacity × interval)",
            fontsize=8.2,
            color="#8B3A3A",
            fontweight="bold",
        )

        for impl in FAST_IMPLS:
            meds, q25s, q75s = [], [], []
            for iv in PACED_INTERVALS:
                vals = np.array(data[(f"paced_{iv}", metric)][impl])
                meds.append(float(np.median(vals)))
                q25s.append(float(np.percentile(vals, 25)))
                q75s.append(float(np.percentile(vals, 75)))

            ax.plot(
                rates,
                meds,
                marker=MARKERS[impl],
                linestyle="-",
                color=COLORS[impl],
                linewidth=2.2,
                markersize=5.5,
                label=LABELS[impl],
                zorder=4,
            )
            ax.fill_between(rates, q25s, q75s, color=COLORS[impl], alpha=0.16, zorder=3)

        ax.set_yscale("log")
        ax.set_ylim(180, 4e5)
        ax.set_xlabel("Offered rate (M items/s)", fontsize=10.5, fontweight="bold")
        ax.set_title(title, fontsize=12, fontweight="bold", pad=26)
        style(ax, both_axes=True)

        ax_top = ax.twiny()
        ax_top.set_xlim(ax.get_xlim())
        tick_idx = [0, 2, 3, 5, 6, 8]
        ax_top.set_xticks([rates[i] for i in tick_idx])
        ax_top.set_xticklabels([f"{PACED_INTERVALS[i] * 1000.0 / TSC_MHZ:.0f} ns" for i in tick_idx], fontsize=8.5, color="#555555")
        ax_top.set_xlabel("Inter-arrival interval (ns, TSC 3.494 GHz)", fontsize=9, color="#555555", labelpad=4)
        ax_top.spines["right"].set_visible(False)

    ax_p50.set_ylabel("Latency (ticks)", fontsize=11, fontweight="bold")
    handles, labels = ax_p50.get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", bbox_to_anchor=(0.5, 0.93), ncol=3, fontsize=9.5, frameon=True)

    fig.tight_layout(rect=[0, 0, 1, 0.87])
    fig.savefig(PACED_OUT_PATH, dpi=300, bbox_inches="tight")
    plt.close(fig)
    print(f"Chart successfully saved as {PACED_OUT_PATH}")


def main() -> None:
    plot_rtt()
    plot_saturated()
    plot_paced()


if __name__ == "__main__":
    main()
