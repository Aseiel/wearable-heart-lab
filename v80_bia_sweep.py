"""V80 bioimpedance sweep. The ring computes body composition from the electrode impedance PLUS the
stored profile; the raw impedance never crosses BLE, but an output that depends on it (body water) is a
disguised impedance reading. This holds the impedance ~constant (same session/finger) and rewrites the
profile (0xA3) before each body-composition test (93 04 01), so only the profile changes. Fitting an
output against height^2 exposes the resistance-index term a*(Height^2 / Z); later, a fixed-profile test
wet vs dry inverts to a RELATIVE impedance.

Profile write (SDK operate.vp_bz, confirmed against a live app capture):
  A3 [height cm][weight kg][age yr][sex 0/1][stepgoal hi lo][sleepgoal hi lo] 00...
Body-comp reply: [93][04][01][state][progress][contact]; state 0=progress,1=result,2=failed.
Result = 3 packets (seq 1..3); each byte6.. joined -> A0 [hdr] then 14 values x2 LE /10.

Weak link: the tool scans-then-connects and reconnects automatically. Keep the ring right next to the PC.
usage: python v80_bia_sweep.py [-a ADDR] [--heights 150,180,210] [--weight 75 --age 30 --sex 1] [-o out.csv]
"""
import argparse
import asyncio
import contextlib
import sys

sys.path.insert(0, r"D:\mt200")
import veepoo  # noqa: E402
from bleak import BleakClient, BleakScanner  # noqa: E402

NAMES = ["bmi", "fat_pct", "fat_mass", "fat_free_mass", "muscle_pct", "muscle_mass",
         "subcut_fat_pct", "water_kg", "water_pct", "skeletal_muscle_pct", "bone_mass",
         "protein_pct", "protein_mass", "bmr"]
ADDR = "C0:0B:FE:A3:6E:14"


def profile_frame(height, weight, age, sex, steps=8000, sleep=480):
    return veepoo.frame(0xA3, height & 0xFF, weight & 0xFF, age & 0xFF, sex & 0xFF,
                        (steps >> 8) & 0xFF, steps & 0xFF, (sleep >> 8) & 0xFF, sleep & 0xFF)


def parse_result(packets):
    blob = b"".join(packets[s] for s in sorted(packets))
    if len(blob) < 30 or blob[0] != 0xA0:
        return None
    out = {"header": blob[1]}
    for i, n in enumerate(NAMES):
        k = 2 + 2 * i
        out[n] = int.from_bytes(blob[k:k + 2], "little") / 10
    return out


async def connect(address):
    """Scan then connect to the found device; verify services. Retry until success."""
    for attempt in range(60):
        dev = None
        try:
            dev = await BleakScanner.find_device_by_address(address, timeout=10.0)
            if dev is None:
                raise RuntimeError("not advertising")
            client = BleakClient(dev, timeout=15.0)
            await client.connect()
            if client.services.get_characteristic(veepoo.WRITE) is None:
                raise RuntimeError("services not ready")
            await client.write_gatt_char(veepoo.WRITE, veepoo.pwd_confirm_frame(0), response=False)
            print(f"   connected (attempt {attempt + 1})                                        ")
            return client
        except Exception as e:
            print(f"   connecting... attempt {attempt + 1} ({type(e).__name__}); keep the ring "
                  f"awake and next to the PC ", end="\r")
            await asyncio.sleep(0.6)
    return None


