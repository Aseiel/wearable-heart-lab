"""
V80 ring: the firmware's skin-conductance test ("GSR", 皮电 in the Veepoo SDK) over BLE.

Command and reply format read from Veepoo's own Android SDK (vpprotocol-2.3.99.15.aar, operate.vp_az
and enums.GsrDetectAck), not guessed. GSR is a sub-command of the ECG opcode 0x93:
    start   93 0A 01   (20-byte frame)
    stop    93 0A 02
    reply   [93][0A][1 = running / 2 = stopped][status][progress 0-100] on F0080002
            status: 0 measuring, 1 busy (stress test), 2 low battery, 3 busy (other test),
                    4 wear check failed, 5 measurement failed
            at progress 100 (frame longer than 11 bytes):
            [5] emotion level  [6] skin moisture %  [7] depression risk  [8] sympathetic activation %
            [9-10] "cortisol" ug/L, 16-bit LE
Support: byte 2 of the 0xA7 capability packet whose byte 19 = 5 (1 = supported; 1 on the V80 tested).

Those results are the firmware's own model scores, not a skin-conductance reading: cortisol and
depression risk cannot be measured through the skin. The SDK reads nothing else from the reply, so
this script also logs EVERY frame on EVERY channel, in case the ring sends raw values during the test.

What the tests on 2026-12-10 showed (one V80, one person):
  - Nothing raw: during a test the ring sends only the 1-s progress frame, ~32 s, then the result.
  - The outer electrode is not used: with no finger on it the test finished normally (emotion 3,
    moisture 46 %), like a dry finger on it (3, 44 %) or a wet one (3, 35 %).
  - Skin moisture DOES follow the skin under the ring: with that finger wet it read 80 %, a minute
    later 70 % (drying), against 35-50 % dry. The vendor app shows ~97 % after washing hands. So it
    is measured on the inside of the ring (an impedance between inner contacts, or optical; the
    protocol does not say which).
  - Nothing else moved: emotion was 3 in every test, sympathetic activation 30-34 %, "cortisol"
    22-35 at random. The green LED is on during the test, and lying on the table the ring refused
    after ~3 s with status 4 (wear check failed); those scores look like pulse-based models.

    python -u v80_gsr.py                 # wear the ring, finger of the other hand on its electrode
    python -u v80_gsr.py --series off,dry,wet   # does it use the electrodes? (finger away / dry / wet)
    python -u v80_gsr.py --series removed       # ring off the finger: does it check wear?

Before running: turn phone Bluetooth off (the ring accepts one connection).
"""
import argparse
import asyncio
import csv
from collections import Counter

from bleak import BleakClient

import veepoo

OP_GSR = 0x0A          # sub-command of 0x93
STATUS = {0: "measuring", 1: "busy: stress test", 2: "low battery", 3: "busy: other test",
          4: "wear check failed", 5: "measurement failed"}


PROMPT = {
    "off": "finger of the other hand AWAY from the ring (nothing touching the outer electrode)",
    "dry": "DRY finger of the other hand resting on the ring's outer electrode",
    "wet": "WET finger (lick it or dip it in water) resting on the ring's outer electrode",
    "removed": "ring OFF your finger, lying on the table, nothing touching it",
    "wetring": "slip the ring off, WET the finger it sits on (and the inside of the ring), put it back on; "
               "nothing on the outer electrode",
}


