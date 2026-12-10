"""
Does the V80 ring send anything that follows skin contact (an impedance or lead-off reading) during
an ECG measurement?

The ring's front end (TI AFE4950) can monitor the impedance between its two electrodes, and the
Veepoo firmware has a skin-conductance ("GSR") test built on it, but its command is unknown. This
probe stays on commands already known to be safe (A1 password + clock, A0 battery, 93 ECG start/stop),
subscribes to EVERY notify channel the ring offers, and walks you through timed phases:

    off    finger of the other hand away from the ring's outer electrode
    light  finger resting lightly on it
    firm   finger pressed firmly
    off    away again
    wet    finger moistened (lick it or dip it in water), then on the electrode

Afterwards it prints every byte position (per channel and opcode) whose value changes with the
phase, plus the ECG samples' level and spread per phase. A byte that is constant while "off" and
moves with pressure and wetness is a candidate impedance / contact reading.

    python -u v80_contact_probe.py                 # scan for the ring
    python -u v80_contact_probe.py -a C0:0B:FE:A3:6E:14
    python v80_contact_probe.py --analyse v80_contact.csv    # re-read an earlier log

Before running: turn phone Bluetooth off (the ring accepts one connection).
"""
import argparse
import asyncio
import csv
import statistics as st
from collections import defaultdict

from bleak import BleakClient

import veepoo
from v80_veepoo_hr import decode_ecg

PHASES = [("off", 12), ("light", 20), ("firm", 20), ("off", 12), ("wet", 24)]
SAY = {
    "off": "finger OFF the electrode",
    "light": "finger ON the electrode, LIGHT touch",
    "firm": "finger ON, press FIRMLY",
    "wet": "WET finger ON the electrode (moisten it first)",
    "dry": "everything DRY: ring on, finger of the other hand resting on the outer electrode",
    "sham": "slide the ring along and back WITHOUT wetting (same handling as the wet step), "
            "then the other finger back on the outer electrode",
    "firmdry": "DRY finger of the other hand on the outer electrode, press FIRMLY and keep that pressure",
    "firmwet": "lift the finger, WET it (water), put it back and press with the SAME firm pressure",
    "firmdry2": "lift the finger, DRY it well on a towel, put it back and press with the SAME firm pressure",
    "wetring": "WET the finger UNDER the ring (slide the ring along, wet the skin, slide it back), "
               "then the other finger back on the outer electrode",
}


def phase_at(t):
    for name, length in PHASES:
        if t < length:
            return name
        t -= length
    return "end"


async def record(a):
    address = a.address or await veepoo.find_address(a.name)
    f = open(a.output, "w", newline="", encoding="utf-8")
    log = csv.writer(f, delimiter=";")
    log.writerow(["time", "t", "phase", "channel", "hex"])
    state = {"t0": None, "phase": "setup", "done": False}
    loop = asyncio.get_running_loop()

    def on_any(sender, data: bytearray):
        t = loop.time() - state["t0"] if state["t0"] is not None else -1.0
        state["last_rx"] = loop.time()
        ch = getattr(sender, "uuid", str(sender))
        log.writerow([veepoo.ts(), f"{t:.3f}", state["phase"], ch, data.hex()])
        if ch == veepoo.NOTIFY and data and data[0] == veepoo.OP_ECG and len(data) > 3 and data[1] == 1 \
                and data[3] == 4:
            state["done"] = True
        if ch != veepoo.ECG_NOTIFY and not a.quiet:
            print(f"  [{t:6.1f}] {ch[4:8]} {data.hex(' ')}")

    async def send(b: bytes, label: str):
        print(f">>> {label}: {b.hex(' ')}")
        await client.write_gatt_char(veepoo.WRITE, b, response=False)

    print(f"Connecting to {address}...")
    async with BleakClient(address, timeout=20.0) as client:
        print("Connected. Channels:")
        subscribed = []
        for s in client.services:
            for c in s.characteristics:
                print(f"   {c.uuid}  {','.join(c.properties)}")
                if {"notify", "indicate"} & set(c.properties):
                    try:
                        await client.start_notify(c, on_any)
                        subscribed.append(c.uuid)
                    except Exception as e:
                        print(f"   (could not subscribe to {c.uuid}: {e})")
        print(f"Subscribed to {len(subscribed)} channels.\n")

        await send(veepoo.pwd_confirm_frame(0), "0xA1 password + clock")
        await asyncio.sleep(1.5)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY), "0xA0 battery")
        await asyncio.sleep(1.0)

        start, stop = veepoo.frame(veepoo.OP_ECG, 1, 1, 1), veepoo.frame(veepoo.OP_ECG, 1, 2, 0)
        total = sum(n for _, n in PHASES)
        print("\nKeep the ring on, hand still. Follow the prompts.\n")
        state["t0"] = loop.time()
        await send(start, "0x93 ECG start")
        try:
            last = None
            while (t := loop.time() - state["t0"]) < total:
                state["phase"] = phase_at(t)
                if state["phase"] != last:
                    last = state["phase"]
                    print(f"\n========  {t:5.1f} s   NOW: {SAY.get(last, last)}  ========\n")
                if state["done"]:
                    state["done"] = False         # one test lasts ~40 s; keep it running
                    await send(start, "0x93 next ECG measurement")
                # the ring sends a status frame every second during ECG. It goes silent when it ends
                # the test on its own (seen after ~10 s with no finger on the outer electrode) or
                # when a weak link stalls without Windows reporting a disconnect. Restart the test
                # once; if it stays silent, the link is gone.
                silent = loop.time() - state.get("last_rx", state["t0"])
                if silent > 5:
                    if state.get("restarted_at") and loop.time() - state["restarted_at"] < 10:
                        if silent > 8:
                            print(f"\n!!! Still silent after a restart at {t:.0f} s: the link is lost. "
                                  "Run again with the ring closer to the PC.\n")
                            break
                    else:
                        print(f"\n!!! The ring went silent at {t - 5:.0f} s. FINGER BACK ON THE OUTER "
                              "ELECTRODE - restarting the ECG test.\n")
                        state["restarted_at"] = loop.time()
                        await send(start, "0x93 ECG restart")
                await asyncio.sleep(0.25)
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            state["phase"] = "end"
            try:
                await send(stop, "0x93 ECG stop")
                await asyncio.sleep(0.5)
            except Exception:
                pass
    f.close()
    print(f"\nLog: {a.output}\n")


