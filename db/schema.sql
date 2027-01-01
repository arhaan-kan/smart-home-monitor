-- Smart Home Environment Monitor — PostgreSQL schema
--   psql -h localhost -U pi -d sensordata -f db/schema.sql

CREATE TABLE IF NOT EXISTS sensor_readings (
    id               BIGSERIAL PRIMARY KEY,
    recorded_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    location         TEXT         NOT NULL DEFAULT 'Living Room',
    temperature      NUMERIC(5,2),      -- degrees C   (DHT22, else BME280)
    humidity         NUMERIC(5,2),      -- percent RH  (DHT22)
    pressure         NUMERIC(7,2),      -- hPa         (BME280)
    altitude         NUMERIC(7,2),      -- metres      (derived)
    light_lux        NUMERIC(9,2),      -- lux         (BH1750)
    air_quality_ppm  INTEGER,           -- raw ADC 0-1023, NOT calibrated ppm
    sound_level      INTEGER,           -- 0-100       (MAX9814 peak-to-peak)
    smoke_detected   BOOLEAN NOT NULL DEFAULT FALSE,
    flame_detected   BOOLEAN NOT NULL DEFAULT FALSE,
    motion_detected  BOOLEAN NOT NULL DEFAULT FALSE
);

COMMENT ON COLUMN sensor_readings.air_quality_ppm IS
  'Raw MCP3008 value 0-1023 from the MQ135. Not a calibrated concentration — '
  'true ppm requires R0 measured in clean air plus a per-gas datasheet curve.';

CREATE TABLE IF NOT EXISTS alerts (
    id            BIGSERIAL PRIMARY KEY,
    triggered_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reading_id    BIGINT REFERENCES sensor_readings(id) ON DELETE SET NULL,
    alert_type    TEXT NOT NULL,
    severity      TEXT NOT NULL
                  CHECK (severity IN ('CRITICAL','DANGER','WARNING')),
    message       TEXT NOT NULL,
    sensor_value  NUMERIC,
    acknowledged  BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS anomalies (
    id             BIGSERIAL PRIMARY KEY,
    detected_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reading_id     BIGINT REFERENCES sensor_readings(id) ON DELETE CASCADE,
    anomaly_score  NUMERIC(8,5) NOT NULL,
    description    TEXT
);

-- Grafana filters almost every query by time, so these matter.
-- At 30s intervals the table gains ~2,900 rows a day.
CREATE INDEX IF NOT EXISTS idx_readings_time  ON sensor_readings (recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_alerts_time    ON alerts          (triggered_at DESC);
CREATE INDEX IF NOT EXISTS idx_anomalies_time ON anomalies       (detected_at DESC);
