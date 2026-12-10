"""Live emotion graph from the V80 ring: skin moisture %, pulse, PPG pulse size and channel 0x82.

The ring can't measure moisture and pulse at the same time: its GSR test (93 0A 01, the only source
of "skin moisture %") takes over the sensor chip for ~27 s and the PPG channels go silent meanwhile.
So the script alternates:
  GSR window  -> one moisture % (plus the ring's emotion / sympathetic scores)
  PPG window  -> raw PPG (0xF3 type 0x08 + PPG/ECG engines): pulse by autocorrelation, pulse size
                 (fingertip vasoconstriction shrinks it) and the slow channel 0x82
Default: continuous PPG. --moisture alternates GSR tests and PPG windows; add --ppg-window 0 for moisture only.

The outer electrode is not needed. Press Enter here, or any key in the graph window, to mark a moment.
usage: python v80_eda_live.py [--phases CALM:120,EMOTION:120,RECOVER:120] [--ppg-window 20] [-o prefix]
"""
import argparse, asyncio, csv, statistics, subprocess, sys, threading, time
from collections import deque
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakScanner, BleakClient

PAD = -8355712            # 0x808080 padding sample
BV_CH, AMP_CH = 0x82, 0x84
INSTR = {
    "CALM": "sit still, breathe normally, ring hand relaxed on the desk",
    "EMOTION": "trigger the emotion now (whatever works for you) - mark the moment it hits",
    "RECOVER": "let it go, calm down, hand still",
    "WET": "dip the RING finger in water (ring stays on), shake drops off, hand still",
    "DRY": "pat the finger + ring dry with a towel, hand still",
    "DESK": "ring hand resting on the desk, relaxed and still",
    "DOWN": "let the ring hand hang straight down beside the chair, relaxed and still",
    "UP": "raise the ring hand above your head (lean the elbow on something if you can), keep it still",
}
COLORS = {"CALM": "#e8f0fb", "EMOTION": "#fde8e8", "RECOVER": "#eaf6ea", "WET": "#e6f4f9", "DRY": "#f6f1e6",
          "DESK": "#eeeeee", "DOWN": "#e3ecf7", "UP": "#fbeedd"}
COLS = ["t", "el", "phase", "mode", "ch82_raw", "ppg_amp", "bpm", "marker",
        "moisture", "gsr_emotion", "sns", "cortisol", "bpm80", "bpm81", "bpm84"]

def s24(b):
    v = int.from_bytes(b, "big"); return v - (1 << 24) if v & 0x800000 else v

def decode(b):
    body = b[1:238]
    return [x for x in (s24(body[i:i+3]) for i in range(0, len(body) - 2, 3)) if x != PAD]

def acf_bpm(x, fs=50.0):
    """pulse from a PPG sample buffer by autocorrelation (period 0.4-1.5 s)"""
    import numpy as np
    x = np.asarray(x, float)
    if len(x) < fs * 4: return None
    x = x - np.convolve(x, np.ones(25) / 25, mode="same")
    x = x[15:-15]; x = (x - x.mean()) / (x.std() or 1)
    ac = np.correlate(x, x, "full")[len(x) - 1:] / len(x)
    lo, hi = int(fs * 0.4), int(fs * 1.5)
    k = lo + int(np.argmax(ac[lo:hi]))
    h = k // 2
    if h >= lo and ac[h] > 0.6 * ac[k]: k = h          # half-period peak almost as strong: use it
    return round(60 * fs / k) if ac[k] > 0.3 else None

def parse_phases(s):
    out, t = [], 0
    for part in s.split(","):
        name, sec = part.split(":"); out.append((t, name.upper())); t += int(sec)
    out.append((t, "DONE")); return out

def phase_at(phases, el):
    cur = phases[0][1]
    for start, name in phases:
        if el >= start: cur = name
    return cur

def smooth(v, n):
    out = []
    for i in range(len(v)):
        w = [x for x in v[max(0, i - n + 1):i + 1] if x is not None]
        out.append(statistics.fmean(w) if w else None)
    return out

def new_axes(plt):
    return plt.subplots(4, 1, figsize=(11, 8.5), sharex=True, gridspec_kw={"height_ratios": [1.8, 1.2, 1.2, 1.0]})

def bv_change(rec):
    """finger blood volume from channel 0x82, as % change from its own early baseline (skips the
    first 15 s of settling). 0x82 is the slow optical light level: more blood absorbs more light, so
    0x82 FALLS when blood volume rises (hand-height test 2026-12-10: hand down -14 %, hand up +48 %).
    Drawn inverted so that up = more blood. Relative only, and NOT sweat/skin conductance."""
    valid = [r["ch82"] for r in rec if r.get("ch82") is not None and r["el"] >= 15]
    if len(valid) < 5: return [None] * len(rec)
    b0 = statistics.median(valid[:25])
    return [(-(r["ch82"] - b0) / abs(b0) * 100) if r.get("ch82") is not None else None for r in rec]