def analyse(path):
    rows = list(csv.DictReader(open(path, encoding="utf-8"), delimiter=";"))
    order = [p for p, _ in PHASES]
    names = list(dict.fromkeys(order))
    # byte position -> phase -> values, for every non-ECG frame (keyed by channel + opcode)
    pos = defaultdict(lambda: defaultdict(list))
    ecg = defaultdict(list)
    trailer = defaultdict(lambda: defaultdict(list))
    for r in rows:
        if r["phase"] not in names:
            continue
        data = bytes.fromhex(r["hex"])
        if not data:
            continue
        ch = r["channel"][4:8]
        if r["channel"] == veepoo.ECG_NOTIFY and data[0] == veepoo.ECG_PACKET_HEADER:
            vals = decode_ecg(bytearray(data))
            if vals:
                ecg[r["phase"]].append((st.median(vals), max(vals) - min(vals)))
            for i in range(1 + len(vals) * 3, len(data)):
                trailer[f"{ch} 88 tail+{i - 1 - len(vals) * 3}"][r["phase"]].append(data[i])
            continue
        key = f"{ch} {data[0]:02X}"
        for i, b in enumerate(data):
            pos[(key, i)][r["phase"]].append(b)

    def row(label, per):
        cells = []
        for p in names:
            v = per.get(p, [])
            cells.append(f"{st.mean(v):8.1f}" if v else "       -")
        return f"{label:24}" + "".join(cells)

    head = f"{'':24}" + "".join(f"{p:>8}" for p in names)
    print("Bytes that change with the phase (mean per phase):\n" + head)
    found = 0
    for (key, i), per in sorted(pos.items()):
        means = [st.mean(v) for v in per.values() if v]
        if len(means) > 1 and max(means) - min(means) >= 0.5:
            print(row(f"{key} byte {i}", per)); found += 1
    for key, per in sorted(trailer.items()):
        means = [st.mean(v) for v in per.values() if v]
        if len(means) > 1 and max(means) - min(means) >= 0.5:
            print(row(key, per)); found += 1
    if not found:
        print("  (none)")
    print("\nECG samples per phase (median of packet medians / median packet range):")
    print(f"{'':24}" + "".join(f"{p:>12}" for p in names))
    print(f"{'level':24}" + "".join(f"{st.median(m for m, _ in ecg[p]):12.0f}" if ecg[p] else f"{'-':>12}" for p in names))
    print(f"{'range':24}" + "".join(f"{st.median(r for _, r in ecg[p]):12.0f}" if ecg[p] else f"{'-':>12}" for p in names))
    print(f"{'packets':24}" + "".join(f"{len(ecg[p]):12d}" for p in names))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="V80: look for a skin-contact / impedance reading during ECG")
    p.add_argument("-n", "--name", default="V80")
    p.add_argument("-a", "--address")
    p.add_argument("-o", "--output", default="v80_contact.csv")
    p.add_argument("--quiet", action="store_true", help="do not print every non-ECG frame")
    p.add_argument("--phases", help="own phases as name:seconds,... e.g. dry:45,wetring:60 "
                                    "(names with a prompt: off light firm wet dry sham wetring)")
    p.add_argument("--analyse", metavar="CSV", help="only analyse an earlier log")
    a = p.parse_args()
    if a.phases:
        PHASES[:] = [(n, int(s)) for n, s in (x.split(":") for x in a.phases.split(","))]
    if not a.analyse:
        asyncio.run(record(a))
    analyse(a.analyse or a.output)
