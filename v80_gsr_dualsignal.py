"""Probe: during the ring's GSR test, also run the ECG engine + F3 raw types and capture EVERY frame on
ECG_NOTIFY. Goal: find a second tagged channel (a lead_type2 the firmware's two-signal sender can emit)
that would be raw GSR / skin impedance, rather than just the 0x88 ECG and 0x80-0x86 PPG we already know.

Read-only commands only: A1 password+clock, A0 battery, 93 ECG start/stop, 93 0A GSR start, F3 1..8.
"""
import asyncio, sys, time, csv
from collections import Counter
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakClient, BleakScanner

ADDR = sys.argv[1] if len(sys.argv) > 1 else "C0:0B:FE:A3:6E:14"
OUT  = sys.argv[2] if len(sys.argv) > 2 else r"D:\mt200\v80_gsr_dualsignal.csv"

async def main():
    dev = await BleakScanner.find_device_by_address(ADDR, timeout=20.0)
    if not dev:
        print("ring not found"); return
    async with BleakClient(dev) as c:
        rows = []; chan = Counter(); gsr = []
        def on_ecg(_, data: bytearray):
            b = bytes(data)
            rows.append((time.time(), "ecg", b.hex()))
            chan[b[0]] += 1
        def on_main(_, data: bytearray):
            b = bytes(data)
            rows.append((time.time(), "main", b.hex()))
            if b[0] == 0x93 and len(b) > 6 and b[1] == 0x0A:
                gsr.append(b)
        await c.start_notify(veepoo.ECG_NOTIFY, on_ecg)
        await c.start_notify(veepoo.NOTIFY, on_main)
        async def w(*d, label=""):
            await c.write_gatt_char(veepoo.WRITE, veepoo.frame(*d), response=False)
            if label: print(">>", label)
            await asyncio.sleep(0.25)
        await w(*veepoo.pwd_confirm_frame(), label="A1 password+clock")
        await w(veepoo.OP_READ_BATTERY, label="A0 battery")
        await w(veepoo.OP_ECG, 1, 1, 1, label="93 ECG engine start")
        await asyncio.sleep(0.5)
        for t in range(1, 9):
            await w(0xF3, t, 1)
        print(">> F3 raw types 1..8 on")
        await w(0x93, 0x0A, 1, label="93 0A GSR start")
        print("hold the ring on your finger, still, ~40 s...")
        t0 = time.time(); last = 0
        while time.time() - t0 < 42:
            await asyncio.sleep(1.0)
            # keepalive engines
            if time.time() - last > 8:
                for t in range(1, 9): await c.write_gatt_char(veepoo.WRITE, veepoo.frame(0xF3, t, 1), response=False)
                await c.write_gatt_char(veepoo.WRITE, veepoo.frame(veepoo.OP_ECG, 1, 1, 1), response=False)
                last = time.time()
        # stop
        for t in range(1, 9): await c.write_gatt_char(veepoo.WRITE, veepoo.frame(0xF3, t, 0), response=False)
        await w(veepoo.OP_ECG, 1, 2, 0, label="93 ECG stop")
        with open(OUT, "w", newline="") as f:
            wr = csv.writer(f, delimiter=";"); wr.writerow(["t", "channel", "hex"])
            for r in rows: wr.writerow(r)
        print(f"\nframes: {len(rows)}  -> {OUT}")
        print("ECG_NOTIFY first-byte (channel/lead tag) counts:")
        for k, n in sorted(chan.items()): print(f"  0x{k:02x}: {n}")
        if gsr:
            g = gsr[-1]
            print(f"GSR last frame: emotion={g[5]} moisture={g[6]}% sns={g[8]} (n={len(gsr)})")

asyncio.run(main())
