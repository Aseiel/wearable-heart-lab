"""Hold single 0xF3 raw types for longer (default 15 s each) and log every frame on every channel.
Usage: python v80_f3_hold.py [types like 13,21,23,20] [seconds] [csv]   (types <= 0x23 only)"""
import asyncio, csv, sys, time
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakScanner, BleakClient
TYPES = [int(x, 16) for x in (sys.argv[1] if len(sys.argv) > 1 else "13,21,23,20").split(",")]
assert all(t <= 0x23 for t in TYPES)
HOLD = float(sys.argv[2]) if len(sys.argv) > 2 else 15
OUT = sys.argv[3] if len(sys.argv) > 3 else r"D:\mt200\v80_f3_hold.csv"
async def main():
    dev = await BleakScanner.find_device_by_address("C0:0B:FE:A3:6E:14", timeout=20.0)
    if not dev: print("ring not found"); return
    f = open(OUT, "w", newline=""); w = csv.writer(f, delimiter=";"); w.writerow(["t", "step", "chan", "len", "hex"])
    t0 = time.time(); step = ["idle"]; seen = {}
    def mk(label):
        def h(_s, d):
            b = bytes(d); w.writerow([f"{time.time()-t0:.2f}", step[0], label, len(b), b.hex()]); f.flush()
            k = (step[0], label, b[0], len(b)); seen[k] = seen.get(k, 0) + 1
            if seen[k] <= 2 and b[0] not in (0xF3,): print(f"  {time.time()-t0:6.1f}s [{step[0]}] {label} 0x{b[0]:02x} len={len(b)} {b[:16].hex()}")
        return h
    async with BleakClient(dev, timeout=25.0) as c:
        await c.start_notify(veepoo.NOTIFY, mk("main")); await c.start_notify(veepoo.ECG_NOTIFY, mk("ecg"))
        async def send(b): await c.write_gatt_char(veepoo.WRITE, b, response=False)
        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY)); await asyncio.sleep(3)
        for t in TYPES:
            step[0] = f"F3_{t:02x}"; print(f"--- type 0x{t:02x} on for {HOLD:.0f} s")
            await send(veepoo.frame(0xF3, t, 1)); await asyncio.sleep(HOLD)
            await send(veepoo.frame(0xF3, t, 0)); await asyncio.sleep(2)
    f.close()
    print("\n=== frames per step ===")
    for k, n in sorted(seen.items()): print(f"  {k[0]:8} {k[1]:5} 0x{k[2]:02x} len={k[3]:3}: {n}")
asyncio.run(main())
