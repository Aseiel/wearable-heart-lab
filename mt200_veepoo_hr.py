"""
MT200 watch (Veepoo / H Band protocol) -> live pulse and ECG to CSV, straight from Windows over BLE.
The protocol and the CSV formats are in veepoo.py, shared with the V80 ring (v80_veepoo_hr.py).

Step 1 (discovery):  python mt200_veepoo_hr.py
    Logs EVERY frame to CSV, split into bytes. Compare with the pulse on the watch screen and
    find the bN column carrying the same number.
Step 2 (normal use): python mt200_veepoo_hr.py --hr-offset 1
    Adds a bpm column and a clean pulse file (time;bpm).
ECG:                 python mt200_veepoo_hr.py --hr-offset 1 --ecg-csv mt200_ecg.csv
    Finger of the OTHER hand on the watch's electrode for the whole measurement. One test lasts
    ~40 s; the script starts the next one when the watch finishes, until -t runs out.

Before running: turn phone Bluetooth off (the watch accepts one connection).
pip install bleak
"""
import asyncio

import veepoo


def decode_ecg(data: bytearray) -> list:
    """F0020002: [0x88][79 x (00, hi, lo) = int16 BE][00][progress %][80 80], ~256 samples/s,
    already filtered by the watch; a short packet is padded with 0x80."""
    out = []
    for i in range(1, min(len(data), 238) - 2, 3):
        if data[i] == 0x80:
            break
        out.append(int.from_bytes(data[i + 1:i + 3], "big", signed=True))
    return out


if __name__ == "__main__":
    p = veepoo.build_parser("MT200", name="MT200", prefix="mt200",
                            description="MT200 watch (Veepoo): live pulse and ECG to CSV")
    asyncio.run(veepoo.run(p.parse_args(), "MT200", decode_ecg,
                           "finger of the other hand on the MT200's electrode for the whole measurement."))
