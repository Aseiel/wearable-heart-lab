"""
How far behind the Polar H10 does a watch's live heart rate run, and does it follow at all?

Both devices record at the same time (record_both.py --h10, or polar_h10.py next to a watch script),
each to a czas;bpm CSV with ISO local times. The watch's lag is the shift that makes its curve sit
closest to the H10's (smallest mean absolute difference over the overlap), searched from 0 to 30 s.
The H10's own number is the strap's beat detector on a chest ECG, so it is the referee.

    python live_hr_lag.py --ref h10_pulse.csv --watch mt200_pulse.csv
    python live_hr_lag.py --ref h10_pulse.csv --watch mt200_pulse.csv --phases phases.json \
        --ref2 h10_pulse_b.csv --watch2 e300dl_pulse.csv --phases2 phases_b.json --out docs/live-hr-lag.png

--phases is the timer file of a two-minute test ({"phases": [{name, start, end}, ...]}, epoch seconds):
the chart's x axis then counts from the start of the second phase and shades the third.
"""
import argparse
import bisect
import csv
import datetime as dt
import json
import statistics as st


def load(path):
    out = []
    with open(path, encoding="utf-8") as fh:
        for row in list(csv.reader(fh, delimiter=";"))[1:]:
            if len(row) > 1 and row[1]:
                out.append((dt.datetime.fromisoformat(row[0]).timestamp(), float(row[1])))
    return out


def nearest(series, t):
    ts = [a for a, _ in series]
    i = min(max(bisect.bisect_left(ts, t), 1), len(series) - 1)
    return series[i][1] if abs(series[i][0] - t) < abs(series[i - 1][0] - t) else series[i - 1][1]


def lag(ref, watch, max_lag=30):
    """(best lag s, mean abs diff at it, mean abs diff with no shift)."""
    lo = max(ref[0][0], watch[0][0])
    hi = min(ref[-1][0], watch[-1][0]) - max_lag
    grid = [lo + i for i in range(int(hi - lo))]
    if not grid:
        raise SystemExit("The two recordings overlap by less than the lag search window.")
    err = {k: st.mean(abs(nearest(watch, t + k) - nearest(ref, t)) for t in grid)
           for k in range(max_lag + 1)}
    best = min(err, key=err.get)
    return best, err[best], err[0]


def panel(ax, ref, watch, phases, watch_name, colors):
    t0 = phases["phases"][1]["start"] if phases else ref[0][0]
    if phases:
        b = phases["phases"][2]
        ax.axvspan(b["start"] - t0, b["end"] - t0, color="#898781", alpha=0.16, lw=0)
        for p in phases["phases"][1:3]:
            ax.text((p["start"] + p["end"]) / 2 - t0, 0.97, p["name"], transform=ax.get_xaxis_transform(),
                    ha="center", va="top", fontsize=9, color="#52514e")
    ax.plot([t - t0 for t, _ in ref], [v for _, v in ref], color=colors[0], lw=2, label="Polar H10 (chest ECG)")
    ax.plot([t - t0 for t, _ in watch], [v for _, v in watch], color=colors[1], lw=2, ls=(0, (5, 3)),
            label=watch_name)
    ax.grid(axis="y", color="#e1e0d9", lw=1)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors="#898781", labelsize=9)
    ax.set_ylabel("bpm", color="#898781", fontsize=9)
    ax.legend(frameon=False, fontsize=9, loc="upper left")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--ref", required=True)
    p.add_argument("--watch", required=True)
    p.add_argument("--watch-name", default="watch")
    p.add_argument("--phases")
    p.add_argument("--ref2")
    p.add_argument("--watch2")
    p.add_argument("--watch2-name", default="second watch")
    p.add_argument("--phases2")
    p.add_argument("--out", help="PNG of the curves")
    a = p.parse_args()

    pairs = [(a.ref, a.watch, a.watch_name, a.phases)]
    if a.ref2 and a.watch2:
        pairs.append((a.ref2, a.watch2, a.watch2_name, a.phases2))
    loaded = []
    for ref_p, watch_p, name, ph_p in pairs:
        ref, watch = load(ref_p), load(watch_p)
        phases = json.load(open(ph_p)) if ph_p else None
        k, e, e0 = lag(ref, watch)
        span = (min(v for _, v in ref), max(v for _, v in ref))
        wspan = (min(v for _, v in watch), max(v for _, v in watch))
        print(f"{name}: lag {k} s (mean |diff| {e:.1f} bpm, {e0:.1f} with no shift); "
              f"H10 range {span[0]:.0f}-{span[1]:.0f}, {name} range {wspan[0]:.0f}-{wspan[1]:.0f}")
        loaded.append((ref, watch, name, phases))

    if a.out:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axes = plt.subplots(len(loaded), 1, figsize=(9, 3.2 * len(loaded)), sharex=True, squeeze=False)
        palette = ["#eb6834", "#1baf7a"]
        for ax, (ref, watch, name, phases), c in zip(axes[:, 0], loaded, palette):
            panel(ax, ref, watch, phases, name, ("#2a78d6", c))
        axes[-1, 0].set_xlabel("seconds from the start of the first test minute", color="#898781", fontsize=9)
        fig.tight_layout()
        fig.savefig(a.out, dpi=150)
        print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
