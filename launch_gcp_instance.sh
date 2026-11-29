#!/bin/bash
#
# launch_gcp_instance.sh
# Provisions a Google Cloud free-tier e2-micro VM for scalp_edge live scanner.
#
# Run this locally on your machine (where gcloud is configured).
# You already have GCP creds.
#
# NOTE ON GCP PROJECT:
#   It's better to create a dedicated project (e.g. "scalp-edge") for isolation
#   and easy cleanup later. Project IDs cannot contain underscores (use hyphens).
#   To create one:
#     gcloud projects create scalp-edge --name="scalp_edge"
#     gcloud config set project scalp-edge
#   Reusing your current project is also fine with no major downsides.
#   This script always uses whatever project is currently active in gcloud.
#
# Usage:
#   chmod +x launch_gcp_instance.sh
#   ./launch_gcp_instance.sh
#
# Defaults to a free-tier eligible zone (us-central1-a).
# Uses e2-micro (always free tier eligible in supported regions).
#
# This script is now self-contained:
#   - Creates the VM (if needed)
#   - Automatically SSHs in and performs full setup:
#     clone, venv, requirements, .env (copies local if present), systemd services
#   - Starts the NQ + ES scanners
#
# No separate deploy script or manual scp/ssh steps required.

set -e

INSTANCE_NAME="scalp-edge-scanner"
ZONE="${GCP_ZONE:-us-central1-a}"
MACHINE_TYPE="e2-micro"
IMAGE_FAMILY="ubuntu-2404-lts-amd64"
IMAGE_PROJECT="ubuntu-os-cloud"
BOOT_DISK_SIZE="30GB"
BOOT_DISK_TYPE="pd-standard"

echo "=== scalp_edge Google Cloud Deployment (free tier e2-micro) ==="

echo "Resolving latest Ubuntu 24.04 LTS image from $IMAGE_PROJECT..."
IMAGE=$(gcloud compute images describe-from-family "$IMAGE_FAMILY" \
  --project "$IMAGE_PROJECT" \
  --format="value(name)" 2>/dev/null)

if [ -z "$IMAGE" ]; then
  echo "Trying alternative family name..."
  IMAGE_FAMILY="ubuntu-2404-lts-amd64"
  IMAGE=$(gcloud compute images describe-from-family "$IMAGE_FAMILY" \
    --project "$IMAGE_PROJECT" \
    --format="value(name)" 2>/dev/null)
fi

if [ -z "$IMAGE" ]; then
  echo "Falling back to listing latest 24.04 image..."
  IMAGE=$(gcloud compute images list \
    --project "$IMAGE_PROJECT" \
    --filter="family:ubuntu-2404-lts-amd64" \
    --limit=1 \
    --format="value(name)" 2>/dev/null)
fi

if [ -z "$IMAGE" ]; then
  echo "ERROR: Could not find a suitable Ubuntu 24.04 image."
  echo "Try: gcloud compute images list --project=ubuntu-os-cloud --filter='family:ubuntu-2404' --limit=5"
  exit 1
fi
echo "Using image: $IMAGE"
echo "Instance: $INSTANCE_NAME"
echo "Zone: $ZONE"
echo "Type: $MACHINE_TYPE (free tier)"
echo ""

# Check if instance exists
if gcloud compute instances describe "$INSTANCE_NAME" --zone="$ZONE" &>/dev/null; then
    echo "Instance $INSTANCE_NAME already exists in $ZONE."
    IP=$(gcloud compute instances describe "$INSTANCE_NAME" --zone="$ZONE" --format='get(networkInterfaces[0].accessConfigs[0].natIP)')
    echo "External IP: $IP"
else
    echo "Creating instance..."
    gcloud compute instances create "$INSTANCE_NAME" \
        --zone="$ZONE" \
        --machine-type="$MACHINE_TYPE" \
        --image="$IMAGE" \
        --image-project="$IMAGE_PROJECT" \
        --boot-disk-size="$BOOT_DISK_SIZE" \
        --boot-disk-type="$BOOT_DISK_TYPE" \
        --scopes="https://www.googleapis.com/auth/cloud-platform" \
        --quiet

    echo "Waiting for instance to be ready..."
    gcloud compute instances wait "$INSTANCE_NAME" --zone="$ZONE" --for=RUNNING

    IP=$(gcloud compute instances describe "$INSTANCE_NAME" --zone="$ZONE" --format='get(networkInterfaces[0].accessConfigs[0].natIP)')
    echo ""
    echo "✅ Instance created!"
    echo "External IP: $IP"
fi

echo ""
echo "Deploying setup to the VM automatically (self-contained)..."

# Deploy committed code from origin.
gcloud compute ssh "$INSTANCE_NAME" --zone="$ZONE" --command '
  set -e
  REPO_DIR="$HOME/scalp_edge"
  if [ ! -d "$REPO_DIR" ]; then
    git clone https://github.com/rbhat/scalp_edge.git "$REPO_DIR" || git clone git@github.com:rbhat/scalp_edge.git "$REPO_DIR"
  fi
  cd "$REPO_DIR"
  git pull --ff-only
  mkdir -p logs data
' --quiet

