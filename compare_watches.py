"""
Compare two watches recorded at the same time: MT200 (Veepoo, optical) and E300DL (YCBT, optical + ECG).

The ECG is the referee. R-peaks in the E300DL's ECG give beat-to-beat heart rate, which is what a
chest strap or a clinic ECG would measure; each watch's reported BPM is scored against it. Without
an ECG trace the two watches can only be compared with each other (agreement), which says how
much they differ but not which one is right - the report says so.

    python compare_watches.py --mt200 mt200_pulse.csv --e300dl e300dl_pulse.csv --ecg e300dl_ecg.csv --mt200-ecg mt200_ecg.csv -o comparison

Writes <out>.png (traces, ECG strip with detected beats, Bland-Altman) and <out>.txt (the numbers),
and prints the same numbers.
"""
import argparse
import csv
import datetime as dt

import numpy as np


# Recordings made before 2026-12-09 have the first version's Polish column names.
OLD_COLUMNS = {"czas": "time", "wartosc": "value", "zrodlo": "source", "kanal": "channel", "typ": "type"}


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        r = csv.DictReader(f, delimiter=";")
        r.fieldnames = [OLD_COLUMNS.get(c, c) for c in r.fieldnames or []]
        return list(r)


def t_of(s):
    return dt.datetime.fromisoformat(s).timestamp()


def load_bpm(path, source=None):
    rows = read_csv(path)
    if source and rows and "source" in rows[0]:
        for src in (source if isinstance(source, tuple) else (source,)):
            picked = [r for r in rows if r["source"] == src]
            if picked:
                rows = picked
                break
        else:
            rows = []
    t = np.array([t_of(r["time"]) for r in rows])
    v = np.array([float(r["bpm"]) for r in rows])
    keep = (v >= 30) & (v <= 220)
    return t[keep], v[keep]


def ecg_to_hr(path):
    """Return (sample_times, ecg, peak_times, rr_seconds, fs)."""
    from scipy.signal import butter, filtfilt, find_peaks

    rows = read_csv(path)
    n = np.array([int(r["n"]) for r in rows])
    x = np.array([float(r["value"]) for r in rows])
    arr = np.array([t_of(r["time"]) for r in rows])
    # Samples arrive in frames stamped with the arrival time; the last sample of each frame was
    # the newest when it was sent. A line through (n_last, arrival) gives the true sample clock.
    # The stream can pause (the MT200 stops for 2-6 s when one 40-s test ends and the next starts),
    # so the clock is fitted per segment: one shared rate, and each segment anchored on its own
    # earliest arrivals (the frames that waited least in the radio).
    last = np.r_[np.nonzero(np.diff(arr))[0], len(arr) - 1]
    fn, ft = n[last].astype(float), arr[last]
    cut = np.nonzero(np.diff(ft) > 1.0)[0] + 1
    segs = [s for s in np.split(np.arange(len(ft)), cut) if len(s) >= 3] or [np.arange(len(ft))]
    dx = np.concatenate([fn[s] - fn[s].mean() for s in segs])
    dy = np.concatenate([ft[s] - ft[s].mean() for s in segs])
    slope = float((dx * dy).sum() / (dx * dx).sum())
    fs = 1.0 / slope
    ends = [fn[s[-1]] for s in segs[:-1]]                  # last sample index of each earlier segment
    seg_of = np.searchsorted(ends, n, side="left")
    t = np.empty(len(n))
    for k, s in enumerate(segs):
        anchor = np.percentile(ft[s] - fn[s] * slope, 10)
        t[seg_of == k] = anchor + n[seg_of == k] * slope

    lo, hi = 5.0, min(25.0, fs * 0.45)
    b, a = butter(2, [lo / (fs / 2), hi / (fs / 2)], btype="band")
    y = filtfilt(b, a, x - np.median(x))
    # QRS is the steepest thing in the trace; polarity depends on which hand touches the electrode.
    if np.percentile(y, 99.5) < -np.percentile(y, 0.5):
        y = -y
    energy = np.convolve(np.gradient(y) ** 2, np.ones(int(0.08 * fs)) / int(0.08 * fs), mode="same")
    thr = 0.3 * np.percentile(energy, 98)
    pk, _ = find_peaks(energy, height=thr, distance=int(0.3 * fs))
    # snap each energy peak to the R apex in the filtered signal
    w = int(0.06 * fs)
    pk = np.array([max(p - w, 0) + int(np.argmax(y[max(p - w, 0):p + w])) for p in pk], dtype=int)
    pk = np.unique(pk)
    pt = t[pk]
    rr = np.diff(pt)
    good = (rr > 0.3) & (rr < 2.0)
    if good.sum() > 4:
        # drop missed/extra beats against the LOCAL rhythm (9-beat median), so a real
        # change of heart rate over the recording is not mistaken for a detection error
        r = np.where(good, rr, np.nan)
        pad = np.pad(r, 4, mode="edge")
        med = np.array([np.nanmedian(pad[i:i + 9]) for i in range(len(r))])
        good &= np.abs(rr - med) < 0.25 * med
    return t, x, y, pt, rr, good, fs


