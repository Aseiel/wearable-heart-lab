# wearable-heart-lab

Small Python tools that read **live heart rate and raw ECG** from cheap smartwatches and a Polar H10
chest strap over Bluetooth LE, straight from a PC, with no vendor app and no cloud. They also compare
the devices against each other, with the ECG as the referee.

> **Not a medical device.** This is a hobby lab. The numbers and pictures it produces are not a
> diagnosis and must not be used to make health decisions. A wrist watch with one lead sees far less
> than a doctor's 12-lead ECG. If you have symptoms, see a doctor.

![Average heartbeat and 6-second strips from the three devices, all worn on the chest](docs/comparison.png)

*The same heart seen by three devices, all on the chest, recorded one after another. Each beat is
scaled so its whole spike (top of R to bottom of S) is the same size, because the watches report
unscaled units and only the H10 reports microvolts.*

## Devices

| Device | Vendor app | Protocol | Live HR | ECG |
|---|---|---|---|---|
| **E300DL** (sold as an "E88"-style ECG watch) | HealthWear | Yucheng YCBT | every 2 s, but it repeats the last spot reading ([does not follow changes](docs/live-hr-lag.md)) | yes, ~250 samples/s, raw 24-bit |
| **MT200** | H Band | Veepoo | yes, every 1 s, [~13 s behind the H10](docs/live-hr-lag.md) | yes, ~256 samples/s, filtered on the watch |
| **V80** ring | H Band | Veepoo | yes, `D0` every 1 s, plus raw PPG at 50 samples/s ([blood-volume signal](docs/v80-blood-volume.md)) | yes, ~500 samples/s, 24-bit |
| **Polar H10** chest strap | Polar Flow | Polar PMD (public SDK) | yes + beat intervals at 1/1024 s | yes, 130 samples/s, **microvolts** |

Other watches on the same protocols (YCBT: many SmartHealth/HealthWear watches and rings; Veepoo:
many H Band watches) will probably work with small changes. Reports and fixes are welcome.

## Quick start

```
pip install -r requirements.txt

python -u e300dl_ycbt.py --hr  -t 300               # E300DL live heart rate
python -u e300dl_ycbt.py --ecg -t 60                # E300DL ECG
python -u mt200_veepoo_hr.py --hr-offset 1 -t 300   # MT200 live heart rate
python -u mt200_veepoo_hr.py --hr-offset 1 --ecg-csv mt200_ecg.csv -t 120   # MT200 ECG
python -u v80_veepoo_hr.py --hr-offset 1 --ecg-csv v80_ecg.csv -t 120       # V80 ring ECG
python -u polar_h10.py -t 120                       # H10 ECG + heart rate + beat intervals

python -u record_both.py -t 120                     # ECG on both watches at once, then compare
python -u record_both.py -t 120 --h10-ecg           # ... plus the H10
python live_hr_lag.py --ref h10_pulse.csv --watch mt200_pulse.csv   # how far a watch lags the H10
python -u record_both.py -t 600 --hr-only --h10-ecg # watches optical, H10 ECG as the referee
python compare_shapes.py "H10=h10_ecg.csv" "E300DL=e300dl_ecg.csv" "MT200=mt200_ecg.csv"
```

- **One connection per device.** Turn the phone's Bluetooth off (or close the vendor app) first.
- **ECG on a watch needs a closed circuit:** the watch on one wrist (or its back on the chest), a
  finger of the *other* hand on the watch's electrode, and stillness for the whole recording.
- **ECG on both watches at once:** one watch per wrist, hands crossed: right finger on the left
  wrist's watch, left finger on the right wrist's watch.
- **The H10** wakes only when its electrodes touch wet skin.
- Tested on Windows 11 with bleak. The scripts are plain bleak and should run elsewhere; the
  "open a paired device without scanning" shortcut (`-a` when a device is not advertising) is Windows-only.

### Output files

All CSVs are `;`-separated with ISO local times. Recordings made before 2026-12-09 have Polish
column names (`czas` = time, `wartosc` = value, `zrodlo` = source); `compare_watches.py` and the
scripts built on it read both.

| File | Columns |
|---|---|
| pulse | `time;bpm` (MT200, V80) or `time;bpm;source` (E300DL: `yc`, `std`, `ecgmode`; H10: `h10`) |
| ECG | `time;n;value`: frame arrival time, running sample number, value (H10 in microvolts) |
| beat intervals (H10) | `time;rr_ms` |
| raw log | every frame in both directions, for protocol work |

## What the comparison measures

