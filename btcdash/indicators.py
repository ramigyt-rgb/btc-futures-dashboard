"""Indicadores técnicos vectorizados (solo usan datos pasados)."""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """RSI de Wilder."""
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(loss != 0, 100.0).where(gain.notna())


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift()
    return pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """ATR de Wilder."""
    return true_range(df).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def session_vwap(df: pd.DataFrame) -> pd.Series:
    """VWAP que reinicia cada día UTC."""
    typical = (df["high"] + df["low"] + df["close"]) / 3
    day = df["time"].dt.floor("D")
    pv = (typical * df["volume"]).groupby(day).cumsum()
    vol = df["volume"].groupby(day).cumsum()
    return pv / vol.replace(0, np.nan)


def trend_state(close, e20, e50, e200) -> pd.Series:
    """+1 alcista (close > EMA20 > EMA50 > EMA200), -1 bajista, 0 neutro."""
    bull = (close > e20) & (e20 > e50) & (e50 > e200)
    bear = (close < e20) & (e20 < e50) & (e50 < e200)
    return pd.Series(np.select([bull, bear], [1, -1], 0), index=close.index)


def add_core(df: pd.DataFrame, warmup: int = 200) -> pd.DataFrame:
    """EMAs, RSI, ATR, volumen relativo y estado de tendencia."""
    d = df.copy()
    d["ema20"] = ema(d["close"], 20)
    d["ema50"] = ema(d["close"], 50)
    d["ema200"] = ema(d["close"], 200)
    d["rsi"] = rsi(d["close"])
    d["atr"] = atr(d)
    d["vol_ratio"] = d["volume"] / d["volume"].rolling(20).mean()
    trend = trend_state(d["close"], d["ema20"], d["ema50"], d["ema200"])
    trend.iloc[:warmup] = 0  # EMA200 sin historia suficiente = sin opinión
    d["trend"] = trend.astype(int)
    return d
