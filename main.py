"""
Smart Home Environment Monitor — collection loop.

Reads every available sensor on a fixed interval, writes to PostgreSQL,
and evaluates alert thresholds. Runs until interrupted.

    python3 main.py

Runs on the host, not in Docker — it needs direct access to /dev/i2c-1,
/dev/spidev0.0 and /dev/gpiochip0. PostgreSQL, pgAdmin and Grafana run
in containers and are reached over localhost.
"""

import os
import sys
import time
import signal
import logging
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv

from collector.sensors import SensorHub
from collector.db import save_reading, check_alerts, init_pool, close_pool

load_dotenv()

INTERVAL = int(os.getenv('COLLECT_INTERVAL', '30'))
LOCATION = os.getenv('LOCATION', 'Living Room')
WARMUP   = int(os.getenv('MQ_WARMUP_SECONDS', '0'))

os.makedirs('logs', exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s — %(message)s',
    handlers=[
        RotatingFileHandler('logs/collector.log',
                            maxBytes=5_000_000, backupCount=3),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger('collector')

_running = True


def _stop(signum, frame):
    global _running
    _running = False
    log.info("Signal %s received — finishing current cycle", signum)


signal.signal(signal.SIGINT,  _stop)
signal.signal(signal.SIGTERM, _stop)


def summarise(d):
    def f(v, unit=''):
        return f"{v}{unit}" if v is not None else "--"
    flags = []
    if d.get('motion_detected'): flags.append('MOTION')
    if d.get('smoke_detected'):  flags.append('SMOKE')
    if d.get('flame_detected'):  flags.append('FLAME')
    tail = "  " + " ".join(flags) if flags else ""
    return (f"T {f(d.get('temperature'),'C')} · "
            f"H {f(d.get('humidity'),'%')} · "
            f"P {f(d.get('pressure'),'hPa')} · "
            f"L {f(d.get('light_lux'),'lx')} · "
            f"AQ {f(d.get('air_quality_ppm'))} · "
            f"S {f(d.get('sound_level'),'%')}{tail}")


def main():
    log.info("Starting — interval %ss, location '%s'", INTERVAL, LOCATION)

    init_pool()
    hub = SensorHub()

    if not hub.available:
        log.error("No sensors available — check wiring. Exiting.")
        close_pool()
        return 1

    if WARMUP > 0:
        log.info("MQ warm-up: waiting %ss for the heaters to stabilise", WARMUP)
        waited = 0
        while _running and waited < WARMUP:
            time.sleep(1)
            waited += 1

    cycle = 0
    try:
        while _running:
            started = time.monotonic()
            cycle += 1

            data = hub.read()
            log.info("#%d  %s", cycle, summarise(data))

            try:
                reading_id = save_reading(data, LOCATION)
                alerts = check_alerts(data, reading_id)

                if hub.buzzer and alerts:
                    worst = {a[1] for a in alerts}
                    if 'CRITICAL' in worst:
                        hub.buzzer.alert_critical()
                    elif 'DANGER' in worst:
                        hub.buzzer.alert_danger()

            except Exception as exc:
                # A database failure must not stop collection
                log.error("Persistence failed on cycle %d: %s", cycle, exc)

            # hold the interval regardless of how long the cycle took
            elapsed = time.monotonic() - started
            end_by  = time.monotonic() + max(0.0, INTERVAL - elapsed)
            while _running and time.monotonic() < end_by:
                time.sleep(0.2)

    finally:
        hub.cleanup()
        close_pool()
        log.info("Stopped after %d cycle(s)", cycle)

    return 0


if __name__ == '__main__':
    sys.exit(main())
