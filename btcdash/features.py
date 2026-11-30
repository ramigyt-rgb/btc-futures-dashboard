"""Construcción de features multi-timeframe SIN look-ahead.

Cada fila del timeframe de entrada recibe únicamente información que estaba
disponible al CIERRE de esa vela:

* Timeframes superiores: se toma la última vela superior ya cerrada
  (``merge_asof`` por hora de cierre).
* Niveles de sesión: se publican recién cuando la sesión terminó.
* Máx/mín del día anterior: del día UTC previo, completo.
* FVG: se detectan y mitigan vela a vela, en orden.

El mismo DataFrame alimenta la vista en vivo (última fila), el backtest (todas
las filas) y el worker de alertas. Hay un test que verifica que truncar los datos
no cambia las filas anteriores.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .config import tf_ms
from .indicators import add_core, session_vwap

# Sesiones para niveles de liquidez (UTC, [inicio, fin) en horas)
LIQUIDITY_SESSIONS = {"asia": (0, 7), "lon": (7, 13), "ny": (13, 21)}
LEVEL_COLUMNS = ["lvl_pdh", "lvl_pdl", "lvl_asia_h", "lvl_asia_l", "lvl_lon_h", "lvl_lon_l", "lvl_ny_h", "lvl_ny_l"]
LEVEL_NAMES = {
    "lvl_pdh": "Máx día anterior", "lvl_pdl": "Mín día anterior",
    "lvl_asia_h": "Máx Asia", "lvl_asia_l": "Mín Asia",
    "lvl_lon_h": "Máx Londres", "lvl_lon_l": "Mín Londres",
    "lvl_ny_h": "Máx NY", "lvl_ny_l": "Mín NY",
}
CONTEXT_PREFIX = {"15m": "m15_", "1h": "h1_", "4h": "h4_"}
CONTEXT_COLUMNS = ["close", "ema20", "ema50", "ema200", "rsi", "atr", "vol_ratio", "trend"]
FVG_COLUMNS = ["fvg_bull_lo", "fvg_bull_hi", "fvg_bear_lo", "fvg_bear_hi"]


# ---------------------------------------------------------------------------
# FVG
# ---------------------------------------------------------------------------
def fvg_scan(df: pd.DataFrame, min_atr: float = 0.2, max_age: int = 120):
    """Detecta FVG vela a vela.

    Devuelve (columnas por vela con el FVG abierto más cercano de cada lado,
    lista de todas las zonas con su estado final) — la lista es para el gráfico.
    Un FVG alcista queda mitigado cuando una vela cierra por debajo de su borde
    inferior (y viceversa); expira tras ``max_age`` velas.
    """
    n = len(df)
    out = np.full((n, 4), np.nan)
    hi, lo, cl = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    at = df["atr"].to_numpy()
    times = df["time"].to_numpy() if "time" in df else np.arange(n)
    active: list = []
    zones: list = []
    for i in range(n):
        # 1) mitigación / expiración con la vela i
        keep = []
        for z in active:
            if z["dir"] == 1 and cl[i] < z["lo"]:
                z["status"], z["end"] = "mitigado", times[i]
            elif z["dir"] == -1 and cl[i] > z["hi"]:
                z["status"], z["end"] = "mitigado", times[i]
            elif i - z["idx"] > max_age:
                z["status"], z["end"] = "expirado", times[i]
            else:
                keep.append(z)
        active = keep
        # 2) nuevo FVG formado por velas i-2, i-1, i
        if i >= 2 and at[i] > 0:
            gap_min = at[i] * min_atr
            if lo[i] - hi[i - 2] > gap_min:
                z = {"dir": 1, "lo": hi[i - 2], "hi": lo[i], "idx": i, "start": times[i - 2], "end": None, "status": "abierto"}
                active.append(z)
                zones.append(z)
            elif lo[i - 2] - hi[i] > gap_min:
                z = {"dir": -1, "lo": hi[i], "hi": lo[i - 2], "idx": i, "start": times[i - 2], "end": None, "status": "abierto"}
                active.append(z)
                zones.append(z)
        # 3) FVG abierto más cercano por dirección
        price = cl[i]
        for k, d in ((0, 1), (2, -1)):
            best, best_dist = None, np.inf
            for z in active:
                if z["dir"] != d:
                    continue
                dist = 0.0 if z["lo"] <= price <= z["hi"] else min(abs(price - z["lo"]), abs(price - z["hi"]))
                if dist < best_dist:
                    best, best_dist = z, dist
            if best is not None:
                out[i, k], out[i, k + 1] = best["lo"], best["hi"]
    cols = pd.DataFrame(out, columns=FVG_COLUMNS, index=df.index)
    return cols, zones


# ---------------------------------------------------------------------------
# Niveles de liquidez
# ---------------------------------------------------------------------------
def liquidity_levels(df: pd.DataFrame, bar_ms: int) -> pd.DataFrame:
    """Niveles publicados por vela, sin mirar el futuro."""
    out = pd.DataFrame(index=df.index, columns=LEVEL_COLUMNS, dtype=float)
    day = df["time"].dt.floor("D")
    daily = df.groupby(day).agg(h=("high", "max"), l=("low", "min"))
    prev = daily.shift(1)
    out["lvl_pdh"] = day.map(prev["h"]).astype(float).values
    out["lvl_pdl"] = day.map(prev["l"]).astype(float).values
    hour = df["time"].dt.hour
    for name, (h0, h1) in LIQUIDITY_SESSIONS.items():
        mask = (hour >= h0) & (hour < h1)
        sess = df[mask].groupby(day[mask]).agg(h=("high", "max"), l=("low", "min"))
        end_time = day + pd.Timedelta(hours=h1)
        # la sesión se publica cuando cerró: vela cuya hora de cierre >= fin de sesión
        bar_close = df["time"] + pd.Timedelta(milliseconds=bar_ms)
        published = bar_close >= end_time
        out[f"lvl_{name}_h"] = np.where(published, day.map(sess["h"]).astype(float), np.nan)
        out[f"lvl_{name}_l"] = np.where(published, day.map(sess["l"]).astype(float), np.nan)
    return out


# ---------------------------------------------------------------------------
# Ensamblado
# ---------------------------------------------------------------------------
def _with_time(df: pd.DataFrame) -> pd.DataFrame:
    d = df.copy()
    if "time" not in d:
        d["time"] = pd.to_datetime(d["ts"], unit="ms", utc=True)
    return d.sort_values("ts").reset_index(drop=True)


def entry_features(df: pd.DataFrame, tf: str) -> pd.DataFrame:
    d = add_core(_with_time(df))
    d["close_ms"] = d["ts"] + tf_ms(tf)
    d["body"] = (d["close"] - d["open"]).abs()
    d["upper_wick"] = d["high"] - d[["open", "close"]].max(axis=1)
    d["lower_wick"] = d[["open", "close"]].min(axis=1) - d["low"]
    d["hh20"] = d["high"].rolling(20).max().shift(1)
    d["ll20"] = d["low"].rolling(20).min().shift(1)
    d["swing_high"] = d["high"].rolling(10).max()
    d["swing_low"] = d["low"].rolling(10).min()
    d["prev_close"] = d["close"].shift(1)
    d["vwap"] = session_vwap(d)
    d = pd.concat([d, liquidity_levels(d, tf_ms(tf))], axis=1)
    return d


def context_features(df: pd.DataFrame, tf: str, fvg_min_atr: float = 0.2) -> pd.DataFrame:
    d = add_core(_with_time(df))
    d["close_ms"] = d["ts"] + tf_ms(tf)
    if tf == "15m":
        fvg, _ = fvg_scan(d, fvg_min_atr)
        d = pd.concat([d, fvg], axis=1)
    return d


def build_features(frames: dict, entry_tf: str = "5m", fvg_min_atr: float = 0.2) -> pd.DataFrame:
    """``frames``: {"5m"|"15m": df, "15m": df, "1h": df, "4h": df} con columnas OHLCV + ts.

    Devuelve el DataFrame del timeframe de entrada con columnas de contexto
    prefijadas (``m15_``, ``h1_``, ``h4_``) y FVG de 15M (``m15_fvg_*``).
    """
    base = entry_features(frames[entry_tf], entry_tf)
    base = base.sort_values("close_ms").reset_index(drop=True)
    for tf, prefix in CONTEXT_PREFIX.items():
        if tf not in frames or frames[tf] is None or frames[tf].empty:
            for c in CONTEXT_COLUMNS:
                base[prefix + c] = np.nan
            continue
        ctx = context_features(frames[tf], tf, fvg_min_atr)
        cols = CONTEXT_COLUMNS + (FVG_COLUMNS if tf == "15m" else [])
        right = ctx[["close_ms"] + cols].rename(columns={c: prefix + c for c in cols})
        right = right.rename(columns={"close_ms": f"{prefix}close_ms"}).sort_values(f"{prefix}close_ms")
        base = pd.merge_asof(base, right, left_on="close_ms", right_on=f"{prefix}close_ms", direction="backward")
    if "m15_fvg_bull_lo" not in base:
        for c in FVG_COLUMNS:
            base["m15_" + c] = np.nan
    return base


def fvg_zones_for_chart(df_15m: pd.DataFrame, min_atr: float = 0.2) -> list:
    d = add_core(_with_time(df_15m))
    _, zones = fvg_scan(d, min_atr)
    return zones
