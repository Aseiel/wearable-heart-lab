"""Connect and print every GATT service/characteristic with its properties."""
import asyncio
import sys
from bleak import BleakClient

if len(sys.argv) < 2:
    sys.exit("usage: python services.py AA:BB:CC:DD:EE:FF")
ADDR = sys.argv[1]


async def main():
    async with BleakClient(ADDR, timeout=20.0) as c:
        print("connected", c.is_connected)
        for s in c.services:
            print(f"[svc] {s.uuid}  {s.description}")
            for ch in s.characteristics:
                print(f"   {ch.uuid}  {','.join(ch.properties)}")


asyncio.run(main())
