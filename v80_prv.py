#!/usr/bin/env python3
"""
v80_prv.py -- PRV/HRV (RMSSD, LF/HF) from V80 raw PPG at 50 Hz.

Because 50 Hz gives only ~20 ms peak timing resolution, this script
up-samples the raw PPG to 250 Hz (cubic interpolation) before refining
peak positions, as the project note recommends.

Input: either
  (a) a raw-PPG CSV from v80_raw_stream.py   (does its own peak detection), or
  (b) the beat CSV from v80_ppg_amplitude.py (reuses its peaks + quality).

Output: one row per IBI plus a short summary:

    time;ibi_ms;rmssd;lf_hf;quality

rmssd and lf_hf are computed over a sliding 60 s window.

Usage:
  python v80_prv.py v80_raw.csv
  python v80_prv.py v80_raw.csv --green 0x80 --no-ambient
  python v80_prv.py v80_ppg_amplitude.csv --from-amp
"""
import argparse
import csv
import sys
from datetime import datetime
from collections import deque

import numpy as np

FS_IN = 50.0
FS_UP = 250.0
WINDOW_S = 60.0
MIN_BEATS_WIN = 8


def parse_time(s: str) -> float:
    s = s.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    raise ValueError(f"unparseable time: {s!r}")


def bandpass(x, fs, lo, hi, order=2):
    try:
        from scipy.signal import butter, filtfilt
        b, a = butter(order, [lo / (fs / 2), hi / (fs / 2)], btype="band")
        return filtfilt(b, a, x)
    except ImportError:
        n = len(x)
        X = np.fft.rfft(x - x.mean())
        freqs = np.fft.rfftfreq(n, 1.0 / fs)
        X[(freqs < lo) | (freqs > hi)] = 0
        return np.fft.irfft(X, n)


def load_raw(path):
    """Same loader as v80_ppg_amplitude.py -- returns {ch: (t, v)}."""
    with open(path, newline="") as f:
        r = csv.reader(f, delimiter=";")
        header = [h.strip().lower() for h in next(r)]
        def col(*names):
            for n in names:
                if n in header:
                    return header.index(n)
            raise KeyError(f"none of {names} in header {header}")
        ti, ci, vi = col("time", "czas"), col("channel", "kanal", "kanał"), col("value", "wartosc", "wartość")
        chans = {}
        for row in r:
            if len(row) <= max(ti, ci, vi):
                continue
            try:
                t = parse_time(row[ti])
                ch = int(row[ci], 16) if row[ci].lower().startswith("0x") else int(row[ci])
                v = int(row[vi])
            except (ValueError, IndexError):
                continue
            chans.setdefault(ch, ([], []))
            chans[ch][0].append(t)
            chans[ch][1].append(v)
    return {ch: (np.asarray(t), np.asarray(v, dtype=np.float64))
            for ch, (t, v) in chans.items()}


def load_amp(path):
    """Read v80_ppg_amplitude.py output -> (times, quality)."""
    times, quality = [], []
    with open(path, newline="") as f:
        r = csv.DictReader(f, delimiter=";")
        for row in r:
            times.append(parse_time(row["time"]))
            quality.append(int(row.get("quality") or 0))
    return np.asarray(times), np.asarray(quality, dtype=int)


def refine_peaks(raw_t, raw_v, fs_in=FS_IN, fs_up=FS_UP):
    """
    Upsample raw PPG to fs_up, band-pass, detect systolic peaks,
    refine each to sub-sample via parabolic interpolation on the upsampled signal.
    Returns array of peak times (seconds) on the original time base.
    """
    # uniform time grid at fs_in, then cubic upsample to fs_up
    t0 = raw_t[0]
    tu = np.arange(t0, raw_t[-1], 1.0 / fs_in)
    vu = np.interp(tu, raw_t, raw_v)

    # detrend + band-pass
    vu = vu - np.polyval(np.polyfit(np.arange(len(vu)), vu, 1), np.arange(len(vu)))
    vu = bandpass(vu, fs_in, 0.5, 8.0)

    # cubic upsample
    up_t = np.arange(t0, tu[-1] - 1.0 / fs_up, 1.0 / fs_up)
    up_v = np.interp(up_t, tu, vu)   # linear is fine here; cubic via scipy if you want
    try:
        from scipy.interpolate import CubicSpline
        up_v = CubicSpline(tu, vu)(up_t)
    except ImportError:
        pass

    # peak detect on upsampled
    min_dist = int(0.33 * fs_up)
    peaks = []
    win = deque(maxlen=int(5 * fs_up))
    for i in range(1, len(up_v) - 1):
        win.append(up_v[i])
        if up_v[i] <= up_v[i - 1] or up_v[i] < up_v[i + 1]:
            continue
        ref = np.median(win) if len(win) >= 10 else 0.0
        if up_v[i] < 0.5 * ref:
            continue
        if peaks and i - peaks[-1] < min_dist:
            if up_v[i] > up_v[peaks[-1]]:
                peaks[-1] = i
            continue
        peaks.append(i)

    # parabolic sub-sample refinement
    refined = []
    for p in peaks:
        if 0 < p < len(up_v) - 1:
            y0, y1, y2 = up_v[p - 1], up_v[p], up_v[p + 1]
            denom = (y0 - 2 * y1 + y2)
            delta = 0.5 * (y0 - y2) / denom if denom != 0 else 0.0
            refined.append(up_t[p] + delta / fs_up)
        else:
            refined.append(up_t[p])
    return np.asarray(refined)


