"""Run from your project root:  python check_setup.py [ICAO]"""
import sys

from airports.database import get_airport_info
from airports.groundnet_loader import find_fg_groundnet

icao = (sys.argv[-1] if len(sys.argv) > 1 else "").upper() or None
if not icao:
    print("Usage: python check_setup.py <ICAO>")
    sys.exit(1)

print(f"groundnet file: {find_fg_groundnet(icao) or 'NOT FOUND -> AI traffic will not spawn'}")
for r in get_airport_info(icao)["runways"]:
    print(f"{r['id']:>3}  end {r['lat']:.5f}, {r['lon']:.5f}  hdg {r['heading']:.1f}  len {r['length_m']:.0f} m")
