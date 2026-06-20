setup:
	python3 -m venv .venv
	. .venv/bin/activate && pip install -r requirements.txt

backtest:
	. .venv/bin/activate && python backtests/vectorized_backtest.py
