"""Leak-free, stationary technical and cyclical feature engineering for MT5 OHLCV bars."""

from __future__ import annotations

from typing import Final

import numpy as np
import pandas as pd
from ta.momentum import RSIIndicator
from ta.trend import MACD
from ta.volatility import AverageTrueRange, BollingerBands


FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "log_ret_1",
    "log_ret_3",
    "log_ret_5",
    "log_ret_10",
    "atr_norm",
    "rsi_14_norm",
    "macd_hist_norm",
    "bb_width",
    "bb_pct_b",
    "vol_10",
    "vol_20",
    "hour_sin",
    "hour_cos",
    "dow_sin",
    "dow_cos",
)

MIN_REQUIRED_BARS: Final[int] = 60


def compute_features(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute stationary, leak-free ML features from an ascending UTC OHLCV DataFrame.

    Returns a DataFrame indexed identically to valid rows containing `FEATURE_COLUMNS`
    plus `atr_14` and `close` (excluded from model input features, used for Triple Barrier
    labeling and ATR-based SL/TP sizing).
    """
    if df.empty or len(df) < MIN_REQUIRED_BARS:
        raise ValueError(
            f"Insufficient OHLCV history ({len(df)} bars); require at least {MIN_REQUIRED_BARS} bars."
        )

    work = df.copy()
    close = work["close"].astype(float)
    high = work["high"].astype(float)
    low = work["low"].astype(float)

    eps = 1e-12
    safe_close = close.clip(lower=eps)

    # Multi-horizon stationary log returns
    log_price = np.log(safe_close)
    work["log_ret_1"] = log_price.diff(1)
    work["log_ret_3"] = log_price.diff(3)
    work["log_ret_5"] = log_price.diff(5)
    work["log_ret_10"] = log_price.diff(10)

    # Volatility-normalized ATR(14)
    atr_indicator = AverageTrueRange(high=high, low=low, close=safe_close, window=14)
    atr_14 = atr_indicator.average_true_range()
    work["atr_14"] = atr_14
    work["atr_norm"] = atr_14 / safe_close

    # Normalized RSI(14) centered around 0 in [-1, 1]
    rsi_14 = RSIIndicator(close=safe_close, window=14).rsi()
    work["rsi_14_norm"] = (rsi_14 - 50.0) / 50.0

    # Price-normalized MACD histogram (12, 26, 9)
    macd_ind = MACD(close=safe_close, window_slow=26, window_fast=12, window_sign=9)
    work["macd_hist_norm"] = macd_ind.macd_diff() / safe_close

    # Bollinger Bands (20, 2.0): width and %B
    bb = BollingerBands(close=safe_close, window=20, window_dev=2.0)
    bb_high = bb.bollinger_hband()
    bb_low = bb.bollinger_lband()
    bb_mid = bb.bollinger_mavg().clip(lower=eps)
    work["bb_width"] = (bb_high - bb_low) / bb_mid
    work["bb_pct_b"] = (safe_close - bb_low) / (bb_high - bb_low + eps)

    # Rolling return volatility
    work["vol_10"] = work["log_ret_1"].rolling(window=10).std()
    work["vol_20"] = work["log_ret_1"].rolling(window=20).std()

    # Cyclical UTC time encoding (hour of day & day of week)
    if not isinstance(work.index, pd.DatetimeIndex):
        raise TypeError("OHLCV DataFrame index must be a UTC pd.DatetimeIndex.")
    idx_utc = work.index.tz_convert("UTC") if work.index.tz is not None else work.index

    hours = idx_utc.hour + idx_utc.minute / 60.0
    dow = idx_utc.dayofweek.astype(float)

    work["hour_sin"] = np.sin(2.0 * np.pi * hours / 24.0)
    work["hour_cos"] = np.cos(2.0 * np.pi * hours / 24.0)
    work["dow_sin"] = np.sin(2.0 * np.pi * dow / 7.0)
    work["dow_cos"] = np.cos(2.0 * np.pi * dow / 7.0)

    keep_cols = [*FEATURE_COLUMNS, "atr_14", "close", "high", "low"]
    result = work[keep_cols].replace([np.inf, -np.inf], np.nan).dropna()
    return result
