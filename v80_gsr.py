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
                  "cortisol"])
    loop = asyncio.get_running_loop()
    seen = Counter()
    st = {"t0": loop.time(), "label": "setup", "done": False, "result": None, "status": None}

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
                print(f"[{t:6.1f}] GSR {progress:3d} %   {data.hex(' ')}")
                if progress == 100 and len(data) > 11:
                    st["result"] = dict(emotion=data[5], skin_moisture=data[6], depression_risk=data[7],
                                        sns_activation=data[8], cortisol=data[9] | data[10] << 8)
                    st["status"], st["done"] = "ok", True
        elif ch != veepoo.ECG_NOTIFY:
            print(f"[{t:6.1f}] {ch[4:8]} {data.hex(' ')}")

    async def send(b: bytes, label: str):
        print(f">>> {label}: {b.hex(' ')}")
        await client.write_gatt_char(veepoo.WRITE, b, response=False)

    async def one_test(label):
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
                await asyncio.sleep(2.0)          # catch anything the ring sends after the result
        r = st["result"] or {}
        res.writerow([veepoo.ts(), label, st["status"]] + [r.get(k, "") for k in
                     ("emotion", "skin_moisture", "sns_activation", "depression_risk", "cortisol")]); rf.flush()
        return st["status"], r

    summary = []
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


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="V80 ring: skin-conductance (GSR) test, every frame logged")
    p.add_argument("-n", "--name", default="V80")
    p.add_argument("-a", "--address")
    p.add_argument("-t", "--time", type=int, default=90, help="give up on one test after this many seconds")
    p.add_argument("--series", help="several tests in a row with a prompt before each, e.g. off,dry,wet")
    p.add_argument("--countdown", type=int, default=10, help="seconds to get ready before each test")
    p.add_argument("-o", "--output", default="v80_gsr_raw.csv", help="every frame")
    p.add_argument("--results", default="v80_gsr.csv", help="one row per test")
    asyncio.run(run(p.parse_args()))
