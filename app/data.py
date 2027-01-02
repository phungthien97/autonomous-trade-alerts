from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import yfinance as yf


def hourly_limit_start_date() -> str:
    """Yahoo 1h candles are limited to roughly last 730 days."""
    return str((datetime.now(timezone.utc) - timedelta(days=729)).date())


def _download_intraday(symbol: str, start: str, end: str, *, interval: str) -> pd.DataFrame:
    df = yf.download(
        symbol,
        start=start,
        end=end,
        interval=interval,
        auto_adjust=False,
        progress=False,
        prepost=False,
        multi_level_index=False,
    )
    if df.empty:
        raise RuntimeError(f"No data downloaded for {symbol} {start} -> {end}")
    df = df.reset_index()
    df = df[["Datetime", "Open", "High", "Low", "Close", "Adj Close", "Volume"]].copy()
    df["Datetime"] = pd.to_datetime(df["Datetime"], utc=True)
    df["TradeDate"] = df["Datetime"].dt.date
    return df.sort_values("Datetime").reset_index(drop=True)


def download_hourly(symbol: str, start: str, end: str) -> pd.DataFrame:
    return _download_intraday(symbol, start, end, interval="60m")


def download_half_hourly(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Yahoo 30-minute bars; availability is much shorter than hourly history."""
    return _download_intraday(symbol, start, end, interval="30m")


def download_daily_actions(symbol: str, start: str, end: str) -> pd.DataFrame:
    """Download daily price/dividend/split actions for research adjustment."""
    df = yf.download(
        symbol,
        start=start,
        end=end,
        interval="1d",
        auto_adjust=False,
        actions=True,
        progress=False,
        prepost=False,
        multi_level_index=False,
    )
    if df.empty:
        raise RuntimeError(f"No daily actions downloaded for {symbol} {start} -> {end}")
    df = df.reset_index()
    date_column = "Date" if "Date" in df.columns else "Datetime"
    wanted = [date_column, "Close", "Adj Close", "Dividends", "Stock Splits"]
    missing = [column for column in wanted if column not in df.columns]
    if missing:
        raise RuntimeError(f"Daily actions for {symbol} missing columns: {', '.join(missing)}")
    df = df[wanted].copy()
    df = df.rename(columns={date_column: "Date"})
    df["Date"] = pd.to_datetime(df["Date"]).dt.date
    return df.sort_values("Date").reset_index(drop=True)


def download_recent_hourly(symbol: str, lookback_days: int) -> pd.DataFrame:
    end = datetime.now(timezone.utc).date() + timedelta(days=1)
    start = max(
        datetime.strptime(hourly_limit_start_date(), "%Y-%m-%d").date(),
        end - timedelta(days=lookback_days),
    )
    return download_hourly(symbol=symbol, start=str(start), end=str(end))
