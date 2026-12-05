"""
MT200 (Veepoo / H Band protocol) -> live pulse and ECG to CSV, straight from Windows over BLE.

Protocol from Gadgetbridge's open code (PR #7100, VeepooConstants / VeepooDeviceSupport):
  - service  F0080001-0451-4000-B000-000000000000
  - notify   F0080002-...  (watch -> PC)
  - write    F0080003-...  (PC -> watch)
  - every command is a 20-byte frame padded with zeros, byte[0] = opcode
  - the reply arrives on notify with the same opcode in byte[0]
  - after connecting, send 0xA1 (password 0 + set clock) FIRST, everything else after
  - 0xD0 = start/stop live pulse: d0 01 / d0 00, BPM in byte 1 (verified 2026-11-16)
  - 0x93 = ECG (verified 2026-11-22; protocol notes: github Grumbel/S226, VeePoo_HBand_BLE_Protocol.md §35)

Step 1 (discovery):  python mt200_veepoo_hr.py
    Logs EVERY frame to CSV, split into bytes. Compare with the pulse on the watch screen and
    find the bN column carrying the same number.
Step 2 (normal use): python mt200_veepoo_hr.py --hr-offset 1
    Adds a bpm column and a clean pulse file (czas;bpm).
ECG:                 python mt200_veepoo_hr.py --hr-offset 1 --ecg-csv mt200_ecg.csv
    Finger of the OTHER hand on the watch's electrode for the whole measurement. One test lasts
    ~40 s; the script starts the next one when the watch finishes, until -t runs out.

CSV column names stay as they are (czas = time, wartosc = value): VideoHighlighter Pro's PULSE lane
imports the czas;bpm header.

Before running: turn phone Bluetooth off (the watch accepts one connection).
pip install bleak
"""
import argparse
import asyncio
import csv
import datetime as dt

from bleak import BleakClient, BleakScanner

SVC = "f0080001-0451-4000-b000-000000000000"
NOTIFY = "f0080002-0451-4000-b000-000000000000"
WRITE = "f0080003-0451-4000-b000-000000000000"
# helper channels - logged just in case
EXTRA_NOTIFY = [
    "f0030002-0451-4000-b000-000000000000",  # suspected auto-measurement channel
    "0000ae02-0000-1000-8000-00805f9b34fb",  # vendor handshake channel
]

OP_PWD_CONFIRM = 0xA1
OP_HR_REALTIME = 0xD0
OP_READ_BATTERY = 0xA0
# ECG: 93 01 01 01 start, 93 01 02 00 stop; status every 1 s on F0080002: [3]=1 running, [3]=4 done,
#   [5] = heart rate; samples on F0020002, ~256/s, already filtered by the watch
OP_ECG = 0x93
ECG_NOTIFY = "f0020002-0451-4000-b000-000000000000"
PACKET = 20


def frame(*data: int) -> bytes:
    b = bytes(data)
    return b + bytes(PACKET - len(b))


def pwd_confirm_frame(password: int = 0) -> bytes:
    """0xA1: [A1][pwd lo][pwd hi][0][year BE hi][year BE lo][month][day][hour][min][sec][1=24h]"""
    n = dt.datetime.now()
    return frame(OP_PWD_CONFIRM, password & 0xFF, (password >> 8) & 0xFF, 0x00,
                 (n.year >> 8) & 0xFF, n.year & 0xFF, n.month, n.day,
                 n.hour, n.minute, n.second, 0x01)


def ts():
    return dt.datetime.now().isoformat(timespec="milliseconds")


async def find_address(name_hint: str) -> str:
    print(f"Looking for '{name_hint}' (8 s)...")
    dev = await BleakScanner.find_device_by_filter(
        lambda d, adv: name_hint.lower() in (adv.local_name or d.name or "").lower()
        or SVC in [u.lower() for u in adv.service_uuids],
        timeout=8.0,
    )
    if not dev:
        raise SystemExit("Watch not found. Is phone Bluetooth off? Is the watch awake?")
    print(f"Found: {dev.name} [{dev.address}]")
    return dev.address


