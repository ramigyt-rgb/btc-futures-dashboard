"""Proveedores de datos de mercado.

* ``ExchangeProvider``: exchange real vía ccxt (por defecto OKX). Velas, funding,
  open interest y libro salen del MISMO exchange, así no hay datos mezclados.
* ``SyntheticProvider``: mercado simulado determinístico para tests y demo offline.

``get_provider()`` elige según la variable ``BTCDASH_PROVIDER`` (``exchange`` |
``synthetic``).
"""
from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..config import tf_ms

OHLCV_COLUMNS = ["ts", "open", "high", "low", "close", "volume"]


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Derivatives:
    """Contexto de derivados. Campos en NaN = no disponible; ``errors`` explica por qué."""

    mark_price: float = math.nan
    index_price: float = math.nan
    funding_rate: float = math.nan          # fracción por período (0.0001 = 0.01 %)
    next_funding_ms: float = math.nan
    open_interest_usd: float = math.nan
    bid: float = math.nan
    ask: float = math.nan
    spread_bps: float = math.nan
    book_imbalance: float = math.nan        # -1..1 dentro de ±10 bps del mid
    errors: list = field(default_factory=list)

    @property
    def basis_bps(self) -> float:
        if not (self.mark_price > 0 and self.index_price > 0):
            return math.nan
        return (self.mark_price / self.index_price - 1) * 10_000


def book_imbalance(bids, asks, mid: float, band_bps: float = 10.0) -> float:
    if not mid or mid <= 0:
        return math.nan
    lo, hi = mid * (1 - band_bps / 10_000), mid * (1 + band_bps / 10_000)
    b = sum(float(q) for p, q, *_ in bids if float(p) >= lo)
    a = sum(float(q) for p, q, *_ in asks if float(p) <= hi)
    return (b - a) / (b + a) if (a + b) > 0 else math.nan


class ExchangeProvider:
    name = "exchange"

    def __init__(self, exchange_id: str = "okx"):
        import ccxt  # import diferido: solo se necesita con datos reales

        cls = getattr(ccxt, exchange_id)
        self.exchange_id = exchange_id
        self.ex = cls({"enableRateLimit": True, "options": {"defaultType": "swap"}, "timeout": 15_000})
        # OKX: 300 velas por pedido reciente, 100 en histórico. Pedimos 300 y
        # paginamos según lo que realmente devuelva.
        self.page_limit = 300

    def fetch_ohlcv(self, symbol: str, tf: str, since: int | None = None, limit: int = 300) -> list:
        last_exc = None
        for attempt in range(3):
            try:
                return self.ex.fetch_ohlcv(symbol, timeframe=tf, since=since, limit=limit)
            except Exception as exc:  # red / rate limit: reintento con backoff
                last_exc = exc
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"No se pudieron obtener velas {symbol} {tf}: {last_exc}") from last_exc

    def derivatives(self, symbol: str) -> Derivatives:
        d = Derivatives()
        try:
            fr = self.ex.fetch_funding_rate(symbol)
            d.funding_rate = float(fr.get("fundingRate") or math.nan)
            d.next_funding_ms = float(fr.get("fundingTimestamp") or fr.get("nextFundingTimestamp") or math.nan)
            d.mark_price = float(fr.get("markPrice") or math.nan)
            d.index_price = float(fr.get("indexPrice") or math.nan)
        except Exception as exc:
            d.errors.append(f"funding: {exc}")
        try:
            oi = self.ex.fetch_open_interest(symbol)
            val = oi.get("openInterestValue")
            if val is None and oi.get("openInterestAmount") is not None and d.mark_price > 0:
                val = float(oi["openInterestAmount"]) * d.mark_price
            d.open_interest_usd = float(val) if val is not None else math.nan
        except Exception as exc:
            d.errors.append(f"open interest: {exc}")
        try:
            ob = self.ex.fetch_order_book(symbol, limit=100)
            if ob.get("bids") and ob.get("asks"):
                d.bid, d.ask = float(ob["bids"][0][0]), float(ob["asks"][0][0])
                mid = (d.bid + d.ask) / 2
                d.spread_bps = (d.ask - d.bid) / mid * 10_000
                d.book_imbalance = book_imbalance(ob["bids"], ob["asks"], mid)
        except Exception as exc:
            d.errors.append(f"libro: {exc}")
        if math.isnan(d.mark_price) and d.bid > 0:
            d.mark_price = (d.bid + d.ask) / 2
        return d


