"""
Veepoo / H Band protocol over BLE: the part the MT200 watch and the V80 ring share.
Not run directly: mt200_veepoo_hr.py and v80_veepoo_hr.py build on it.

Protocol from Gadgetbridge's open code (PR #7100, VeepooConstants / VeepooDeviceSupport):
  - service  F0080001-0451-4000-B000-000000000000
  - notify   F0080002-...  (device -> PC)
  - write    F0080003-...  (PC -> device)
  - every command is a 20-byte frame padded with zeros, byte[0] = opcode
  - the reply arrives on notify with the same opcode in byte[0]
  - after connecting, send 0xA1 (password 0 + set clock) FIRST, everything else after
  - 0xD0 = start/stop live pulse: d0 01 / d0 00, BPM in byte 1 (verified on the MT200 2026-11-16)
  - 0x93 = ECG (verified 2026-11-22; protocol notes: github Grumbel/S226, VeePoo_HBand_BLE_Protocol.md §35)
    93 01 01 01 start, 93 01 02 00 stop; status every 1 s on F0080002: [3]=1 running, [3]=4 done,
    [5] = heart rate; samples on F0020002. How a sample is packed differs per device, so each
    device script passes its own decoder.
  - Other tests under 0x93 (read from Veepoo's Android SDK vpprotocol-2.3.99.15, 2026-12-10):
    93 0A 01/02 skin-conductance "GSR" (see v80_gsr.py), 93 04 01/02 body composition (reply
    [93][04][1][state 0 measuring, 1 result, 2 failed, 3 busy, 4 low power][progress][contact 0 = on,
    1 = off]; the result is 14 finished values, BMI to BMR, computed on the device). Neither sends
    raw impedance or samples: the devices compute everything themselves.
  - Never send the SDK's "F2 debug" commands: all four erase data and/or settings, or power off.

Output CSVs are ";"-separated with ISO local times:
    raw log   time;channel;opcode;hex;bpm;b0..b19     every frame from the device, split into bytes
    pulse     time;bpm
    ecg       time;n;value                            n = running sample index, time = frame arrival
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
ECG_NOTIFY = "f0020002-0451-4000-b000-000000000000"

OP_PWD_CONFIRM = 0xA1
OP_READ_BATTERY = 0xA0
OP_HR_REALTIME = 0xD0
OP_ECG = 0x93
ECG_PACKET_HEADER = 0x88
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
    """name_hint: one or more comma-separated name fragments. A device that advertises the Veepoo
    service matches too, but not every one does (the V80 advertises only FEE7)."""
    hints = [h.strip().lower() for h in name_hint.split(",") if h.strip()]
    print(f"Looking for {' or '.join(hints)} (8 s)...")
    seen = {}

    def match(d, adv):
        name = adv.local_name or d.name or ""
        if name:
            seen[d.address] = (name, adv.rssi)
        return any(h in name.lower() for h in hints) or SVC in [u.lower() for u in adv.service_uuids]

    dev = await BleakScanner.find_device_by_filter(match, timeout=8.0)
    if not dev:
        names = ", ".join(f"{n} [{a}] {r} dBm" for a, (n, r) in seen.items()) or "nothing with a name"
        raise SystemExit(f"Device not found (saw: {names}).\n"
                         "If it is listed under another name, pass -n NAME or -a ADDRESS. If it is not listed,\n"
                         "it is probably connected to the phone: turn phone Bluetooth off, wake the device.")
    print(f"Found: {dev.name} [{dev.address}]")
    return dev.address


def build_parser(device: str, name: str, prefix: str, description: str) -> argparse.ArgumentParser:
    """Options every Veepoo device script takes; the defaults name the device's own files."""
    p = argparse.ArgumentParser(description=description)
    p.add_argument("-n", "--name", default=name, help="device name fragment(s) to scan for, comma-separated")
    p.add_argument("-a", "--address", help="device address, e.g. AA:BB:CC:DD:EE:FF (skips the scan)")
    p.add_argument("-t", "--time", type=int, default=300, help="recording length [s]")
    p.add_argument("-o", "--output", default=f"{prefix}_raw.csv", help="log of every frame")
    p.add_argument("--hr-csv", default=f"{prefix}_pulse.csv", help="clean time;bpm file")
    p.add_argument("--hr-offset", type=int, help="which byte of the 0xD0 frame is BPM (1 on the MT200)")
    p.add_argument("--hr-start", default="d001", help="hex of the start command (d0 01)")
    p.add_argument("--hr-stop", default="d000", help="hex of the stop command (d0 00)")
    p.add_argument("--repeat", type=int, default=0, help="repeat the start every N s (0 = never)")
    p.add_argument("--ecg-csv", help="ECG mode: save the waveform (time;n;value); --hr-csv gets the "
                                     f"heart rate the {device} computes from the ECG")
    p.add_argument("--password", type=int, default=0)
    p.add_argument("--with-response", action="store_true", help="write with response")
    return p


async def run(a, device: str, decode_ecg, ecg_hint: str):
    """Connect, log every frame, and run live pulse (0xD0) or ECG (0x93) for a.time seconds.
    decode_ecg(packet) -> list of sample values from one F0020002 packet (header byte already checked)."""
    address = a.address or await find_address(a.name)

    raw_f = open(a.output, "w", newline="", encoding="utf-8")
    raw = csv.writer(raw_f, delimiter=";")
    raw.writerow(["time", "channel", "opcode", "hex", "bpm"] + [f"b{i}" for i in range(PACKET)])

    hr_f = hr = None
    if a.hr_offset is not None:
        hr_f = open(a.hr_csv, "w", newline="", encoding="utf-8")
        hr = csv.writer(hr_f, delimiter=";")
        hr.writerow(["time", "bpm"])

    ecg_f = ecg = None
    st = {"n": 0, "started": False, "done": False}
    if a.ecg_csv:
        ecg_f = open(a.ecg_csv, "w", newline="", encoding="utf-8")
        ecg = csv.writer(ecg_f, delimiter=";")
        ecg.writerow(["time", "n", "value"])

    def on_ecg(sender, data: bytearray):
        if not data or data[0] != ECG_PACKET_HEADER:
            return
        t = ts()
        for v in decode_ecg(data):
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
                st["done"] = True                     # the device finished its measurement (100 %)
            elif data[3] == 1 and hr is not None and 30 <= data[5] <= 220:
                bpm = data[5]                         # heart rate the device computes from the ECG (byte 5)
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
            print(f"\nECG: {ecg_hint}")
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
