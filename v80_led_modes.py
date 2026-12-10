"""Which engine lights which LED, and which one streams raw PPG?  Runs three modes ~20 s each:
  A  pulse engine only (D0 01)          B  pulse + ECG engine (D0 01 + 93 01 01 01, what v80_eda_live uses)
  C  ECG engine only (93 01 01 01)
each with the raw-data command (0xF3 types 1..8). Watch the LED under the ring and note its colour per mode.
Prints how many raw frames per channel arrived, and a pulse from the raw waveform."""
import asyncio, sys, time, statistics
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakScanner, BleakClient
sys.path.insert(0, r"D:\mt200")
from v80_eda_live import decode, acf_bpm
HOLD = float(sys.argv[1]) if len(sys.argv) > 1 else 20
MODES = [("A", "pulse engine only", [veepoo.frame(veepoo.OP_HR_REALTIME, 1)]),
         ("B", "pulse + ECG engine", [veepoo.frame(veepoo.OP_HR_REALTIME, 1), veepoo.frame(0x93, 1, 1, 1)]),
         ("C", "ECG engine only", [veepoo.frame(0x93, 1, 1, 1)])]
async def main():
    dev = None
    for _ in range(15):
        dev = await BleakScanner.find_device_by_address("C0:0B:FE:A3:6E:14", timeout=12.0)
        if dev: break
        print("ring not found, scanning again...")
    if not dev: return
    cur = {"m": None}; cnt = {}; bufs = {}; d0 = {}
    def on_raw(_h, d):
        b = bytes(d)
        if cur["m"] and len(b) >= 238 and 0x80 <= b[0] <= 0x86:
            sm = decode(b); k = (cur["m"], b[0]); cnt[k] = cnt.get(k, 0) + 1
            bufs.setdefault(k, []).extend(sm)
    def on_main(_h, d):
        b = bytes(d)
        if cur["m"] and b and b[0] == 0xD0 and len(b) > 1 and b[1]: d0.setdefault(cur["m"], []).append(b[1])
    async with BleakClient(dev, timeout=25.0) as c:
        await c.start_notify(veepoo.ECG_NOTIFY, on_raw); await c.start_notify(veepoo.NOTIFY, on_main)
        async def send(b): await c.write_gatt_char(veepoo.WRITE, b, response=False)
        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY)); await asyncio.sleep(1)
        for name, desc, starts in MODES:
            print(f"\n=== MODE {name}: {desc} - LOOK AT THE LED NOW, note its colour ({HOLD:.0f} s) ===")
            cur["m"] = name
            for s in starts: await send(s); await asyncio.sleep(0.3)
            for pt in range(1, 9): await send(veepoo.frame(0xF3, pt, 1)); await asyncio.sleep(0.2)
            t_end = time.time() + HOLD
            while time.time() < t_end:
                await asyncio.sleep(1)
                if int(t_end - time.time()) % 8 == 0:
                    for s in starts: await send(s)
            cur["m"] = None
            for pt in range(1, 9): await send(veepoo.frame(0xF3, pt, 0)); await asyncio.sleep(0.05)
            await send(veepoo.frame(0x93, 1, 2, 0)); await send(veepoo.frame(veepoo.OP_HR_REALTIME, 0))
            n = {ch: v for (m, ch), v in cnt.items() if m == name}
            pulses = {f"0x{ch:02x}": acf_bpm(bufs[(name, ch)][-400:]) for ch in (0x80, 0x81, 0x84) if (name, ch) in bufs}
            print(f"    raw frames per channel: { {f'0x{k:02x}': v for k, v in sorted(n.items())} or 'NONE'}")
            print(f"    pulse from raw: {pulses or '-'}   ring's own pulse (D0): {statistics.median(d0[name]) if d0.get(name) else '-'}")
            print("    (pause 4 s)"); await asyncio.sleep(4)
asyncio.run(main())