def to_grid(t, v, grid, max_gap=5.0):
    """1 Hz series; NaN where the source had nothing within max_gap seconds."""
    if len(t) < 2:
        return np.full_like(grid, np.nan)
    out = np.interp(grid, t, v)
    idx = np.searchsorted(t, grid)
    prev = t[np.clip(idx - 1, 0, len(t) - 1)]
    nxt = t[np.clip(idx, 0, len(t) - 1)]
    near = np.minimum(np.abs(grid - prev), np.abs(nxt - grid))
    out[near > max_gap] = np.nan
    out[(grid < t[0]) | (grid > t[-1])] = np.nan
    return out


def score(est, ref, max_lag=15):
    """Bias, MAE, RMSE, r at zero lag and at the lag that fits best (est delayed by +lag s)."""
    def at(lag):
        e = np.roll(est, -lag) if lag else est
        if lag > 0:
            e[-lag:] = np.nan
        elif lag < 0:
            e[:-lag] = np.nan
        m = ~np.isnan(e) & ~np.isnan(ref)
        if m.sum() < 10:
            return None
        d = e[m] - ref[m]
        r = np.corrcoef(e[m], ref[m])[0, 1] if np.std(e[m]) > 0 and np.std(ref[m]) > 0 else np.nan
        return dict(n=int(m.sum()), bias=d.mean(), mae=np.abs(d).mean(), rmse=np.sqrt((d ** 2).mean()),
                    r=r, loa=1.96 * d.std(), within5=float((np.abs(d) <= 5).mean()))
    zero = at(0)
    if zero is None:
        return None
    best_lag = min(range(-max_lag, max_lag + 1), key=lambda L: (at(L) or {"mae": 1e9})["mae"])
    zero["lag"] = best_lag
    zero["mae_lag"] = at(best_lag)["mae"]
    return zero


def fmt(name, s, cov):
    if s is None:
        return f"{name:14} too little overlap"
    return (f"{name:14} n={s['n']:4}  coverage {cov:5.1%}  bias {s['bias']:+5.1f}  MAE {s['mae']:4.1f}  "
            f"RMSE {s['rmse']:4.1f}  r {s['r']:.2f}  <=5 bpm {s['within5']:5.1%}  LoA +/-{s['loa']:.1f}  "
            f"lag {s['lag']:+d} s (MAE then {s['mae_lag']:.1f})")


def ecg_quality(e):
    """Signal-to-noise: median R height over the noise between beats (MAD of the filtered trace)."""
    y, t, pt = e["y"], e["t"], e["pt"]
    r = np.interp(pt, t, y)
    mask = np.ones(len(t), bool)
    for p_ in pt:
        mask[(t > p_ - 0.12) & (t < p_ + 0.12)] = False
    noise = 1.4826 * np.median(np.abs(y[mask] - np.median(y[mask]))) if mask.any() else np.nan
    return float(np.median(r) / noise) if noise else np.nan


def ecg_shape(e):
    """Beat-shape fidelity on a wide band (0.5-40 Hz, keeps P and T waves).

    Returns (median correlation of each beat with the median beat, P-wave and T-wave size with the
    R peak = 1). A watch that filters before sending looks clean by SNR but loses P/T detail and
    adds filter dips; this measures what is actually left of the heartbeat.
    """
    from scipy.signal import butter, filtfilt
    t, x, pt, fs = e["t"], e["x"], e["pt"], e["fs"]
    b, a = butter(2, [0.5 / (fs / 2), min(40.0, fs * 0.45) / (fs / 2)], btype="band")
    xw = filtfilt(b, a, x - np.median(x))
    pre, post = int(0.30 * fs), int(0.50 * fs)
    idx = np.searchsorted(t, pt)
    beats = np.array([xw[k - pre:k + post] for k in idx if k - pre >= 0 and k + post < len(xw)])
    if len(beats) < 5:
        return np.nan, np.nan, np.nan
    beats = beats / np.median(np.abs(beats[:, pre]))
    tmpl = np.median(beats, axis=0)
    r = float(np.median([np.corrcoef(bb, tmpl)[0, 1] for bb in beats]))
    ms = np.arange(-pre, post) / fs * 1000
    p = float(np.ptp(tmpl[(ms > -250) & (ms < -80)]))
    tw = float(np.ptp(tmpl[(ms > 150) & (ms < 400)]))
    return r, p, tw