if [ -f .env ]; then
  echo "Copying local InsightSentry configuration into the VM..."
  STAGING_DIR=$(gcloud compute ssh "$INSTANCE_NAME" --zone="$ZONE" --quiet --command 'mktemp -d')
  gcloud compute scp .env "$INSTANCE_NAME:$STAGING_DIR/scanner.env" --zone="$ZONE" --quiet
  gcloud compute ssh "$INSTANCE_NAME" --zone="$ZONE" --quiet --command \
    "install -m 600 '$STAGING_DIR/scanner.env' ~/scalp_edge/.env && rm '$STAGING_DIR/scanner.env' && rmdir '$STAGING_DIR'"
fi

# Run the rest of the setup (venv, pip, systemd, etc.)
# Use $(cat <<'REMOTE_SCRIPT' ...) to safely embed the remote script containing single quotes,
# while keeping $VARs unexpanded locally so they expand on the remote shell.
gcloud compute ssh "$INSTANCE_NAME" --zone="$ZONE" --command "$(cat << 'REMOTE_SCRIPT'
  set -e
  echo "=== Remote setup starting on GCP VM ==="

  cd "$HOME/scalp_edge"

  sudo apt-get update -y
  sudo apt-get install -y python3 python3-venv python3-pip curl unzip

  # Install rclone for Google Drive sync
  if ! command -v rclone &> /dev/null; then
    echo "Installing rclone..."
    curl -O https://downloads.rclone.org/rclone-current-linux-amd64.zip
    unzip rclone-current-linux-amd64.zip
    cd rclone-*-linux-amd64
    sudo cp rclone /usr/bin/
    sudo chown root:root /usr/bin/rclone
    sudo chmod 755 /usr/bin/rclone
    cd ..
    rm -rf rclone-*-linux-amd64 rclone-current-linux-amd64.zip
  fi

  VENV_DIR=".venv"
  if [ ! -d "$VENV_DIR" ]; then
    echo "Creating virtual environment..."
    python3 -m venv "$VENV_DIR"
  fi

  echo "Installing dependencies..."
  source "$VENV_DIR/bin/activate"
  pip install --upgrade pip
  pip install -r requirements.txt

  if [ ! -f .env ]; then
    echo "Creating .env template..."
    (umask 077 && cat > .env) << "EENV"
INSIGHTSENTRY_API_KEY=your_insightsentry_key_here
# Add other env vars if needed
EENV
    echo "⚠️  IMPORTANT: Edit .env on the VM (nano .env) and put your real InsightSentry API key!"
  fi

  CURRENT_USER=$(whoami)
  CURRENT_HOME=$HOME

  bash install_scanner_service.sh

  # Optional logrotate
  if [ ! -f /etc/logrotate.d/scalp_edge ]; then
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
        systemctl reload scalp_edge_scanner > /dev/null 2>&1 || true
    endscript
}
EOF
  fi

  mkdir -p "$CURRENT_HOME/bin" "$CURRENT_HOME/scalp_edge/logs" "$CURRENT_HOME/.config/rclone"
  install -m 755 sync_backtest.sh "$CURRENT_HOME/bin/sync_backtest.sh"

  # Install/repair cron idempotently (strip prior entries for this script, use ET-adjusted UTC hours: 12-22 covers 9-16 ET year-round)
  # Note: VM clock is UTC; trading logic inside scanner + sync is driven by ET (America/New_York)
  (crontab -l 2>/dev/null | grep -v 'sync_backtest.sh' || true; echo "*/15 12-22 * * 1-5 $CURRENT_HOME/bin/sync_backtest.sh push >> $CURRENT_HOME/scalp_edge/logs/drive_sync.log 2>&1") | crontab -

  echo ""
  echo "=== Deployment complete on VM ==="
  echo ""
  echo "Next:"
  echo "  - If .env needs editing: nano $CURRENT_HOME/scalp_edge/.env"
  echo "  - Restart services: sudo systemctl restart scalp_edge_scanner"
  echo "  - Status: sudo systemctl status scalp_edge_scanner"
  echo "  - Logs: journalctl -u scalp_edge_scanner -f"
  echo ""
  echo "Google Drive sync setup (required for results to appear in your folder):"
  echo "  1. On your Mac (or here), run: rclone config"
  echo "  2. Create a new remote named exactly 'gdrive' and authenticate with your Google account"
  echo "  3. Copy the config to the VM (one-time):"
  echo "     gcloud compute scp ~/.config/rclone/rclone.conf scalp-edge-scanner:~/.config/rclone/ --zone=us-central1-a"
  echo "  4. A sync script is at ~/bin/sync_backtest.sh (uses your specific folder ID 1dcP25TeQ5_OV8HrCuMGB2TcvsJ8-jWgv)"
  echo "  5. Cron (idempotent on re-run) runs */15 12-22 * * 1-5 (UTC equiv of ~8:45-17:45 ET to cover market)"
  echo ""
  echo "The VM will run the scanners 24/7 (idles outside ET market hours)."
REMOTE_SCRIPT
)" 2>&1

echo ""
echo "✅ Full self-contained deployment finished!"
echo "Connect with: gcloud compute ssh $INSTANCE_NAME --zone=$ZONE"
echo "Monitor logs with the command shown above."
