"""Hunt for a raw moisture/impedance stream on the V80 ring.

Runs the ring's own GSR test (93 0A 01, the one that produces "moisture %") and, while it runs,
switches on each 0xF3 raw-data type that stayed silent when idle (0x09-0x1F, 0x21, 0x23), then all
of them together. Logs every frame on every notify channel and reports anything that is not the
normal GSR progress/result traffic. Never sends types above 0x23 (factory/calibration code).
"""
import asyncio, csv, sys, time
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakScanner, BleakClient

ADDR = sys.argv[1] if len(sys.argv) > 1 else "C0:0B:FE:A3:6E:14"
OUT = sys.argv[2] if len(sys.argv) > 2 else r"D:\mt200\v80_moisture_hunt.csv"
SILENT = [int(x, 16) for x in sys.argv[3].split(",")] if len(sys.argv) > 3 else list(range(0x13, 0x20)) + [0x21, 0x23]
# 0x12 starts the PPG engine and blocks the GSR test; 0x09-0x11 were tested during GSR: nothing new
CHANS = {veepoo.NOTIFY: "main", veepoo.ECG_NOTIFY: "ecg"}
for u in veepoo.EXTRA_NOTIFY: CHANS[u] = "extra-" + u[:8]
NORMAL = {("main", 0x93), ("main", 0xF3), ("main", 0xA0), ("main", 0xA1), ("main", 0xA6),
          ("main", 0xA7), ("main", 0xB8), ("main", 0x80)}

async def main():
    dev = None
    for i in range(30):
        dev = await BleakScanner.find_device_by_address(ADDR, timeout=12.0)
        if dev: break
        print(f"scan {i+1}: ring not found")
    if not dev: return
    f = open(OUT, "w", newline=""); w = csv.writer(f, delimiter=";")
    w.writerow(["t", "step", "chan", "len", "hex"])
    t0 = time.time(); step = ["idle"]; seen = {}; gsr = {"state": None, "results": [], "last": 0.0}
    def mk(label):
        def h(_s, data):
            b = bytes(data); dt = time.time() - t0
            w.writerow([f"{dt:.2f}", step[0], label, len(b), b.hex()]); f.flush()
            key = (step[0], label, b[0], len(b)); seen[key] = seen.get(key, 0) + 1
            if label == "main" and b[0] == 0x93 and len(b) > 4 and b[1] == 0x0A:
                gsr["last"] = dt
                if b[4] >= 100:                      # test finished: progress byte reached 100 %
                    gsr["state"] = 1; gsr["results"].append((dt, b.hex())); print(f"  {dt:6.1f}s GSR done {b.hex()}")
            elif (label, b[0]) not in NORMAL and seen[key] <= 2:
                print(f"  !! {dt:6.1f}s [{step[0]}] {label} 0x{b[0]:02x} len={len(b)} {b[:16].hex()}")
        return h
    async with BleakClient(dev, timeout=25.0) as c:
        for u, label in CHANS.items():
            try: await c.start_notify(u, mk(label))
            except Exception as e: print("no notify on", label, e)
        async def send(b): await c.write_gatt_char(veepoo.WRITE, b, response=False)
        async def gsr_start(): await send(veepoo.frame(0x93, 0x0A, 0x01))
        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY)); await asyncio.sleep(0.5)
        print("idle 6 s ..."); await asyncio.sleep(6)
        step[0] = "gsr"; await gsr_start(); print("GSR test started - keep the ring hand still, finger dry")
        await asyncio.sleep(6)
        for t in SILENT:
            step[0] = f"gsr+F3_{t:02x}"
            if gsr["state"] in (1, 2) or time.time() - t0 - gsr["last"] > 4:
                await gsr_start(); gsr["state"] = None; gsr["last"] = time.time() - t0; await asyncio.sleep(1.0)
            await send(veepoo.frame(0xF3, t, 1)); await asyncio.sleep(2.5)
            await send(veepoo.frame(0xF3, t, 0)); await asyncio.sleep(0.4)
        step[0] = "gsr+ALL"; await gsr_start(); print("all silent types on together, 35 s ...")
        for t in SILENT: await send(veepoo.frame(0xF3, t, 1)); await asyncio.sleep(0.1)
        for _ in range(35):
            await asyncio.sleep(1)
            if gsr["state"] in (1, 2) or time.time() - t0 - gsr["last"] > 4:
                await gsr_start(); gsr["state"] = None; gsr["last"] = time.time() - t0
        for t in SILENT: await send(veepoo.frame(0xF3, t, 0)); await asyncio.sleep(0.05)
        await send(veepoo.frame(0x93, 0x0A, 0x00))
    f.close()
    print("\n=== frames per step (step, channel, first byte, length): count ===")
    for k, n in sorted(seen.items()):
        flag = "" if (k[1], k[2]) in NORMAL else "   <-- NEW"
        print(f"  {k[0]:12} {k[1]:16} 0x{k[2]:02x} len={k[3]:3}: {n}{flag}")
    print(f"GSR results: {len(gsr['results'])}; log -> {OUT}")

asyncio.run(main())
