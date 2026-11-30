"""Diario de señales: registro, resolución (TP/SL/tiempo) y límites diarios.

Usa exactamente la misma simulación de salida que el backtest, así lo que muestra
el diario es comparable con lo que prometía el backtest.
"""
from __future__ import annotations

import hashlib
import json
import math

import pandas as pd

from .backtest import simulate_exit, trade_pnl
from .config import Settings, tf_ms
from .data.provider import now_ms
from .data.sync import closed_only
from .engine import Evaluation


def signal_id(symbol: str, tf: str, strategy: str, direction: str, bar_ms: int) -> str:
    raw = f"{symbol}|{tf}|{strategy}|{direction}|{int(bar_ms)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def local_day(ms: int, tz: str) -> str:
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").tz_convert(tz).strftime("%Y-%m-%d")


def day_bounds_ms(day: str, tz: str) -> tuple[int, int]:
    start = pd.Timestamp(day).tz_localize(tz)
    end = start + pd.Timedelta(days=1)
    return int(start.tz_convert("UTC").value // 1_000_000), int(end.tz_convert("UTC").value // 1_000_000)


def day_stats(store, s: Settings, day: str) -> dict:
    a, b = day_bounds_ms(day, s.tz)
    sig = store.signals(since_ms=a - 2 * 86_400_000)
    created = sig[(sig["bar_ms"] >= a) & (sig["bar_ms"] < b)] if not sig.empty else sig
    closed = sig[(sig["status"].isin(["TP", "SL", "TIEMPO"])) & (sig["exit_ms"].fillna(0) >= a) & (sig["exit_ms"].fillna(0) < b)] if not sig.empty else sig
    r = pd.to_numeric(closed["r_multiple"], errors="coerce").dropna() if not closed.empty else pd.Series(dtype=float)
    return {
        "day": day, "created": int(len(created)), "n": int(len(r)), "wins": int((r > 0).sum()),
        "total_r": float(r.sum()) if len(r) else 0.0, "exp_r": float(r.mean()) if len(r) else 0.0,
        "open": int((sig["status"] == "OPEN").sum()) if not sig.empty else 0,
        # R del día: cerradas hoy (las que se abrieron hoy y siguen abiertas no cuentan aún)
        "day_r": float(r.sum()) if len(r) else 0.0,
    }


def guard_blockers(store, s: Settings, now: int | None = None) -> tuple[list, dict]:
    day = local_day(now or now_ms(), s.tz)
    st = day_stats(store, s, day)
    out = []
    if st["created"] >= s.max_signals_per_day:
        out.append(f"Límite diario: {st['created']}/{s.max_signals_per_day} señales")
    if st["day_r"] <= -abs(s.max_daily_loss_r):
        out.append(f"Stop diario: {st['day_r']:+.2f} R (máx −{abs(s.max_daily_loss_r):.1f} R)")
    return out, st


def record_signal(store, e: Evaluation, s: Settings, source: str = "worker") -> str | None:
    """Registra la señal (idempotente). Devuelve el id o None si ya existía."""
    sid = signal_id(s.symbol, s.entry_tf, e.strategy, e.direction, e.bar_ms)
    if store.signal_exists(sid):
        return None
    sg = 1 if e.direction == "LONG" else -1
    entry = e.entry * (1 + sg * s.slippage_fraction)
    store.add_signal({
        "id": sid, "symbol": s.symbol, "tf": s.entry_tf, "strategy": e.strategy, "direction": e.direction,
        "bar_ms": e.bar_ms, "entry": entry, "sl": e.sl, "tp": e.tp, "rr_net": e.rr_net, "score": e.score,
        "status": "OPEN", "source": source,
        "reasons": json.dumps({"trigger": e.trigger_detail, "warnings": e.warnings,
                               "checks": [c for c, ok, _ in e.checks if ok]}, ensure_ascii=False),
    })
    return sid


def has_open(store, strategy: str) -> bool:
    op = store.signals(status="OPEN")
    return not op.empty and (op["strategy"] == strategy).any()


def resolve_open(store, s: Settings, now: int | None = None) -> list:
    """Cierra señales abiertas que tocaron TP/SL o vencieron. Devuelve las cerradas."""
    now = now or now_ms()
    open_ = store.signals(status="OPEN")
    if open_.empty:
        return []
    out = []
    for sig in open_.to_dict("records"):
        tf = sig.get("tf") or s.entry_tf
        step = tf_ms(tf)
        bars = store.load_candles(sig["symbol"], tf, start_ms=int(sig["bar_ms"]) + step)
        bars = closed_only(bars, tf, now)
        max_bars = max(1, int(s.max_hold_hours * 3_600_000 // step))
        if bars.empty:
            continue
        outcome, px, exit_ms, _, _ = simulate_exit(bars, sig["direction"], float(sig["sl"]), float(sig["tp"]), max_bars)
        if outcome == "ABIERTA":
            continue
        entry = float(sig["entry"])
        eff_exit, pnl_pts, _, _ = trade_pnl(sig["direction"], entry, px, outcome, s)
        risk = abs(entry - float(sig["sl"]))
        r = pnl_pts / risk if risk > 0 else math.nan
        store.update_signal(sig["id"], status=outcome, exit_price=eff_exit, exit_ms=exit_ms, r_multiple=r)
        sig.update(status=outcome, exit_price=eff_exit, exit_ms=exit_ms, r_multiple=r)
        out.append(sig)
    return out


def journal_metrics(sig: pd.DataFrame) -> dict:
    closed = sig[sig["status"].isin(["TP", "SL", "TIEMPO"])] if not sig.empty else sig
    r = pd.to_numeric(closed["r_multiple"], errors="coerce").dropna() if not closed.empty else pd.Series(dtype=float)
    if r.empty:
        return {"n": 0, "winrate": math.nan, "exp_r": math.nan, "total_r": 0.0, "pf": math.nan}
    loss = r[r <= 0].sum()
    return {"n": int(len(r)), "winrate": float((r > 0).mean() * 100), "exp_r": float(r.mean()),
            "total_r": float(r.sum()), "pf": float(r[r > 0].sum() / abs(loss)) if loss != 0 else math.inf}
