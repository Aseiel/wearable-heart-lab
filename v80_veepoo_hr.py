"""
V80 ring (Veepoo / H Band protocol) -> ECG and pulse to CSV, straight from Windows over BLE.
The protocol and the CSV formats are in veepoo.py, shared with the MT200 watch (mt200_veepoo_hr.py).

ECG:         python v80_veepoo_hr.py --hr-offset 1 --ecg-csv v80_ecg.csv -t 120
    Signed 24-bit samples, ~500/s (verified 2026-12-05). Touch the ring's electrode with a finger of
    the OTHER hand for the whole measurement. One test lasts ~40 s; the script starts the next one
    when the ring finishes, until -t runs out.
Live pulse:  python v80_veepoo_hr.py --hr-offset 1
    Not verified on the V80: on 2026-12-09 the ring answered 0xD0 with 0 bpm every second
    (it may not have been worn).

The V80 advertises as "V80" with only the FEE7 service, so it is found by name. It is slow to
reach (about -85 dBm across a desk): keep it close to the PC.

Before running: turn phone Bluetooth off (the ring accepts one connection).
pip install bleak
"""
import asyncio

import veepoo


def decode_ecg(data: bytearray) -> list:
    """F0020002, 242 bytes: [0x88][79 x signed 24-bit BE][00 00 00][packet counter];
    every 7th packet holds only 26 samples and is padded with 0x80 0x80 0x80 (~500 samples/s in all).
    (Before 2026-12-10 the 00 00 00 was read as an 80th sample: one false zero every 79 samples.)"""
    out = []
    for i in range(1, 1 + 79 * 3, 3):
        g = bytes(data[i:i + 3])
        if len(g) < 3 or g == b"\x80\x80\x80":
            break
        out.append(int.from_bytes(g, "big", signed=True))
    return out


if __name__ == "__main__":
    p = veepoo.build_parser("V80", name="V80", prefix="v80",
                            description="V80 ring (Veepoo): ECG and pulse to CSV")
    asyncio.run(veepoo.run(p.parse_args(), "V80", decode_ecg,
                           "finger of the other hand on the V80's electrode for the whole measurement."))