async def run(a):
    address = a.address or await veepoo.find_address(a.name)
    labels = [x.strip() for x in a.series.split(",") if x.strip()] if a.series else ["test"]
    f = open(a.output, "w", newline="", encoding="utf-8")
    log = csv.writer(f, delimiter=";")
    log.writerow(["time", "t", "label", "channel", "hex"])
    rf = open(a.results, "w", newline="", encoding="utf-8")
    res = csv.writer(rf, delimiter=";")
    res.writerow(["time", "label", "status", "emotion", "skin_moisture", "sns_activation", "depression_risk",
                  "cortisol", "pulse_bpm"])
    loop = asyncio.get_running_loop()
    seen = Counter()
    st = {"t0": loop.time(), "label": "setup", "done": False, "result": None, "status": None,
          "pulse_on": False, "pulse": []}

    def on_any(sender, data: bytearray):
        t = loop.time() - st["t0"]
        ch = getattr(sender, "uuid", str(sender))
        log.writerow([veepoo.ts(), f"{t:.3f}", st["label"], ch, data.hex()]); f.flush()
        seen[f"{ch[:8]} {data[0]:02X}" if data else f"{ch[:8]} (empty)"] += 1
        if ch == veepoo.NOTIFY and len(data) > 4 and data[0] == veepoo.OP_ECG and data[1] == OP_GSR:
            state, status, progress = data[2], data[3], data[4]
            if state == 2:
                print(f"[{t:6.1f}] GSR stopped")
                st["done"] = True
            elif status != 0:
                print(f"[{t:6.1f}] GSR refused: {STATUS.get(status, status)}")
                st["status"], st["done"] = STATUS.get(status, status), True
            else:
                if a.live is None:
                    print(f"[{t:6.1f}] GSR {progress:3d} %   {data.hex(' ')}")
                if progress == 100 and len(data) > 11:
                    st["result"] = dict(emotion=data[5], skin_moisture=data[6], depression_risk=data[7],
                                        sns_activation=data[8], cortisol=data[9] | data[10] << 8)
                    st["status"], st["done"] = "ok", True
        elif ch == veepoo.NOTIFY and data and data[0] == veepoo.OP_HR_REALTIME:
            if st["pulse_on"] and len(data) > 1 and data[1] > 0:
                st["pulse"].append(data[1])
        elif ch != veepoo.ECG_NOTIFY and a.live is None:
            print(f"[{t:6.1f}] {ch[4:8]} {data.hex(' ')}")

    async def send(b: bytes, label: str):
        print(f">>> {label}: {b.hex(' ')}")
        await st["client"].write_gatt_char(veepoo.WRITE, b, response=False)

    async def pulse_read(n):
        """Live pulse (d0 01) until n non-zero readings (1/s; the first ~13 s are zeros while it settles),
        then d0 00. The ring measures one thing at a time: pulse stops while a GSR test runs."""
        st.update(pulse_on=True, pulse=[], label="pulse")
        await send(veepoo.frame(veepoo.OP_HR_REALTIME, 1), "0xD0 pulse start")
        t0 = loop.time()
        try:
            while len(st["pulse"]) < n and loop.time() - t0 < 30:
                await asyncio.sleep(0.25)
        finally:
            st["pulse_on"] = False
            await send(veepoo.frame(veepoo.OP_HR_REALTIME, 0), "0xD0 pulse stop")
            await asyncio.sleep(0.3)
        p = sorted(st["pulse"])
        return p[len(p) // 2] if p else ""

    async def one_test(label, pulse=""):
        st.update(label=label, done=False, result=None, status="timeout", t0=loop.time())
        await send(veepoo.frame(veepoo.OP_ECG, OP_GSR, 1), "0x93 0A GSR start")
        try:
            while not st["done"] and loop.time() - st["t0"] < a.time:
                await asyncio.sleep(0.25)
        finally:
            if not st["result"]:
                try:
                    await send(veepoo.frame(veepoo.OP_ECG, OP_GSR, 2), "0x93 0A GSR stop")
                    await asyncio.sleep(1.0)
                except Exception:
                    pass
            else:
                # catch anything the ring sends after the result (live mode: start the next test sooner)
                await asyncio.sleep(0.3 if a.live is not None else 2.0)
        r = st["result"] or {}
        res.writerow([veepoo.ts(), label, st["status"]] + [r.get(k, "") for k in
                     ("emotion", "skin_moisture", "sns_activation", "depression_risk", "cortisol")] + [pulse])
        rf.flush()
        return st["status"], r

    async def setup(client):
        st["client"] = client
        for s in client.services:
            for c in s.characteristics:
                if {"notify", "indicate"} & set(c.properties):
                    try:
                        await client.start_notify(c, on_any)
                    except Exception:
                        pass
        await send(veepoo.pwd_confirm_frame(0), "0xA1 password + clock")
        await asyncio.sleep(1.5)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY), "0xA0 battery")
        await asyncio.sleep(1.0)

    summary = []
    if a.live is not None:
        await live(a, address, setup, one_test, summary, loop, pulse_read)
        f.close(); rf.close()
        print(f"\nLog: {a.output}   results: {a.results}")
        return
    try:
        for k, label in enumerate(labels, 1):
            # count down BEFORE connecting: handling the ring (taking it off, wetting the finger)
            # easily drops a weak link, so each test gets a fresh connection once you are ready
            say = PROMPT.get(label, "wear the ring; rest a finger of the other hand on its outer electrode")
            print(f"\n========  TEST {k}/{len(labels)} ({label}): {say}  ========")
            for n in range(a.countdown, 0, -1):
                print(f"   connecting in {n} s ", end="\r"); await asyncio.sleep(1)
            print(f"   connecting to {address}...   ")
            st["label"] = "setup"
            async with BleakClient(address, timeout=20.0) as client:
                await setup(client)
                print("   measuring - keep still")
                summary.append((label,) + await one_test(label))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        f.close(); rf.close()

    print(f"\nFrames by channel and first byte: {dict(seen)}")
    print("\nResults (the ring's own scores):")
    print(f"{'test':8}{'status':20}{'emotion':>8}{'moisture %':>12}{'sympath. %':>12}{'risk':>6}{'cortisol':>10}")
    for label, status, r in summary:
        print(f"{label:8}{status:20}" + "".join(f"{r.get(k, '-')!s:>{w}}" for k, w in
              (("emotion", 8), ("skin_moisture", 12), ("sns_activation", 12), ("depression_risk", 6),
               ("cortisol", 10))))
    print(f"\nLog: {a.output}   results: {a.results}")


