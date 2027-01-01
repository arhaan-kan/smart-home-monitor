"""
Standalone sensor verification. No database required.

    python3 tests/test_sensors.py

Run this after any wiring change, before starting the collector.
"""

import sys
import time
import logging

sys.path.insert(0, '.')
logging.basicConfig(level=logging.INFO, format='%(levelname)s — %(message)s')

from collector.sensors import SensorHub

EXPECTED = ['bme280', 'bh1750', 'dht22', 'mcp3008', 'mq135',
            'mq2_analog', 'mq2_digital', 'max9814', 'pir', 'ky026', 'buzzer']


def row(label, value, unit='', width=15):
    shown = f"{value}{unit}" if value is not None else "not available"
    return f"  {label:<{width}} {shown}"


def main():
    print("Sensor verification\n" + "=" * 48)
    hub = SensorHub()

    print(f"\nAvailable ({len(hub.available)}):")
    for name in EXPECTED:
        mark = "ok " if name in hub.available else "-- "
        print(f"  {mark} {name}")

    missing = [n for n in EXPECTED if n not in hub.available]
    if missing:
        print(f"\nMissing: {', '.join(missing)}")

    print("\nReading every 3 seconds. Ctrl+C to stop.\n")

    try:
        while True:
            d = hub.read()
            print("-" * 48)
            print(row("Temperature", d['temperature'], " C"))
            print(row("Humidity",    d['humidity'], " %"))
            print(row("Pressure",    d['pressure'], " hPa"))
            print(row("Light",       d['light_lux'], " lux"))
            print(row("Air quality", d['air_quality_ppm'], " raw"))
            print(row("Sound",       d['sound_level'], " %"))
            print(row("Smoke",       "DETECTED" if d['smoke_detected'] else "clear"))
            print(row("Flame",       "DETECTED" if d['flame_detected'] else "clear"))
            print(row("Motion",      "yes" if d['motion_detected'] else "no"))
            time.sleep(3)
    except KeyboardInterrupt:
        print("\nStopped")
    finally:
        hub.cleanup()


if __name__ == '__main__':
    main()
