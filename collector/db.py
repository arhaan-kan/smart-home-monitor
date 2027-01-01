"""
PostgreSQL persistence and threshold alerting.

Every value reaches the database through a parameterised query. The SQL
statement and the data travel separately, so a value can never be
interpreted as SQL. That is what makes injection impossible rather than
merely unlikely.

A small connection pool is used rather than one connection per write.
Opening a TCP connection and authenticating every 30 seconds would be
wasteful and slow.
"""

import os
import logging
from contextlib import contextmanager

from psycopg2 import pool as pgpool
from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger(__name__)

# (low, high) — outside this range raises a WARNING
THRESHOLDS = {
    'temperature':     (15.0, 35.0),
    'humidity':        (20.0, 80.0),
    'air_quality_ppm': (0,    600),
    'sound_level':     (0,    80),
}

_pool = None


def init_pool(minconn=1, maxconn=3):
    global _pool
    if _pool is not None:
        return _pool
    _pool = pgpool.SimpleConnectionPool(
        minconn, maxconn,
        host     = os.getenv('DB_HOST', 'localhost'),
        port     = os.getenv('DB_PORT', '5432'),
        dbname   = os.getenv('DB_NAME', 'sensordata'),
        user     = os.getenv('DB_USER', 'pi'),
        password = os.getenv('DB_PASSWORD'),
    )
    log.info("Connection pool ready (%s-%s)", minconn, maxconn)
    return _pool


@contextmanager
def cursor():
    """Borrow a connection, yield a cursor, always return the connection."""
    if _pool is None:
        init_pool()
    conn = _pool.getconn()
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _pool.putconn(conn)


def close_pool():
    global _pool
    if _pool is not None:
        _pool.closeall()
        _pool = None
        log.info("Connection pool closed")


INSERT_READING = """
    INSERT INTO sensor_readings
        (location, temperature, humidity, pressure, altitude,
         light_lux, air_quality_ppm, sound_level,
         smoke_detected, flame_detected, motion_detected)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    RETURNING id
"""


def save_reading(data, location='Living Room'):
    """Persist one reading. Returns the new row id."""
    with cursor() as cur:
        cur.execute(INSERT_READING, (
            location,
            data.get('temperature'),     data.get('humidity'),
            data.get('pressure'),        data.get('altitude'),
            data.get('light_lux'),       data.get('air_quality_ppm'),
            data.get('sound_level'),
            data.get('smoke_detected'),  data.get('flame_detected'),
            data.get('motion_detected'),
        ))
        return cur.fetchone()[0]


INSERT_ALERT = """
    INSERT INTO alerts (reading_id, alert_type, severity, message, sensor_value)
    VALUES (%s, %s, %s, %s, %s)
"""


def check_alerts(data, reading_id=None):
    """Evaluate thresholds, persist any alerts, return them."""
    found = []

    if data.get('flame_detected'):
        found.append(('FLAME', 'CRITICAL',
                      'Flame detected by KY-026 infrared sensor', None))

    if data.get('smoke_detected'):
        found.append(('SMOKE', 'DANGER',
                      'Smoke or combustible gas detected by MQ2', None))

    for key, (low, high) in THRESHOLDS.items():
        value = data.get(key)
        if value is None:
            continue
        if value < low:
            found.append((f'{key.upper()}_LOW', 'WARNING',
                          f'{key} below range: {value} (min {low})', value))
        elif value > high:
            found.append((f'{key.upper()}_HIGH', 'WARNING',
                          f'{key} above range: {value} (max {high})', value))

    if found:
        with cursor() as cur:
            for alert_type, severity, message, value in found:
                cur.execute(INSERT_ALERT,
                            (reading_id, alert_type, severity, message, value))
        for _, severity, message, _ in found:
            log.warning("[%s] %s", severity, message)

    return found