PHASE_SAY = {
    "calm": "sit still, breathe slowly; skin under the ring DRY",
    "exercise": "get your pulse UP: squats or stairs (readings may fail while you move - fine)",
    "emotion": "work yourself up while sitting still: replay something that made you really angry or "
               "anxious, as vividly as you can; keep the ring hand still",
    "pushups": "do 10 push-ups (readings may fail while you move - fine), then sit back down",
    "relax": "deep relaxation: eyes closed, shoulders loose, breathe in 4 s, out 6 s (6 breaths a "
             "minute); think of something warm, like a hug; ring hand resting",
    "rest": "open your eyes, breathe normally, stay seated and still",
    "aroused": "get aroused, whatever works for you; keep the ring hand as still as you can",
    "breath15": "breathe 15 times a minute: in 2 s, out 2 s, gently, not deep; stay still",
    "breath20": "breathe 20 times a minute: in 1.5 s, out 1.5 s, shallow and gentle; "
                "stop and breathe normally if you get dizzy",
    "recover": "sit down and keep still; your pulse is still up",
    "wet": "slide the ring along, WET the skin under it, slide it back",
    "wetcalm": "sit still, breathe slowly; skin under the ring WET",
    "plainwater": "slide the ring along, wet the skin under it with PLAIN TAP water, slide it back; sit still",
    "saltwater": "slide the ring along, wet the skin under it with SALTY water (dissolve salt in water), "
                 "slide it back; sit still",
}


def parse_schedule(text):
    """'calm:3,exercise:1.5' -> [('calm', 180.0), ('exercise', 90.0)]"""
    return [(n.strip(), float(m) * 60) for n, m in (x.split(":") for x in text.split(","))]


