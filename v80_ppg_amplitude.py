#!/usr/bin/env python3
"""
v80_ppg_amplitude.py -- PPG pulse-amplitude / vasoconstriction index from V80 raw PPG.

Reads a raw-PPG CSV produced by v80_raw_stream.py (time;channel;value),
picks the green channel (default 0x80) minus the ambient channel (default 0x86),
band-pass filters, detects systolic peaks, and writes one row per beat:

    time;amplitude;baseline;ratio;quality

where
  amplitude = peak - preceding trough (pulse amplitude, arbitrary units)
  baseline  = slow moving average of amplitude (e.g. 20 s)
  ratio     = amplitude / baseline   (< 0.6 = strong vasoconstriction)
  quality   = 0 good, 1 low amplitude, 2 bad timing (used by v80_prv.py)

Usage:
  python v80_ppg_amplitude.py v80_raw.csv
  python v80_ppg_amplitude.py v80_raw.csv --green 0x80 --ambient 0x86 --out amp.csv
  python v80_ppg_amplitude.py v80_raw.csv --no-ambient      # if file has no 0x86
"""
import argparse
import csv
import sys
from datetime import datetime
from collections import deque

import numpy as np

FS_DEFAULT = 50.0          # V80 raw PPG sample rate (Hz)
BP_LO, BP_HI = 0.5, 8.0    # band-pass for pulse wave
MIN_PEAK_DIST_S = 0.33     # 180 bpm ceiling
BASELINE_WIN_S = 20.0      # slow baseline for vasoconstriction ratio
LOW_AMP_FRAC = 0.5         # quality flag if amplitude < 50% of baseline


def parse_time(s: str) -> float:
    """ISO local time -> seconds since epoch. Tolerates 'czas' column."""
    s = s.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    raise ValueError(f"unparseable time: {s!r}")


def load_channels(path):
    """
    Return dict {channel_int: (t_seconds_array, value_array)}.
    Accepts headers: time;channel;value  or  czas;kanal;wartosc  or  czas;...
    """
    with open(path, newline="") as f:
        r = csv.reader(f, delimiter=";")
        header = [h.strip().lower() for h in next(r)]
        # locate columns
        def col(*names):
            for n in names:
                if n in header:
                    return header.index(n)
            raise KeyError(f"none of {names} in header {header}")
        ti = col("time", "czas")
        ci = col("channel", "kanal", "kanał")
        vi = col("value", "wartosc", "wartość")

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


def bandpass(x, fs, lo, hi, order=2):
    """Cheap 2nd-order Butterworth band-pass via scipy if available, else FFT."""
    try:
        from scipy.signal import butter, filtfilt
        b, a = butter(order, [lo / (fs / 2), hi / (fs / 2)], btype="band")
        return filtfilt(b, a, x)
    except ImportError:
        # FFT fallback (zero-phase, no ringing at edges)
        n = len(x)
        X = np.fft.rfft(x - x.mean())
        freqs = np.fft.rfftfreq(n, 1.0 / fs)
        X[(freqs < lo) | (freqs > hi)] = 0
        return np.fft.irfft(X, n)