class SyntheticProvider:
    """Mercado simulado con régimen de tendencia/rango. Determinístico por semilla.

    Las velas se generan en una grilla fija de 5m desde ``origin`` y se agregan al
    timeframe pedido, así llamadas distintas devuelven datos consistentes.
    """

    name = "synthetic"
    _cache: dict = {}

    def __init__(self, seed: int = 7, page_limit: int = 300, start_price: float = 60_000.0,
                 origin: str = "2025-01-01", end_ms: int | None = None):
        self.seed = seed
        self.page_limit = page_limit
        self.start_price = start_price
        self.origin_ms = int(pd.Timestamp(origin, tz="UTC").value // 1_000_000)
        self.end_ms = end_ms
        self.calls = 0

    def _base(self) -> pd.DataFrame:
        end = self.end_ms or now_ms()
        step = tf_ms("5m")
        end = end - end % step
        key = (self.seed, self.start_price, self.origin_ms, end)
        if key in self._cache:
            return self._cache[key]
        n = int((end - self.origin_ms) // step) + 1
        rng = np.random.default_rng(self.seed)
        # régimen: deriva que cambia cada ~3 días, volatilidad intradía con ciclo horario
        regime_len = 864
        n_reg = n // regime_len + 2
        shocks = rng.normal(0, 0.00012, size=n_reg)
        drifts = np.empty(n_reg)
        level = 0.0  # log-precio acumulado por régimen, con reversión a la media
        for k in range(n_reg):
            drifts[k] = shocks[k] - 0.25 * level / regime_len
            level += drifts[k] * regime_len
        drift = np.repeat(drifts, regime_len)[:n]
        ts = self.origin_ms + np.arange(n, dtype=np.int64) * step
        hours = (ts // 3_600_000) % 24
        vol = 0.0016 * (1 + 0.6 * ((hours >= 7) & (hours < 17)))
        rets = drift + rng.standard_normal(n) * vol
        close = self.start_price * np.exp(np.cumsum(rets))
        open_ = np.concatenate([[self.start_price], close[:-1]])
        span = np.abs(rng.standard_normal(n)) * vol * close * 0.8
        high = np.maximum(open_, close) + span * rng.uniform(0.2, 1.0, n)
        low = np.minimum(open_, close) - span * rng.uniform(0.2, 1.0, n)
        volume = rng.lognormal(3.0, 0.5, n) * (1 + 2 * np.abs(rets) / vol.mean())
        df = pd.DataFrame({"ts": ts, "open": open_, "high": high, "low": low, "close": close, "volume": volume})
        self._cache[key] = df
        return df

    def _frame(self, tf: str) -> pd.DataFrame:
        base = self._base()
        if tf == "5m":
            return base
        key = (self.seed, self.start_price, self.origin_ms, int(base["ts"].iloc[-1]), tf)
        if key in self._cache:
            return self._cache[key]
        step = tf_ms(tf)
        g = base.groupby(base["ts"] // step * step)
        out = pd.DataFrame({
            "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
            "close": g["close"].last(), "volume": g["volume"].sum(),
        }).reset_index().rename(columns={"index": "ts"})
        out.columns = OHLCV_COLUMNS
        self._cache[key] = out
        return out

    def fetch_ohlcv(self, symbol: str, tf: str, since: int | None = None, limit: int = 300) -> list:
        self.calls += 1
        df = self._frame(tf)
        limit = min(limit, self.page_limit)
        if since is None:
            part = df.tail(limit)
        else:
            part = df[df["ts"] >= since].head(limit)
        return part[OHLCV_COLUMNS].values.tolist()

    def derivatives(self, symbol: str) -> Derivatives:
        last = float(self._base()["close"].iloc[-1])
        return Derivatives(
            mark_price=last, index_price=last * 0.9998, funding_rate=0.0001,
            next_funding_ms=float(now_ms() + 3_600_000), open_interest_usd=8.5e9,
            bid=last - 0.5, ask=last + 0.5, spread_bps=1 / last * 10_000, book_imbalance=0.08,
        )


def get_provider(exchange_id: str = "okx"):
    kind = os.environ.get("BTCDASH_PROVIDER", "exchange").strip().lower()
    if kind == "synthetic":
        return SyntheticProvider()
    return ExchangeProvider(exchange_id)
