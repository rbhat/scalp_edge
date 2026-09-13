# Deploying scalp_edge to Oracle Cloud (Always Free Tier)

This guide walks through deploying the live morning OR 5min scanners (NQ + ES) to a free Oracle Cloud Ubuntu VM.

**Behavior:**
- Entry signals generated **only inside the morning windows** (Set2: 9:30-11:30 ET after 15min OR; Set1: 10:00-11:30 after 30min OR).
- Once in a position: **hold until TP (1.5R / 2.5R), SL (OR low), or EOD flat at 16:00 ET**. No overnight positions.
- Script keeps a light Databento subscription during regular trading hours (approx 9:00-16:30 ET) to monitor open positions, then exits cleanly after ~16:15 ET.
- CPU is very low outside active hours (subscription idles or loop sleeps).
- Paper signals + resolutions logged to `data/signals.db`.
- Services auto-restart on boot or crash (`Restart=always`).

## 1. Get a Free Oracle Cloud Instance

1. Go to [https://www.oracle.com/cloud/free/](https://www.oracle.com/cloud/free/)
2. Sign up / log in with your Oracle account (you'll need to verify with a credit card — you will **not** be charged for Always Free resources).
3. In the OCI Console (top-left ☰ hamburger menu):

   **Start here:**
   - ☰ → **Compute** → **Instances**
   - Click the big blue **Create Instance** button.

### Image selection (this is where most people get stuck)
- Scroll down to the **Image and shape** section.
- Click **Change image** (or **Edit** next to the image preview).
- In the image selector:
  - Click **Ubuntu** (on the left).
  - Choose **Canonical Ubuntu 24.04** (recommended: **Canonical Ubuntu 24.04 Minimal** or **Canonical Ubuntu 24.04 Minimal aarch64** for the ARM shape).
- Click **Select Image**.

### Shape
- Still in **Image and shape**, click **Change shape**.
- Under **Shape series**, select **Ampere**.
- Choose **VM.Standard.A1.Flex** (this is the Always Free eligible one).
- Drag the sliders to use as much as you want (up to 4 OCPU / 24 GB RAM total for free tier).
- Click **Select shape**.

### Networking — Public IP (the deep part — exact clicks)
In the **Networking** section (sometimes labeled **Primary VNIC information**):

**Recommended easy path for first time:**
- Under **Primary network**, select **Create new virtual cloud network**.
- Give it a name like `scalp-edge-vcn`.
- It will create a public subnet for you.

**Or (even cleaner):**
- Before or during instance creation, go to ☰ → **Networking** → **Virtual cloud networks** → **Start VCN Wizard** → choose **Create VCN with Internet Connectivity**. Then come back to Create Instance and select that VCN.

**Critical Public IP setting:**
- Find **Subnet** and pick a **public subnet** (it will usually say "public").
- Look for the section **Primary VNIC IP addresses** (or just below the subnet selector).
- **Private IPv4 address**: Leave as **Automatically assign private IPv4 address**.
- **Public IPv4 address**: **Check the box for "Automatically assign public IPv4 address"**.

This checkbox is the one that actually gives you the public IP you can SSH to.

- **SSH keys**: Under **Add SSH keys**, select **Paste public SSH key** and paste the contents of your `~/.ssh/id_ed25519.pub` (generate one locally if needed with `ssh-keygen -t ed25519`).

4. Click **Create** at the bottom.

5. Wait until the instance shows **Running** (green).

6. On the instance details page you will see the **Public IP** address listed.

7. SSH in:
   ```bash
   ssh -i ~/.ssh/your_key ubuntu@YOUR_PUBLIC_IP
   ```

**Tip:** If you don't see a public IP after creation, go to the instance → **Attached VNICs** (in the Resources list) → click the primary VNIC → **IPv4 Addresses** and assign one there (but it's much better to check the box during creation).

### "Out of capacity for shape VM.Standard.A1.Flex" (all ADs)

This is extremely common with the Always Free Ampere shape. Capacity appears and disappears throughout the day.

**Quick console workaround:**
- In the Create Instance form, change the **Availability domain** (try AD-1, AD-2, AD-3) and click Create again.
- Keep retrying every few minutes.

**Best solution: Use the retry script (recommended)**

We added `launch_oracle_a1.sh` that uses the OCI CLI and automatically retries across all availability domains.

#### Step-by-step: `oci setup config` (fixes "Invalid OCID format")

You need this for the script to talk to Oracle.

1. Install CLI (one time):
   ```bash
   brew install oci-cli
   # or
   bash -c "$(curl -L https://raw.githubusercontent.com/oracle/oci-cli/master/scripts/install/install.sh)"
   ```

2. **Get the correct OCIDs** (this is where most people paste wrong values):

   **Tenancy OCID:**
   - Top right → click your **Profile icon**
   - Click **Tenancy: <your-tenancy-name>**
   - Copy the long value under **Tenancy Information** that starts with `ocid1.tenancy...`

   **User OCID:**
   - Top right → click your **Profile icon**
   - Click **User Settings** (or your name)
   - Copy the value that starts with `ocid1.user...`

3. Run the wizard:
   ```bash
   oci setup config
   ```

   Answer like this:
   - Config file location → just press Enter
   - **User OCID** → paste the `ocid1.user...` one (no extra spaces)
   - **Tenancy OCID** → paste the `ocid1.tenancy...` one
   - Region → enter the **region identifier** (not the friendly name).  
  "US East (Ashburn)" in the console = `us-ashburn-1` (the main one).  
  Enter `us-ashburn-1` unless you specifically see your VCN only under `us-ashburn-2`.
   - When it asks about the key → choose **Generate a new key pair** (easiest)
   - Accept the defaults for the rest

4. After it finishes, it will show you a public key. You usually need to:
   - Go back to **User Settings → API Keys**
   - Add the public key it generated (or follow the exact instruction the wizard prints).

5. Test it works (the plain `oci iam user get` needs a parameter):
   ```bash
   USER_ID=$(grep '^user=' ~/.oci/config | head -1 | cut -d= -f2 | tr -d ' ')
   oci iam user get --user-id $USER_ID
   ```
   It should show your user details without error.

6. Verify the config works:
   ```bash
   oci iam user get
   ```

7. Check / edit the launcher script (I pre-set VCN_NAME="scalp_edge_ven" and REGION="us-ashburn-1"):
   ```bash
   nano launch_oracle_a1.sh
   ```
   Confirm `SSH_PUB_KEY` points to your actual `.pub` file.

8. Run the launcher (it will keep retrying on capacity errors):
   ```bash
   chmod +x launch_oracle_a1.sh
   ./launch_oracle_a1.sh
   ```

When it succeeds it will print the **Public IP**.

Then SSH in as `ubuntu` user with your private key and run `./deploy_oracle.sh` on the new instance.

### Common Problem: "Automatically assign public IPv4 address" is grayed out / can't toggle

This is a **very common** OCI UI quirk.

**Cause:** When you choose "Create new public subnet" *inside* the Create Instance form, Oracle often doesn't fully set up the Internet Gateway. The UI then treats the subnet as not eligible for public IPs, so the toggle stays disabled.

**Fix 1 — Recommended (do this first)**

1. Cancel the current instance creation (or leave the tab).
2. Go to:
   - ☰ (hamburger) → **Networking** → **Virtual cloud networks**
3. Click **Start VCN Wizard**.
4. Select **Create VCN with Internet Connectivity**.
5. Give it a name (e.g. `scalp-edge-vcn`), leave other defaults, and finish the wizard.
   - This creates a proper VCN + **public subnet** + Internet Gateway + correct route rules.
6. Now go back to **Compute → Instances → Create Instance**.
7. In the **Networking** section:
   - **Primary network** → **Select existing virtual cloud network**
   - Pick the VCN you just created.
   - **Subnet** → select the one that has "public" in the name (usually something like `public-subnet-...`)
   - Now scroll to **Primary VNIC IP addresses** — the **"Automatically assign public IPv4 address"** checkbox should be enabled. Check it.

**Fix 2 — Assign public IP after the instance is created (quick & dirty)**

You can launch the instance even with the toggle off, then add the public IP afterward:

1. Finish creating the instance (it will have only a private IP).
2. Wait until it shows **Running**.
3. Click the instance name to open details.
4. In the left sidebar (or under Resources), click **Attached VNICs**.
5. Click the name of the **Primary VNIC**.
6. Under Resources, click **IPv4 Addresses**.
7. Find your private IP row, click the three dots **⋮** → **Edit** (or "Assign public IP address").
8. Choose **Ephemeral public IP** (or create a reserved one) and save.
9. The public IP will appear shortly on the main instance page.

After you have the public IP, SSH in as `ubuntu@YOUR_PUBLIC_IP` and run the deploy script.

## 2. Prepare the Instance

On the VM:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git
```

Clone the repo (use the same command you use locally):

```bash
git clone git@github.com:rbhat/scalp_edge.git
cd scalp_edge
```

## 3. Run the Deploy Script

The repo includes an **idempotent** deploy script:

```bash
chmod +x deploy_oracle.sh
./deploy_oracle.sh
```

What it does (safe to re-run any time):
- Updates system packages
- Installs git, python3-venv, curl, pip, etc.
- Clones (or pulls) the repo into `/home/ubuntu/scalp_edge`
- Creates `.venv` (if needed) and `pip install -r requirements.txt` (includes `databento`)
- Creates `.env` template (if none exists)
- Creates + enables two systemd services:
  - `scalp_edge_scanner_nq.service`
  - `scalp_edge_scanner_es.service`
- Starts the services
- Sets up logrotate for `logs/*.log` (harmless if you don't use file logs)

**Note**: 
- Data caches in `data/backtest_cache/*.dbn.zst` (for 3-week high preload) are included via git.
- `data/signals.db` (and its table) will be created automatically on first paper trade log.
- `logs/` and `data/` directories are ensured by the deploy script.

## 4. Configure Your Databento Key

Edit the `.env` file:

```bash
nano .env
```

Add (at minimum):

```
DATABENTO_API_KEY=your_real_key_here
```

Save and exit.

## 5. Restart the Services

After editing `.env` (or after code changes):

```bash
sudo systemctl restart scalp_edge_scanner_nq
sudo systemctl restart scalp_edge_scanner_es
```

You can restart just one:

```bash
sudo systemctl restart scalp_edge_scanner_nq
```

## 6. Check Status

```bash
sudo systemctl status scalp_edge_scanner_nq
sudo systemctl status scalp_edge_scanner_es
```

You should see `Active: active (running)`.

## 7. What Runs

Each service runs (example for NQ):

```bash
/home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py \
  --mode live --symbol NQ --slippage 0.25
```

Same for ES (just change `--symbol ES`).

These are defined in:
- `/etc/systemd/system/scalp_edge_scanner_nq.service`
- `/etc/systemd/system/scalp_edge_scanner_es.service`

## 8. Viewing Logs (Primary: systemd journal)

All stdout/stderr from the scanners goes to the journal:

```bash
# Live tail NQ (recommended during market hours)
sudo journalctl -u scalp_edge_scanner_nq -f

# Same for ES
sudo journalctl -u scalp_edge_scanner_es -f

# Last 200 lines (no follow)
sudo journalctl -u scalp_edge_scanner_nq -n 200 --no-pager

# Search for interesting events
sudo journalctl -u scalp_edge_scanner_nq --no-pager | grep -E "(LIVE SIGNAL|RESOLVED|eod_close|SIGNAL|Error|Past EOD)"
```

**Key things to look for in logs**:
- `*** LIVE SIGNAL ***` — entry generated inside window
- `Position resolved:` or `RESOLVED` — TP, SL, or target hit
- `eod_close` — forced flat at 16:00 ET
- `Past EOD, shutting down for today.` — clean exit after 16:15
- `ERROR: No Databento...` — missing/wrong key in .env
- `Subscribed. Waiting for live data...`

**File logs** (`logs/morning_*.log`): These are created by macOS launchd plists. On Oracle they are not automatically written unless you enhance the unit files with `StandardOutput=file:...`. Journal is the authoritative source on Oracle.

## 9. Restarting / Stopping / Starting Services

```bash
# Restart (after .env edit, code update, or to pick up changes)
sudo systemctl restart scalp_edge_scanner_nq
sudo systemctl restart scalp_edge_scanner_es

# Stop (e.g. for maintenance)
sudo systemctl stop scalp_edge_scanner_nq
sudo systemctl stop scalp_edge_scanner_es

# Start
sudo systemctl start scalp_edge_scanner_nq
sudo systemctl start scalp_edge_scanner_es

# Status (shows Active, recent logs snippet, PID)
sudo systemctl status scalp_edge_scanner_nq
sudo systemctl status scalp_edge_scanner_es

# Reload systemd after manually editing .service files
sudo systemctl daemon-reload
```

Services have `Restart=always` + `RestartSec=30`, so they come back automatically on crash or reboot.

## 10. Making It Run Only During Market Hours (Optional)

The live scanner is designed for low idle cost:
- Subscribes and processes only during ~9:00–16:30 ET (to support position monitoring to EOD).
- Exits cleanly after 16:15 ET (`Past EOD, shutting down...`).
- The next day the `Restart=always` (or cron) brings it back.

**If you prefer the service to be completely stopped outside hours**, use cron or systemd timers instead of (or in addition to) the always-on services.

Example (edit with `crontab -e`):

```cron
# Weekdays 9:15 AM ET (13:15 UTC during EDT; adjust offset as needed)
15 13 * * 1-5 /home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py --mode live --symbol NQ --slippage 0.25 >> /home/ubuntu/scalp_edge/logs/cron_nq.log 2>&1 &
15 13 * * 1-5 /home/ubuntu/scalp_edge/.venv/bin/python /home/ubuntu/scalp_edge/live_morning_scanner.py --mode live --symbol ES --slippage 0.25 >> /home/ubuntu/scalp_edge/logs/cron_es.log 2>&1 &
```

The script itself will still exit after the window. You can also `systemctl stop` the services after hours if desired.

The default systemd services (set up by the script) are the simplest "always available + low CPU" option.

## 11. Daily Monitoring & Checking Results (10 AM ET + EOD)

### At ~10:00 AM ET (during/after first window)
```bash
# 1. Quick service health
sudo systemctl status scalp_edge_scanner_nq --no-pager
sudo systemctl status scalp_edge_scanner_es --no-pager

# 2. Watch live output
sudo journalctl -u scalp_edge_scanner_nq -f

# 3. Check recent signals (from inside the VM)
cd /home/ubuntu/scalp_edge
python -c '
import sqlite3, pandas as pd
from datetime import datetime, timezone
conn = sqlite3.connect("data/signals.db")
df = pd.read_sql("SELECT created_at, symbol, direction, entry_price, notes FROM signals ORDER BY created_at DESC LIMIT 20", conn)
print(df.to_string())
conn.close()
'
```

### At EOD (~16:15 ET or next morning)
Look in journal for resolutions:
```bash
sudo journalctl -u scalp_edge_scanner_nq -n 100 --no-pager | cat
sudo journalctl -u scalp_edge_scanner_es -n 100 --no-pager | cat
```

Query today's outcomes (signals + resolutions):
```bash
cd /home/ubuntu/scalp_edge
python -c '
import sqlite3, pandas as pd
conn = sqlite3.connect("data/signals.db")
df = pd.read_sql("""
  SELECT created_at, symbol, direction, entry_price, notes
  FROM signals
  ORDER BY created_at DESC
  LIMIT 30
""", conn)
print(df.to_string())
conn.close()
'
```

**Useful notes patterns to search**:
- `LIVE SIGNAL` — entry
- `RESOLVED stopped/target2/target1`
- `eod_close` — forced exit at 16:00
- `morning_or:` — setup reason

### All paper results live in one place
`data/signals.db` (SQLite). Both live scanner and `backtest_morning.py` append here. No separate "live results" file.

Other artifacts:
- Analysis CSVs: `data/backtest_cache/analysis_set{1,2}_*.csv`
- Forward test CSVs: `data/backtest_cache/forward_test_*.csv` (mostly from mac runs)

## 12. Updating the Deployment

1. SSH in
2. `cd /home/ubuntu/scalp_edge && git pull`
3. (Optional) re-run `./deploy_oracle.sh` — it is safe and idempotent
4. Restart the scanners:
   ```bash
   sudo systemctl restart scalp_edge_scanner_nq
   sudo systemctl restart scalp_edge_scanner_es
   ```
5. Check they came up cleanly:
   ```bash
   sudo journalctl -u scalp_edge_scanner_nq -n 20 --no-pager
   ```

## 13. Manual / Debug Run (without going through systemd)

Useful for testing the key or a specific day:

```bash
cd /home/ubuntu/scalp_edge
source .venv/bin/activate
python live_morning_scanner.py --mode live --symbol NQ --slippage 0.25
```

Same for `--symbol ES`.

To run replay on Oracle (historical as live):

```bash
python live_morning_scanner.py --mode replay --symbol NQ --start 2026-06-01 --end 2026-06-10 --slippage 0.25
```

## 14. CPU / Resource Usage

- Outside market hours: the process is alive but the inner loop either sleeps or is blocked on the Databento iterator with almost no CPU.
- During RTH (9-16:30): light 1m → 5m aggregation + state updates. Negligible on an Always Free A1 shape.
- You can verify with:
  ```bash
  htop          # or top / ps aux | grep python
  ```
- If concerned, use the cron approach in section 10 to have the process completely absent outside hours.

## 15. Troubleshooting

| Problem                        | Command / Fix |
|--------------------------------|---------------|
| Service fails to start         | `sudo journalctl -u scalp_edge_scanner_nq -n 80 --no-pager` |
| "No Databento API key"         | `cat .env` — ensure `DATABENTO_API_KEY=...` (no quotes), then restart services |
| No signals showing             | Confirm ET time is inside a window (9:30-11:30 or 10:00-11:30). Check journal for "Subscribed" and data flow. Databento key must allow live GLBX.MDP3. |
| High CPU when market closed    | `htop`; normally should be near zero. Restart the service or use cron timer approach. |
| Old code running               | `git pull`, then `sudo systemctl restart ...` |
| Permission / venv issues       | Re-run `./deploy_oracle.sh` (it re-creates venv if missing) |
| Want fresh logs only           | `sudo journalctl --vacuum-time=3d` (cleans old journal) |

Also ensure the small preload files exist:
```bash
ls -l data/backtest_cache/*.dbn.zst | head -5
```

## Summary of What Runs Automatically

Two systemd services (enabled on boot):

- NQ: `live_morning_scanner.py --mode live --symbol NQ --slippage 0.25`
- ES: `live_morning_scanner.py --mode live --symbol ES --slippage 0.25`

**Lifecycle on a trading day (Oracle):**
1. Boot or previous day exit → service is (re)started by systemd.
2. ~9:00-9:30 ET — subscribes, preloads 3w high, waits for data.
3. Morning windows — generates at most one entry per symbol if rules pass.
4. Post-entry — monitors every 5min bar for TP/SL until 16:00.
5. 16:00 — force EOD resolution if still open.
6. >16:15 — prints "Past EOD, shutting down for today." and exits the live loop.
7. Systemd keeps the unit "active" (process has ended); next trading day a fresh invocation happens via restart/cron.

All entries, resolutions, and EOD flats are appended to `data/signals.db`.

See also: `how_to_use.md`, `README.md`, `docs/design.md`.