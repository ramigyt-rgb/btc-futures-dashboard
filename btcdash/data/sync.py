"""Sincronización incremental de velas: exchange -> store, con paginación.

El exchange devuelve como máximo unos cientos de velas por pedido; para tener meses
de historia paginamos hacia adelante con ``since`` y guardamos todo en el store.
Las siguientes llamadas solo piden lo que falta.
"""
from __future__ import annotations

import pandas as pd

from ..config import tf_ms
from .provider import now_ms


def _fetch_forward(provider, symbol: str, tf: str, start_ms: int, end_ms: int, max_pages: int = 2000) -> list:
    step = tf_ms(tf)
    cursor = int(start_ms)
    out: list = []
    limit = getattr(provider, "page_limit", 300)
    empty = 0
    for _ in range(max_pages):
        if cursor > end_ms or empty >= 40:
            break
        rows = provider.fetch_ohlcv(symbol, tf, since=cursor, limit=limit)
        rows = [r for r in rows if r and int(r[0]) >= cursor]
        if not rows:
            # hueco (mantenimiento, lista nueva): saltamos una página hacia adelante
            empty += 1
            cursor += step * limit
            continue
        empty = 0
        out.extend(rows)
        last = int(rows[-1][0])
        nxt = last + step
        if nxt <= cursor:
            break
        cursor = nxt
    return out


def sync_candles(provider, store, symbol: str, tf: str, lookback_ms: int, end_ms: int | None = None) -> pd.DataFrame:
    """Asegura en el store las velas de ``[ahora - lookback, ahora]`` y las devuelve.

    Devuelve un DataFrame con columnas ts, open, high, low, close, volume (ts en ms,
    apertura de la vela). La última vela puede estar en formación.
    """
    end_ms = end_ms or now_ms()
    step = tf_ms(tf)
    start = (end_ms - lookback_ms) // step * step
    rng = store.candle_range(symbol, tf)
    if rng is None:
        store.upsert_candles(symbol, tf, _fetch_forward(provider, symbol, tf, start, end_ms))
    else:
        lo, hi, _ = rng
        if start < lo:  # falta historia hacia atrás
            store.upsert_candles(symbol, tf, _fetch_forward(provider, symbol, tf, start, lo - step))
        # re-pedimos la última guardada (podía estar en formación) y lo nuevo
        store.upsert_candles(symbol, tf, _fetch_forward(provider, symbol, tf, hi, end_ms))
    return store.load_candles(symbol, tf, start_ms=start)


def to_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Agrega columna ``time`` (UTC) y ordena."""
    out = df.copy()
    out = out.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    out["time"] = pd.to_datetime(out["ts"], unit="ms", utc=True)
    return out


def closed_only(df: pd.DataFrame, tf: str, now: int | None = None) -> pd.DataFrame:
    """Quita la vela en formación: el motor solo decide sobre velas cerradas."""
    if df.empty:
        return df
    now = now or now_ms()
    return df[df["ts"] + tf_ms(tf) <= now].reset_index(drop=True)
