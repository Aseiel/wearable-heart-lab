"""
Polar H10 chest strap -> ECG (microvolts), heart rate and beat-to-beat intervals to CSV, over BLE.

The H10 is the referee the watches lack: a calibrated chest ECG that keeps contact while you move,
and RR intervals at 1/1024 s from the strap's own beat detector.

Protocol (Polar's public BLE SDK, "PMD" measurement service):
  FB005C81  control point   write + indicate
  FB005C82  data            notify
  start ECG  02 00 | 00 01 8200 | 01 01 0E00   = start, type ECG, sample rate 130 Hz, resolution 14 bit
  stop ECG   03 00
  reply      F0 <op> <type> <status 0=ok> ...
  data frame [type 00][timestamp u64 LE, ns since 2000-01-01, of the LAST sample][frame type 00]
             [samples: 3 bytes signed LE, microvolts] x N
  Heart rate: standard 2A37, with RR intervals (flags bit 4) in 1/1024 s.

The strap wakes only when its electrodes touch wet skin; dry or off the chest it does not advertise.

    python -u polar_h10.py -t 120                       # ECG + HR + RR
    python -u polar_h10.py -t 600 --no-ecg              # HR + RR only

Outputs (";"-separated, ISO local times, like the watch scripts):
    --ecg-csv  czas;n;wartosc        wartosc in microvolts, czas = frame arrival
    --hr-csv   czas;bpm;zrodlo       zrodlo = h10
    --rr-csv   czas;rr_ms            every beat interval the strap reports
"""
import argparse
import asyncio
import csv
import datetime as dt
import struct
import sys

from bleak import BleakClient, BleakScanner

PMD_CTRL = "fb005c81-02e7-f387-1cad-8acd2d8df0c8"
PMD_DATA = "fb005c82-02e7-f387-1cad-8acd2d8df0c8"
HR_MEAS = "00002a37-0000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"

ECG_START = bytes([0x02, 0x00, 0x00, 0x01, 0x82, 0x00, 0x01, 0x01, 0x0E, 0x00])
ECG_STOP = bytes([0x03, 0x00])
EPOCH_2000 = dt.datetime(2000, 1, 1)


def ts() -> str:
    return dt.datetime.now().isoformat(timespec="milliseconds")


async def find(address: str | None, name: str):
    print(f"Looking for {address or repr(name)} (up to 20 s) - strap on, electrodes wet...")
    dev = await BleakScanner.find_device_by_filter(
        lambda d, adv: (address and d.address.upper() == address.upper())
        or (not address and name.lower() in (adv.local_name or d.name or "").lower()),
        timeout=20.0)
    if dev:
        print(f"Found: {dev.name} [{dev.address}]")
        return dev
    if address:
        print(f"Not advertising - opening {address} directly (Windows may hold the link).")
        return address
    raise SystemExit("H10 not seen. Is the strap on and the electrodes wet?")


def make_client(dev) -> BleakClient:
    c = BleakClient(dev, timeout=20.0)
    if isinstance(dev, str) and sys.platform == "win32":
        c._backend._device_info = int(dev.replace(":", ""), 16)
    return c


