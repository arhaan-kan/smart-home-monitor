"""
MQ sensor baseline capture.

The raw ADC value is a voltage, not a concentration. Converting to ppm
honestly requires R0 — the sensor's resistance in clean air — measured
over a long run in a well-ventilated room, plus a per-gas curve from
the datasheet.

This script records the baseline so that conversion becomes possible.

    python3 scripts/calibrate.py --hours 24
"""

import sys
import time
import json
import argparse
from datetime import datetime

sys.path.insert(0, '.')
from collector.sensors import SensorHub


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--hours', type=float, default=24)
    ap.add_argument('--out', default='mq_baseline.json')
    args = ap.parse_args()

    hub = SensorHub()
    if 'mcp3008' not in hub.available:
        print("MCP3008 unavailable — cannot calibrate")
        return 1

    print(f"Recording baseline for {args.hours} hours.")
    print("Keep the room well ventilated and free of solvents.\n")

    end = time.time() + args.hours * 3600
    mq135, mq2 = [], []

    try:
        while time.time() < end:
            r = hub.raw_analog()
            mq135.append(r['mq135'])
            mq2.append(r['mq2'])
            remaining = (end - time.time()) / 3600
            print(f"  {len(mq135):5} samples · {remaining:5.2f}h left · "
                  f"MQ135 {r['mq135']:4}  MQ2 {r['mq2']:4}   ",
                  end="\r", flush=True)
            time.sleep(10)
    except KeyboardInterrupt:
        print("\nInterrupted — saving what was collected")
    finally:
        hub.cleanup()

    if not mq135:
        print("No samples collected")
        return 1

    result = {
        'recorded_at': datetime.now().isoformat(),
        'samples': len(mq135),
        'mq135': {'mean': round(sum(mq135)/len(mq135), 1),
                  'min': min(mq135), 'max': max(mq135)},
        'mq2':   {'mean': round(sum(mq2)/len(mq2), 1),
                  'min': min(mq2), 'max': max(mq2)},
    }
    with open(args.out, 'w') as fh:
        json.dump(result, fh, indent=2)

    print(f"\n\nSaved to {args.out}")
    print(f"  MQ135 baseline: {result['mq135']['mean']}")
    print(f"  MQ2   baseline: {result['mq2']['mean']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
