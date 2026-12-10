#!/usr/bin/env python3
"""
v80_arterial_stiffness.py -- fingertip arterial-stiffness proxies from V80 raw PPG.

WHAT THIS IS (and is NOT)
-------------------------
From a clean, resting fingertip PPG this computes the research proxies that the
literature links to arterial stiffness / vascular ageing:

  * SI  (Stiffness Index, Millasseau)  = body_height / dT      [m/s]
        dT = time from systolic peak to the diastolic (reflected) peak.
        Rises with stiffer arteries. NEEDS your height.
  * RI  (Reflection Index)             = dia_amp / sys_amp * 100 [%]
  * b/a and AGI (ageing index) from the 2nd derivative of the PPG (SDPPG/APG,
        Takazawa). b/a rises (less negative) with age/stiffness.

These are SCREENING proxies from one optical fingertip sensor, NOT a medical
measurement. The V80 samples at only 50 Hz; we mitigate that by ensemble-
averaging many beats and cubic-upsampling the mean beat to 500 points before
differentiating. Absolute numbers still carry large device uncertainty -- read
the morphology and the trend, do not treat a single number as a diagnosis.
This CANNOT diagnose anything; if you are concerned, use a validated device /
see a clinician.

USAGE
-----
  # capture ~90 s live, sit still, then analyse + graph:
  python v80_arterial_stiffness.py --address C0:0B:FE:A3:6E:14 --seconds 90 \
         --height-cm 180 --age 30 -o v80_stiffness

  # re-analyse a per-sample CSV (time;channel;value) we saved earlier:
  python v80_arterial_stiffness.py --csv v80_stiffness_samples.csv \
         --height-cm 180 --age 30 -o v80_stiffness
"""
import argparse, asyncio, csv, sys, time, math
from datetime import datetime
import numpy as np

sys.path.insert(0, r"D:\mt200")
# reuse the user's proven helpers
from v80_ppg_amplitude import bandpass, detect_peaks  # noqa: E402

FS = 50.0
PAD = -8355712                 # 0x808080 padding sample
BP_LO, BP_HI = 0.5, 8.0
NBEAT = 500                    # points in the resampled mean beat
CAP_CHANS = range(0x80, 0x87)  # 0x80..0x86


# ---------- frame decode (same as v80_eda_live.py) ----------
def s24(b):
    v = int.from_bytes(b, "big")
    return v - (1 << 24) if v & 0x800000 else v

def decode(body):
    return [x for x in (s24(body[i:i + 3]) for i in range(0, len(body) - 2, 3)) if x != PAD]


