"""List nearby BLE devices with name, address, RSSI and advertised services."""
import asyncio
from bleak import BleakScanner


async def main():
    found = await BleakScanner.discover(timeout=10.0, return_adv=True)
    rows = sorted(found.values(), key=lambda da: -(da[1].rssi or -999))
    for d, adv in rows:
        name = adv.local_name or d.name or "?"
        print(f"{d.address}  rssi={adv.rssi:>4}  {name!r:30}  {', '.join(adv.service_uuids)}")


asyncio.run(main())
