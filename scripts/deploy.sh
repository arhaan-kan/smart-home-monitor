#!/usr/bin/env bash
#
# One-command deployment on a Raspberry Pi 5.
#   ./scripts/deploy.sh
#
set -euo pipefail

cd "$(dirname "$0")/.."
echo "Smart Home Environment Monitor — deploy"
echo "======================================="

# 1 — interfaces
echo
echo "[1/6] Checking I2C and SPI"
[ -e /dev/i2c-1 ]      || { echo "  /dev/i2c-1 missing. Enable I2C: sudo raspi-config"; exit 1; }
[ -e /dev/spidev0.0 ]  || { echo "  /dev/spidev0.0 missing. Enable SPI: sudo raspi-config"; exit 1; }
[ -e /dev/gpiochip0 ]  || { echo "  /dev/gpiochip0 missing."; exit 1; }
echo "  ok — i2c-1, spidev0.0, gpiochip0"

# 2 — config
echo
echo "[2/6] Configuration"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "  created .env from the example — edit the password before production"
else
  echo "  .env already present"
fi

# 3 — python deps
echo
echo "[3/6] Python dependencies"
pip install -r requirements.txt --break-system-packages --quiet
echo "  ok"

# 4 — containers
echo
echo "[4/6] Starting containers"
set -a; . ./.env; set +a
docker compose -f infra/docker-compose.yml up -d
echo "  waiting for PostgreSQL"
for i in $(seq 1 30); do
  if docker exec smarthome-db pg_isready -U "${DB_USER}" -d "${DB_NAME}" >/dev/null 2>&1; then
    echo "  ok — database accepting connections"; break
  fi
  sleep 2
  [ "$i" = "30" ] && { echo "  timed out waiting for PostgreSQL"; exit 1; }
done

# 5 — schema
echo
echo "[5/6] Applying schema"
docker exec -i smarthome-db psql -U "${DB_USER}" -d "${DB_NAME}" < db/schema.sql >/dev/null
echo "  ok — tables and indexes present"

# 6 — verify
echo
echo "[6/6] Sensor check"
timeout 25 python3 - <<'PY' || echo "  (sensor check skipped or timed out)"
import sys, logging
sys.path.insert(0, '.')
logging.basicConfig(level=logging.ERROR)
from collector.sensors import SensorHub
hub = SensorHub()
print(f"  {len(hub.available)} device(s): {', '.join(sorted(hub.available))}")
hub.cleanup()
PY

IP=$(hostname -I | awk '{print $1}')
cat <<MSG

Done.

  pgAdmin   http://${IP}:5050
  Grafana   http://${IP}:3000

Start collecting:
  python3 main.py

Install as a service so it survives reboot:
  ./scripts/install-service.sh
MSG
