#!/bin/bash
# Activate the scalp_edge virtual environment
source "$(dirname "$0")/.venv/bin/activate"
echo "✅ Activated .venv (Python $(python --version | cut -d' ' -f2))"
echo "Run 'deactivate' to exit."
