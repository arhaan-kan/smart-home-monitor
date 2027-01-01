"""
Anomaly detection using an Isolation Forest.

Why unsupervised
----------------
Supervised learning needs labelled examples of every class. Abnormal
household conditions are rare by definition and cannot be produced on
demand, so a labelled set is not obtainable. Isolation Forest instead
learns the shape of normal data and flags whatever sits apart from it.

How it works
------------
The model builds an ensemble of trees, each partitioning the data on a
randomly chosen feature at a randomly chosen split point. A point that
differs from the bulk of the data is isolated in fewer splits, so its
average path length across the ensemble is shorter. That becomes the
anomaly score.

Hour of day is included as a feature so the model learns context.
Bright light at 03:00 is anomalous in a way that bright light at noon
is not, and no threshold on light alone can express that.

    python3 ml/anomaly.py --train      # after 24h+ of collection
    python3 ml/anomaly.py              # score the last hour
"""

import os
import sys
import pickle
import logging
import argparse
from datetime import datetime, timedelta, timezone

import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.preprocessing import StandardScaler

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from collector.db import cursor, init_pool, close_pool

log = logging.getLogger('anomaly')

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          'anomaly_model.pkl')

FEATURES = ['temperature', 'humidity', 'pressure',
            'light_lux', 'air_quality_ppm', 'sound_level', 'hour']

CONTAMINATION     = 0.05
MIN_TRAINING_ROWS = 500


def load_readings(hours):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    sql = """
        SELECT id, recorded_at, temperature, humidity, pressure,
               light_lux, air_quality_ppm, sound_level
        FROM sensor_readings
        WHERE recorded_at > %s
          AND temperature IS NOT NULL
        ORDER BY recorded_at ASC
    """
    with cursor() as cur:
        cur.execute(sql, (since,))
        rows = cur.fetchall()
        cols = [c[0] for c in cur.description]

    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        return df

    df['hour'] = pd.to_datetime(df['recorded_at']).dt.hour
    for col in FEATURES:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    return df


def prepare(df):
    present = [c for c in FEATURES if c in df.columns]
    X = df[present].copy()
    X = X.fillna(X.median(numeric_only=True))
    return X.values, present


def train(days=7):
    df = load_readings(hours=days * 24)

    if len(df) < MIN_TRAINING_ROWS:
        print(f"Only {len(df)} rows — need at least {MIN_TRAINING_ROWS}.")
        print("Let the collector run longer before training.")
        return False

    X, cols = prepare(df)
    scaler   = StandardScaler()
    X_scaled = scaler.fit_transform(X)

    model = IsolationForest(n_estimators=100,
                            contamination=CONTAMINATION,
                            random_state=42, n_jobs=-1)
    model.fit(X_scaled)

    with open(MODEL_PATH, 'wb') as fh:
        pickle.dump({'model': model, 'scaler': scaler, 'features': cols,
                     'trained': datetime.now(timezone.utc).isoformat(),
                     'n_rows': len(df)}, fh)

    print(f"Trained on {len(df)} readings across {days} days")
    print(f"Features: {', '.join(cols)}")
    print(f"Saved to {MODEL_PATH}")
    return True


def load_model():
    if not os.path.exists(MODEL_PATH):
        return None
    with open(MODEL_PATH, 'rb') as fh:
        return pickle.load(fh)


def describe(row):
    """Human-readable reason, so a flagged row is actionable."""
    reasons = []
    t, h  = row.get('temperature'), row.get('humidity')
    aq, s = row.get('air_quality_ppm'), row.get('sound_level')
    lx    = row.get('light_lux')
    hr    = int(row.get('hour', 12))

    if pd.notna(t) and (t > 32 or t < 14):   reasons.append(f"temperature {t:.1f} C")
    if pd.notna(h) and (h > 82 or h < 18):   reasons.append(f"humidity {h:.0f}%")
    if pd.notna(aq) and aq > 650:            reasons.append(f"air quality {aq:.0f}")
    if pd.notna(lx) and lx > 500 and (hr < 6 or hr >= 23):
        reasons.append(f"light {lx:.0f} lux at {hr:02d}:00")
    if pd.notna(s) and s > 82:               reasons.append(f"sound {s:.0f}%")

    return " · ".join(reasons) if reasons else "unusual combination of readings"


INSERT_ANOMALY = """
    INSERT INTO anomalies (reading_id, anomaly_score, description)
    VALUES (%s, %s, %s)
    ON CONFLICT DO NOTHING
"""


def detect(hours=1):
    saved = load_model()
    if saved is None:
        print("No trained model. Run with --train first.")
        return

    df = load_readings(hours=hours)
    if df.empty:
        print("No readings in the requested window.")
        return

    X, _     = prepare(df)
    X_scaled = saved['scaler'].transform(X)
    preds    = saved['model'].predict(X_scaled)
    scores   = saved['model'].score_samples(X_scaled)

    flagged = [(int(df.iloc[i]['id']), float(sc), describe(df.iloc[i]))
               for i, (p, sc) in enumerate(zip(preds, scores)) if p == -1]

    if flagged:
        with cursor() as cur:
            for rid, score, text in flagged:
                cur.execute(INSERT_ANOMALY, (rid, round(score, 5), text))
        print(f"{len(flagged)} anomaly(ies) in {len(df)} readings:\n")
        for rid, score, text in flagged:
            print(f"  reading {rid}  score {score:+.3f}  {text}")
    else:
        print(f"No anomalies in {len(df)} readings.")


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description="Isolation Forest anomaly detection")
    ap.add_argument('--train', action='store_true', help="train a new model")
    ap.add_argument('--days',  type=int, default=7, help="training window in days")
    ap.add_argument('--hours', type=int, default=1, help="detection window in hours")
    args = ap.parse_args()

    logging.basicConfig(level=logging.WARNING)
    init_pool()
    try:
        train(days=args.days) if args.train else detect(hours=args.hours)
    finally:
        close_pool()