async def main(a):
    address = a.address or await find_address(a.name)

    raw_f = open(a.output, "w", newline="", encoding="utf-8")
    raw = csv.writer(raw_f, delimiter=";")
    raw.writerow(["czas", "kanal", "opcode", "hex", "bpm"] + [f"b{i}" for i in range(PACKET)])

    hr_f = hr = None
    if a.hr_offset is not None:
        hr_f = open(a.hr_csv, "w", newline="", encoding="utf-8")
        hr = csv.writer(hr_f, delimiter=";")
        hr.writerow(["czas", "bpm"])

    ecg_f = ecg = None
    st = {"n": 0, "started": False, "done": False}
    if a.ecg_csv:
        ecg_f = open(a.ecg_csv, "w", newline="", encoding="utf-8")
        ecg = csv.writer(ecg_f, delimiter=";")
        ecg.writerow(["czas", "n", "wartosc"])

    def on_ecg(sender, data: bytearray):
        """F0020002: [0x88][79 x (00, hi, lo) = int16 BE][00][progress %][80 80]; a short packet is padded with 0x80."""
        if not data or data[0] != 0x88:
            return
        t = ts()
        if a.ecg_24bit:
            # V80 ring: [0x88][80 x signed 24-bit BE][2-3 trailer bytes, the last one a packet counter];
            # every 7th packet is short, padded with 0x80 0x80 0x80 (507 samples/s in all)
            for i in range(1, 1 + 80 * 3, 3):
                g = bytes(data[i:i + 3])
                if len(g) < 3 or g == b"\x80\x80\x80":
                    break
                v = int.from_bytes(g, "big", signed=True)
                st["started"] = st["started"] or v != 0
                if st["started"]:
                    ecg.writerow([t, st["n"], v])
                    st["n"] += 1
            ecg_f.flush()
            return
        for i in range(1, min(len(data), 238) - 2, 3):
            if data[i] == 0x80:
                break
            v = int.from_bytes(data[i + 1:i + 3], "big", signed=True)
            st["started"] = st["started"] or v != 0   # the first seconds are zeros until the signal settles
            if st["started"]:
                ecg.writerow([t, st["n"], v])
                st["n"] += 1
        ecg_f.flush()

    def on_data(sender, data: bytearray):
        ch = getattr(sender, "uuid", str(sender))[4:8]
        op = data[0] if data else -1
        bpm = ""
        if op == OP_ECG and len(data) > 5 and data[1] == 1:
            if data[3] == 4:
                st["done"] = True                     # the watch finished its measurement (100 %)
            elif data[3] == 1 and hr is not None and 30 <= data[5] <= 220:
                bpm = data[5]                         # heart rate the watch computes from the ECG (byte 5)
                hr.writerow([ts(), bpm]); hr_f.flush()
        elif hr is not None and op == OP_HR_REALTIME and len(data) > a.hr_offset:
            v = data[a.hr_offset]
            if 30 <= v <= 220:
                bpm = v
                hr.writerow([ts(), v])
                hr_f.flush()
        tag = f"  -> PULSE {bpm}" if bpm != "" else ""
        print(f"[{ts()}] {ch} op={op:02X} {data.hex(' ')}{tag}")
        raw.writerow([ts(), ch, f"{op:02X}", data.hex(), bpm] + list(data))
        raw_f.flush()

    async def send(b: bytes, label: str):
        print(f">>> {label}: {b.hex(' ')}")
        await client.write_gatt_char(WRITE, b, response=a.with_response)

    print(f"Connecting to {address}...")
    async with BleakClient(address, timeout=20.0) as client:
        print("Connected.")
        await client.start_notify(NOTIFY, on_data)
        for u in EXTRA_NOTIFY:
            try:
                await client.start_notify(u, on_data)
            except Exception:
                pass

        await send(pwd_confirm_frame(a.password), "0xA1 password + clock")
        await asyncio.sleep(1.5)
        await send(frame(OP_READ_BATTERY), "0xA0 battery (link test)")
        await asyncio.sleep(1.0)

        if ecg is not None:
            await client.start_notify(ECG_NOTIFY, on_ecg)
            start, stop = frame(OP_ECG, 1, 1, 1), frame(OP_ECG, 1, 2, 0)
            mode = "0x93 ECG"
            print("\nECG: finger of the other hand on the MT200's electrode for the whole measurement.")
            await send(start, "0x93 ECG start")
        else:
            start = frame(*bytes.fromhex(a.hr_start))
            stop = frame(*bytes.fromhex(a.hr_stop))
            mode = "0xD0 live pulse"
            await send(start, "0xD0 live pulse start")

        print(f"\nListening {a.time} s. Log: {a.output}"
              + (f", pulse: {a.hr_csv}" if hr else "") + "  (Ctrl+C ends)\n")
        try:
            elapsed = 0
            while elapsed < a.time:
                await asyncio.sleep(1)
                elapsed += 1
                # some firmware needs the start repeated - optional
                if a.repeat and elapsed % a.repeat == 0:
                    await send(start, f"{mode} restart")
                if st["done"] and elapsed < a.time - 5:
                    st["done"] = False                # one ECG test lasts ~40 s - start the next one
                    await send(start, "0x93 next ECG measurement")
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            try:
                await send(stop, f"{mode} stop")
                await asyncio.sleep(0.5)
            except Exception:
                pass

    raw_f.close()
    for f in (hr_f, ecg_f):
        if f:
            f.close()
    if ecg is not None:
        print(f"ECG: {st['n']} samples -> {a.ecg_csv}")
    print("Done.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="MT200 / Veepoo: live pulse and ECG to CSV")
    p.add_argument("-n", "--name", default="MT200")
    p.add_argument("-a", "--address", help="watch address, e.g. AA:BB:CC:DD:EE:FF (skips the scan)")
    p.add_argument("-t", "--time", type=int, default=300, help="recording length [s]")
    p.add_argument("-o", "--output", default="mt200_raw.csv", help="log of every frame")
    p.add_argument("--hr-csv", default="mt200_pulse.csv", help="clean czas;bpm file")
    p.add_argument("--hr-offset", type=int, help="which byte of the 0xD0 frame is BPM (1 on the MT200)")
    p.add_argument("--hr-start", default="d001", help="hex of the start command (d0 01)")
    p.add_argument("--hr-stop", default="d000", help="hex of the stop command (d0 00)")
    p.add_argument("--repeat", type=int, default=0, help="repeat the start every N s (0 = never)")
    p.add_argument("--ecg-csv", help="ECG mode: save the waveform (czas;n;wartosc); --hr-csv gets the heart rate from the ECG")
    p.add_argument("--ecg-24bit", action="store_true", help="V80 ring: ECG samples are signed 24-bit (the MT200 sends 16-bit)")
    p.add_argument("--password", type=int, default=0)
    p.add_argument("--with-response", action="store_true", help="write with response")
    asyncio.run(main(p.parse_args()))