# ---------- capture ----------
async def capture(address, seconds, out_samples, hold=0):
    import veepoo
    from bleak import BleakScanner, BleakClient
    dev = await BleakScanner.find_device_by_address(address, timeout=20.0)
    if not dev:
        sys.exit("ring not found -- free it from the phone and wake it")
    series = {c: [] for c in CAP_CHANS}      # channel -> list of samples (in arrival order)
    t0 = [None]

    def on_raw(_h, data):
        b = bytes(data)
        if len(b) < 238 or not 0x80 <= b[0] <= 0x86:
            return
        sm = decode(b)
        if not sm:
            return
        # skip the periodic LED-off "dark" frame (whole frame collapses to ~0)
        if b[0] in (0x80, 0x81, 0x83, 0x84) and max(sm) - min(sm) < 3 and abs(np.mean(sm)) < 5:
            return
        series[b[0]].extend(sm)
        if t0[0] is None:
            t0[0] = time.time()

    async with BleakClient(dev) as c:
        await c.start_notify(veepoo.ECG_NOTIFY, on_raw)
        await c.start_notify(veepoo.NOTIFY, lambda *_: None)
        async def send(x): await c.write_gatt_char(veepoo.WRITE, x, response=False)
        async def ppg_on(prime=True):
            # start pulse engine + raw stream; the engines stop on their own, so
            # this is re-sent periodically as a keepalive (mirrors v80_eda_live.py).
            await send(veepoo.frame(0xD0, 1)); await asyncio.sleep(0.3)
            await send(veepoo.frame(0x93, 1, 1, 1)); await asyncio.sleep(0.3)
            for pt in (range(1, 9) if prime else [0x08]):
                await send(veepoo.frame(0xF3, pt, 1)); await asyncio.sleep(0.2)
        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(0xA0)); await asyncio.sleep(0.4)
        await ppg_on(prime=True)
        print(f"capturing {seconds}s -- sit still, hand resting, ring hand relaxed ...")
        if hold:
            print("  >>> breathe normally; I will tell you when to HOLD <<<")
        start = time.time(); end = start + seconds
        last = 0; ka = start; said = set()
        hold_a, hold_b = 15, 15 + hold        # breath-hold window (wall seconds)
        while time.time() < end:
            await asyncio.sleep(0.5)
            el = time.time() - start
            if hold:
                if el >= hold_a and "hold" not in said:
                    print(f"\n  ===== HOLD YOUR BREATH NOW for ~{hold}s (stay still) =====\n"); said.add("hold")
                if el >= hold_b and "breathe" not in said:
                    print("\n  ===== breathe normally again =====\n"); said.add("breathe")
            n = len(series[0x80])
            if n != last:
                print(f"  {int(end - time.time()):3d}s left  0x80 samples={n}")
                last = n
            if time.time() - ka >= 8:          # keepalive every 8 s
                await ppg_on(prime=False); ka = time.time()
        try:
            for pt in range(1, 9):
                await send(veepoo.frame(0xF3, pt, 0)); await asyncio.sleep(0.03)
            await send(veepoo.frame(0x93, 1, 2, 0))
            await send(veepoo.frame(0xD0, 0))
        except Exception:
            pass

    # write per-sample CSV on a reconstructed 50 Hz grid (feeds amplitude/prv too)
    base = t0[0] or time.time()
    with open(out_samples, "w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["time", "channel", "value"])
        for ch, vals in series.items():
            for i, v in enumerate(vals):
                ts = datetime.fromtimestamp(base + i / FS).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
                w.writerow([ts, f"0x{ch:02x}", v])
    counts = {hex(c): len(v) for c, v in series.items() if v}
    print(f"captured samples: {counts}")
    return series


# ---------- load per-sample CSV ----------
def load_samples(path):
    series = {}
    with open(path, newline="") as f:
        r = csv.reader(f, delimiter=";")
        hdr = [h.strip().lower() for h in next(r)]
        ci = hdr.index("channel") if "channel" in hdr else 1
        vi = hdr.index("value") if "value" in hdr else 2
        for row in r:
            if len(row) <= max(ci, vi):
                continue
            try:
                ch = int(row[ci], 16) if row[ci].lower().startswith("0x") else int(row[ci])
                v = float(row[vi])
            except ValueError:
                continue
            series.setdefault(ch, []).append(v)
    return series


# ---------- analysis ----------
def best_channel(series):
    """pick the channel with the strongest pulsatility (AC/DC on the 50 Hz grid)."""
    best, score = None, -1
    for ch, v in series.items():
        if ch not in CAP_CHANS or len(v) < int(20 * FS):
            continue
        a = np.asarray(v, float)
        f = bandpass(a - a.mean(), FS, BP_LO, BP_HI)
        s = np.std(f)
        if s > score:
            best, score = ch, s
    return best

def ensemble_beat(filt, peaks):
    """foot->foot segmentation, reject motion beats, cubic-resample to NBEAT, average."""
    ibi = np.diff([p for p in peaks])
    med_ibi = np.median(ibi) if len(ibi) else 0
    # foot = pulse onset, the local minimum in a short window just BEFORE each
    # systolic peak (stable; argmin over the whole inter-peak span jitters into
    # diastole and wrecks beat alignment).
    pre = int(0.33 * med_ibi); near = int(0.05 * med_ibi)
    feet = []
    for p in peaks:
        lo = p - pre; hi = p - near
        if lo < 0 or hi <= lo:
            continue
        feet.append(lo + int(np.argmin(filt[lo:hi])))
    beats, durs = [], []
    for k in range(len(feet) - 1):
        a, b = feet[k], feet[k + 1]
        d = b - a
        if d < 0.4 * med_ibi or d > 1.8 * med_ibi:   # motion / missed beat
            continue
        seg = filt[a:b].astype(float)
        if np.ptp(seg) == 0:
            continue
        seg = (seg - seg.min()) / np.ptp(seg)
        xs = np.linspace(0, 1, len(seg))
        xt = np.linspace(0, 1, NBEAT)
        beats.append(np.interp(xt, xs, seg))
        durs.append(d / FS)
    if len(beats) < 8:
        return None, None, None, 0
    B = np.array(beats)
    tmpl = np.median(B, axis=0)
    # reject beats poorly correlated with the template (motion/artefact)
    good = [bb for bb in B if np.corrcoef(bb, tmpl)[0, 1] > 0.9]
    if len(good) >= 8:
        B = np.array(good)
    mean = B.mean(axis=0)
    sd = B.std(axis=0)
    return mean, sd, float(np.median(durs)), len(B)

def smooth_beat(y, frac=0.03):
    """light smoothing before differentiating (Savitzky-Golay if scipy, else MA)."""
    n = len(y); w = max(5, int(frac * n) | 1)
    try:
        from scipy.signal import savgol_filter
        return savgol_filter(y, w, 3)
    except ImportError:
        k = np.ones(w) / w
        return np.convolve(y, k, mode="same")


def apg_waves(apg):
    """a,b,c,d,e on the 2nd derivative. a and b are the two DOMINANT waves (a =
    large positive at the systolic upstroke, b = large negative just after);
    c,d,e are the smaller alternating extrema that follow."""
    n = len(apg)
    a = int(np.argmax(apg[:int(0.30 * n)]))
    bw = apg[a + 1:int(0.45 * n)]
    if len(bw) == 0:
        return {"a": a}
    b = a + 1 + int(np.argmin(bw))
    pts = {"a": a, "b": b}
    i = b
    want_max = True
    step = max(2, int(0.04 * n))
    for name in ["c", "d", "e"]:
        hi = min(n - 1, i + int(0.18 * n))
        seg = apg[i + step:hi]
        if len(seg) < 2:
            break
        j = i + step + (int(np.argmax(seg)) if want_max else int(np.argmin(seg)))
        pts[name] = j
        i = j
        want_max = not want_max
    return pts

def find_diastolic(tmpl, vpg):
    """diastolic/reflected peak = secondary maximum after the dicrotic notch."""
    n = len(tmpl)
    sys_i = int(np.argmax(tmpl))
    lo = max(sys_i + int(0.08 * n), int(0.30 * n))
    hi = int(0.80 * n)
    if hi <= lo + 2:
        return None
    seg = tmpl[lo:hi]
    # prefer a true local max; else the inflection where VPG rises back toward 0
    loc = []
    for j in range(1, len(seg) - 1):
        if seg[j] >= seg[j - 1] and seg[j] >= seg[j + 1]:
            loc.append(lo + j)
    if loc:
        return max(loc, key=lambda j: tmpl[j])
    vseg = vpg[lo:hi]
    return lo + int(np.argmax(vseg))   # shoulder (max upslope in diastole)

def select_window(filt, fs, period, win_s=22.0, step_s=3.0):
    """return (segment, (lo_s,hi_s)) = the ~win_s stretch with the steadiest beat
    shape (lowest ensemble spread) -- isolates a breath-hold / motion-free window.
    Uses the GLOBAL period for peak gating and rejects any window whose beat count
    disagrees with it (guards against double-period mis-detection)."""
    n = len(filt); w = int(win_s * fs)
    if period is None or n <= int((win_s + 5) * fs):
        return filt, (0.0, n / fs)
    md = 0.6 * period
    expect = win_s / period
    best = None
    for lo in range(0, n - w + 1, int(step_s * fs)):
        seg = filt[lo:lo + w]
        pk = detect_peaks(seg, fs, min_dist_s=md)
        if not (0.7 * expect <= len(pk) <= 1.4 * expect):   # HR must match global
            continue
        mean, sd, Tb, nb = ensemble_beat(seg, pk)
        if mean is None or not (0.75 * period <= Tb <= 1.25 * period):
            continue
        q = float(np.mean(sd))
        if best is None or q < best[0]:
            best = (q, lo, seg)
    if best is None:
        return filt, (0.0, n / fs)
    _, lo, seg = best
    return seg, (lo / fs, (lo + w) / fs)


def estimate_period(filt, fs):
    """true beat period (s) by autocorrelation -- immune to the diastolic peak
    that fools a local-maxima detector into counting 2 beats per pulse."""
    n = len(filt)
    seg = filt[int(0.2 * n):int(0.8 * n)] if n > int(20 * fs) else filt
    seg = seg - seg.mean()
    if np.all(seg == 0):
        return None
    ac = np.correlate(seg, seg, "full")[len(seg) - 1:]
    if ac[0] == 0:
        return None
    ac = ac / ac[0]
    lags = np.arange(len(ac)) / fs
    m = (lags > 0.40) & (lags < 1.8)          # 33..150 bpm
    if not m.any():
        return None
    return float(lags[m][np.argmax(ac[m])])


def analyse(series, height_cm, age):
    ch = best_channel(series)
    if ch is None:
        sys.exit("no channel with enough pulsatile PPG -- recapture, sit still")
    sig = np.asarray(series[ch], float)
    sig = sig - np.polyval(np.polyfit(np.arange(len(sig)), sig, 1), np.arange(len(sig)))
    filt = bandpass(sig, FS, BP_LO, BP_HI)
    period = estimate_period(filt, FS)            # robust HR from the whole capture
    filt, win = select_window(filt, FS, period)   # steadiest segment (e.g. breath-hold)
    min_dist = 0.6 * period if period else 0.33   # keep only the systolic peak per beat
    peaks = detect_peaks(filt, FS, min_dist_s=min_dist)
    if len(peaks) < 8:
        sys.exit(f"only {len(peaks)} beats on 0x{ch:02x} -- need a longer, stiller capture or fewer artefacts")
    mean, sd, Tbeat, nbeats = ensemble_beat(filt, peaks)
    if mean is None:
        sys.exit("not enough clean beats -- recapture, keep the hand still")

    # upsampled mean beat already NBEAT pts over Tbeat seconds
    t = np.linspace(0, Tbeat, NBEAT)
    dt = Tbeat / NBEAT
    sm = smooth_beat(mean)
    vpg = np.gradient(sm, dt)
    apg = np.gradient(vpg, dt)

    sys_i = int(np.argmax(mean))
    dia_i = find_diastolic(mean, vpg)
    hr = 60.0 / Tbeat

    quality_sd = float(np.mean(sd))      # 0 = identical beats, >~0.12 = noisy/variable
    good_beat = quality_sd <= 0.12
    res = {"channel": f"0x{ch:02x}", "window_s": win, "hr": hr, "Tbeat": Tbeat, "nbeats": nbeats,
           "sys_i": sys_i, "dia_i": dia_i, "t": t, "mean": mean, "sd": sd,
           "vpg": vpg, "apg": apg, "quality_sd": quality_sd, "good_beat": good_beat}

    # SI + RI (need a resolvable diastolic peak)
    if dia_i and dia_i > sys_i:
        dT = (dia_i - sys_i) * dt
        res["dT_ms"] = dT * 1000
        if height_cm:
            res["SI"] = (height_cm / 100.0) / dT
        res["RI"] = 100.0 * mean[dia_i] / mean[sys_i]
    # b/a + AGI
    pts = apg_waves(apg)
    res["apg_pts"] = pts
    if {"a", "b"} <= pts.keys() and apg[pts["a"]] != 0:
        res["b_over_a"] = apg[pts["b"]] / apg[pts["a"]]
        if {"c", "d", "e"} <= pts.keys():
            a = apg[pts["a"]]
            res["AGI"] = (apg[pts["b"]] - apg[pts["c"]] - apg[pts["d"]] - apg[pts["e"]]) / a

    # per-beat b/a trend (stability)
    res["age"] = age
    return res


# ---------- reference bands (APPROXIMATE, screening only) ----------
def age_band_SI(age):
    # Millasseau-type: SI ~ rises ~0.08 m/s per year from ~6.5 at 20
    if not age:
        return None
    lo = 5.5 + 0.06 * (age - 20)
    hi = 7.5 + 0.10 * (age - 20)
    return (round(lo, 1), round(hi, 1))

def vascular_age_from_ba(ba):
    # Takazawa-type rough trend: b/a ~ -1.0 at 20 -> ~ -0.4 at 70 (+0.012/yr).
    # VERY rough; +-15 yr. ba is negative.
    return max(15, min(90, 20 + (ba + 1.0) / 0.012))


# ---------- plot ----------
def plot(res, out_png):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    t, mean, sd = res["t"] * 1000, res["mean"], res["sd"]
    fig, ax = plt.subplots(2, 2, figsize=(12, 8))
    fig.suptitle("V80 fingertip arterial-stiffness proxies (screening only, not a diagnosis)",
                 fontsize=12, weight="bold")

    # A: mean beat
    a0 = ax[0, 0]
    a0.fill_between(t, mean - sd, mean + sd, color="#c9e3f7", label="±1 SD across beats")
    a0.plot(t, mean, color="#1f6fb2", lw=2, label="mean beat")
    si = res["sys_i"]; a0.plot(t[si], mean[si], "o", color="#c0392b", ms=7, label="systolic")
    di = res.get("dia_i")
    if di:
        a0.plot(t[di], mean[di], "s", color="#27ae60", ms=7, label="diastolic/reflected")
    a0.set_title(f"mean PPG beat  (ch {res['channel']}, {res['nbeats']} beats, "
                 f"{res['hr']:.0f} bpm)")
    a0.set_xlabel("ms within beat"); a0.set_ylabel("normalised"); a0.legend(fontsize=8)

    # B: APG with waves
    a1 = ax[0, 1]
    a1.plot(t, res["apg"], color="#8e44ad", lw=1.6)
    a1.axhline(0, color="#999", lw=0.8)
    for name, i in res.get("apg_pts", {}).items():
        a1.annotate(name, (t[i], res["apg"][i]), fontsize=10, weight="bold",
                    ha="center", color="#6c3483")
        a1.plot(t[i], res["apg"][i], ".", color="#6c3483")
    a1.set_title("2nd derivative (APG / SDPPG) -- a,b,c,d,e waves")
    a1.set_xlabel("ms within beat"); a1.set_ylabel("accel.")

    # C: index readout vs age band
    a2 = ax[1, 0]; a2.axis("off")
    lines = []
    lines.append(f"heart rate        {res['hr']:.0f} bpm")
    if "dT_ms" in res:
        lines.append(f"dT sys->dia       {res['dT_ms']:.0f} ms")
    if "SI" in res:
        band = age_band_SI(res.get("age"))
        extra = f"   (age {res['age']} typical {band[0]}-{band[1]})" if band else ""
        lines.append(f"Stiffness Index   {res['SI']:.1f} m/s{extra}")
    if "RI" in res:
        lines.append(f"Reflection Index  {res['RI']:.0f} %")
    if "b_over_a" in res:
        ba = res["b_over_a"]
        lines.append(f"b/a ratio         {ba:+.2f}")
        if ba < 0 and res.get("good_beat"):
            va = vascular_age_from_ba(ba)
            lines.append(f"  rough vasc. age  ~{va:.0f} yr  (+-15, screening)")
        else:
            lines.append(f"  (beat too variable -> b/a unreliable, no age est.)")
    if "AGI" in res:
        lines.append(f"ageing index AGI  {res['AGI']:+.2f}")
    a2.text(0.02, 0.95, "\n".join(lines), va="top", family="monospace", fontsize=12,
            transform=a2.transAxes)
    conf = ("GOOD beat quality" if res.get("good_beat")
            else f"LOW CONFIDENCE - beats vary a lot (spread {res['quality_sd']:.2f}); recapture very still")
    a2.text(0.02, 0.30, conf, va="bottom", fontsize=10, weight="bold",
            color=("#1e8449" if res.get("good_beat") else "#b9770e"), transform=a2.transAxes)
    a2.text(0.02, 0.05,
            "Research proxies from one 50 Hz optical sensor.\n"
            "Screening & relative trend only -- not a medical measurement.",
            va="bottom", fontsize=8, color="#666", transform=a2.transAxes)

    # D: velocity (VPG)
    a3 = ax[1, 1]
    a3.plot(t, res["vpg"], color="#16a085", lw=1.6)
    a3.axhline(0, color="#999", lw=0.8)
    a3.set_title("1st derivative (VPG, upslope/downslope)")
    a3.set_xlabel("ms within beat"); a3.set_ylabel("velocity")

    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(out_png, dpi=120)
    print(f"graph -> {out_png}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", help="analyse a saved per-sample CSV instead of capturing")
    ap.add_argument("--address", default="C0:0B:FE:A3:6E:14")
    ap.add_argument("--seconds", type=int, default=90)
    ap.add_argument("--breathhold", type=int, default=0,
                    help="prompt a breath-hold of N s mid-capture (0 = off); analyses the steadiest window")
    ap.add_argument("--height-cm", type=float, default=None)
    ap.add_argument("--age", type=int, default=None)
    ap.add_argument("-o", "--out", default="v80_stiffness")
    args = ap.parse_args()

    if args.csv:
        series = load_samples(args.csv)
    else:
        secs = args.seconds
        if args.breathhold:
            secs = max(args.seconds, 15 + args.breathhold + 8)
        series = asyncio.run(capture(args.address, secs, args.out + "_samples.csv", hold=args.breathhold))

    res = analyse(series, args.height_cm, args.age)

    print("\n=== arterial-stiffness proxies (screening only) ===")
    print(f"channel {res['channel']}  beats {res['nbeats']}  HR {res['hr']:.0f} bpm"
          f"  (window {res['window_s'][0]:.0f}-{res['window_s'][1]:.0f}s)")
    if "dT_ms" in res: print(f"dT sys->dia   {res['dT_ms']:.0f} ms")
    if "SI" in res:    print(f"Stiffness Index {res['SI']:.1f} m/s")
    if "RI" in res:    print(f"Reflection Index {res['RI']:.0f} %")
    if "b_over_a" in res:
        ba = res['b_over_a']
        tail = (f"  (rough vasc age ~{vascular_age_from_ba(ba):.0f} yr)"
                if ba < 0 and res.get("good_beat") else "  (unreliable - beat too variable)")
        print(f"b/a {ba:+.2f}{tail}")
    print(f"beat quality: {'GOOD' if res.get('good_beat') else 'LOW (recapture very still)'}"
          f"  spread={res['quality_sd']:.2f}")
    if "AGI" in res:   print(f"AGI {res['AGI']:+.2f}")
    plot(res, args.out + ".png")


if __name__ == "__main__":
    main()
