#!/bin/bash
set -e
if [ ! -d ".venv" ]; then
  echo "Creating venv with Python 3.12..."
  python3.12 -m venv .venv
fi
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
echo "✅ Environment ready. Use 'source activate.sh' or 'make backtest'"
