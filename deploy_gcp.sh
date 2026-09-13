#!/bin/bash
#
# deploy_gcp.sh
# Idempotent deployment script for scalp_edge live scanner on Google Cloud Ubuntu.
#
# Run this on a fresh Google Cloud e2-micro Ubuntu VM (after gcloud compute ssh and cloning the repo).
#
# NOTE: This uses whatever GCP project is active. See launch_gcp_instance.sh for project advice.
#
# Usage:
#   chmod +x deploy_gcp.sh
#   ./deploy_gcp.sh
#
# It will:
# - Update system
# - Install dependencies (git, python3-venv, etc.)
# - Set up venv and install requirements
# - Create .env template (edit it with your key!)
# - Set up systemd services for NQ and ES scanners
# - Enable and start them (they will run 24/7 but script idles outside market hours)
#
# For the "come online at time" behavior: the live_morning_scanner.py already has
# logic to only subscribe and act during the active windows (9:15-11:50 ET approx).
# Outside that, it sleeps or exits the subscription loop, keeping CPU low.
#
# How to get a Google Cloud instance (free tier):
# 1. Ensure you have gcloud CLI configured (you do on your Mac).
# 2. Run ./launch_gcp_instance.sh locally (creates e2-micro in us-central1-a or similar free zone).
# 3. gcloud compute ssh scalp-edge-scanner --zone=us-central1-a
# 4. On the VM:
#    sudo apt update && sudo apt install -y git
#    git clone https://github.com/rbhat/scalp_edge.git
#    cd scalp_edge
#    ./deploy_gcp.sh
#
# After deploy:
# - Edit .env with your Databento key.
# - sudo systemctl restart scalp_edge_scanner_nq
# - sudo systemctl restart scalp_edge_scanner_es
# - Check status: sudo systemctl status scalp_edge_scanner_nq
# - Logs: journalctl -u scalp_edge_scanner_nq -f
#
# The services will auto-start on boot.
# GCP e2-micro is always-free tier eligible in supported regions.

set -e

echo "=== scalp_edge Google Cloud Deployment (idempotent, e2-micro free tier) ==="

# Update system
echo "Updating system packages..."
sudo apt-get update -y
sudo apt-get upgrade -y
sudo apt-get install -y git python3 python3-venv python3-pip curl

# Clone or update repo (assumes you're in the repo dir or it will clone)
REPO_DIR="$HOME/scalp_edge"
if [ ! -d "$REPO_DIR" ]; then
    echo "Cloning repo..."
    git clone https://github.com/rbhat/scalp_edge.git "$REPO_DIR" || git clone git@github.com:rbhat/scalp_edge.git "$REPO_DIR"
fi

cd "$REPO_DIR"

echo "Pulling latest changes..."
git pull || true

# Ensure runtime dirs exist
mkdir -p logs data
chmod 755 logs data || true

# Setup virtualenv
VENV_DIR=".venv"
if [ ! -d "$VENV_DIR" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
fi

echo "Installing dependencies..."
source "$VENV_DIR/bin/activate"
pip install --upgrade pip
pip install -r requirements.txt

# Setup .env if not exists
if [ ! -f .env ]; then
    echo "Creating .env template..."
    cat > .env << EOF
DATABENTO_API_KEY=your_databento_key_here
# Add other env vars if needed
EOF
    echo "⚠️  IMPORTANT: Edit .env and put your real Databento API key!"
else
    echo ".env already exists (not overwriting)."
fi

# Detect current user for systemd (GCP often uses your gcloud username)
CURRENT_USER=$(whoami)
CURRENT_HOME=$HOME

# Create systemd service for NQ
echo "Setting up systemd service for NQ..."
sudo tee /etc/systemd/system/scalp_edge_scanner_nq.service > /dev/null << EOF
[Unit]
Description=Scalp Edge Live Morning Scanner (NQ)
After=network.target

[Service]
Type=simple
User=$CURRENT_USER
WorkingDirectory=$CURRENT_HOME/scalp_edge
Environment=PYTHONUNBUFFERED=1
ExecStart=$CURRENT_HOME/scalp_edge/.venv/bin/python $CURRENT_HOME/scalp_edge/live_morning_scanner.py --mode live --symbol NQ --slippage 0.25
Restart=always
RestartSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Create systemd service for ES
echo "Setting up systemd service for ES..."
sudo tee /etc/systemd/system/scalp_edge_scanner_es.service > /dev/null << EOF
[Unit]
Description=Scalp Edge Live Morning Scanner (ES)
After=network.target

[Service]
Type=simple
User=$CURRENT_USER
WorkingDirectory=$CURRENT_HOME/scalp_edge
Environment=PYTHONUNBUFFERED=1
ExecStart=$CURRENT_HOME/scalp_edge/.venv/bin/python $CURRENT_HOME/scalp_edge/live_morning_scanner.py --mode live --symbol ES --slippage 0.25
Restart=always
RestartSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Reload systemd
sudo systemctl daemon-reload

# Enable services (will start on boot)
sudo systemctl enable scalp_edge_scanner_nq.service
sudo systemctl enable scalp_edge_scanner_es.service

# Start services (idempotent - if already running, this is fine)
sudo systemctl start scalp_edge_scanner_nq.service || true
sudo systemctl start scalp_edge_scanner_es.service || true

echo "✅ Services installed and started (or restarted if already running)."

# Optional: Setup log rotation (idempotent)
if [ ! -f /etc/logrotate.d/scalp_edge ]; then
    echo "Setting up log rotation..."
    sudo tee /etc/logrotate.d/scalp_edge > /dev/null << EOF
$CURRENT_HOME/scalp_edge/logs/*.log {
    daily
    rotate 14
    compress
    missingok
    notifempty
    create 0644 $CURRENT_USER $CURRENT_USER
    sharedscripts
    postrotate
        systemctl reload scalp_edge_scanner_nq scalp_edge_scanner_es > /dev/null 2>&1 || true
    endscript
}
EOF
fi

echo ""
echo "=== Deployment complete ==="
echo ""
echo "Next steps:"
echo "1. Edit .env with your real Databento key:"
echo "   nano .env"
echo ""
echo "2. Restart services after editing .env:"
echo "   sudo systemctl restart scalp_edge_scanner_nq"
echo "   sudo systemctl restart scalp_edge_scanner_es"
echo ""
echo "3. Check status:"
echo "   sudo systemctl status scalp_edge_scanner_nq"
echo "   sudo systemctl status scalp_edge_scanner_es"
echo ""
echo "4. View logs:"
echo "   journalctl -u scalp_edge_scanner_nq -f"
echo "   journalctl -u scalp_edge_scanner_es -f"
echo ""
echo "The services start on boot and the script itself only does real work during the morning windows."