def draw(fig, axes, rec, phases, markers, final=False):
    import matplotlib.pyplot as plt
    if not rec: return
    t = [r["el"] for r in rec]
    for ax in axes: ax.clear()
    for i, (start, name) in enumerate(phases[:-1]):
        for ax in axes: ax.axvspan(start, phases[i + 1][0], color=COLORS.get(name, "#f2f2f2"), zorder=0)
        axes[0].text(start + 1, 1.0, name, transform=axes[0].get_xaxis_transform(), va="top", fontsize=8, color="#555")
    gs = None                                                    # grey bands = GSR windows (no PPG then)
    for r in rec + [{"el": t[-1], "mode": "end"}]:
        if r.get("mode") == "gsr" and gs is None: gs = r["el"]
        elif r.get("mode") != "gsr" and gs is not None:
            for ax in axes[:3]: ax.axvspan(gs, r["el"], color="#d9d9d9", alpha=0.5, zorder=0, lw=0)
            gs = None
    for m in markers:
        for ax in axes: ax.axvline(m, color="#c0392b", lw=1, ls="--")
    bv = bv_change(rec)
    axes[0].axhline(0, color="#888", lw=0.8)
    axes[0].plot(t, bv, color="#e6a0a0", lw=0.8)
    axes[0].plot(t, smooth(bv, 5), color="#a93226", lw=2)
    axes[0].set_ylabel("finger blood volume\n% change (ch 0x82\ninverted: up = more blood)")
    axes[1].plot(t, [r["bpm"] for r in rec], color="#c0392b", lw=1.6, marker=".", ms=3)
    axes[1].set_ylabel("pulse bpm\n(raw PPG)")
    axes[2].plot(t, smooth([r["amp"] for r in rec], 3), color="#8e44ad", lw=1.6)
    axes[2].set_ylabel(f"PPG pulse size\nch 0x{AMP_CH:02x}")
    mo = [(r["el"], r["moisture"]) for r in rec if r.get("moisture") is not None]
    if mo:
        axes[3].plot([x for x, _ in mo], [y for _, y in mo], color="#117a65", lw=2, marker="o", ms=5)
        for x, y in mo: axes[3].annotate(f"{y:.0f}", (x, y), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8)
        axes[3].margins(y=0.35)
    else:
        axes[3].text(0.5, 0.5, "no moisture readings (run with --moisture)", transform=axes[3].transAxes, ha="center", color="#888")
    axes[3].set_ylabel("skin moisture %\n(ring GSR test)"); axes[3].set_xlabel("seconds")
    axes[0].set_title("V80 ring - finger blood volume, pulse, pulse size, moisture"
                      + ("  (grey = GSR test, no PPG)" if mo else "") + "; red dashed = your markers", fontsize=10)
    fig.tight_layout()
    if not final:
        fig.canvas.draw_idle(); plt.pause(0.01)

def load_rec(path):
    rec, markers = [], []
    try:
        for r in csv.DictReader(open(path, newline=""), delimiter=";"):
            f = lambda k: float(r[k]) if r.get(k) not in (None, "") else None
            rec.append({"el": float(r["el"]), "mode": r.get("mode"), "ch82": f("ch82_raw") if "ch82_raw" in r else f("eda_0x82"), "amp": f("ppg_amp"),
                        "bpm": f("bpm"), "moisture": f("moisture")})
            if r.get("marker"): markers.append(float(r["marker"]))
    except (FileNotFoundError, KeyError, ValueError):
        pass
    return rec, markers

def watch(path, phases):
    import matplotlib.pyplot as plt
    plt.ion(); fig, axes = new_axes(plt)
    marks = path[:-4] + "_marks.txt"
    def on_key(_ev):
        with open(marks, "a") as fh: fh.write(f"{time.time():.3f}\n")
    fig.canvas.mpl_connect("key_press_event", on_key)
    while plt.fignum_exists(fig.number):
        rec, markers = load_rec(path)
        draw(fig, axes, rec, phases, markers)
        plt.pause(1.0)

