# V80 ring: raw PPG stream and a finger blood-volume signal

Measured on 2026-12-10 with `v80_eda_live.py`. The wearer sat at a PC with the V80 on one finger and
**did not touch the outer electrode**. A timer prompted three phases: calm, emotion (the wearer worked
up a strong emotion of their own choosing) and recovery.

![Blood-volume drop, PPG pulse size and pulse through a calm / emotion / recover run](v80-blood-volume.png)

*Top: channel 0x82 as % change from its calm level, drawn inverted (up = more blood in the finger,
see the hand-height test below). Middle: size of each pulse beat in the PPG. Bottom: pulse from the
raw PPG waveform.*

## Channel 0x82 follows finger blood volume: hand-height test

Raising the hand above the heart drains blood from the finger and letting it hang down pools it,
without changing sweat. Five 40-second phases, hand still in each:

![Channel 0x82, pulse and pulse size with the hand on the desk, hanging down and raised](v80-hand-height.png)

| phase | 0x82 | change vs desk | PPG pulse size | pulse |
|---|---|---|---|---|
| desk | 202k | – | 44k | 76 |
| hand down | 173k | **−14 %** | 17k | 59 |
| desk | 205k | +1 % | 27k | 64 |
| hand up | 299k | **+48 %** | 105k | 61 |
| desk | 213k | +5 % (still returning) | 79k | 64 |

0x82 follows the hand within seconds and comes back each time. More blood absorbs more light, so
**0x82 falls when blood volume rises** and rises when blood drains. The graphs draw it inverted, so
up = more blood. Sweat cannot change that fast or that much, so this is an optical blood signal, not
EDA. It is relative only: the ring's LED and gain settings fix the scale.

## What emotion did to it

In both calm/emotion/recover runs 0x82 fell during the emotion phase and came part way back in
recovery. By the hand-height result that means **more** blood in the finger during emotion:

| run | calm | emotion | recovery |
|---|---|---|---|
| calm 60 s / emotion 120 s / recover 60 s (figure) | 161k | 143k (−12 %) | 148k → 151k |
| calm / emotion / recover / wet / dry, 60 s each | 198k | 181k (−9 %) | 185k (+2 %) |
| emotion only, 120 s | – | 170k → 163k (−4 %) | – |

The pulse rose (62 → 91 bpm) and the PPG pulse size shrank by ~40 % at the same time.

**This is the open question.** The textbook stress response in the fingertip is the opposite:
vessels narrow, blood volume falls and 0x82 should rise. The emotion pattern (0x82 down, pulse size
down) looks instead like the hand-down phase, i.e. venous blood pooling. Possible explanations:

- the hand changed posture or pressed on something at the emotion prompt (the pulse-size spikes at
  60 s and 185 s in the first figure suggest the hand moved at both turns);
- tensing the hand or forearm muscles squeezed blood back into the finger veins;
- a real vascular response that differs from the classic picture for this person or this kind of
  emotion.

A run with the hand resting still on the desk the whole time, and ideally a reference sensor, is
needed to tell these apart. Until then the emotion effect on 0x82 is unconfirmed; the pulse rise is
the reliable emotion signal.

## Firmware dark frames: the regular bumps are not you

About every 9 s the firmware switches the LEDs off for one frame, probably to measure ambient light
or re-adjust LED brightness. In that frame channels 0x80, 0x81, 0x83 and 0x84 read about 0, 0x82
jumps by +70 %, and the next 0x84 frame holds the LED switching back on (4-10× the normal pulse
size). The events are 9.0 s apart to within ±0.05 s, every time, in every phase. Uncleaned, they show
up as spikes in 0x82 and pulse size together. `v80_eda_live.py` detects them (0x80 reading ~0) and
skips those frames.

## Caveats

- One person, one afternoon; two full emotion runs and one hand-height run.
- No reference sensor was worn. Which LED and photodiode 0x82 represents is not known.
- The first ~20 s of every run is the sensor settling and is left out of baselines.

