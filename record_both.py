"""
Record MT200 and E300DL at the same moment, then compare them (ECG on the E300DL as the referee).

    python -u record_both.py -t 120              # ECG on BOTH watches (the referee) + each watch's own HR
    python -u record_both.py -t 600 --hr-only    # optical HR only on both (no referee, agreement only)
    python -u record_both.py -t 600 --hr-only --h10-ecg   # watches optical, Polar H10 chest ECG as referee
                                                          # (the H10 keeps contact while you move)

ECG on both at once: each watch measures between its back (your wrist) and its electrode (a finger of
the OTHER hand). Watch A on the left wrist, watch B on the right: right finger on A, left finger on B.

One Windows Bluetooth adapter holds both connections. Phone Bluetooth off - each watch takes one
connection. Everything lands in a session_<date>_<time> folder next to this script.
"""
import argparse
import datetime as dt
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent


def main(a):
    out = HERE / f"session_{dt.datetime.now():%Y-%m-%d_%H%M}"
    out.mkdir(exist_ok=True)
    py = sys.executable
    mt = [py, "-u", str(HERE / "mt200_veepoo_hr.py"), "-t", str(a.time), "--hr-offset", "1",
          "-o", str(out / "mt200_raw.csv"), "--hr-csv", str(out / "mt200_pulse.csv")]
    if not a.hr_only:
        mt += ["--ecg-csv", str(out / "mt200_ecg.csv")]
    mt += ["-a", a.mt200] if a.mt200 else []
    e8 = [py, "-u", str(HERE / "e300dl_ycbt.py"), "-t", str(a.time), "--quiet",
          "-o", str(out / "e300dl_raw.csv"), "--hr-csv", str(out / "e300dl_pulse.csv"),
          "--ecg-csv", str(out / "e300dl_ecg.csv"), "--hr" if a.hr_only else "--ecg"]
    e8 += ["-a", a.e300dl] if a.e300dl else []

    h1 = [py, "-u", str(HERE / "polar_h10.py"), "-t", str(a.time + 10), "--quiet",
          "--ecg-csv", str(out / "h10_ecg.csv"), "--hr-csv", str(out / "h10_pulse.csv"),
          "--rr-csv", str(out / "h10_rr.csv")] + ([] if a.h10_ecg else ["--no-ecg"])

    jobs = [("E300DL", e8, "e300dl.log"), ("MT200", mt, "mt200.log")]
    if a.h10 or a.h10_ecg:
        jobs.append(("H10", h1, "h10.log"))
    print(f"Session: {out}  ({', '.join(j[0] for j in jobs)})")
    procs = []
    # E300DL first: it can take longest to find; the MT200 and H10 connect quickly.
    for name, cmd_, log in jobs:
        procs.append((name, subprocess.Popen(cmd_, stdout=open(out / log, "w", encoding="utf-8"),
                                             stderr=subprocess.STDOUT)))
    try:
        for _, p_ in procs:
            p_.wait()
    except KeyboardInterrupt:
        for _, p_ in procs:
            p_.terminate()
    print("  ".join(f"{n} exit {p_.returncode}" for n, p_ in procs) + "  (logs in the session folder)")

    cmd = [py, str(HERE / "compare_watches.py"), "-o", str(out / "comparison")]
    if (out / "mt200_pulse.csv").exists():
        cmd += ["--mt200", str(out / "mt200_pulse.csv")]
    if (out / "e300dl_pulse.csv").exists():
        cmd += ["--e300dl", str(out / "e300dl_pulse.csv")]
    if (out / "h10_pulse.csv").exists():
        cmd += ["--h10", str(out / "h10_pulse.csv")]
    for flag, name in (("--ecg", "e300dl_ecg.csv"), ("--mt200-ecg", "mt200_ecg.csv"), ("--h10-ecg", "h10_ecg.csv")):
        f = out / name
        if (flag == "--h10-ecg" or not a.hr_only) and f.exists() and f.stat().st_size > 100:
            cmd += [flag, str(f)]
    subprocess.run(cmd)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Record MT200 + E300DL together and compare")
    p.add_argument("-t", "--time", type=int, default=120, help="recording length [s]")
    p.add_argument("--hr-only", action="store_true", help="optical HR on both watches instead of ECG")
    p.add_argument("--mt200", help="MT200 address (default: scan for 'MT200')")
    p.add_argument("--e300dl", help="E300DL address (default: scan for 'E300DL')")
    p.add_argument("--h10", action="store_true", help="also record the Polar H10 (HR + RR)")
    p.add_argument("--h10-ecg", action="store_true", help="also record the Polar H10 with its ECG")
    main(p.parse_args())