async def live(a, address, setup, one_test, summary, loop, pulse_read):
    """GSR tests back to back over one connection: one moisture reading per test (~35 s). The ring
    sends nothing in between, so this is as live as moisture gets. Reconnects if the link drops."""
    plan = parse_schedule(a.schedule) if a.schedule else []
    if plan:
        a.live = sum(sec for _, sec in plan) / 60
    t_start = loop.time()
    end = t_start + a.live * 60 if a.live else float("inf")

    def phase_now():
        el = loop.time() - t_start
        for name, sec in plan:
            if el < sec:
                return name
            el -= sec
        return plan[-1][0] if plan else "live"

    async def announce():
        last = None
        while True:
            ph = phase_now()
            if plan and ph != last:
                last = ph
                nxt = sum(sec for _, sec in plan[:[n for n, _ in plan].index(ph) + 1]) - (loop.time() - t_start)
                until = (__import__("datetime").datetime.now()
                         + __import__("datetime").timedelta(seconds=nxt)).strftime("%H:%M:%S")
                print(f"\n========  {veepoo.ts()[11:19]} - {until}  NOW: {ph.upper()} - "
                      f"{PHASE_SAY.get(ph, ph)}  ========\n")
            await asyncio.sleep(0.5)

    ann = asyncio.create_task(announce())
    print(f"Live moisture: one GSR test after another, {'until Ctrl-C' if not a.live else f'{a.live} min'}."
          "\nWear the ring as usual; the outer electrode is not needed.\n")
    if a.pulse:
        print(f"Before each GSR test: live pulse until {a.pulse} readings (~{13 + a.pulse} s).")
    print(f"{'time':8}  {'#':>4}  {'phase':9}{'pulse':>6}{'emotion':>8}{'sympath':>8}  {'moisture':<14}{'OUR EMOTION':>18}")
    n = 0
    base = {"p": [], "m": [], "bp": None, "bm": None}   # personal calm baseline
    def _med(xs):
        xs = sorted(xs); k = len(xs)
        return None if k == 0 else (xs[k//2] if k % 2 else (xs[k//2-1] + xs[k//2]) / 2)
    try:
        while loop.time() < end:
            try:
                async with BleakClient(address, timeout=20.0) as client:
                    await setup(client)
                    while loop.time() < end and client.is_connected:
                        ph = phase_now()
                        bpm = await pulse_read(a.pulse) if a.pulse else ""
                        status, r = await one_test(ph, bpm)
                        n += 1
                        if status == "ok":
                            m = r["skin_moisture"]
                            summary.append(m)
                            bp = bpm if isinstance(bpm, int) else None
                            if base["bm"] is None:                     # still collecting the calm baseline
                                base["m"].append(m)
                                if bp: base["p"].append(bp)
                                ar = f"(baseline {len(base['m'])}/{a.baseline})"
                                if len(base["m"]) >= a.baseline:
                                    base["bm"] = _med(base["m"]); base["bp"] = _med(base["p"]) if base["p"] else None
                            else:
                                dm = m - base["bm"]
                                dp = (bp - base["bp"]) if (bp and base["bp"]) else None
                                pterm = (dp / 4.0) if dp is not None else 0.0   # +4 bpm  ~ +1
                                mterm = dm / 6.0                                 # +6 %    ~ +1
                                score = max(0, min(10, round(pterm + mterm)))
                                dps = f"{dp:+.0f}bpm" if dp is not None else "  -  "
                                ar = f"dP{dps} dM{dm:+.0f}%  ->{score:2d}/10"
                            print(f"{veepoo.ts()[11:19]}  {n:4d}  {ph:9}{bpm!s:>6}{r['emotion']:8d}{r['sns_activation']:8d}"
                                  f"  {m:3d} %{'#' * (m // 6):<8}{ar:>18}")
                        else:
                            print(f"{veepoo.ts()[11:19]}  {n:4d}  ({status}) - next try in 5 s")
                            await asyncio.sleep(5)
            except (KeyboardInterrupt, asyncio.CancelledError):
                raise
            except Exception as e:
                print(f"{veepoo.ts()[11:19]}  link lost ({e}); reconnecting in 3 s")
                await asyncio.sleep(3)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        ann.cancel()
    if summary:
        print(f"\n{len(summary)} readings: min {min(summary)} %, max {max(summary)} %, "
              f"mean {sum(summary) / len(summary):.0f} %")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="V80 ring: skin-conductance (GSR) test, every frame logged")
    p.add_argument("-n", "--name", default="V80")
    p.add_argument("-a", "--address")
    p.add_argument("-t", "--time", type=int, default=90, help="give up on one test after this many seconds")
    p.add_argument("--series", help="several tests in a row with a prompt before each, e.g. off,dry,wet")
    p.add_argument("--countdown", type=int, default=10, help="seconds to get ready before each test")
    p.add_argument("--live", type=float, metavar="MIN", help="moisture tracking: GSR tests back to back for "
                   "MIN minutes (0 = until Ctrl-C), one reading every ~35 s; replaces --series")
    p.add_argument("--pulse", type=int, metavar="N", help="live mode: before each GSR test read live pulse "
                   "until N readings (1/s after ~13 s settling); the ring cannot do both at once")
    p.add_argument("--schedule", help="live mode with prompted phases, NAME:MINUTES,... e.g. "
                   "calm:3,exercise:1.5,recover:3,wet:1,wetcalm:3 (phases with a prompt: "
                   + " ".join(PHASE_SAY) + "); each reading is labelled with its phase")
    p.add_argument("--baseline", type=int, default=3, metavar="N", help="emotion index: use the first N "
                   "readings as the calm baseline, then score pulse+moisture rise above it (needs --pulse)")
    p.add_argument("-o", "--output", default="v80_gsr_raw.csv", help="every frame")
    p.add_argument("--results", default="v80_gsr.csv", help="one row per test")
    args = p.parse_args()
    if args.schedule and args.live is None:
        args.live = 0                     # a schedule runs in live mode; its length comes from the phases
    asyncio.run(run(args))
