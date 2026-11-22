"""
E300DL (HealthWear app, BLE name "E300DL xxxx") -> live pulse and ECG to CSV, straight from Windows over BLE.

The watch speaks the Yucheng YCBT protocol (vendor SDK com.yucheng.ycbtsdk; documented from the
decompiled SDK by PulseLoop - github.com/saksham2001/PulseLoopiOS, tasks/ycbt-protocol.md):

  service  BE940000-7333-BE46-B7AE-689E71722BD5
    BE940001  write + indicate   commands go here, command replies come back here
    BE940003  indicate           realtime stream (06 xx) and history data
  frame    [TYPE][CMD][LEN u16 LE = whole frame][payload][CRC16-CCITT-FALSE LE]
  group 4  (ring -> app pushes) must be ACKed with 04 <cmd> 00, or the watch keeps resending

  live HR    rings: 03 2F 01 00 - this watch answers FC (unsupported); --hr-start picks what to send
             instead (default 03 09 01 01 02 = realtime upload, type 1 = heart rate; verified 2026-11-22),
             and the standard 2A37 channel is logged too
                                                    -> 06 01 [bpm]
  ECG        a SEQUENCE, each step after the previous reply (YC SDK source, github wanghaofei/ycsdk,
             YCBTClientImpl Group_StartEcgTest; verified on the watch 2026-11-22, ~247 samples/s):
               03 02 02        ECG mode on (watch shows its ECG screen; replies 02)
               03 0B 01 01     ECG waveform upload on   <- without this the watch measures but sends nothing
               03 09 01 03 02  realtime BP/HR upload on
               03 0B 01 00     PPG waveform upload on
             stop: 03 0B 00 01, 03 0B 00 00, 03 09 00 03 02, 03 02 00
                                                    -> 06 05 [24-bit signed LE samples x 58]
                                                       06 03 [SBP][DBP][HR] every 2 s (watch's own estimate)
                                                       06 04 PPG raw, 03 14 [ecg status][ppg status]
  The watch also exposes the standard Heart Rate service (2A37); it is logged too, as a cross-check.

When Windows has the watch paired it keeps the link itself and the watch stops advertising; the
script then opens the address given with -a directly instead of scanning (Windows only).

ECG needs a closed circuit: the watch on one wrist, a finger of the OTHER hand on the electrode
(usually the side button / bezel) for the whole recording.

Usage (phone Bluetooth off - the watch takes one connection):
    python -u e300dl_ycbt.py --probe                       # handshake + 15 s HR + 20 s ECG, all frames logged
    python -u e300dl_ycbt.py --hr  -t 600 --hr-csv e300dl_pulse.csv
    python -u e300dl_ycbt.py --ecg -t 60  --ecg-csv e300dl_ecg.csv --hr-csv e300dl_pulse.csv

Outputs (";"-separated, ISO local times, like mt200_veepoo_hr.py):
    raw log   czas;kanal;typ;cmd;len;payload_hex           every frame, both directions
    puls      czas;bpm;zrodlo                              zrodlo = yc (06 01) / std (2A37) / ecgmode (06 03)
    ecg       czas;n;wartosc                               n = running sample index, czas = frame arrival
pip install bleak
"""
import argparse
import asyncio
import csv
import datetime as dt
import struct
import sys

from bleak import BleakClient, BleakScanner

SVC = "be940000-7333-be46-b7ae-689e71722bd5"
CMD_CH = "be940001-7333-be46-b7ae-689e71722bd5"
STREAM_CH = "be940003-7333-be46-b7ae-689e71722bd5"
STD_HR = "00002a37-0000-1000-8000-00805f9b34fb"
UART_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"

CH_NAME = {CMD_CH: "cmd", STREAM_CH: "stream", STD_HR: "2a37", UART_TX: "uart"}


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, no reflection, no xor-out."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


assert crc16(b"123456789") == 0x29B1


def yc_frame(typ: int, cmd: int, payload: bytes = b"") -> bytes:
    body = bytes([typ, cmd]) + struct.pack("<H", len(payload) + 6) + payload
    return body + struct.pack("<H", crc16(body))


def time_payload() -> bytes:
    n = dt.datetime.now()
    return struct.pack("<H", n.year) + bytes([n.month, n.day, n.hour, n.minute, n.second, n.weekday()])


def ts() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


def ecg_samples(payload: bytes) -> list[int]:
    """06 05 payload -> signed 24-bit little-endian samples (AIPraseDataUtil.praseData)."""
    out = []
    for i in range(0, len(payload) - 2, 3):
        v = payload[i] | (payload[i + 1] << 8) | (payload[i + 2] << 16)
        if v & 0x800000:
            v -= 1 << 24
        out.append(v)
    return out