async def main(a):
    dev = await find(a.address, a.name)
    hr_f = open(a.hr_csv, "w", newline="", encoding="utf-8")
    hr = csv.writer(hr_f, delimiter=";"); hr.writerow(["czas", "bpm", "zrodlo"])
    rr_f = open(a.rr_csv, "w", newline="", encoding="utf-8")
    rrw = csv.writer(rr_f, delimiter=";"); rrw.writerow(["czas", "rr_ms"])
    ecg_f = ecg = None
    if a.ecg:
        ecg_f = open(a.ecg_csv, "w", newline="", encoding="utf-8")
        ecg = csv.writer(ecg_f, delimiter=";"); ecg.writerow(["czas", "n", "wartosc"])
    st = {"n": 0, "frames": 0, "first": None, "last": None, "dev_t0": None, "dev_t1": None}

    def on_hr(_, data: bytearray):
        flags = data[0]
        bpm = struct.unpack_from("<H", data, 1)[0] if flags & 1 else data[1]
        i = 3 if flags & 1 else 2
        if flags & 0x08:
            i += 2
        rrs = []
        if flags & 0x10:
            while i + 1 < len(data):
                rrs.append(struct.unpack_from("<H", data, i)[0] * 1000 / 1024)
                i += 2
        t = ts()
        contact = None if not flags & 0x04 else bool(flags & 0x02)
        if 30 <= bpm <= 220 and contact is not False:
            hr.writerow([t, bpm, "h10"])
        for r in rrs:
            rrw.writerow([t, f"{r:.1f}"])
        hr_f.flush(); rr_f.flush()
        if not a.quiet:
            print(f"[{t}] HR {bpm:3d}  RR {[round(r) for r in rrs]}  contact={contact}")

    def on_ctrl(_, data: bytearray):
        print(f"[{ts()}] control: {data.hex(' ')}"
              + ("" if len(data) < 4 or data[0] != 0xF0 else f"  (status {data[3]}{' = ok' if data[3] == 0 else ''})"))

    def on_pmd(_, data: bytearray):
        if not data or data[0] != 0x00 or ecg is None:
            return
        dev_t = struct.unpack_from("<Q", data, 1)[0]
        if data[9] != 0x00:
            print(f"unexpected ECG frame type {data[9]}")
            return
        t = ts()
        k = 0
        for i in range(10, len(data) - 2, 3):
            v = int.from_bytes(data[i:i + 3], "little", signed=True)
            ecg.writerow([t, st["n"], v])
            st["n"] += 1
            k += 1
        st["frames"] += 1
        st["first"] = st["first"] or dt.datetime.now()
        st["last"] = dt.datetime.now()
        st["dev_t0"] = st["dev_t0"] or dev_t
        st["dev_t1"] = dev_t
        if st["frames"] % 20 == 1:
            print(f"[{t}] ECG frame {st['frames']}: {k} samples, total {st['n']}")
        ecg_f.flush()

    client = make_client(dev)
    async with client:
        for _ in range(10):                       # Windows raises the MTU shortly after connecting
            if client.mtu_size > 23:
                break
            await asyncio.sleep(0.3)
        print(f"Connected. MTU {client.mtu_size}")
        try:
            print(f"Battery {(await client.read_gatt_char(BATTERY))[0]} %")
        except Exception:
            pass
        await client.start_notify(HR_MEAS, on_hr)
        if ecg is not None:
            await client.start_notify(PMD_CTRL, on_ctrl)
            await client.start_notify(PMD_DATA, on_pmd)
            print(f">>> ECG start: {ECG_START.hex(' ')}")
            await client.write_gatt_char(PMD_CTRL, ECG_START, response=True)
        print(f"\nRecording {a.time} s.  (Ctrl+C ends)\n")
        try:
            await asyncio.sleep(a.time)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            if ecg is not None:
                try:
                    await client.write_gatt_char(PMD_CTRL, ECG_STOP, response=True)
                    await asyncio.sleep(0.5)
                except Exception:
                    pass

    if st["n"] and st["last"] > st["first"]:
        span = (st["last"] - st["first"]).total_seconds()
        dspan = (st["dev_t1"] - st["dev_t0"]) / 1e9
        print(f"\nECG: {st['n']} samples in {st['frames']} frames, ~{st['n'] / span:.1f} samples/s by arrival"
              + (f", {(st['n'] - st['n'] / st['frames']) / dspan:.2f} by the strap's own clock" if dspan > 0 else ""))
    for f in (hr_f, rr_f, ecg_f):
        if f:
            f.close()
    print("Done.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Polar H10: ECG + HR + RR to CSV")
    p.add_argument("-n", "--name", default="Polar H10")
    p.add_argument("-a", "--address",
                   help="BLE address, e.g. AA:BB:CC:DD:EE:FF; on Windows used directly when the strap is not advertising")
    p.add_argument("-t", "--time", type=int, default=120, help="recording length [s]")
    p.add_argument("--no-ecg", dest="ecg", action="store_false", help="HR + RR only")
    p.add_argument("--ecg-csv", default="h10_ecg.csv")
    p.add_argument("--hr-csv", default="h10_pulse.csv")
    p.add_argument("--rr-csv", default="h10_rr.csv")
    p.add_argument("--quiet", action="store_true", help="don't print every HR notification")
    asyncio.run(main(p.parse_args()))
