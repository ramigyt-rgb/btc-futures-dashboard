"""Carga de mercado compartida por el dashboard y el worker."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from .config import Settings
from .data.provider import Derivatives, now_ms
from .data.sync import closed_only, sync_candles
from .features import build_features

DAY = 86_400_000
# historia necesaria para que EMA200, sesiones y FVG estén "calientes"
WARMUP_DAYS = {"5m": 4, "15m": 12, "1h": 35, "4h": 140}


@dataclass
class MarketState:
    features: pd.DataFrame          # timeframe de entrada, solo velas cerradas
    frames: dict                    # velas crudas por timeframe (incluye la vela en formación)
    last_price: float
    derivatives: Derivatives
    fetched_ms: int

    @property
    def last_row(self) -> dict:
        return self.features.iloc[-1].to_dict() if not self.features.empty else {}

    @property
    def data_age_sec(self) -> float:
        """Segundos desde el cierre de la última vela usada por el motor."""
        if self.features.empty:
            return float("inf")
        return (self.fetched_ms - int(self.features["close_ms"].iloc[-1])) / 1000


def timeframes_for(entry_tf: str) -> list:
    return sorted({entry_tf, "15m", "1h", "4h"}, key=lambda t: ["5m", "15m", "1h", "4h"].index(t))


def load_frames(provider, store, s: Settings, extra_days: float = 0.0) -> dict:
    out = {}
    for tf in timeframes_for(s.entry_tf):
        out[tf] = sync_candles(provider, store, s.symbol, tf, int((WARMUP_DAYS[tf] + extra_days) * DAY))
    return out


def load_market(provider, store, s: Settings, with_derivatives: bool = True) -> MarketState:
    now = now_ms()
    frames = load_frames(provider, store, s)
    closed = {tf: closed_only(df, tf, now) for tf, df in frames.items()}
    feat = build_features(closed, s.entry_tf, s.fvg_min_atr)
    last_price = float(frames[s.entry_tf]["close"].iloc[-1]) if not frames[s.entry_tf].empty else float("nan")
    deriv = Derivatives()
    if with_derivatives:
        try:
            deriv = provider.derivatives(s.symbol)
        except Exception as exc:  # nunca rompe el análisis
            deriv.errors.append(str(exc))
    return MarketState(feat, frames, last_price, deriv, now)


def load_backtest_features(provider, store, s: Settings, days: int) -> tuple[pd.DataFrame, int]:
    """Features para backtest de ``days`` días + warmup. Devuelve (features, start_ms)."""
    now = now_ms()
    frames = load_frames(provider, store, s, extra_days=days)
    closed = {tf: closed_only(df, tf, now) for tf, df in frames.items()}
    feat = build_features(closed, s.entry_tf, s.fvg_min_atr)
    start_ms = now - days * DAY
    return feat, start_ms
