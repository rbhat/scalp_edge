# Remote Deployment Guide

## Google Cloud Platform (GCP)

This is the recommended way to run the live scanners persistently in the cloud (after issues with Oracle).

### Quick Start

1. Ensure you have a local `.env` with your real `DATABENTO_API_KEY`.

2. Run the self-contained launcher (re-run anytime to repair/ update code, cron, services):

   ```bash
   chmod +x launch_gcp_instance.sh
   ./launch_gcp_instance.sh
   ```

   - Creates (or reuses) an `e2-micro` VM in a free-tier zone (default `us-central1-a`).
   - Clones the repo, sets up venv + dependencies.
   - **Copies your local `.env` automatically** to the VM at `~/scalp_edge/.env`.
   - **scp's latest live_morning_scanner.py + src/ + monitoring/ + sync_backtest.sh** (git alone would be stale for untracked/modified files).
   - Creates/restarts systemd services for NQ and ES live scanners (Restart=always, PYTHONUNBUFFERED=1, absolute paths).
   - Installs rclone and sets up `~/bin/sync_backtest.sh` + weekday cron (idempotent) for Google Drive.

3. SSH in to verify:

   ```bash
   gcloud compute ssh scalp-edge-scanner --zone=us-central1-a
   sudo systemctl status scalp_edge_scanner_nq scalp_edge_scanner_es
   journalctl -u scalp_edge_scanner_nq -n 50 --no-pager | cat
   ```

### Editing the Databento Key (and ensuring it gets copied)

**Best way (auto-copied):**

Edit **locally first** before running the launcher:

```bash
nano .env
```

Ensure at least:

```
DATABENTO_API_KEY=your_real_key_here
```

Then run `./launch_gcp_instance.sh`. The script will scp it to `~/scalp_edge/.env` on the VM.

**After the VM is deployed:**

```bash
gcloud compute ssh scalp-edge-scanner --zone=us-central1-a

cd ~/scalp_edge
nano .env

sudo systemctl restart scalp_edge_scanner_nq scalp_edge_scanner_es
```

### Google Drive Sync for Backtest / Forward Test Data

All forward/backtest data (signals.db, forward_test_*.csv, analysis_*.csv, recent logs) is synced to:

https://drive.google.com/drive/u/0/folders/1iSOX3MOz6nf2U41PPOR5pvBjNX-8MkRM

#### Setup (one-time, after VM is up)

The deployment installs rclone and creates `~/bin/sync_backtest.sh` + a cron (re-running launcher fixes cron).

To activate:

1. On your Mac, install rclone if needed:

   ```bash
   brew install rclone
   ```

2. Configure a remote named exactly `gdrive`:

   ```bash
   rclone config
   ```
   - New remote → name: `gdrive`
   - Type: `drive`
   - Authenticate with Google.
   - (The script uses `--drive-root-folder-id` to target the exact folder above.)

3. Copy the config to the VM (one-time; re-run scp if you reconfig):

   ```bash
   gcloud compute scp ~/.config/rclone/rclone.conf scalp-edge-scanner:~/.config/rclone/ --zone=us-central1-a
   ```

4. Test from the VM:

   ```bash
   gcloud compute ssh scalp-edge-scanner --zone=us-central1-a
   ~/bin/sync_backtest.sh push --dry-run
   ~/bin/sync_backtest.sh push
   # Verify what is in the Drive target (from VM):
   rclone ls "gdrive:" --drive-root-folder-id=1iSOX3MOz6nf2U41PPOR5pvBjNX-8MkRM
   ```

Cron (installed/updated by launcher): `*/15 12-22 * * 1-5` (UTC hours covering ET 9-16 trading, year round). Runs `sync_backtest.sh push`. Logs: `~/scalp_edge/logs/drive_sync.log`.

Re-run launcher on Mac anytime: it scps fresh code, restarts services, repairs crontab (no duplicates).

You can also run manually:

```bash
~/bin/sync_backtest.sh push
```

**What gets synced (with structure preserved):**

- `data/signals.db`
- `data/backtest_cache/forward_test_*.csv`
- `data/backtest_cache/analysis*.csv`
- Recent `logs/*.log` files

See `sync_backtest.sh --help` for push/pull/move options (bidirectional support).

### Results on the VM

- Paper trades / signals (from live windows): `~/scalp_edge/data/signals.db`
- Forward/backtest outputs: `~/scalp_edge/data/backtest_cache/*.csv`
- Logs: `~/scalp_edge/logs/`

All appear in the Drive folder (CSVs + signals.db at folder root, logs/ sub) via `~/bin/sync_backtest.sh push` or cron. No nesting of backtest_cache/ subdir thanks to sync logic.

### Pulling data locally (if needed)

```bash
gcloud compute scp scalp-edge-scanner:~/scalp_edge/data/signals.db ./data/ --zone=us-central1-a
gcloud compute scp "scalp-edge-scanner:~/scalp_edge/data/backtest_cache/*" ./data/backtest_cache/ --recurse --zone=us-central1-a
```

### Notes

- Services auto-start on boot and only do real work during ET market hours.
- The script (launch_gcp_instance.sh) is fully self-contained.
- For the historical forward test harness, use `python backtest_morning.py` (formerly forward_test_morning.py) locally or on the VM; results will sync via the Drive script.

See also `sync_backtest.sh` for standalone use (works on Mac too if rclone is configured).