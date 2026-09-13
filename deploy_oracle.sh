#!/bin/bash
#
# deploy_oracle.sh
# Idempotent deployment script for scalp_edge live scanner on Oracle Cloud Ubuntu.
#
# Run this on a fresh Oracle Cloud Always Free Ubuntu VM (after SSH and cloning the repo).
#
# Usage:
#   chmod +x deploy_oracle.sh
#   ./deploy_oracle.sh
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
# How to get an Oracle Cloud instance:
# 1. Go to https://www.oracle.com/cloud/free/
# 2. Sign up (free tier, you'll need a credit card for verification but won't be charged for Always Free resources).
# 3. In the OCI Console:
#    - Create a compartment (optional but recommended).
#    - Go to Compute > Instances > Create Instance.
#    - Image: Ubuntu 24.04 (or 22.04)
#    - Shape: VM.Standard.A1.Flex (Always Free eligible - up to 4 OCPU / 24GB RAM shared across 2 instances).
#    - Networking: Select VCN, subnet with public IP.
#    - Add your SSH public key (generate with ssh-keygen if needed).
#    - Create.
# 4. SSH in: ssh -i your_key ubuntu@INSTANCE_PUBLIC_IP
# 5. git clone git@github.com:rbhat/scalp_edge.git  (or https)
# 6. cd scalp_edge
# 7. ./deploy_oracle.sh
#
# After deploy:
# - Edit .env with your Databento key.
# - sudo systemctl restart scalp_edge_scanner_nq
# - sudo systemctl restart scalp_edge_scanner_es
# - Check status: sudo systemctl status scalp_edge_scanner_nq
# - Logs: journalctl -u scalp_edge_scanner_nq -f
#
# To make it strictly "come online at time" (start/stop the service):
# Add cron or use systemd timers (example in comments below).
#
# The services will auto-start on boot.

set -e

echo "=== scalp_edge Oracle Cloud Deployment (idempotent) ==="

# Update system
echo "Updating system packages..."
sudo apt-get update -y
sudo apt-get upgrade -y
sudo apt-get install -y git python3 python3-venv python3-pip curl

# Clone or update repo (assumes you're in the repo dir or it will clone)
REPO_DIR="/home/ubuntu/scalp_edge"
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

# Create systemd service for NQ
echo "Setting up systemd service for NQ..."
sudo tee /etc/systemd/system/scalp_edge_scanner_nq.service > /dev/null << 'EOF'
[Unit]
Description=Scalp Edge Live Morning Scanner (NQ)
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/scalp_edge
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py --mode live --symbol NQ --slippage 0.25
Restart=always
RestartSec=30
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Create systemd service for ES
echo "Setting up systemd service for ES..."
sudo tee /etc/systemd/system/scalp_edge_scanner_es.service > /dev/null << 'EOF'
[Unit]
Description=Scalp Edge Live Morning Scanner (ES)
After=network.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/scalp_edge
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py --mode live --symbol ES --slippage 0.25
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
    sudo tee /etc/logrotate.d/scalp_edge > /dev/null << 'EOF'
/home/ubuntu/scalp_edge/logs/*.log {
    daily
    rotate 14
    compress
    missingok
    notifempty
    create 0644 ubuntu ubuntu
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
echo "5. To make it strictly start only during market hours (even more efficient):"
echo "   You can add systemd timers or cron jobs."
echo "   Example cron (edit with crontab -e):"
echo "   15 13 * * 1-5 /home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py --mode live --symbol NQ --slippage 0.25  # 9:15 AM ET (UTC-4/5)"
echo "   (Adjust timezone; the script itself will sleep outside the window anyway.)"
echo ""
echo "The script is designed to be very low CPU when outside the active windows (it sleeps or only runs the subscription during ~9:15-11:30 ET window + position monitoring to 16:00 ET)."
