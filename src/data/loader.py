"""Load historical OHLCV and derive features from InsightSentry futures bars."""

import numpy as np
import pandas as pd

from src.data.insightsentry import fetch_series


def load_bars(
    symbol: str = "NQ",
    start: str | None = None,
    end: str | None = None,
    timeframe: str = "1min",
) -> pd.DataFrame:
    """Return OHLCV indexed by UTC bar start. A date-only end includes that date."""
    symbol = symbol.upper()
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
    price_step: float | None = None,
    value_area_pct: float = 0.70,
) -> pd.DataFrame:
    """
    Add Volume Profile Analysis (VPA) features: POC, VAH, VAL per session.

    Bins each bar's volume at its closing price.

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