class Assembler:
    """Frames are reassembled by their LEN field, never by notification boundaries."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes):
        self.buf += data
        while len(self.buf) >= 6:
            length = self.buf[2] | (self.buf[3] << 8)
            if length < 6 or length > 4096:
                del self.buf[0]          # out of sync: slide one byte
                continue
            if len(self.buf) < length:
                return
            f = bytes(self.buf[:length])
            del self.buf[:length]
            ok = crc16(f[:-2]) == (f[-2] | (f[-1] << 8))
            yield f[0], f[1], f[4:-2], ok


async def find_device(name_hint: str, address: str | None):
    hint = name_hint.lower()
    scan_s = 10.0 if address else 40.0
    print(f"Looking for {address or repr(name_hint)} (up to {scan_s:.0f} s)...")
    dev = await BleakScanner.find_device_by_filter(
        lambda d, adv: (address and d.address.upper() == address.upper())
        or (not address and (hint in (adv.local_name or d.name or "").lower()
                             or SVC in [u.lower() for u in adv.service_uuids])),
        timeout=scan_s,
    )
    if not dev:
        if address:
            print(f"Not advertising - opening {address} directly (Windows may already hold the link).")
            return address
        raise SystemExit("Watch not seen. Phone Bluetooth off? Watch screen awake?")
    print(f"Found: {dev.name} [{dev.address}]")
    return dev


def make_client(dev) -> BleakClient:
    c = BleakClient(dev, timeout=20.0)
    if isinstance(dev, str) and sys.platform == "win32":
        # Skip bleak's scan: WinRT can open a paired/connected device straight from its address.
        c._backend._device_info = int(dev.replace(":", ""), 16)
    return c


ECG_START = [(0x03, 0x02, b"\x02", "ECG mode on"), (0x03, 0x0B, b"\x01\x01", "ECG wave upload on"),
             (0x03, 0x09, b"\x01\x03\x02", "realtime BP/HR on"), (0x03, 0x0B, b"\x01\x00", "PPG wave upload on")]
ECG_STOP = [(0x03, 0x0B, b"\x00\x01", "ECG wave off"), (0x03, 0x0B, b"\x00\x00", "PPG wave off"),
            (0x03, 0x09, b"\x00\x03\x02", "realtime BP/HR off"), (0x03, 0x02, b"\x00", "ECG mode off")]


async def main(a):
    dev = await find_device(a.name, a.address)

    raw_f = open(a.output, "w", newline="", encoding="utf-8")
    raw = csv.writer(raw_f, delimiter=";")
    raw.writerow(["czas", "kanal", "typ", "cmd", "len", "payload_hex"])

    hr_f = open(a.hr_csv, "w", newline="", encoding="utf-8")
    hr = csv.writer(hr_f, delimiter=";")
    hr.writerow(["czas", "bpm", "zrodlo"])

    ecg_f = ecg = None
    if a.ecg or a.probe:
        ecg_f = open(a.ecg_csv, "w", newline="", encoding="utf-8")
        ecg = csv.writer(ecg_f, delimiter=";")
        ecg.writerow(["czas", "n", "wartosc"])

    state = {"n": 0, "ecg_frames": 0, "first_ecg": None, "last_ecg": None}
    asm = {CMD_CH: Assembler(), STREAM_CH: Assembler()}
    client: BleakClient | None = None
    pending_acks: list[bytes] = []

    def log_frame(ch, typ, cmd, payload, note=""):
        raw.writerow([ts(), ch, f"{typ:02X}", f"{cmd:02X}", len(payload), payload.hex()])
        if not a.quiet or (typ, cmd) not in ((6, 5), (6, 4)):
            p = payload.hex(" ")
            print(f"[{ts()}] {ch:6} {typ:02X} {cmd:02X} ({len(payload):3}) {p[:90]}{'…' if len(p) > 90 else ''}{note}")

    def handle(ch_uuid, typ, cmd, payload, ok):
        ch = CH_NAME.get(ch_uuid, ch_uuid[4:8])
        note = "" if ok else "  !CRC"
        if typ == 0x06 and cmd == 0x01 and payload:
            bpm = payload[0]
            if 30 <= bpm <= 220:
                hr.writerow([ts(), bpm, "yc"]); hr_f.flush()
            note += f"  -> HR {bpm}"
        elif typ == 0x06 and cmd == 0x03 and len(payload) >= 3:
            sbp, dbp, bpm = payload[0], payload[1], payload[2]
            if 30 <= bpm <= 220:
                hr.writerow([ts(), bpm, "ecgmode"]); hr_f.flush()
            note += f"  -> BP {sbp}/{dbp} HR {bpm}"
        elif typ == 0x03 and cmd == 0x14 and len(payload) >= 2:
            note += (f"  -> electrode {'no contact' if payload[0] else 'contact'}, "
                     f"PPG {({0: 'worn', 1: 'not worn', 2: 'error'}).get(payload[1], payload[1])}")
        elif typ == 0x06 and cmd == 0x05 and ecg is not None:
            s = ecg_samples(payload)
            t = ts()
            for v in s:
                ecg.writerow([t, state["n"], v])
                state["n"] += 1
            state["ecg_frames"] += 1
            state["first_ecg"] = state["first_ecg"] or dt.datetime.now()
            state["last_ecg"] = dt.datetime.now()
            if state["ecg_frames"] % 25 == 1:
                print(f"[{t}] ECG frame {state['ecg_frames']}: {len(s)} samples, total {state['n']}, "
                      f"range {min(s) if s else 0}..{max(s) if s else 0}")
        elif typ == 0x04:
            if not (len(payload) == 1 and payload[0] >= 0xFB):
                pending_acks.append(yc_frame(0x04, cmd, b"\x00"))
            if cmd == 0x12:
                note += "  -> PPI"
        if len(payload) == 1 and payload[0] >= 0xFB:
            note += {0xFB: "  (unsupported group)", 0xFC: "  (unsupported key)", 0xFD: "  (length err)",
                     0xFE: "  (data err)", 0xFF: "  (crc err)"}[payload[0]]
        log_frame(ch, typ, cmd, payload, note)
        raw_f.flush()

    def on_yc(sender, data: bytearray):
        uuid = getattr(sender, "uuid", str(sender)).lower()
        for typ, cmd, payload, ok in asm.setdefault(uuid, Assembler()).feed(bytes(data)):
            handle(uuid, typ, cmd, payload, ok)

    def on_std_hr(sender, data: bytearray):
        flags = data[0]
        bpm = struct.unpack_from("<H", data, 1)[0] if flags & 1 else data[1]
        i = 3 if flags & 1 else 2
        if flags & 0x08:
            i += 2  # energy expended
        rr = []
        if flags & 0x10:
            while i + 1 < len(data):
                rr.append(round(struct.unpack_from("<H", data, i)[0] / 1024 * 1000))
                i += 2
        t = ts()
        if 30 <= bpm <= 220:
            hr.writerow([t, bpm, "std"]); hr_f.flush()
        raw.writerow([t, "2a37", "", "", len(data), data.hex()])
        if not a.quiet:
            print(f"[{t}] 2a37   bpm={bpm} contact={'?' if not flags & 4 else bool(flags & 2)} rr_ms={rr}")

    def on_other(sender, data: bytearray):
        uuid = getattr(sender, "uuid", str(sender)).lower()
        raw.writerow([ts(), CH_NAME.get(uuid, uuid[4:8]), "", "", len(data), data.hex()])
        print(f"[{ts()}] {CH_NAME.get(uuid, uuid[4:8]):6} {data.hex(' ')}")

    async def send(typ, cmd, payload=b"", label=""):
        f = yc_frame(typ, cmd, payload)
        raw.writerow([ts(), "->", f"{typ:02X}", f"{cmd:02X}", len(payload), payload.hex()])
        print(f">>> {label}: {f.hex(' ')}")
        await client.write_gatt_char(CMD_CH, f, response=a.with_response)

    async def flush_acks():
        while pending_acks:
            f = pending_acks.pop(0)
            await client.write_gatt_char(CMD_CH, f, response=False)

    async def listen(seconds: float):
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            await flush_acks()
            await asyncio.sleep(0.2)

    async def send_seq(seq):
        for typ, cmd, pl, label in seq:
            await send(typ, cmd, pl, f"{typ:02X} {cmd:02X} {label}")
            await listen(0.4)   # the SDK sends each step only after the previous reply

    print(f"Connecting to {getattr(dev, 'address', dev)}...")
    client = make_client(dev)
    async with client:
        print(f"Connected. MTU {client.mtu_size}")
        await client.start_notify(CMD_CH, on_yc)
        await client.start_notify(STREAM_CH, on_yc)
        if a.std_hr or a.probe:
            try:
                await client.start_notify(STD_HR, on_std_hr)
            except Exception as e:
                print("2A37 notify failed:", e)
        if a.probe:
            try:
                await client.start_notify(UART_TX, on_other)
            except Exception as e:
                print("UART notify failed:", e)

        await send(0x01, 0x00, time_payload(), "01 00 set clock")
        await listen(0.6)
        await send(0x02, 0x00, b"\x47\x43", "02 00 device info")
        await listen(0.6)
        if a.probe:
            await send(0x02, 0x01, b"\x47\x46", "02 01 support bitmap")
            await listen(0.6)
            await send(0x03, 0x0A, b"", "03 0A query sample rate")
            await listen(0.8)

        try:
            if a.probe:
                # Rings take 03 2F; this watch answers it with FC (unsupported key). Its live HR
                # is the realtime upload switch with type 1.
                await send(0x03, 0x2F, b"\x01\x00", "03 2F start live HR (ring style, expect FC)")
                await listen(1.0)
                await send(0x03, 0x09, b"\x01\x01\x02", "03 09 realtime HR upload on")
                print("\nLive HR for 15 s...\n")
                await listen(15)
                await send(0x03, 0x09, b"\x00\x01\x02", "03 09 realtime HR upload off")
                await listen(1.5)
                print("\nECG for 20 s - FINGER OF THE OTHER HAND ON THE ELECTRODE NOW\n")
                await send_seq(ECG_START)
                await listen(20)
            elif a.ecg:
                print(f"\nECG for {a.time} s - finger of the other hand on the electrode.  (Ctrl+C ends)\n")
                await send_seq(ECG_START)
                await listen(a.time)
            else:
                for typ, cmd, pl in a.hr_start:
                    await send(typ, cmd, pl, f"{typ:02X} {cmd:02X} HR start")
                    await listen(0.5)
                print(f"\nLive HR for {a.time} s.  (Ctrl+C ends)\n")
                elapsed = 0
                while elapsed < a.time:
                    await listen(1)
                    elapsed += 1
                    if a.repeat and elapsed % a.repeat == 0:
                        for typ, cmd, pl in a.hr_start:
                            await send(typ, cmd, pl, "HR restart")
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            try:
                if a.ecg or a.probe:
                    await send_seq(ECG_STOP)
                else:
                    for typ, cmd, pl in a.hr_start:
                        await send(typ, cmd, bytes([0]) + pl[1:], f"{typ:02X} {cmd:02X} HR stop")
                await listen(1.0)
            except Exception:
                pass

    if state["n"] and state["first_ecg"] and state["last_ecg"] > state["first_ecg"]:
        span = (state["last_ecg"] - state["first_ecg"]).total_seconds()
        print(f"\nECG: {state['n']} samples in {state['ecg_frames']} frames over {span:.1f} s "
              f"-> ~{state['n'] / span:.0f} samples/s")
    for f in (raw_f, hr_f, ecg_f):
        if f:
            f.close()
    print("Done.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="E300DL / YCBT: live pulse and ECG to CSV")
    p.add_argument("-n", "--name", default="E300DL", help="part of the BLE name to scan for")
    p.add_argument("-a", "--address",
                   help="BLE address, e.g. AA:BB:CC:DD:EE:FF; on Windows used directly when the watch is not advertising")
    p.add_argument("-t", "--time", type=int, default=300, help="recording length [s]")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="handshake + 15 s HR + 20 s ECG, everything logged")
    mode.add_argument("--hr", action="store_true", help="live HR (default)")
    mode.add_argument("--ecg", action="store_true", help="ECG waveform (+ whatever HR the watch reports)")
    p.add_argument("-o", "--output", default="e300dl_raw.csv", help="log of every frame")
    p.add_argument("--hr-csv", default="e300dl_pulse.csv", help="czas;bpm;zrodlo")
    p.add_argument("--ecg-csv", default="e300dl_ecg.csv", help="czas;n;wartosc")
    p.add_argument("--no-std-hr", dest="std_hr", action="store_false",
                   help="don't log the standard 2A37 heart-rate channel")
    p.add_argument("--hr-start", default="0309:010102",
                   help="HR start commands as TTCC:payload, comma-separated; stop = same with first byte 00")
    p.add_argument("--repeat", type=int, default=0, help="re-send HR start every N s (0 = never)")
    p.add_argument("--quiet", action="store_true", help="don't print every ECG/PPG frame")
    p.add_argument("--with-response", action="store_true", help="write with response")
    args = p.parse_args()
    args.hr_start = [(int(c[:2], 16), int(c[2:4], 16), bytes.fromhex(pl))
                     for c, pl in (x.split(":") for x in args.hr_start.split(",") if x)]
    asyncio.run(main(args))