`compare_watches.py` turns each ECG into beat-to-beat heart rate (R-peak detection), scores every
device's own reported heart rate against it (bias, average error, delay), matches the ECGs beat by
beat (clock offset, interval differences), and judges each ECG by **beat shape**: how consistent the
beats are and how much of the P and T waves survives. Signal-to-noise alone is misleading: a device
that filters before sending looks clean while losing real detail.

What one evening of testing showed (one person, at rest):

- **E300DL**: the truest heartbeat when contact is good (clear P and T waves, beat consistency 0.99).
  It is sensitive to electrode contact, and its stream drops about 1.2 s every ~26 s.
- **MT200**: clean-looking but filtered on the watch; the P wave is halved and a filter dip follows
  each spike. It stays readable when contact is poor.
- **Polar H10**: the most reliable, hands-free, and the only one in real units. It is the referee
  for anything involving movement.
- Beat intervals from the two watch ECGs agree to ~13 ms; every device's own heart rate was within
  ~1.5 bpm of the ECG at rest, and ~5 s behind it.

## Protocol notes

**E300DL / YCBT**: service `BE940000-7333-BE46-B7AE-689E71722BD5`, commands and replies on
`BE940001`, stream on `BE940003`. Frame: `[type][cmd][len u16 LE = whole frame][payload][CRC-16/CCITT-FALSE LE]`.
- Live HR: `03 09 01 01 02` (realtime upload, type 1) -> `06 01 [bpm]`. The ring-style `03 2F` is refused (`FC`).
- **ECG is a sequence**, each step after the previous reply: `03 02 02` (ECG mode), `03 0B 01 01`
  (ECG waveform upload; without it the watch measures but sends nothing), `03 09 01 03 02`,
  `03 0B 01 00`. Stop: `03 0B 00 01`, `03 0B 00 00`, `03 09 00 03 02`, `03 02 00`.
- `06 05` = 58 samples of 24-bit signed LE; `06 03` = `[SBP][DBP][HR]` every 2 s (the watch's own estimate).
- Group `04` pushes need an ACK `04 <cmd> 00`; do not answer `03 14` (status).

**MT200 and V80 / Veepoo** (shared code in `veepoo.py`): write `F0080003`, notify `F0080002`, 20-byte frames, `A1` (password + clock) first.
- Live HR: `D0 01`; BPM is byte 1 of each `D0` reply.
- ECG: `93 01 01 01` start, `93 01 02 00` stop. Samples on `F0020002`: `[0x88][79 x (00, hi, lo) = int16 BE][00][progress %][80 80]`;
  status every second on `F0080002` (`[3]=1` running, `[3]=4` done, `[5]` = HR). One test lasts ~40 s.
- V80 ECG uses the same commands, but each packet is `[0x88][80 x signed 24-bit BE][trailer]`, ~500 samples/s.
  The ring advertises only `FEE7` (not the Veepoo service), so the script finds it by its name, `V80`.
- V80 raw PPG: `D0 01` + `93 01 01 01`, then `F3 <type> 01` for types 1..8, resent every ~8 s. Frames on `F0020002`:
  `[channel 0x80..0x86][50 x signed 24-bit BE][0x80 padding][4-byte tail]`. See [docs/v80-blood-volume.md](docs/v80-blood-volume.md).

**Polar H10 / PMD**: control `FB005C81`, data `FB005C82`. Start ECG `02 00 00 01 82 00 01 01 0E 00`
(130 Hz, 14 bit), stop `03 00`. Frame: `[00][timestamp u64 LE ns][00][3-byte signed LE microvolts] x 73`.
Heart rate and RR intervals come on the standard `2A37`.

## Credits

Protocol knowledge from public work by others:
[PulseLoop](https://github.com/saksham2001/PulseLoopiOS) (YCBT protocol reference),
the Yucheng SDK source published at [wanghaofei/ycsdk](https://github.com/wanghaofei/ycsdk) (the ECG start sequence),
[Grumbel/S226](https://github.com/Grumbel/S226) (Veepoo / H Band protocol notes),
[Gadgetbridge](https://codeberg.org/Freeyourgadget/Gadgetbridge) (Veepoo support, PR #7100), and
[Polar BLE SDK](https://github.com/polarofficial/polar-ble-sdk) (PMD measurement service).
No vendor code is included. Product names belong to their owners; this project is not affiliated with
or endorsed by any of them.

Made alongside [VideoHighlighter](https://github.com/Aseiel/VideoHighlighter), whose timeline can show
the pulse CSV as a lane next to the video.

## License

[MIT](LICENSE)
