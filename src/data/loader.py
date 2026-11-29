"""Fetch InsightSentry OHLCV and read archived DBN files for offline backtests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import pandas as pd

from src.data.insightsentry import fetch_series


CACHE_DIR = Path("data/backtest_cache")


def _normalize_symbol(sym: str) -> str:
    """Normalize Databento symbols like 'NQ.c.0' -> 'NQ'."""
    if not sym:
        return sym
    s = sym.split(".")[0].upper()
    if s in {"NQ", "ES", "RTY", "MES", "MNQ"}:
        return s
    return sym


def load_dbn_file(path: str | Path) -> pd.DataFrame:
    """Load a single .dbn.zst trades file into raw trades DataFrame."""
    import databento as db

    store = db.DBNStore.from_file(str(path))
    df = store.to_df()
    if "ts_event" not in df.columns:
        df = df.reset_index()
    # Prefer ts_event for bar alignment (actual trade time)
    if "ts_event" in df.columns:
        df = df.set_index(pd.to_datetime(df["ts_event"], utc=True))
    return df


def load_bars(
    symbol: str = "NQ",
    start: Optional[str] = None,
    end: Optional[str] = None,
    timeframe: str = "1min",
    cache_dir: Path | str | None = None,
    files: Optional[Iterable[str | Path]] = None,
) -> pd.DataFrame:
    """Return UTC OHLCV bars from InsightSentry, or from explicit archived DBN files."""
    symbol = symbol.upper()
    if files is None and cache_dir is None:
        return _load_insightsentry_bars(symbol, start, end, timeframe)

    cache_dir = Path(cache_dir or CACHE_DIR)
    if files is None:
        files = sorted(cache_dir.glob(f"*_{symbol}*.trades.dbn.zst")) or sorted(cache_dir.glob("*.trades.dbn.zst"))
    if not files:
        raise FileNotFoundError(f"No DBN trades files found for {symbol} in {cache_dir}")

    all_bars: list[pd.DataFrame] = []

    for f in files:
        fpath = Path(f)
        print(f"[loader] Loading {fpath.name} ...")
        trades = load_dbn_file(fpath)

        # Filter by normalized symbol if present
        if "symbol" in trades.columns:
            norm = trades["symbol"].map(_normalize_symbol)
            trades = trades[norm == symbol.upper()]
        elif "instrument_id" in trades.columns:
            # Try symbology mapping as fallback
            sym_map = _load_symbology_for_file(f)
            if sym_map:
                trades["symbol"] = trades["instrument_id"].astype(str).map(sym_map).fillna(trades.get("symbol", ""))
                trades = trades[trades["symbol"].map(_normalize_symbol) == symbol.upper()]

        if trades.empty:
            continue

        # Make sure we have proper time index for resample
        if not isinstance(trades.index, pd.DatetimeIndex):
            if "ts_event" in trades.columns:
                trades = trades.set_index(pd.to_datetime(trades["ts_event"], utc=True))
            else:
                continue

        # Resample directly (already filtered to target symbol)
        ohlcv = trades.resample(timeframe).agg(
            open=("price", "first"),
            high=("price", "max"),
            low=("price", "min"),
            close=("price", "last"),
            volume=("size", "sum"),
        ).dropna(subset=["open"])

        ohlcv["symbol"] = symbol
        ohlcv = ohlcv.reset_index().rename(columns={"index": "ts_event"}).set_index("ts_event")
        all_bars.append(ohlcv)

    if not all_bars:
        raise ValueError(f"No data loaded for symbol={symbol}")

    df = pd.concat(all_bars).sort_index()

    # Dedup index if overlapping files
    df = df[~df.index.duplicated(keep="first")]

    if start:
        df = df[df.index >= pd.Timestamp(start, tz="UTC")]
    if end:
        df = df[df.index <= pd.Timestamp(end, tz="UTC")]

    # Clean columns order
    df = df[["symbol", "open", "high", "low", "close", "volume"]]

    return _validate_bars(df, symbol)


def _load_insightsentry_bars(symbol, start, end, timeframe):
    interval, remainder = divmod(pd.Timedelta(timeframe), pd.Timedelta(minutes=1))
    if remainder or not 1 <= interval <= 1440:
        raise ValueError("InsightSentry history requires a whole-minute timeframe (1–1440 minutes)")

    now = pd.Timestamp.now(tz="UTC")
    if end:
        stop = pd.to_datetime(end, utc=True)
        # Include the full UTC date when the caller supplies a date with no time.
        if len(end) == 10:
            stop += pd.Timedelta(days=1) - pd.Timedelta(nanoseconds=1)
        stop = min(stop, now)
    else:
        stop = now
    first = pd.to_datetime(start, utc=True) if start else stop.normalize() - pd.Timedelta(days=6)
    if first > stop:
        raise ValueError("History start must be on or before the end")

    params = {"bar_type": "minute", "bar_interval": interval, "badj": "false"}
    if first >= now.normalize() - pd.Timedelta(days=7):
        # Seven days of minute data fit within the recent-series limit.
        rows = fetch_series(symbol, "series", dp=12000, **params)
    else:
        rows = []
        for month in pd.period_range(first.date(), stop.date(), freq="M"):
            rows.extend(fetch_series(symbol, "history", start_date=str(month), **params))
    if not rows:
        raise ValueError(f"No InsightSentry data for {symbol} in the requested range")
    df = pd.DataFrame(rows)
    df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("time"), unit="s", utc=True), name="ts_event")
    df = df.loc[~df.index.duplicated(keep="last")].sort_index()
    completed = df.index + pd.Timedelta(minutes=interval) <= now
    df = df.loc[(df.index >= first) & (df.index <= stop) & completed, ["open", "high", "low", "close", "volume"]].copy()
    if df.empty:
        raise ValueError(f"No completed InsightSentry bars for {symbol} in the requested range")
    df.insert(0, "symbol", symbol)
    return df


def _validate_bars(df, symbol):
    # === Strict data quality enforcement (never modify raw downloaded files) ===
    expected = symbol
    if not (df["symbol"] == expected).all():
        bad = df[df["symbol"] != expected]["symbol"].unique()
        raise ValueError(f"Symbol filtering failed for {expected}. Found bad symbols: {bad}")

    # Catch mixed-in ES/NQ prices in the archived datasets.
    if expected in ("NQ", "MNQ"):
        if (df["close"] < 15000).any():
            raise ValueError(f"Corrupt low prices detected for {expected} (got values below 15k)")
    elif expected in ("ES", "MES"):
        if (df["close"] > 15000).any():
            raise ValueError(f"Corrupt high prices detected for {expected} (got values above 15k)")

    return df


def _load_symbology_for_file(dbn_path: Path) -> dict:
    """Load matching symbology.json next to the dbn file if present."""
    stem = dbn_path.stem.replace(".trades", "")
    sym_file = dbn_path.with_name(stem + ".symbology.json")
    if sym_file.exists():
        try:
            raw = json.loads(sym_file.read_text())
            # The json we saw is {instrument_id_str: "NQ", ...}
            return {int(k): v for k, v in raw.items()} if isinstance(raw, dict) else {}
        except Exception:
            pass
    return {}


def add_vwap(df: pd.DataFrame, session_start_hour: int = 22) -> pd.DataFrame:
    """
    Add *session* VWAP + z-score bands.

    Globex session for ES/NQ typically resets around 18:00 CT previous day
    (~22:00 or 23:00 UTC depending on DST). We use a configurable shift.

    session_start_hour: UTC hour at which a new trading session "day" begins.
    Default 22 = good approximation for 6pm ET / Globex open.
    """
    df = df.copy()
    tp = (df["high"] + df["low"] + df["close"]) / 3.0

    # Robust session key: shift time so session rolls over at the desired hour
    idx = pd.Series(df.index, index=df.index)
    session = (idx - pd.Timedelta(hours=session_start_hour)).dt.date
    df["_session"] = session

    cum_vol = df["volume"].groupby(df["_session"]).cumsum().replace(0, 1)
    cum_tpvol = (tp * df["volume"]).groupby(df["_session"]).cumsum()

    df["vwap"] = cum_tpvol / cum_vol

    # Within-session deviation (rolling std of close vs current vwap)
    dev = (df["close"] - df["vwap"]).groupby(df["_session"])
    df["vwap_std"] = dev.transform(lambda x: x.rolling(45, min_periods=8).std().ffill())
    df["vwap_z"] = (df["close"] - df["vwap"]) / df["vwap_std"].replace(0, np.nan)

    df["vwap_upper_1"] = df["vwap"] + df["vwap_std"]
    df["vwap_lower_1"] = df["vwap"] - df["vwap_std"]
    df["vwap_upper_2"] = df["vwap"] + 2 * df["vwap_std"]
    df["vwap_lower_2"] = df["vwap"] - 2 * df["vwap_std"]

    # Cleanup
    df = df.drop(columns=["_session"], errors="ignore")
    return df


def add_volume_profile(
    bars: pd.DataFrame,
    price_step: Optional[float] = None,
    value_area_pct: float = 0.70,
) -> pd.DataFrame:
    """
    Add Volume Profile Analysis (VPA) features: POC, VAH, VAL per session.

    Uses bar close * volume as approximation (good enough on 1m for many purposes).
    For higher precision, load raw trades and bin 'price' instead of 'close'.

    price_step: tick size (NQ/ES usually 0.25). Auto-detected if None.
    value_area_pct: typically 0.70 (70% of volume around POC).
    """
    df = bars.copy().reset_index()

    if price_step is None:
        sym = str(df["symbol"].iloc[0]).upper() if "symbol" in df.columns else "NQ"
        price_step = 0.25 if sym in {"NQ", "MNQ", "ES", "MES"} else 0.25

    # Session key (use same logic as VWAP for consistency)
    idx = pd.to_datetime(df["ts_event"])
    session = (idx - pd.Timedelta(hours=22)).dt.date
    df["_session"] = session

    # Bin prices
    df["price_bin"] = (df["close"] / price_step).round() * price_step

    # Build profiles per session
    profile_rows = []
    for sess, g in df.groupby("_session"):
        prof = g.groupby("price_bin")["volume"].sum()
        if prof.empty or prof.sum() == 0:
            continue

        total_vol = prof.sum()
        poc = prof.idxmax()

        # Build value area by expanding from POC
        sorted_prices = prof.sort_index().index.tolist()
        if poc not in sorted_prices:
            poc = sorted_prices[len(sorted_prices) // 2]

        i = sorted_prices.index(poc)
        left, right = i, i
        va_vol = prof.iloc[i]

        target = total_vol * value_area_pct

        while va_vol < target and (left > 0 or right < len(sorted_prices) - 1):
            left_vol = prof.iloc[left - 1] if left > 0 else -1
            right_vol = prof.iloc[right + 1] if right < len(sorted_prices) - 1 else -1

            if left_vol >= right_vol and left > 0:
                left -= 1
                va_vol += left_vol
            elif right < len(sorted_prices) - 1:
                right += 1
                va_vol += right_vol
            else:
                break

        val = sorted_prices[left]
        vah = sorted_prices[right]

        profile_rows.append({
            "_session": sess,
            "poc": poc,
            "vah": vah,
            "val": val,
            "va_width": vah - val,
        })

    if not profile_rows:
        df["poc"] = np.nan
        df["vah"] = np.nan
        df["val"] = np.nan
        return df.set_index("ts_event")[["symbol", "open", "high", "low", "close", "volume", "poc", "vah", "val"]]

    prof_df = pd.DataFrame(profile_rows).set_index("_session")
    df = df.merge(prof_df, on="_session", how="left")

    # Distance features (useful for signals)
    df["dist_to_poc"] = df["close"] - df["poc"]
    df["dist_to_vah"] = df["close"] - df["vah"]
    df["dist_to_val"] = df["close"] - df["val"]
    df["in_value_area"] = (df["close"] >= df["val"]) & (df["close"] <= df["vah"])

    # Cleanup helper column
    df = df.drop(columns=["_session", "price_bin"], errors="ignore")

    # Restore index
    if "ts_event" in df.columns:
        df = df.set_index("ts_event")

    return df[["symbol", "open", "high", "low", "close", "volume", "poc", "vah", "val",
               "dist_to_poc", "dist_to_vah", "dist_to_val", "in_value_area"] + 
              [c for c in df.columns if c not in ["symbol", "open", "high", "low", "close", "volume",
               "poc", "vah", "val", "dist_to_poc", "dist_to_vah", "dist_to_val", "in_value_area"]]]


if __name__ == "__main__":
    # Quick smoke test
    bars = load_bars("NQ")
    bars = add_vwap(bars)
    bars = add_volume_profile(bars)
    print(bars.tail(5)[["close", "vwap", "poc", "vah", "val", "in_value_area"]])
    print("Shape:", bars.shape)
