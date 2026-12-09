"""
Side-by-side ECG of several devices: average heartbeat, a 6-s strip of each, and the numbers.

Every trace is aligned on its own R peak and scaled to a common size, because the watches report
unscaled units and only the Polar H10 reports microvolts. Default: the whole spike (top of R to
bottom of S) = 1, so the R peaks do not have to coincide; --scale r makes the R peak = 1 instead.

    python compare_shapes.py -o shape_comparison.png "Polar H10 chest=h10_ecg.csv" "E300DL chest=e300dl_ecg.csv" ...
"""
import argparse

import numpy as np
from scipy.signal import butter, filtfilt

import compare_watches as cw


def analyse(path, mode="ptp"):
    t, x, y, pt, rr, good, fs = cw.ecg_to_hr(path)
    b, a = butter(2, [0.5 / (fs / 2), min(40.0, fs * 0.45) / (fs / 2)], btype="band")
    xw = filtfilt(b, a, x - np.median(x))
    # refine every beat onto the positive spike (the detector may lock onto the deepest point)
    w = int(0.08 * fs)
    idx = np.searchsorted(t, pt)
    idx = np.array([max(k - w, 0) + int(np.argmax(xw[max(k - w, 0):k + w])) for k in idx])
    pre, post = int(0.30 * fs), int(0.50 * fs)
    idx = idx[(idx - pre >= 0) & (idx + post < len(xw))]
    beats = np.array([xw[k - pre:k + post] for k in idx])
    r_height = np.median(beats[:, pre])
    raw_t = np.median(beats, axis=0)
    qrs = raw_t[max(0, pre - int(0.1 * fs)):pre + int(0.1 * fs)]
    # "ptp": the whole spike, top of R to bottom of S, = 1 (tops do not have to coincide);
    # "r": the R peak = 1 (tops coincide; shows the rest of the beat relative to the R peak)
    scale = (qrs.max() - qrs.min()) if mode == "ptp" else r_height
    beats = beats / scale
    tmpl = np.median(beats, axis=0)
    ms = np.arange(-pre, post) / fs * 1000
    cc = np.array([np.corrcoef(bb, tmpl)[0, 1] for bb in beats])
    resid = float(np.median(np.std(beats - tmpl, axis=1)))
    # beat intervals that pass compare_watches' check against the local rhythm; RMSSD only from
    # neighbouring pairs that both pass, so a missed or extra beat cannot inflate it
    r = rr[good]
    pairs = np.diff(rr)[good[:-1] & good[1:]]
    return dict(t=t, xw=xw / scale, fs=fs, ms=ms, tmpl=tmpl, beats=beats, idx=idx,
                cons=float(np.median(cc)), resid=resid,
                p=float(np.ptp(tmpl[(ms > -250) & (ms < -60)])),
                s=float(tmpl[(ms > 0) & (ms < 80)].min()),
                tw=float(tmpl[(ms > 150) & (ms < 420)].max()),
                hr=60 / np.median(r), rmssd=1000 * np.sqrt(np.mean(pairs ** 2)),
                kept=float(good.mean()), units=r_height, r_rel=float(r_height / scale))


def main(a):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    items = [s.split("=", 1) for s in a.items]
    res = [(name, analyse(path, a.scale)) for name, path in items]
    yl = "R top to S bottom = 1" if a.scale == "ptp" else "R peak = 1"
    colors = ["#e09f3e", "#005f73", "#8f2d56", "#3a5a40", "#6c757d"]

    fig = plt.figure(figsize=(15, 3.0 + 2.0 * len(res) + 1.6), constrained_layout=True)
    gs = fig.add_gridspec(1 + len(res) + 1, 1, height_ratios=[3.0] + [2.0] * len(res) + [1.6])
    ax0 = fig.add_subplot(gs[0])
    for (name, d), c in zip(res, colors):
        ax0.plot(d["ms"], d["tmpl"], lw=2.2, color=c, label=name)
    ax0.axhline(0, color="#999", lw=0.5)
    ax0.set_xlim(-300, 500); ax0.set_xlabel("ms from the R peak"); ax0.set_ylabel(yl)
    ax0.set_title("Average heartbeat, " + ("whole spike (R to S) scaled to the same size - the devices use different units"
                  if a.scale == "ptp" else "R peak scaled to 1 for every device - the devices use different units"))
    ax0.legend(fontsize=9)
    for k, ((name, d), c) in enumerate(zip(res, colors)):
        ax = fig.add_subplot(gs[1 + k])
        mid = d["idx"][len(d["idx"]) // 2]
        start = max(0, mid - int(3 * d["fs"]))
        seg = slice(start, start + int(6 * d["fs"]))
        tt = d["t"][seg] - d["t"][start]
        ax.plot(tt, d["xw"][seg], color=c, lw=0.9)
        ax.set_xlim(0, 6); ax.set_ylim(-1.0, 1.0) if a.scale == "ptp" else ax.set_ylim(-1.4, 1.4)
        ax.axhline(0, color="#ccc", lw=0.5)
        ax.set_title(f"{name}: 6 s, {d['fs']:.0f} samples/s", loc="left", fontsize=9)
        ax.tick_params(labelsize=8)
    axt = fig.add_subplot(gs[-1]); axt.axis("off")
    cols = ["device", "samples/s", "beats usable", "beat consistency", "residual noise", "R peak", "P wave", "S dip",
            "T wave", "HR", "RMSSD", "R in own units"]
    rows = [[name, f"{d['fs']:.0f}", f"{d['kept']:.0%}", f"{d['cons']:.3f}", f"{d['resid']:.3f}", f"{d['r_rel']:.2f}", f"{d['p']:.2f}",
             f"{d['s']:.2f}", f"{d['tw']:.2f}", f"{d['hr']:.0f}", f"{d['rmssd']:.0f} ms",
             (f"{d['units'] / 1000:.2f} mV" if "h10" in name.lower() else f"{d['units']:.0f} units")]
            for name, d in res]
    tb = axt.table(cellText=rows, colLabels=cols, loc="center", cellLoc="center")
    tb.auto_set_font_size(False); tb.set_fontsize(9); tb.scale(1, 1.4)
    fig.suptitle(a.title, fontsize=12)
    fig.savefig(a.out, dpi=110)
    for name, d in res:
        print(f"{name:16} {d['fs']:4.0f}/s kept {d['kept']:4.0%} consistency {d['cons']:.3f} residual {d['resid']:.3f} R {d['r_rel']:.2f} "
              f"P {d['p']:.2f} S {d['s']:.2f} T {d['tw']:.2f} HR {d['hr']:.0f} RMSSD {d['rmssd']:.0f}")
    print("wrote", a.out)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("items", nargs="+", help='"name=path/to/ecg.csv"')
    p.add_argument("-o", "--out", default="shape_comparison.png")
    p.add_argument("--scale", choices=["ptp", "r"], default="ptp",
                   help="ptp: whole spike R-to-S = 1 (default); r: R peak = 1")
    p.add_argument("--title", default="ECG of each device, all on the chest (recorded one after another, not at once)")
    main(p.parse_args())
