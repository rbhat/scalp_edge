#!/bin/bash
#
# run_full_5m_analysis.sh
#
# Runs the full 5-minute OR pattern analysis for ES + NQ using as much
# history as the caches provide (no narrow date slicing).
#
# This is a long-running job (loading multi-GB Databento files + 5min
# resampling + VWAP + VPA + HTF levels + two OR setups).
#
# On macOS you MUST use caffeinate so the machine doesn't sleep.
#
# Usage:
#   chmod +x run_full_5m_analysis.sh
#   ./run_full_5m_analysis.sh
#
# To run detached and get notified when done:
#   nohup ./run_full_5m_analysis.sh > logs/full_5m_$(date +%Y%m%d_%H%M).log 2>&1 &
#   (the script itself uses caffeinate internally)
#
# When it finishes you will get a macOS notification + "Analysis complete" message.
#

set -euo pipefail

echo "=== scalp_edge: Full 5m OR Scalp Pattern Analysis ==="
echo "Date: $(date)"
echo "Using full available history from data/backtest_cache/"
echo

# Make sure we are in the project root
if [[ ! -f "backtests/pattern_analysis_5min.py" ]]; then
    echo "ERROR: Must be run from the scalp_edge root directory."
    exit 1
fi

# Activate the venv (the project's activate.sh does "source .venv/bin/activate")
if [[ -f "activate.sh" ]]; then
    echo "Activating virtual environment..."
    # shellcheck source=./activate.sh
    source ./activate.sh
else
    echo "WARNING: activate.sh not found. Assuming venv is already active."
fi

# Verify python has the packages
python -c "import databento, pandas, pytz; print('Dependencies OK')" || {
    echo "ERROR: Required packages not available in venv."
    exit 1
}

# Create logs dir if needed
mkdir -p logs

LOGFILE="logs/full_5m_analysis_$(date +%Y%m%d_%H%M%S).log"

echo "Starting analysis (output also going to $LOGFILE)..."
echo "Using caffeinate to keep the Mac awake."
echo

# Run under caffeinate so the system stays awake for the whole job.
# -i = prevent idle sleep
caffeinate -i python backtests/pattern_analysis_5min.py 2>&1 | tee "$LOGFILE"

echo
echo "=== Analysis finished successfully ==="
echo "Results saved to:"
ls -l data/backtest_cache/analysis_set*.csv 2>/dev/null || true

# Notify the user on macOS (works even if run detached via nohup)
if command -v osascript >/dev/null 2>&1; then
    osascript -e 'display notification "Full 5m OR scalp pattern analysis complete. Check the CSVs in data/backtest_cache/" with title "scalp_edge" sound name "Glass"'
fi

echo "You can now review the results in data/backtest_cache/analysis_set1_esnq.csv and analysis_set2_esnq.csv"
echo "Done at $(date)"