async def main(a):
    phases = parse_phases(a.phases); total = phases[-1][0]
    if not a.no_plot:      # graph window in its own process: Qt and bleak can't share a thread on Windows
        subprocess.Popen([sys.executable, __file__, "--watch", a.output + ".csv", "--phases", a.phases])
    dev = None
    for i in range(30):
        dev = await BleakScanner.find_device_by_address(a.address, timeout=12.0)
        if dev: break
        print(f"scan {i+1}: ring not found - free it from the phone / wake it")
    if not dev: return

    raw_f = open(a.output + "_raw.csv", "w", newline=""); raw_w = csv.writer(raw_f, delimiter=";")
    raw_w.writerow(["t", "el", "phase", "chan", "mean", "min", "max", "n", "skipped"])
    sec_f = open(a.output + ".csv", "w", newline=""); sec_w = csv.writer(sec_f, delimiter=";"); sec_w.writerow(COLS)

    buf = {0x80: deque(maxlen=400), 0x81: deque(maxlen=400), 0x84: deque(maxlen=400)}
    st = {"t0": None, "mode": "ppg", "since": 0.0, "ka": 0.0, "gsr": None, "gsr_note": "", "frames": 0}
    latest = {}; amp_now = [None]; markers = []; new_marks = []
    def el(): return time.time() - st["t0"] if st["t0"] else 0.0

    def on_raw(_h, data):
        b = bytes(data)
        if st["mode"] != "ppg" or len(b) < 238 or not 0x80 <= b[0] <= 0x86: return
        sm = decode(b)
        if not sm: return
        m = statistics.fmean(sm); now = time.time(); st["frames"] += 1
        # The firmware switches the LEDs off for one frame every ~9 s (0x80/81/83/84 read ~0, 0x82 jumps
        # +70%) and the next 0x84 frame holds the LED switching back on. Skip those frames.
        if b[0] == 0x80:
            ref = st.get("ref80")
            if ref and abs(m) < 0.05 * abs(ref): st["blank"] = now
            else: st["ref80"] = m if not ref else 0.9 * ref + 0.1 * m
        dark = now - st.get("blank", -99) < 0.6
        settling = b[0] == AMP_CH and now - st.get("blank", -99) < 1.7
        raw_w.writerow([f"{now:.3f}", f"{el():.2f}", phase_at(phases, el()), f"0x{b[0]:02x}",
                        f"{m:.1f}", min(sm), max(sm), len(sm), int(dark or settling)])
        if dark: st["dark"] = st.get("dark", 0) + 1; return
        latest[b[0]] = m
        if b[0] == AMP_CH and not settling: amp_now[0] = max(sm) - min(sm)
        if b[0] in buf and not settling: buf[b[0]].extend(sm)

    def on_main(_h, data):
        b = bytes(data)
        if len(b) > 10 and b[0] == 0x93 and b[1] == 0x0A and st["mode"] == "gsr":
            if b[2] == 2: st["gsr_note"] = "stopped"
            elif b[3] != 0: st["gsr_note"] = f"refused (status {b[3]})"
            elif b[4] >= 100:
                st["gsr"] = dict(moisture=b[6], emotion=b[5], sns=b[8], cortisol=b[9] | b[10] << 8)

    def keys():
        while True:
            try: sys.stdin.readline()
            except Exception: return
            if st["t0"]: new_marks.append(el())
    threading.Thread(target=keys, daemon=True).start()
    marks_path = a.output + "_marks.txt"; open(marks_path, "w").close(); marks_seen = [0]
    def graph_marks():
        try: lines = open(marks_path).read().split()
        except OSError: return
        for ln in lines[marks_seen[0]:]:
            if st["t0"]: new_marks.append(float(ln) - st["t0"])
        marks_seen[0] = len(lines)

    rec = []
    async with BleakClient(dev, timeout=25.0) as c:
        await c.start_notify(veepoo.ECG_NOTIFY, on_raw)
        await c.start_notify(veepoo.NOTIFY, on_main)
        async def send(b): await c.write_gatt_char(veepoo.WRITE, b, response=False)
        async def ppg_on(prime=True):
            await send(veepoo.frame(veepoo.OP_HR_REALTIME, 1)); await asyncio.sleep(0.3)
            await send(veepoo.frame(0x93, 1, 1, 1)); await asyncio.sleep(0.3)
            for pt in (range(1, 9) if prime else [0x08]):
                await send(veepoo.frame(0xF3, pt, 1)); await asyncio.sleep(0.2)
        async def ppg_off():
            for pt in range(1, 9): await send(veepoo.frame(0xF3, pt, 0)); await asyncio.sleep(0.05)
            await send(veepoo.frame(0x93, 1, 2, 0)); await send(veepoo.frame(veepoo.OP_HR_REALTIME, 0))
        async def to_gsr():
            await ppg_off(); await asyncio.sleep(0.6)
            st.update(mode="gsr", since=el(), gsr=None, gsr_note="")
            await send(veepoo.frame(0x93, 0x0A, 0x01))
        async def to_ppg():
            for q in buf.values(): q.clear()
            latest.clear(); amp_now[0] = None
            st.update(mode="ppg", since=el(), ka=el()); await ppg_on()

        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY)); await asyncio.sleep(0.4)
        st["t0"] = time.time()
        if a.moisture: await to_gsr()
        else: await to_ppg()
        last_ph = None; k = 0
        print(f"connected - outer electrode not needed. Total {total} s. "
              f"Mark a moment: Enter here or any key in the graph window.")
        try:
            while el() < total:
                await asyncio.sleep(1.0); k += 1
                ph = phase_at(phases, el())
                if ph != last_ph: print(f"\n=== {ph}: {INSTR.get(ph, '')} ==="); last_ph = ph
                moist = None
                if st["mode"] == "gsr":
                    res = st["gsr"]
                    if res or st["gsr_note"] or el() - st["since"] > 45:
                        if res:
                            moist = res
                            print(f"{int(el()):4d}s {ph:8} MOISTURE {res['moisture']}%  (ring emotion {res['emotion']}, sympathetic {res['sns']}%)")
                        else:
                            print(f"{int(el()):4d}s {ph:8} GSR test gave no result: {st['gsr_note'] or 'timeout'}")
                        if a.ppg_window > 0: await to_ppg()
                        else: await to_gsr()
                elif a.moisture and el() - st["since"] >= a.ppg_window:
                    await to_gsr()
                elif st["mode"] == "ppg" and el() - st["ka"] >= 8:
                    await ppg_on(prime=False); st["ka"] = el()  # keepalive: engines stop on their own
                mk = ""
                graph_marks()
                while new_marks:
                    m = new_marks.pop(0); markers.append(m); mk = f"{m:.1f}"; print(f"   * marker at {m:.1f} s")
                ppg = {ch: acf_bpm(list(q)) for ch, q in buf.items()} if st["mode"] == "ppg" else {}
                good = [v for v in ppg.values() if v]
                r = {"el": el(), "mode": st["mode"], "ch82": latest.get(BV_CH) if st["mode"] == "ppg" else None,
                     "amp": amp_now[0] if st["mode"] == "ppg" else None,
                     "bpm": statistics.median(good) if good else None,
                     "moisture": moist["moisture"] if moist else None}
                rec.append(r)
                sec_w.writerow([f"{time.time():.3f}", f"{r['el']:.1f}", ph, r["mode"],
                                f"{r['ch82']:.1f}" if r["ch82"] is not None else "", r["amp"] if r["amp"] is not None else "",
                                r["bpm"] or "", mk,
                                moist["moisture"] if moist else "", moist["emotion"] if moist else "",
                                moist["sns"] if moist else "", moist["cortisol"] if moist else "",
                                ppg.get(0x80) or "", ppg.get(0x81) or "", ppg.get(0x84) or ""])
                sec_f.flush(); raw_f.flush()
                if st["mode"] == "ppg" and k % 5 == 0:
                    print(f"{int(r['el']):4d}s {ph:8} pulse={r['bpm']}  size={r['amp']}  0x82={round(r['ch82']) if r['ch82'] else None}")
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            try: await ppg_off()
            except Exception: pass
    raw_f.close(); sec_f.close()
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    fig, axes = new_axes(plt)
    draw(fig, axes, rec, phases, markers, final=True)
    fig.savefig(a.output + ".png", dpi=130); print(f"graph -> {a.output}.png")
    print(f"data -> {a.output}.csv (per second), {a.output}_raw.csv (raw frames); {st['frames']} raw frames, {st.get('dark', 0)} dark-frame channels skipped")

def cli():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-a", "--address", default="C0:0B:FE:A3:6E:14")
    ap.add_argument("--phases", default="CALM:120,EMOTION:120,RECOVER:120")
    ap.add_argument("--ppg-window", type=float, default=20, help="seconds of PPG between GSR tests (0 = moisture only)")
    ap.add_argument("--moisture", action="store_true", help="alternate GSR tests (moisture %%) with PPG windows; "
                    "without it PPG runs continuously, which gives a far better pulse / blood-volume trace")
    ap.add_argument("-o", "--output", default=r"D:\mt200\v80_emotion_run")
    ap.add_argument("--no-plot", action="store_true")
    ap.add_argument("--watch", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.watch: watch(a.watch, parse_phases(a.phases))
    else: asyncio.run(main(a))

if __name__ == "__main__":
    cli()
