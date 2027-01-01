#!/usr/bin/env bash
#
# Install the collector as a systemd service so it starts on boot and
# restarts if it crashes.
#   ./scripts/install-service.sh
#
set -euo pipefail

cd "$(dirname "$0")/.."
PROJECT_DIR="$(pwd)"
RUN_USER="$(whoami)"
UNIT=/etc/systemd/system/smarthome-collector.service

echo "Installing smarthome-collector.service"
echo "  project : ${PROJECT_DIR}"
echo "  user    : ${RUN_USER}"

sudo tee "${UNIT}" >/dev/null <<UNITFILE
[Unit]
Description=Smart Home Environment Monitor collector
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${PROJECT_DIR}
ExecStart=/usr/bin/python3 ${PROJECT_DIR}/main.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

# MQ heaters need time to settle after a cold boot
Environment=MQ_WARMUP_SECONDS=300

[Install]
WantedBy=multi-user.target
UNITFILE

sudo systemctl daemon-reload
sudo systemctl enable smarthome-collector
sudo systemctl restart smarthome-collector

sleep 3
sudo systemctl status smarthome-collector --no-pager || true

cat <<MSG

Installed.

  status   sudo systemctl status smarthome-collector
  logs     journalctl -u smarthome-collector -f
  stop     sudo systemctl stop smarthome-collector
  disable  sudo systemctl disable smarthome-collector
MSG
