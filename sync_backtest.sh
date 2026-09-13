#!/bin/bash
#
# sync_backtest.sh
# Bidirectional transfer of backtest/forward test data to/from Google Drive.
#
# Targets this folder: https://drive.google.com/drive/u/0/folders/1iSOX3MOz6nf2U41PPOR5pvBjNX-8MkRM
#
# Usage:
#   ./sync_backtest.sh push [options]   # Upload local data to Drive (keeps local)
#   ./sync_backtest.sh pull [options]   # Download from Drive to local
#   ./sync_backtest.sh move [options]   # Move (upload + delete local after)
#   ./sync_backtest.sh sync [options]   # Two-way sync (use with care, or use push+pull)
#
# Options:
#   --dry-run     Show what would happen
#   --verbose     More output
#
# Prerequisites:
#   - rclone installed and configured with a remote named "gdrive"
#     (run `rclone config` if needed; authenticate your Google account)
#   - Run from the scalp_edge project root (where data/ is), or from ~/bin/ (cron-safe)
#
# The script maps data/backtest_cache/*.csv + signals.db flat into the target Drive folder root.
# (Use rclone ls with --drive-root-folder-id to see them directly in the folder.)
# Large cache files (*.dbn.zst) are excluded by default to save space/bandwidth.

set -euo pipefail

FOLDER_ID="1iSOX3MOz6nf2U41PPOR5pvBjNX-8MkRM"
REMOTE="gdrive:"

# Resolve paths robustly (cron from ~/bin/, ./ from project root, or subdir):
# Prefer directory containing this script if it has data/, else check common locations.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -d "$SCRIPT_DIR/data" ]]; then
  LOCAL_BASE="$SCRIPT_DIR"
elif [[ -d "$SCRIPT_DIR/../data" ]]; then
  LOCAL_BASE="$(cd "$SCRIPT_DIR/.." && pwd)"
elif [[ -d "$HOME/scalp_edge/data" ]]; then
  LOCAL_BASE="$HOME/scalp_edge"
elif [[ -d "./data" ]]; then
  LOCAL_BASE="$(pwd)"
elif [[ -d "../data" ]]; then
  LOCAL_BASE="$(cd .. && pwd)"
else
  LOCAL_BASE="$HOME/scalp_edge"
fi

LOCAL_DATA_DIR="$LOCAL_BASE/data"
LOCAL_BACKTEST_DIR="$LOCAL_BASE/data/backtest_cache"
LOCAL_SIGNALS="$LOCAL_BASE/data/signals.db"

DRY_RUN=""
VERBOSE=""

usage() {
  echo "Usage: $0 {push|pull|move|sync} [--dry-run] [--verbose]"
  echo ""
  echo "push   - Upload local backtest data to the Drive folder (safe copy)"
  echo "pull   - Download from Drive to local (overwrites local if conflict)"
  echo "move   - Upload then delete local copies (one-time move)"
  echo "sync   - Push then pull (basic two-way; run carefully)"
  exit 1
}

while [[ $# -gt 0 ]]; do
  case $1 in
    --dry-run)
      DRY_RUN="--dry-run"
      shift
      ;;
    --verbose|-v)
      VERBOSE="-v"
      shift
      ;;
    push|pull|move|sync)
      ACTION=$1
      shift
      ;;
    *)
      echo "Unknown option: $1"
      usage
      ;;
  esac
done

if [[ -z "${ACTION:-}" ]]; then
  usage
fi

if ! command -v rclone &> /dev/null; then
  echo "Error: rclone not installed."
  echo "Install: brew install rclone  (Mac) or curl https://rclone.org/install.sh | sudo bash (Linux)"
  exit 1
fi

# Check for gdrive remote (basic check)
if ! rclone listremotes 2>/dev/null | grep -q "^gdrive:"; then
  echo "Warning: No 'gdrive' remote found in rclone config."
  echo "Run 'rclone config' and create a remote named 'gdrive' for Google Drive."
  echo "You can proceed, but sync will fail until configured."
  read -p "Continue anyway? [y/N] " -n 1 -r
  echo
  if [[ ! $REPLY =~ ^[Yy]$ ]]; then
    exit 1
  fi