def rmssd(ibi_ms):
    if len(ibi_ms) < 2:
        return float("nan")
    d = np.diff(ibi_ms)
    return float(np.sqrt(np.mean(d * d)))


def lf_hf(ibi_ms, fs_hz):
    """
    LF/HF ratio from an IBI series sampled at ~fs_hz.
    LF = 0.04-0.15 Hz, HF = 0.15-0.4 Hz. Returns nan if too short.
    """
    if len(ibi_ms) < MIN_BEATS_WIN:
        return float("nan")
    # resample IBI onto uniform grid
    t = np.cumsum(ibi_ms) / 1000.0
    t = t - t[0]
    if t[-1] <= 0:
        return float("nan")
    grid = np.arange(0, t[-1], 1.0 / fs_hz)
    if len(grid) < 16:
        return float("nan")
    interp = np.interp(grid, t, ibi_ms - np.mean(ibi_ms))
    # Welch PSD (scipy) or simple periodogram fallback
    try:
        from scipy.signal import welch
        f, pxx = welch(interp, fs=fs_hz, nperseg=min(256, len(interp)))
    except ImportError:
        pxx = np.abs(np.fft.rfft(interp)) ** 2
        f = np.fft.rfftfreq(len(interp), 1.0 / fs_hz)
    lf = pxx[(f >= 0.04) & (f < 0.15)].sum()
    hf = pxx[(f >= 0.15) & (f < 0.4)].sum()
    return float(lf / hf) if hf > 0 else float("nan")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", help="raw PPG CSV or v80_ppg_amplitude.csv")
    ap.add_argument("--from-amp", action="store_true",
                    help="input is v80_ppg_amplitude.py output (reuse its beats)")
    ap.add_argument("--green", default="0x80")
    ap.add_argument("--ambient", default="0x86")
    ap.add_argument("--no-ambient", action="store_true")
    ap.add_argument("--fs", type=float, default=FS_IN)
    ap.add_argument("--window", type=float, default=WINDOW_S,
                    help="sliding window for RMSSD/LF-HF (s)")
    ap.add_argument("--out", default="v80_prv.csv")
    args = ap.parse_args()

    if args.from_amp:
        times, quality = load_amp(args.csv)
        if len(times) < 3:
            sys.exit("need at least 3 beats from amplitude file")
        peak_times = times
    else:
        chans = load_raw(args.csv)
        green_ch = int(args.green, 16) if args.green.lower().startswith("0x") else int(args.green)
        if green_ch not in chans:
            sys.exit(f"green channel {args.green} not in file; have {[hex(c) for c in chans]}")
        tg, vg = chans[green_ch]
        if not args.no_ambient:
            amb_ch = int(args.ambient, 16) if args.ambient.lower().startswith("0x") else int(args.ambient)
            if amb_ch in chans:
                ta, va = chans[amb_ch]
                vg = vg - np.interp(tg, ta, va)
        peak_times = refine_peaks(tg, vg, fs_in=args.fs)
        quality = np.zeros(len(peak_times), dtype=int)

    if len(peak_times) < 3:
        sys.exit(f"only {len(peak_times)} peaks -- check channel / quality")

    ibi_ms = np.diff(peak_times) * 1000.0

    # sliding-window metrics
    rmssd_v = np.full(len(ibi_ms), np.nan)
    lfhf_v = np.full(len(ibi_ms), np.nan)
    for i in range(len(ibi_ms)):
        # window is defined on peak-time axis (seconds)
        lo = np.searchsorted(peak_times, peak_times[i] - args.window)
        hi = np.searchsorted(peak_times, peak_times[i] + args.window)
        seg = ibi_ms[max(0, lo):max(0, hi - 1)]
        if len(seg) >= MIN_BEATS_WIN:
            rmssd_v[i] = rmssd(seg)
            # fs_hz for LF/HF: beats per second in the segment
            span = peak_times[min(len(peak_times) - 1, hi - 1)] - peak_times[lo]
            fs_seg = len(seg) / span if span > 0 else 1.0
            lfhf_v[i] = lf_hf(seg, fs_seg)

    with open(args.out, "w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["time", "ibi_ms", "rmssd", "lf_hf", "quality"])
        for i in range(len(ibi_ms)):
            w.writerow([
                datetime.fromtimestamp(peak_times[i + 1]).isoformat(timespec="milliseconds"),
                f"{ibi_ms[i]:.1f}",
                "" if np.isnan(rmssd_v[i]) else f"{rmssd_v[i]:.1f}",
                "" if np.isnan(lfhf_v[i]) else f"{lfhf_v[i]:.2f}",
                int(quality[i + 1]) if i + 1 < len(quality) else 0,
            ])

    valid = ~np.isnan(rmssd_v)
    if valid.any():
        print(f"wrote {args.out}: {len(ibi_ms)} IBIs, "
              f"median RMSSD {np.nanmedian(rmssd_v):.1f} ms, "
              f"median LF/HF {np.nanmedian(lfhf_v):.2f}, "
              f"windows {int(valid.sum())}/{len(ibi_ms)} valid")
    else:
        print(f"wrote {args.out}: {len(ibi_ms)} IBIs, no valid windows "
              f"(need >= {MIN_BEATS_WIN} beats in {args.window:g} s)")


if __name__ == "__main__":
    main()