async def one_test(client, loop, timeout=70):
    st = {"packets": {}, "progress": 0, "done": None}

    def on_notify(_sender, data: bytearray):
        if len(data) < 4 or data[0] != 0x93 or data[1] != 0x04:
            return
        state = data[3]
        if state == 0x00:
            st["progress"] = data[4] if len(data) > 4 else st["progress"]
        elif state == 0x01:
            st["packets"][data[4]] = bytes(data[6:])
            if len(st["packets"]) >= 3:
                st["done"] = "ok"
        elif state == 0x02:
            st["done"] = "failed"

    try:
        await client.start_notify(veepoo.NOTIFY, on_notify)
        await client.write_gatt_char(veepoo.WRITE, veepoo.frame(0x93, 0x04, 0x01), response=False)
        t0 = loop.time()
        last = -1
        while st["done"] is None and loop.time() - t0 < timeout:
            if not client.is_connected:
                return "disconnected"
            if st["progress"] != last:
                print(f"      ...{st['progress']:3d}%", end="\r")
                last = st["progress"]
            await asyncio.sleep(0.3)
    except Exception as e:
        return "disconnected" if "disconnect" in str(e).lower() else None
    finally:
        with contextlib.suppress(Exception):
            await client.stop_notify(veepoo.NOTIFY)
        with contextlib.suppress(Exception):
            await client.write_gatt_char(veepoo.WRITE, veepoo.frame(0x93, 0x04, 0x02), response=False)
    return parse_result(st["packets"]) if st["done"] == "ok" else None


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-a", "--address", default=ADDR)
    ap.add_argument("--heights", default="150,180,210")
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--age", type=int, default=30)
    ap.add_argument("--sex", type=int, default=1)
    ap.add_argument("-o", "--output", default="v80_bia_sweep.csv")
    args = ap.parse_args()
    heights = [int(h) for h in args.heights.split(",")]
    loop = asyncio.get_running_loop()

    import csv
    f = open(args.output, "w", newline="", encoding="utf-8")
    w = csv.writer(f, delimiter=";")
    w.writerow(["height", "weight", "age", "sex"] + NAMES)
    rows = []

    print("Put the ring on, finger of the OTHER hand on the outer electrode, ring right next to the PC.")
    client = await connect(args.address)
    if client is None:
        print("could not connect"); return
    try:
        for h in heights:
            got = None
            for attempt in range(4):
                if not client.is_connected:
                    print("   link dropped, reconnecting (keep holding contact)...")
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                    client = await connect(args.address)
                    if client is None:
                        break
                await client.write_gatt_char(veepoo.WRITE,
                                             profile_frame(h, args.weight, args.age, args.sex),
                                             response=False)
                await asyncio.sleep(1.0)
                print(f">>> height {h}cm  (try {attempt + 1})                                   ")
                got = await one_test(client, loop)
                if isinstance(got, dict):
                    break
                if got == "disconnected":
                    print("   lost connection during the test, will reconnect")
                    continue
                print("   contact/measurement failed, retrying - keep holding")
                await asyncio.sleep(0.8)
            if not isinstance(got, dict):
                print(f"   {h}cm: gave up after retries"); continue
            w.writerow([h, args.weight, args.age, args.sex] + [got[n] for n in NAMES]); f.flush()
            rows.append((h, got))
            print(f"   {h}cm -> water {got['water_kg']:.1f}kg ({got['water_pct']:.1f}%)  "
                  f"FFM {got['fat_free_mass']:.1f}kg  fat {got['fat_pct']:.1f}%  BMR {got['bmr']:.0f}")
    finally:
        with contextlib.suppress(Exception):
            await client.disconnect()
        f.close()

    if len(rows) >= 2:
        import numpy as np
        H2 = np.array([h * h for h, _ in rows], float)
        print("\n=== dependence on height^2 (the impedance term lives here) ===")
        for key in ("water_kg", "fat_free_mass", "muscle_mass", "protein_mass", "fat_mass"):
            y = np.array([r[key] for _, r in rows], float)
            if np.ptp(H2) == 0:
                continue
            m, c = np.polyfit(H2, y, 1)
            pred = m * H2 + c
            ss = 1 - np.sum((y - pred) ** 2) / max(np.sum((y - y.mean()) ** 2), 1e-9)
            print(f"  {key:16} = {m:+.6e}*H^2 + {c:7.2f}   R^2={ss:.3f}  (range {y.min():.1f}..{y.max():.1f})")
        print("\nClean high-R^2 on water_kg/FFM => that output is a*(H^2/Z); slope = a/Z this session.")
    print(f"\nsaved {args.output}  ({len(rows)} tests)")


if __name__ == "__main__":
    asyncio.run(main())