## What does not give EDA on this ring

- **Raw impedance:** never sent over Bluetooth. Checked with the SDK, a sniff of the official app,
  and all 36 raw-data types of command 0xF3, idle and during the GSR and body-composition tests. The
  body-composition impedance is high-frequency (body water), so it would not follow sweat anyway.
- **"Skin moisture %":** the ring's GSR test (93 0A 01) lights the green LED and returns one finished
  number per test (~27 s). It took over the sensor for the whole test (no PPG meanwhile), zigzagged by
  ~15 points between consecutive tests and did not rise during emotion in our run.

## What the app calls these, and what we decode

The vendor app (H Band / H Ring) never shows the clinical words "EDA" or "GSR". It presents the GSR
test's result as wellness scores. The Polish UI labels the main one **"aktywacja współczulnego układu
nerwowego"** (sympathetic nervous system activation), alongside a mood / emotion score.

That sympathetic-activation value is exactly the byte our decoder reads as `sns_activation` (byte 8 of
the `93 0A` result), and in testing it matched the number the app displayed. So we reproduce the app's
own metric, not a derived guess:

| app label (PL) | app meaning | our decoded field | result byte |
|---|---|---|---|
| aktywacja współczulnego układu nerwowego | sympathetic nervous system activation | `sns_activation` | data[8] |
| (emocje / nastrój) | emotion / mood | `emotion` | data[5] |
| (wilgotność skóry) | skin moisture % | `skin_moisture` | data[6] |

**What we have not proven** (important): we read out the same finished bytes the app shows, and no
more. We do **not** know:

- the **formula** - how the firmware turns the raw impedance/optical samples into these numbers (the
  raw samples never leave the ring, so it is a black box);
- what the numbers **physically mean** - "aktywacja współczulnego układu nerwowego" is the app's
  *label* for byte 8; we proved we read that byte, not that its value is a valid measure of real
  sympathetic nervous-system activity. No independent reference (e.g. a lab EDA/HRV device) was ever
  compared against it.

Treat `cortisol` (data[9..10]) with particular caution: no ring can measure blood cortisol optically
or electrically, so that field is a vendor estimate, not a real hormone reading.

So the honest frame: we reverse-engineered the app's own output and reproduce it faithfully, but
whether these scores are physiologically meaningful is unproven and the algorithm behind them is
unknown. "EDA" is our scientific name for the impedance *modality*; it is not a claim that the ring's
score is a validated EDA measurement.

## Does the GSR test actually use impedance?

The ring has **three different measurements** that are easy to mix up:

| what | how | electrodes | what leaves over BLE |
|---|---|---|---|
| finger blood volume (ch 0x82, this doc) | **optical** (LED light into the finger) | none | raw stream, ~50 Hz, one hand |
| GSR / skin moisture % | **electrode skin impedance** (low power, local) | inner (under the ring) | finished score only, ~1 per 27 s |
| body composition / BMI | **electrode bioimpedance** (high freq, whole body) | inner **+ outer** (circuit through the other hand) | finished numbers only |

The "blood flow / blood volume" finding in this document is only about **channel 0x82**, the live
optical stream. It never meant the GSR or body-composition tests are optical. Those two are the
electrode measurements; this section is about the GSR one.


Most likely yes: the ring's GSR number is built on **electrode skin impedance**, not just the green
light. The evidence, all from the decompressed firmware plus the TI datasheet:

- The chip is a **TI AFE4950** (firmware string `TI4950_charge_led_start`). Per TI's datasheet its ECG
  chain "can also be used to continuously monitor the impedance between a pair of electrodes at low
  power". That electrode-pair impedance is the **only** impedance method the chip has, and it is the
  textbook basis of GSR / skin conductance.
- The firmware has a dedicated `ALG_GSR` algorithm (`GSR_Init`, `ALG_GSR RUN start/end`), separate
  from the PPG, SpO2 and blood-sugar algorithms.
