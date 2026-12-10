"""V80 raw AFE stream via the 0xF3 Set-RawDataType command (type 0x08 = all channels).
Each 242-byte ECG-channel frame = [chan 0x80..0x86][79x 3-byte BE signed samples, 0x80-padded][4B tail].
Prints a live per-channel table (mean + % change vs baseline) so you can see which channel tracks
skin contact / moisture (the EDA-like signal). Logs every frame to CSV."""
import asyncio, sys, time, csv, statistics
sys.path.insert(0, r'D:\mt200')
import veepoo
from bleak import BleakScanner, BleakClient

ADDR = sys.argv[1] if len(sys.argv)>1 else "C0:0B:FE:A3:6E:14"
OUT  = sys.argv[2] if len(sys.argv)>2 else r"D:\mt200\v80_raw_stream.csv"
RAWTYPE = int(sys.argv[3],16) if len(sys.argv)>3 else 0x08
PAD = -8355712  # 0x808080 as signed 24-bit = padding sentinel

def s24(b):
    v = int.from_bytes(b,'big'); return v-(1<<24) if v & 0x800000 else v

def decode(frame):
    ch = frame[0]; body = frame[1:238]
    sm = [s24(body[i:i+3]) for i in range(0,len(body)-2,3)]
    sm = [x for x in sm if x != PAD]
    return ch, sm

def ts(): return time.strftime("%H:%M:%S")

async def main():
    dev = None
    for i in range(40):
        dev = await BleakScanner.find_device_by_address(ADDR, timeout=12.0)
        if dev: break
        print(f"scan {i+1}: not found...")
    if not dev:
        print("RING NOT FOUND — free it from the phone / wake it"); return
    import os
    csvf=open(OUT,"w",newline=""); cw=csv.writer(csvf,delimiter=";")
    cw.writerow(["t","phase","chan","mean","n","min","max"]); csvf.flush()
    nrows=[0]; baseline={}; latest={}
    PHASES=[(0,"warmup"),(10,"DRY-1"),(30,"WET"),(50,"DRY-2"),(70,"STARTLE"),(85,"done")]
    t_start=[None]
    def phase():
        if t_start[0] is None: return "warmup"
        el=time.time()-t_start[0]
        cur="warmup"
        for sec,name in PHASES:
            if el>=sec: cur=name
        return cur
    def on_ecg(_h, data):
        b=bytes(data)
        if len(b)>=238 and 0x80<=b[0]<=0x86:
            ch,sm = decode(b)
            if sm:
                m=statistics.fmean(sm)
                latest[ch]=(m, len(sm), min(sm), max(sm))
                baseline.setdefault(ch, m)
                cw.writerow([f"{time.time():.3f}",phase(),f"0x{ch:02x}",f"{m:.1f}",len(sm),min(sm),max(sm)])
                csvf.flush(); nrows[0]+=1

    async with BleakClient(dev, timeout=25.0) as c:
        await c.start_notify(veepoo.ECG_NOTIFY, on_ecg)
        async def send(b): await c.write_gatt_char(veepoo.WRITE, b, response=False)
        await send(veepoo.pwd_confirm_frame()); await asyncio.sleep(0.6)
        await send(veepoo.frame(veepoo.OP_READ_BATTERY)); await asyncio.sleep(0.4)
        await send(veepoo.frame(veepoo.OP_HR_REALTIME, 1)); await asyncio.sleep(0.4)  # PPG engine
        await send(veepoo.frame(0x93, 1, 1, 1)); await asyncio.sleep(0.4)             # ECG engine (raw trigger)
        for pt in range(1, RAWTYPE+1):               # prime: cumulative enable
            await send(veepoo.frame(0xF3, pt, 0x01)); await asyncio.sleep(0.25)
        t_start[0]=time.time()
        INSTR={"DRY-1":"hold still, dry skin","WET":">>> WET the ring finger + outer electrode NOW <<<",
               "DRY-2":"dry it off, hold still","STARTLE":">>> take a sharp breath / clench <<<","done":"DONE - Ctrl-C"}
        print(f"{ts()} streaming raw 0x{RAWTYPE:02x}. Follow the phase prompts:")
        try:
            k=0
            while True:
                await asyncio.sleep(1.0)
                k+=1
                if k%8==0:
                    await send(veepoo.frame(veepoo.OP_HR_REALTIME, 1))
                    await send(veepoo.frame(0x93, 1, 1, 1))
                    await send(veepoo.frame(0xF3, RAWTYPE, 0x01))
                cells=[]
                for ch in sorted(latest):
                    m,n,mn,mx = latest[ch]
                    b0 = baseline.get(ch,m) or 1
                    d = (m-baseline.get(ch,m))/abs(b0)*100 if b0 else 0
                    cells.append(f"0x{ch:02x}:{m:>10.0f}({d:+5.1f}%)")
                ph=phase(); note=INSTR.get(ph,"")
                print(f"{ts()} [{ph:7}] {note}")
                print(f"         " + "  ".join(cells))
        except (KeyboardInterrupt, asyncio.CancelledError):
            pass
        finally:
            try:
                await send(veepoo.frame(0xF3, RAWTYPE, 0x00))
                await send(veepoo.frame(0x93, 1, 2, 0))
                await send(veepoo.frame(veepoo.OP_HR_REALTIME, 0))
                await c.stop_notify(veepoo.ECG_NOTIFY)
            except Exception: pass
    try: csvf.close()
    except Exception: pass
    print(f"{ts()} stopped; {nrows[0]} frames -> {OUT}")

asyncio.run(main())
