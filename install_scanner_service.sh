#!/bin/bash
# Install the combined ES/NQ scanner from this checkout on a systemd host.
set -euo pipefail

repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
scanner_user="$(id -un)"
service=scalp_edge_scanner.service

cd "$repo_dir"
.venv/bin/python live_morning_scanner.py --help >/dev/null

sudo tee "/etc/systemd/system/$service" >/dev/null <<EOF
[Unit]
Description=Scalp Edge InsightSentry Morning Scanner (ES and NQ)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=$scanner_user
WorkingDirectory=$repo_dir
Environment=PYTHONUNBUFFERED=1
ExecStart=$repo_dir/.venv/bin/python $repo_dir/live_morning_scanner.py --mode live --symbol both --slippage 0.25
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
for legacy in scalp_edge_scanner_nq.service scalp_edge_scanner_es.service; do
  if [[ "$(systemctl show "$legacy" --property=LoadState --value)" == "loaded" ]]; then
    sudo systemctl disable --now "$legacy"
  fi
done

sudo systemctl enable "$service"
sudo systemctl restart "$service"
sudo systemctl is-active "$service"