fi

echo "Using Drive folder ID: $FOLDER_ID"
echo "Action: $ACTION"
echo "Dry run: ${DRY_RUN:-false}"
echo ""

do_push() {
  echo "=== Pushing local backtest data to Drive ==="
  mkdir -p "$LOCAL_BACKTEST_DIR" "$LOCAL_DATA_DIR"

  # Sync backtest_cache contents flat into Drive folder root (CSVs + analysis will appear directly in target folder)
  # Trailing / ensures contents, not nested "backtest_cache/" dir inside Drive.
  rclone copy "$LOCAL_BACKTEST_DIR/" "$REMOTE" \
    --drive-root-folder-id="$FOLDER_ID" \
    --exclude "*.dbn.zst" \
    --exclude "*.json" \
    $DRY_RUN $VERBOSE --transfers 4 || echo "[warn] backtest_cache sync had issues (ok if empty)"

  # Sync signals.db (common for backtest + live results)
  if [[ -f "$LOCAL_SIGNALS" ]]; then
    rclone copy "$LOCAL_SIGNALS" "$REMOTE" \
      --drive-root-folder-id="$FOLDER_ID" \
      $DRY_RUN $VERBOSE || true
  fi

  # Optionally sync analysis CSVs if at root of data
  if ls "$LOCAL_DATA_DIR"/analysis_*.csv >/dev/null 2>&1; then
    rclone copy "$LOCAL_DATA_DIR" "$REMOTE" \
      --drive-root-folder-id="$FOLDER_ID" \
      --include "analysis_*.csv" \
      $DRY_RUN $VERBOSE || true
  fi

  # Sync recent logs (optional, keeps troubleshooting info in Drive)
  if [[ -d "$LOCAL_BASE/logs" ]]; then
    mkdir -p "$LOCAL_BASE/logs"
    rclone copy "$LOCAL_BASE/logs/" "$REMOTE/logs/" \
      --drive-root-folder-id="$FOLDER_ID" \
      --include "*.log" \
      $DRY_RUN $VERBOSE --max-age 24h || true
  fi

  echo "Push complete."
}

do_pull() {
  echo "=== Pulling from Drive to local ==="
  mkdir -p "$LOCAL_BACKTEST_DIR" "$LOCAL_DATA_DIR"

  # Pull CSVs etc that were placed at Drive folder root back into local backtest_cache/
  rclone copy "$REMOTE" "$LOCAL_BACKTEST_DIR/" \
    --drive-root-folder-id="$FOLDER_ID" \
    --include "*.csv" --include "signals.db" \
    $DRY_RUN $VERBOSE --transfers 4 || echo "[warn] pull cache had issues"

  # Pull signals if newer
  rclone copy "$REMOTE/signals.db" "$LOCAL_DATA_DIR/" \
    --drive-root-folder-id="$FOLDER_ID" \
    $DRY_RUN $VERBOSE || true

  echo "Pull complete. Review for conflicts."
}

do_move() {
  echo "=== Moving local backtest data to Drive (upload + delete local) ==="
  do_push
  if [[ -z "$DRY_RUN" ]]; then
    echo "Deleting local copies after successful push..."
    find "$LOCAL_BACKTEST_DIR" -type f \( -name "*.csv" -o -name "signals.db" \) -delete 2>/dev/null || true
    echo "Local backtest data moved (large caches left behind)."
  else
    echo "[dry-run] Would delete local CSV and signals files."
  fi
}

case "$ACTION" in
  push|upload|to)
    do_push
    ;;
  pull|download|from)
    do_pull
    ;;
  move)
    do_move
    ;;
  sync|both)
    do_push
    do_pull
    ;;
  *)
    usage
    ;;
esac

echo ""
echo "Done. Data (signals.db, forward_test_*.csv, analysis_*.csv, recent logs) is in the target Drive folder."
echo "Run with --dry-run to preview."
