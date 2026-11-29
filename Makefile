setup:
	python3.12 -m venv .venv
	. .venv/bin/activate && pip install --upgrade pip && pip install -r requirements.txt

backtest:
	. .venv/bin/activate && python backtests/vectorized_backtest.py

test-imports:
	. .venv/bin/activate && python -c "import databento, vectorbt as vbt, pandas, polars, pandas_ta, pytz; from websockets.sync.client import connect; print('All imports OK')"