def smooth_ref(hr_t, hr_v, grid, k=5):
    ref = to_grid(hr_t, hr_v, grid, max_gap=3.0)
    pad = np.pad(ref, k // 2, mode="edge")
    return np.array([np.nanmedian(pad[i:i + k]) if np.isfinite(pad[i:i + k]).any() else np.nan
                     for i in range(len(ref))])


def match_beats(pa, pb, window=0.1):
    """Pair each R-peak of A with B's nearest one.

    Returns (clock offset s, share of A's beats matched, interval differences ms of matched pairs).
    Both ECGs record the same heart, so after the offset the beats should coincide.
    """
    if len(pa) < 3 or len(pb) < 3:
        return None
    idx = np.clip(np.searchsorted(pb, pa), 1, len(pb) - 1)
    near = np.where(np.abs(pb[idx - 1] - pa) < np.abs(pb[idx] - pa), idx - 1, idx)
    d = pb[near] - pa
    off = np.median(d)
    ok = np.abs(d - off) < window
    pairs = np.nonzero(ok)[0]
    rr = [1000 * ((pb[near[j]] - pb[near[i]]) - (pa[j] - pa[i]))
          for i, j in zip(pairs[:-1], pairs[1:]) if j == i + 1 and near[j] == near[i] + 1]
    return off, ok.mean(), np.array(rr)


def main(a):
    series = {}
    if a.mt200:
        series["MT200"] = load_bpm(a.mt200)
    if a.e300dl:
        series["E300DL"] = load_bpm(a.e300dl, ("yc", "ecgmode"))
        try:
            ts_, vs_ = load_bpm(a.e300dl, "std")
            if len(ts_) and not np.array_equal(ts_, series["E300DL"][0]):
                series["E300DL 2A37"] = (ts_, vs_)
        except KeyError:
            pass
    if a.h10:
        series["H10"] = load_bpm(a.h10, "h10")
    series = {k: v for k, v in series.items() if len(v[0]) > 1}
    ecgs = {}
    for name, path in (("E300DL ECG", a.ecg), ("MT200 ECG", a.mt200_ecg), ("H10 ECG", a.h10_ecg)):
        if path:
            t, x, y, pt, rr, good, fs = ecg_to_hr(path)
            ecgs[name] = dict(t=t, x=x, y=y, pt=pt, fs=fs, hr_t=pt[1:][good], hr_v=60.0 / rr[good],
                              good=good, rr=rr)

    starts = [s[0][0] for s in series.values()] + [e["t"][0] for e in ecgs.values()]
    ends = [s[0][-1] for s in series.values()] + [e["t"][-1] for e in ecgs.values()]
    if not starts:
        raise SystemExit("No data.")
    t0, t1 = max(starts), min(ends)
    if t1 - t0 < 20:
        raise SystemExit(f"Recordings overlap for only {t1 - t0:.0f} s - were they run at the same time?")
    grid = np.arange(np.ceil(t0), np.floor(t1) + 1)
    g = {k: to_grid(*v, grid) for k, v in series.items()}

    lines = [f"Overlap: {dt.datetime.fromtimestamp(t0):%H:%M:%S} - {dt.datetime.fromtimestamp(t1):%H:%M:%S} "
             f"({t1 - t0:.0f} s)", ""]
    for k, (t, v) in series.items():
        span = t[(t >= t0) & (t <= t1)]
        gaps = np.diff(span) if len(span) > 1 else np.array([0])
        lines.append(f"{k:14} {len(span):5} readings, median every {np.median(gaps):.1f} s, longest gap {gaps.max():.0f} s")

    verdict = []
    ref_s = None
    if ecgs:
        lines += ["", "ECG traces (kept = intervals that fit the local rhythm; SNR = R height / noise between beats):"]
        refs = {}
        for name, e in ecgs.items():
            inside = (e["pt"] >= t0) & (e["pt"] <= t1)
            g_rr = e["rr"][e["good"]]
            e["snr"] = ecg_quality(e)
            e["kept"] = float(e["good"].mean()) if len(e["good"]) else 0.0
            e["shape_r"], e["p"], e["tw"] = ecg_shape(e)
            refs[name] = smooth_ref(e["hr_t"], e["hr_v"], grid)
            rmssd = 1000 * np.sqrt(np.mean(np.diff(g_rr) ** 2)) if len(g_rr) > 2 else float("nan")
            lines.append(f"  {name:11} ~{e['fs']:.0f} samples/s, {inside.sum()} beats in overlap, "
                         f"kept {e['kept']:5.1%}, SNR {e['snr']:.0f}, mean HR {np.mean(e['hr_v']):.1f}, "
                         f"RMSSD {rmssd:.0f} ms")
            lines.append(f"  {'':11} beat shape: consistency r {e['shape_r']:.3f}, "
                         f"P wave {e['p']:.2f}, T wave {e['tw']:.2f} (R peak = 1)")
        names_e = list(ecgs)
        for i_ in range(len(names_e)):
            for j_ in range(i_ + 1, len(names_e)):
                na, nb = names_e[i_], names_e[j_]
                m = match_beats(ecgs[na]["pt"], ecgs[nb]["pt"])
                lines.append(f"  {na} vs {nb}:")
                if m:
                    off, frac, rrd = m
                    lines.append(f"    beat by beat: {frac:5.1%} of {na} beats have a {nb} beat at the same moment "
                                 f"(clock offset {off * 1000:+.0f} ms)")
                    if len(rrd):
                        lines.append(f"    same beats, interval difference: median {np.median(np.abs(rrd)):.0f} ms, "
                                     f"95 % within {np.percentile(np.abs(rrd), 95):.0f} ms")
                s_ = score(refs[nb], refs[na])
                if s_:
                    lines.append("    " + fmt("HR from ECGs", s_, 1.0))
        if len(ecgs) >= 2:
            usable = [k for k in ecgs if ecgs[k]["kept"] >= 0.9]
            noisy = [k for k in ecgs if k not in usable]
            if len(usable) >= 2:
                # Judge what is left of the heartbeat, not how smooth the trace is
                # (SNR rewards a device that filters before sending).
                ranked_e = sorted(usable, key=lambda k: (ecgs[k]["shape_r"], ecgs[k]["p"]), reverse=True)
                verdict.append("Truer heartbeat, best first: " + ", ".join(
                    f"{k} (consistency {ecgs[k]['shape_r']:.3f}, P {ecgs[k]['p']:.2f})" for k in ranked_e))
            if noisy:
                verdict.append("Too noisy to judge: " + ", ".join(
                    f"{k} (kept {ecgs[k]['kept']:.0%}, SNR {ecgs[k]['snr']:.0f})" for k in noisy)
                    + " - check electrode contact")
        # The referee: a noisy ECG makes a bad one, so average only the clean traces;
        # with none clean, fall back to the best one available.
        clean = [k for k in ecgs if ecgs[k]["kept"] >= 0.85 and ecgs[k]["snr"] >= 15]
        order = sorted(ecgs, key=lambda k: (k in clean, ecgs[k]["kept"], ecgs[k]["snr"]), reverse=True)
        if len(clean) >= 2:
            with np.errstate(all="ignore"), __import__("warnings").catch_warnings():
                __import__("warnings").simplefilter("ignore")
                ref_s = np.nanmean(np.vstack([refs[k] for k in clean]), axis=0)
            ref_name = "mean of " + ", ".join(clean)
        else:
            ref_s = refs[order[0]].copy()
            ref_name = f"{order[0]} only"
            others = [k for k in order[1:] if k not in clean]
            if others:
                ref_name += " - " + ", ".join(others) + " too noisy to referee"
        lines += ["", f"Each watch's own HR vs the ECG ({ref_name}) "
                      "(bias = watch - ECG; lag > 0 = watch runs behind):"]
        results = {}
        for name, v in g.items():
            s = score(v, ref_s)
            cov = np.mean(~np.isnan(v[~np.isnan(ref_s)])) if np.any(~np.isnan(ref_s)) else 0
            results[name] = s
            lines.append("  " + fmt(name, s, cov))
        ranked = sorted((s["mae"], n) for n, s in results.items() if s)
        if ranked:
            verdict.append(f"Reported HR closest to the ECG: {ranked[0][1]} (MAE {ranked[0][0]:.1f} bpm)"
                           + (", then " + ", ".join(f"{n} ({m_:.1f})" for m_, n in ranked[1:]) if len(ranked) > 1 else ""))
    names = list(g)
    if len(names) >= 2:
        lines += ["", "Watch vs watch, reported HR (no referee - how much they differ, not who is right):"]
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                s = score(g[names[i]], g[names[j]])
                lines.append("  " + fmt(f"{names[i]}-{names[j]}"[:14], s, 1.0))
    lines += [""] + verdict
    report = "\n".join(lines)
    print(report)
    with open(a.out + ".txt", "w", encoding="utf-8") as f:
        f.write(report + "\n")

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = 2 + len(ecgs)
    fig, ax = plt.subplots(rows, 1, figsize=(13, 3.0 * rows), constrained_layout=True)
    secs = grid - grid[0]
    colors = {"MT200": "#d1495b", "E300DL": "#00798c", "E300DL 2A37": "#66a182",
              "MT200 ECG": "#8f2d56", "E300DL ECG": "#005f73", "H10": "#e09f3e", "H10 ECG": "#9c6644"}
    for name, e in ecgs.items():
        ax[0].plot(e["hr_t"] - grid[0], e["hr_v"], ".", ms=3, color=colors[name], alpha=0.5,
                   label=f"{name} beat-to-beat")
    if ref_s is not None:
        ax[0].plot(secs, ref_s, color="#333", lw=1.5, label="ECG reference (5-s median)")
    for k, v in g.items():
        ax[0].plot(secs, v, lw=1.3, label=k, color=colors.get(k))
    ax[0].set_ylabel("bpm"); ax[0].set_xlabel("s"); ax[0].legend(loc="upper right", fontsize=8)
    ax[0].set_title("Heart rate, same moment on both watches")
    # the same 10 s window in every ECG strip: where the poorest trace has the most kept beats
    cands = np.arange(t0, max(t0, t1 - 10) + 0.5, 1.0)
    def kept_in(e, w):
        bt = e["hr_t"]
        return int(((bt >= w) & (bt <= w + 10)).sum())
    w0 = max(cands, key=lambda w: min((kept_in(e, w) for e in ecgs.values()), default=0)) if ecgs else t0
    for i, (name, e) in enumerate(ecgs.items()):
        ax_ = ax[1 + i]
        m = (e["t"] >= w0) & (e["t"] <= w0 + 10)
        ax_.plot(e["t"][m] - grid[0], e["y"][m], lw=0.8, color=colors[name])
        pm = (e["pt"] >= w0) & (e["pt"] <= w0 + 10)
        ax_.plot(e["pt"][pm] - grid[0], np.interp(e["pt"][pm], e["t"], e["y"]), "v", color="#d1495b")
        ax_.set_title(f"{name}: 10 s (filtered) with detected beats"); ax_.set_xlabel("s")
    ba = ax[-1]
    ref_for_ba = ref_s if ref_s is not None else (g[names[1]] if len(names) > 1 else None)
    if ref_for_ba is not None and g:
        for k, v in g.items():
            if ref_s is None and k == names[1]:
                continue
            m = ~np.isnan(v) & ~np.isnan(ref_for_ba)
            mean = (v[m] + ref_for_ba[m]) / 2
            diff = v[m] - ref_for_ba[m]
            ba.scatter(mean, diff, s=6, alpha=0.5, label=k, color=colors.get(k))
            if m.sum():
                ba.axhline(diff.mean(), color=colors.get(k), lw=1)
                for sgn in (-1, 1):
                    ba.axhline(diff.mean() + sgn * 1.96 * diff.std(), color=colors.get(k), lw=0.6, ls="--")
        ba.axhline(0, color="#999", lw=0.6)
        ba.set_xlabel("mean bpm"); ba.set_ylabel("difference bpm")
        ba.set_title("Bland-Altman vs " + ("ECG" if ref_s is not None else names[1])
                     + " (line = bias, dashed = 95 % limits)")
        ba.legend(fontsize=8)
    fig.savefig(a.out + ".png", dpi=110)
    print(f"\nWrote {a.out}.png and {a.out}.txt")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="MT200 vs E300DL (vs Polar H10) heart rate, ECG as referee")
    p.add_argument("--mt200", help="mt200_veepoo_hr.py --hr-csv output (time;bpm)")
    p.add_argument("--e300dl", help="e300dl_ycbt.py --hr-csv output (time;bpm;source)")
    p.add_argument("--ecg", help="e300dl_ycbt.py --ecg-csv output (time;n;value)")
    p.add_argument("--mt200-ecg", help="mt200_veepoo_hr.py --ecg-csv output (time;n;value)")
    p.add_argument("--h10", help="polar_h10.py --hr-csv output (time;bpm;source)")
    p.add_argument("--h10-ecg", help="polar_h10.py --ecg-csv output (time;n;value, microvolts)")
    p.add_argument("-o", "--out", default="comparison")
    main(p.parse_args())