def detect_peaks(sig, fs, min_dist_s=MIN_PEAK_DIST_S):
    """
    Simple adaptive peak detector: local maxima above 0.5 * running median
    of the last 5 s. Returns indices into sig.
    """
    min_dist = max(1, int(min_dist_s * fs))
    peaks = []
    win = deque(maxlen=int(5 * fs))
    for i in range(1, len(sig) - 1):
        win.append(sig[i])
        if sig[i] <= sig[i - 1] or sig[i] < sig[i + 1]:
            continue
        ref = np.median(win) if len(win) >= 10 else 0.0
        if sig[i] < 0.5 * ref:
            continue
        if peaks and i - peaks[-1] < min_dist:
            if sig[i] > sig[peaks[-1]]:
                peaks[-1] = i
            continue
        peaks.append(i)
    return peaks


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", help="raw PPG CSV from v80_raw_stream.py")
    ap.add_argument("--green", default="0x80", help="green channel (default 0x80)")
    ap.add_argument("--ambient", default="0x86", help="ambient channel (default 0x86)")
    ap.add_argument("--no-ambient", action="store_true",
                    help="don't subtract ambient (file has no ambient channel)")
    ap.add_argument("--fs", type=float, default=FS_DEFAULT, help="sample rate (Hz)")
    ap.add_argument("--baseline", type=float, default=BASELINE_WIN_S,
                    help="baseline window for ratio (s)")
    ap.add_argument("--out", default="v80_ppg_amplitude.csv",
                    help="output CSV (default v80_ppg_amplitude.csv)")
    args = ap.parse_args()

    chans = load_channels(args.csv)
    if not chans:
        sys.exit("no samples parsed")

    green_ch = int(args.green, 16) if args.green.lower().startswith("0x") else int(args.green)
    if green_ch not in chans:
        sys.exit(f"green channel {args.green} not in file; have "
                 f"{[hex(c) for c in chans]}")

    tg, vg = chans[green_ch]

    if not args.no_ambient:
        amb_ch = int(args.ambient, 16) if args.ambient.lower().startswith("0x") else int(args.ambient)
        if amb_ch not in chans:
            sys.exit(f"ambient channel {args.ambient} not in file; "
                     f"use --no-ambient or pick from {[hex(c) for c in chans]}")
        ta, va = chans[amb_ch]
        # align ambient onto green time grid (linear interp) and subtract
        va_on_g = np.interp(tg, ta, va)
        raw = vg - va_on_g
    else:
        raw = vg.copy()

    # detrend + band-pass
    raw = raw - np.polyval(np.polyfit(np.arange(len(raw)), raw, 1), np.arange(len(raw)))
    filt = bandpass(raw, args.fs, BP_LO, BP_HI)

    peaks = detect_peaks(filt, args.fs)
    if len(peaks) < 3:
        sys.exit(f"only {len(peaks)} peaks found -- check channel / quality")

    # amplitude per beat = peak - preceding local minimum
    amps, times = [], []
    for k, p in enumerate(peaks):
        lo = peaks[k - 1] + 1 if k > 0 else max(0, p - int(0.4 * args.fs))
        hi = p
        trough = int(np.argmin(filt[lo:hi])) + lo if hi > lo else p
        amp = filt[p] - filt[trough]
        amps.append(amp)
        times.append(tg[p])
    amps = np.asarray(amps)
    times = np.asarray(times)

    # slow baseline (moving average of amplitude over --baseline seconds)
    base_win = max(3, int(args.baseline * args.fs / np.median(np.diff(peaks))))
    base = np.empty_like(amps)
    for i in range(len(amps)):
        lo = max(0, i - base_win // 2)
        hi = min(len(amps), i + base_win // 2 + 1)
        base[i] = np.median(amps[lo:hi])
    base[base == 0] = np.nan
    ratio = amps / base

    # quality flags
    quality = np.zeros(len(amps), dtype=int)
    quality[amps < LOW_AMP_FRAC * np.nanmedian(amps)] = 1
    ibi = np.diff(times)
    if len(ibi):
        med = np.median(ibi)
        quality[np.r_[False, (ibi < 0.5 * med) | (ibi > 1.5 * med)]] = 2

    with open(args.out, "w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["time", "amplitude", "baseline", "ratio", "quality"])
        for i in range(len(amps)):
            w.writerow([
                datetime.fromtimestamp(times[i]).isoformat(timespec="milliseconds"),
                f"{amps[i]:.3f}",
                f"{base[i]:.3f}" if not np.isnan(base[i]) else "",
                f"{ratio[i]:.3f}" if not np.isnan(ratio[i]) else "",
                int(quality[i]),
            ])

    n_low = int(np.sum(quality == 1))
    n_bad = int(np.sum(quality == 2))
    print(f"wrote {args.out}: {len(amps)} beats, "
          f"low-amp {n_low}, bad-timing {n_bad}, "
          f"median ratio {np.nanmedian(ratio):.2f}")


if __name__ == "__main__":
    main()