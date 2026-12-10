"""Does the AFE4950 stream RAW impedance on a channel the official app never subscribes to?
The app enables only the main notify (0x0016). The ring's raw-waveform path is the ECG characteristic
(f0020002). This subscribes to the MAIN notify + both EXTRA channels + the ECG channel, then runs a
normal body-composition test (93 04 01) and logs EVERY frame on EVERY channel. If raw impedance/waveform
exists, it should appear on the ECG or extra channels during the ~30 s measurement.
Read-only and safe: only subscribes to existing characteristics and sends the same 93 04 01 the app sends.
usage: python v80_bmi_rawprobe.py [ADDR] [out.csv]
"""
import asyncio, contextlib, sys, time
sys.path.insert(0, r"D:\mt200")
import veepoo
from bleak import BleakClient, BleakScanner

ADDR = sys.argv[1] if len(sys.argv) > 1 else "C0:0B:FE:A3:6E:14"
OUT  = sys.argv[2] if len(sys.argv) > 2 else r"D:\mt200\v80_bmi_rawprobe.csv"
MODE = (sys.argv[3] if len(sys.argv) > 3 else "bmi").lower()   # bmi (93 04 01) or gsr (93 0a 01)
SUB  = 0x0A if MODE == "gsr" else 0x04

# label every characteristic we listen on
CHANS = {
    veepoo.NOTIFY:      "MAIN(0016)",
    veepoo.ECG_NOTIFY:  "ECG(f0020002)",
}
for u in veepoo.EXTRA_NOTIFY:
    CHANS[u] = f"EXTRA({u[:8]})"

t0 = time.time()
rows = []          # (t, chan, hexbytes)
counts = {}        # chan -> frame count
ecg_like = []      # frames on non-main channels

def mk_handler(uuid):
    label = CHANS[uuid]
    def h(_s, data: bytearray):
        dt = time.time() - t0
        hx = data.hex()
        rows.append((dt, label, hx))
        counts[label] = counts.get(label, 0) + 1
        if not label.startswith("MAIN"):
            ecg_like.append((dt, label, hx))
            print(f"  !! {dt:6.2f}s  {label:16} {hx[:60]}  <-- NON-MAIN DATA")
        elif len(data) > 5 and data[0] == 0x93 and data[1] == SUB:
            state = data[3]
            tag = {0: f"progress {data[4]}%", 1: "RESULT", 2: "FAILED"}.get(state, f"state{state}")
            print(f"     {dt:6.2f}s  body-comp {tag}  (contact byte={data[5]})          ", end="\r")
    return h

async def connect(address):
    for attempt in range(60):
        try:
            dev = await BleakScanner.find_device_by_address(address, timeout=10.0)
            if dev is None:
                raise RuntimeError("not advertising")
            client = BleakClient(dev, timeout=15.0)
            await client.connect()
            if client.services.get_characteristic(veepoo.WRITE) is None:
                raise RuntimeError("services not ready")
            await client.write_gatt_char(veepoo.WRITE, veepoo.pwd_confirm_frame(0), response=False)
            print(f"   connected (attempt {attempt+1})                                   ")
            return client
        except Exception as e:
            print(f"   connecting... attempt {attempt+1} ({type(e).__name__})      ", end="\r")
            await asyncio.sleep(0.6)
    return None

async def main():
    print("Put the ring on, finger of the OTHER hand on the outer electrode, ring next to the PC.")
    client = await connect(ADDR)
    if client is None:
        print("could not connect"); return
    try:
        # subscribe to EVERY channel we can
        subscribed = []
        for uuid, label in CHANS.items():
            if client.services.get_characteristic(uuid) is not None:
                with contextlib.suppress(Exception):
                    await client.start_notify(uuid, mk_handler(uuid))
                    subscribed.append(label)
        print("subscribed:", ", ".join(subscribed))
        if "ECG(f0020002)" not in subscribed:
            print("   (note: ECG characteristic not present/subscribable)")

        # give the user time to press the outer electrode firmly BEFORE firing
        for i in range(6, 0, -1):
            print(f">>> get FIRM contact on the outer electrode... firing in {i} s   ", end="\r")
            await asyncio.sleep(1)
        await client.write_gatt_char(veepoo.WRITE, veepoo.frame(0x93, SUB, 0x01), response=False)
        print(f"\n>>> sent 93 {SUB:02x} 01 ({MODE} start); KEEP HOLDING; logging all channels 50 s ...")
        await asyncio.sleep(50)
    finally:
        with contextlib.suppress(Exception):
            for uuid in CHANS:
                with contextlib.suppress(Exception):
                    await client.stop_notify(uuid)
        with contextlib.suppress(Exception):
            await client.disconnect()

    with open(OUT, "w", encoding="utf-8") as f:
        f.write("t;channel;hex\n")
        for dt, lab, hx in rows:
            f.write(f"{dt:.3f};{lab};{hx}\n")
    print("\n=== frames per channel ===")
    for lab, n in counts.items():
        print(f"   {lab:16} {n}")
    print(f"\nnon-MAIN frames (raw-impedance candidates): {len(ecg_like)}")
    print(f"saved {OUT}  ({len(rows)} frames)")

asyncio.run(main())