- Its samples arrive through the **electrode (ECG) data path**: the receiver that handles multi-channel
  ECG samples also range-checks GSR samples (`gsr len error`, `gsr sample error`), i.e. GSR rides the
  same electrode front-end as the ECG, not the optical PPG path.
- Empirically, the moisture % followed **wetness of the skin under the ring** and ignored the outer
  electrode, which fits a local measurement across the **inner** electrodes (the ones pressed against
  the finger), while the whole-body bioimpedance test (body composition) is the one that needs the
  outer electrode to complete the circuit through the other hand.

The green LED is on during the test as well (the firmware has a combined `EcgGreenFlag` "ECG + green"
mode), so an optical channel probably runs alongside the impedance one. We never see the raw GSR
samples — only the finished score — so this is a strong inference from the sample path, the algorithm
and the chip's capabilities, not a direct measurement of the raw impedance.

**What this does not give us:** the impedance is measured and consumed on-chip. Only the finished
moisture / emotion / sympathetic numbers leave over Bluetooth (~one set per 27 s test), never the raw
conductance trace, so it cannot be used as a live EDA signal. See the list above.

## All four signals in one run (combined mode)

Running `v80_eda_live.py --moisture` alternates a GSR test with a PPG window, so one capture carries
**all four** readings: finger blood volume, pulse, PPG pulse size (the three optical signals), and the
GSR moisture %.

![One run with blood volume, pulse, PPG pulse size and GSR moisture](v80-combined-run.png)

*Calm / emotion / recover, ~6 min. Top three panels are the continuous optical signals; the bottom
panel is the GSR moisture score (one point per ~50 s). Grey bands mark the GSR tests.*

The figure also shows **why this combined mode is a compromise**: each GSR test takes the sensor for
~27 s (grey bands), during which there is no PPG, and the stream needs several seconds to settle again
afterwards. So the pulse trace is full of gaps (and the lone ~130 bpm point is a settling glitch, not a
real beat), and the blood-volume panel is dominated by restart transients. Moisture also zig-zags
(61 → 46 → 34 → 45 → 27 → 44 → 26) without tracking the phase.

For actually tracking emotion, run PPG **continuously** (no `--moisture`): that gives the clean
pulse-rise and blood-volume curves in the figures above. Use the combined mode only when you also want
the slow moisture number alongside.

## How the raw stream is reached

Commands (20-byte Veepoo frames on `F0080003`, after `A1` password + clock):

- `D0 01` (pulse engine) and `93 01 01 01` (ECG engine), then `F3 <type> 01` for types 1..8.
- Resend all three every ~8 s, or the engines stop.
- With the pulse engine alone only channel 0x80 streams; 0x82 needs both engines.

Frames arrive on `F0020002`: 242 bytes = `[channel 0x80..0x86][50 × signed 24-bit big-endian][0x80
padding][4-byte tail]`, about one frame per channel per second (50 samples/s).

| channel | behaviour | use |
|---|---|---|
| 0x83, 0x84 | large, pulsatile | pulse and pulse size |
| 0x80, 0x81 | slow, drift as the ring settles | pulse (0x80 also with the pulse engine alone) |
| 0x82 | slow light level, falls when blood volume rises | finger blood volume (relative) |
| 0x85 | ~0 ± 100 | ambient / noise |
| 0x86 | constant `2000, 2000, 200, 200, 30, 25, 0, 0, 300, 11, 11, …` | settings |

Types above 0x23 reach factory and calibration code and must not be sent.

## Running it

```
python -u v80_eda_live.py --phases CALM:90,EMOTION:90,RECOVER:120 -o v80_bv_run
python -u v80_eda_live.py --phases DESK:40,DOWN:40,DESK:40,UP:40,DESK:40 -o v80_hand_height
python -u v80_eda_live.py --moisture                     # alternate GSR tests and PPG windows
```

A live graph opens in its own window. Press Enter in the terminal, or any key in the graph window,
to mark a moment. Output: `<prefix>.csv` (per second), `<prefix>_raw.csv` (every frame),
`<prefix>.png`.

