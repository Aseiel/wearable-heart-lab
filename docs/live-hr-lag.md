# Live heart rate: how far behind the chest strap do the watches run?

Measured on 2026-11-26 with `live_hr_lag.py`. The wearer sat still in front of a PC and wore the
Polar H10 together with one watch. A timer showed two one-minute windows, A and B. The wearer chose
one of them, without saying which, to watch an exciting video, and spent the other on something
neutral. The H10's heart rate comes from its own beat detector on a chest ECG, so it is the referee.

![Heart rate from the H10 and from each watch through the same two-minute test](live-hr-lag.png)

*Top: H10 and MT200 worn together. Bottom: H10 and E300DL worn together, in an earlier run of the
same test. Minute B (shaded) was the exciting one both times.*

## What the curves show

**The H10 shows the event as it happens.** Heart rate sat flat at 66-70 bpm through minute A. In
the first ten seconds of minute B it rose by about 10 bpm, and it climbed to about 90 by the end of
the minute. In the earlier run it jumped from 67 to 102 within seconds of minute B starting. The
beat-to-beat variability fell at the same time: RMSSD dropped from about 25-30 ms to about 10 ms
through minute B, then recovered right after it.

**The MT200 follows, about 13 s late.** Its curve has the same shape as the H10's. Shifted 13 s
earlier, it sits 2.6 bpm from the H10 on average across the test, against 3.5 bpm unshifted. Over the
whole recording, including the minutes after the test, the best shift is 9 s (3.2 bpm). The watch
smooths its number, so it trails more when the heart rate is changing fast. It also:

- reported a 75-77 bpm bump for about 15 s at the start of minute A that the H10 did not see,
  most likely a hand movement;
- overshot to 93 bpm just after the H10 had peaked at 91 and started to fall;
- wandered 10 bpm above the H10 for a while after the test.

So the MT200 shows that heart rate went up and roughly when, to about 15 s. It cannot place the
moment to the second, and it gives no beat intervals, so it cannot measure heart-rate variability.

**The E300DL did not follow at all.** Both of its live heart-rate outputs reported 65 bpm for the
whole recording: its own stream (`06 01`, every 2 s, 162 readings) and the standard Bluetooth heart
rate service (`2A37`, 32 readings). Meanwhile the H10 went from 65 to 102 and back. In this mode the watch
appears to repeat its last spot measurement rather than measure continuously. Do not use its live
stream to follow changes in heart rate.

## Lining a watch up with a video

When the recording position is known exactly (in VideoHighlighter, each reading is placed by OBS's
own recording clock), the watch's delay is the only error left. Subtract a fixed delay per device:
about 13 s for the MT200 when the heart rate is rising, from this test. It is an approximation: the
delay is longer during fast changes than at rest (about 5 s at rest on 2026-11-22). For timing to
the second, use the H10's beat intervals. Each one ends at a real heartbeat, so no shift is needed.

## Reproduce

```
python -u polar_h10.py -t 300 --no-ecg --hr-csv h10_pulse.csv --rr-csv h10_rr.csv
python -u mt200_veepoo_hr.py --hr-offset 1 -t 300 --hr-csv mt200_pulse.csv     # at the same time
python live_hr_lag.py --ref h10_pulse.csv --watch mt200_pulse.csv --watch-name MT200 --out lag.png
```

The recordings themselves stay on the PC: they are personal health data and `.gitignore` keeps
them out of the repository.
