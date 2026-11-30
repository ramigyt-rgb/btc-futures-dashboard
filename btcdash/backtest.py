"""Backtest realista, walk-forward y Monte Carlo.

Reglas de simulación (las mismas que usa el diario de señales del worker):

* La señal se decide al CIERRE de la vela ``i`` y se entra en la APERTURA de
  ``i+1`` con slippage.
* SL y TP se revisan vela a vela; si ambos se tocan en la misma vela se asume SL
  (conservador). Si la vela abre más allá del SL, se sale en la apertura.
* Comisión taker en entrada y salida; slippage en entrada, SL y salida por tiempo.
* Salida por tiempo tras ``max_hold_hours``.
* Una posición a la vez; límites diarios de señales y de pérdida en R.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np
import pandas as pd

from .config import STRATEGIES, Settings
from .engine import VALID, evaluate

TRADE_COLUMNS = ["strategy", "direction", "signal_ms", "entry_ms", "exit_ms", "entry", "sl", "tp", "exit",
                 "outcome", "bars", "r", "r_gross", "pnl_usd", "fees_usd", "equity", "score", "rr_net"]


# ---------------------------------------------------------------------------
# Salida de una operación
# ---------------------------------------------------------------------------
def simulate_exit(bars: pd.DataFrame, direction: str, sl: float, tp: float, max_bars: int):
    """Recorre ``bars`` (desde la vela de entrada) y devuelve (outcome, precio, ts, n_velas, idx).

    outcome: ``TP`` | ``SL`` | ``TIEMPO`` | ``ABIERTA`` (sin datos suficientes aún).
    """
    long = direction == "LONG"
    o, h, l, c, ts = (bars[k].to_numpy() for k in ("open", "high", "low", "close", "ts"))
    n = min(len(bars), max_bars)
    for j in range(n):
        if long:
            if o[j] <= sl:
                return "SL", float(o[j]), int(ts[j]), j + 1, j
            if o[j] >= tp:
                return "TP", float(o[j]), int(ts[j]), j + 1, j
            hit_sl, hit_tp = l[j] <= sl, h[j] >= tp
        else:
            if o[j] >= sl:
                return "SL", float(o[j]), int(ts[j]), j + 1, j
            if o[j] <= tp:
                return "TP", float(o[j]), int(ts[j]), j + 1, j
            hit_sl, hit_tp = h[j] >= sl, l[j] <= tp
        if hit_sl:
            return "SL", float(sl), int(ts[j]), j + 1, j
        if hit_tp:
            return "TP", float(tp), int(ts[j]), j + 1, j
    if len(bars) >= max_bars and n > 0:
        return "TIEMPO", float(c[n - 1]), int(ts[n - 1]), n, n - 1
    return "ABIERTA", math.nan, None, n, n - 1


def trade_pnl(direction: str, entry: float, exit_price: float, outcome: str, s: Settings):
    """Precio de entrada/salida efectivos y PnL en puntos (neto y bruto) por 1 BTC."""
    sg = 1 if direction == "LONG" else -1
    slip = s.slippage_fraction
    eff_exit = exit_price if outcome == "TP" else exit_price * (1 - sg * slip)
    gross = (eff_exit - entry) * sg
    fees = (entry + eff_exit) * s.fee_fraction
    return eff_exit, gross - fees, gross, fees


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------
@dataclass
class BacktestResult:
    trades: pd.DataFrame
    equity: pd.DataFrame
    metrics: dict
    settings: Settings
    strategies: list = field(default_factory=list)


def _day_key(ts_ms: int, tz: str) -> str:
    return pd.Timestamp(ts_ms, unit="ms", tz="UTC").tz_convert(tz).strftime("%Y-%m-%d")


def run_backtest(feat: pd.DataFrame, s: Settings, strategies: list | None = None, start_ms: int | None = None) -> BacktestResult:
    strategies = strategies or [s.strategy]
    feat = feat.reset_index(drop=True)
    recs = feat.to_dict("records")
    n = len(recs)
    ts = feat["ts"].to_numpy()
    hours = (pd.to_datetime(feat["ts"], unit="ms", utc=True).dt.hour + pd.to_datetime(feat["ts"], unit="ms", utc=True).dt.minute / 60).to_numpy()
    weekday = pd.to_datetime(feat["ts"], unit="ms", utc=True).dt.day_of_week.to_numpy()
    in_sess = np.zeros(n, dtype=bool)
    for a, b in s.sessions_utc:
        in_sess |= (hours >= a) & (hours < b)

    equity = float(s.account_usd)
    rows, curve = [], [(int(ts[0]) if n else 0, equity)]
    day_count: dict = {}
    day_r: dict = {}
    i = 0
    first = int(np.searchsorted(ts, start_ms)) if start_ms else 0
    i = max(i, first)
    while i < n - 1:
        if s.session_filter and not in_sess[i]:
            i += 1
            continue
        if s.avoid_weekends and weekday[i] >= 5:
            i += 1
            continue
        dk = _day_key(int(ts[i]), s.tz)
        ctx = None
        if day_count.get(dk, 0) >= s.max_signals_per_day or day_r.get(dk, 0.0) <= -abs(s.max_daily_loss_r):
            i += 1
            continue
        best = None
        for st in strategies:
            ev = evaluate(recs[i], s, st, ctx)
            if ev.status == VALID and (best is None or ev.score > best.score):
                best = ev
        if best is None:
            i += 1
            continue
        d, sg = best.direction, (1 if best.direction == "LONG" else -1)
        nxt = recs[i + 1]
        entry = float(nxt["open"]) * (1 + sg * s.slippage_fraction)
        risk_pts = (entry - best.sl) * sg
        if risk_pts <= 0 or (best.tp - entry) * sg <= 0:
            i += 1  # el gap de apertura invalidó la idea
            continue
        future = feat.iloc[i + 1:i + 1 + s.max_hold_bars]
        outcome, px, exit_ms, bars, j = simulate_exit(future, d, best.sl, best.tp, s.max_hold_bars)
        if outcome == "ABIERTA":
            break
        eff_exit, pnl_pts, gross_pts, fee_pts = trade_pnl(d, entry, px, outcome, s)
        cost_pts = entry * 2 * (s.fee_fraction + s.slippage_fraction)
        qty = (equity * s.risk_fraction) / (risk_pts + cost_pts)
        qty = min(qty, equity * s.leverage / entry)
        pnl_usd = qty * pnl_pts
        equity += pnl_usd
        r = pnl_pts / risk_pts
        rows.append({
            "strategy": best.strategy, "direction": d, "signal_ms": int(ts[i]), "entry_ms": int(nxt["ts"]),
            "exit_ms": exit_ms, "entry": entry, "sl": best.sl, "tp": best.tp, "exit": eff_exit, "outcome": outcome,
            "bars": bars, "r": r, "r_gross": gross_pts / risk_pts, "pnl_usd": pnl_usd, "fees_usd": qty * fee_pts,
            "equity": equity, "score": best.score, "rr_net": best.rr_net,
        })
        curve.append((exit_ms, equity))
        day_count[dk] = day_count.get(dk, 0) + 1
        day_r[dk] = day_r.get(dk, 0.0) + r
        i = i + 1 + j + 1  # siguiente vela después de la salida
    trades = pd.DataFrame(rows, columns=TRADE_COLUMNS)
    eq = pd.DataFrame(curve, columns=["ts", "equity"])
    span_days = (ts[-1] - ts[first]) / 86_400_000 if n > first + 1 else 0
    return BacktestResult(trades, eq, metrics(trades, s.account_usd, span_days), s, strategies)


# ---------------------------------------------------------------------------
# Métricas
# ---------------------------------------------------------------------------
def max_drawdown_pct(equity: np.ndarray) -> float:
    eq = np.asarray(equity, dtype=float)
    if eq.size == 0:
        return 0.0
    peak = np.maximum.accumulate(eq)
    return float(np.max((peak - eq) / peak) * 100)


def max_streak(values, losing: bool = True) -> int:
    best = cur = 0
    for v in values:
        cur = cur + 1 if ((v < 0) if losing else (v > 0)) else 0
        best = max(best, cur)
    return best


def metrics(trades: pd.DataFrame, start_equity: float, span_days: float = 0.0) -> dict:
    n = len(trades)
    base = {"trades": n, "winrate": math.nan, "profit_factor": math.nan, "expectancy_r": math.nan,
            "expectancy_r_gross": math.nan, "total_r": 0.0, "avg_win_r": math.nan, "avg_loss_r": math.nan,
            "net_pnl": 0.0, "return_pct": 0.0, "max_dd_pct": 0.0, "max_loss_streak": 0, "sqn": math.nan,
            "fees_usd": 0.0, "avg_bars": math.nan, "trades_per_week": 0.0, "span_days": span_days}
    if n == 0:
        return base
    r = trades["r"].to_numpy(dtype=float)
    wins, losses = r[r > 0], r[r <= 0]
    eq = np.concatenate([[start_equity], trades["equity"].to_numpy(dtype=float)])
    std = r.std(ddof=1) if n > 1 else math.nan
    base.update({
        "winrate": float((r > 0).mean() * 100),
        "profit_factor": float(wins.sum() / abs(losses.sum())) if losses.sum() != 0 else math.inf,
        "expectancy_r": float(r.mean()),
        "expectancy_r_gross": float(trades["r_gross"].mean()),
        "total_r": float(r.sum()),
        "avg_win_r": float(wins.mean()) if wins.size else math.nan,
        "avg_loss_r": float(losses.mean()) if losses.size else math.nan,
        "net_pnl": float(eq[-1] - start_equity),
        "return_pct": float((eq[-1] / start_equity - 1) * 100),
        "max_dd_pct": max_drawdown_pct(eq),
        "max_loss_streak": max_streak(r),
        "sqn": float(math.sqrt(n) * r.mean() / std) if std and std > 0 else math.nan,
        "fees_usd": float(trades["fees_usd"].sum()),
        "avg_bars": float(trades["bars"].mean()),
        "trades_per_week": float(n / (span_days / 7)) if span_days > 0 else 0.0,
    })
    return base


def breakdown(trades: pd.DataFrame, by: str, tz: str = "UTC") -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    t = trades.copy()
    when = pd.to_datetime(t["entry_ms"], unit="ms", utc=True).dt.tz_convert(tz)
    if by == "hour":
        t["grupo"] = when.dt.hour
    elif by == "weekday":
        t["grupo"] = when.dt.day_of_week.map({0: "Lun", 1: "Mar", 2: "Mié", 3: "Jue", 4: "Vie", 5: "Sáb", 6: "Dom"})
    else:
        t["grupo"] = t[by]
    g = t.groupby("grupo")["r"]
    out = pd.DataFrame({
        "trades": g.size(), "winrate_%": g.apply(lambda x: (x > 0).mean() * 100),
        "expectativa_R": g.mean(), "total_R": g.sum(),
    }).reset_index()
    return out


# ---------------------------------------------------------------------------
# Walk-forward: elegir estrategia en el pasado, medirla en el futuro
# ---------------------------------------------------------------------------
def walk_forward(feat: pd.DataFrame, s: Settings, folds: int = 4, start_ms: int | None = None,
                 strategies: list | None = None, min_trades: int = 5) -> tuple[pd.DataFrame, dict]:
    """Corre cada estrategia por separado, divide el tiempo en ``folds`` ventanas y, en
    cada ventana k, opera la estrategia que mejor expectativa tuvo en la ventana k-1.
    Las ventanas k ≥ 1 son fuera de muestra respecto de esa elección.
    """
    strategies = strategies or list(STRATEGIES)
    per = {st: run_backtest(feat, s.for_strategy(st), [st], start_ms).trades for st in strategies}
    t0 = start_ms or int(feat["ts"].iloc[0])
    t1 = int(feat["ts"].iloc[-1])
    edges = np.linspace(t0, t1, folds + 1)
    rows = []
    oos_r: list = []
    prev_pick = None
    for k in range(folds):
        a, b = edges[k], edges[k + 1]
        stats = {}
        for st, tr in per.items():
            w = tr[(tr["entry_ms"] >= a) & (tr["entry_ms"] < b)]
            stats[st] = (len(w), float(w["r"].mean()) if len(w) else math.nan, w["r"].tolist())
        row = {"ventana": k + 1, "desde": pd.Timestamp(int(a), unit="ms", tz="UTC"), "hasta": pd.Timestamp(int(b), unit="ms", tz="UTC"),
               "estrategia_elegida": prev_pick or "—"}
        if prev_pick:
            nn, exp, rr = stats[prev_pick]
            row.update({"trades_oos": nn, "expectativa_oos_R": exp, "total_oos_R": float(np.sum(rr)) if rr else 0.0})
            oos_r.extend(rr)
        eligible = {st: v for st, v in stats.items() if v[0] >= min_trades and not math.isnan(v[1])}
        best = max(eligible, key=lambda st: eligible[st][1]) if eligible else None
        row["mejor_en_ventana"] = best or "—"
        row["expectativa_mejor_R"] = eligible[best][1] if best else math.nan
        rows.append(row)
        prev_pick = best if best and eligible[best][1] > 0 else None
    summary = {
        "oos_trades": len(oos_r),
        "oos_expectancy_r": float(np.mean(oos_r)) if oos_r else math.nan,
        "oos_total_r": float(np.sum(oos_r)) if oos_r else 0.0,
        "per_strategy": {st: metrics(tr, s.account_usd) for st, tr in per.items()},
    }
    return pd.DataFrame(rows), summary


# ---------------------------------------------------------------------------
# Monte Carlo
# ---------------------------------------------------------------------------
def monte_carlo(r_values, start_equity: float, risk_fraction: float, paths: int = 5000, horizon: int = 100,
                ruin_dd_pct: float = 30.0, seed: int = 42) -> dict:
    r = np.asarray([x for x in r_values if np.isfinite(x)], dtype=float)
    if r.size < 5:
        return {"ok": False, "reason": "Se necesitan al menos 5 operaciones para simular."}
    rng = np.random.default_rng(seed)
    sample = rng.choice(r, size=(paths, horizon), replace=True)
    growth = 1 + sample * risk_fraction            # riesgo compuesto sobre equity
    eq = start_equity * np.cumprod(growth, axis=1)
    eq = np.concatenate([np.full((paths, 1), start_equity), eq], axis=1)
    peak = np.maximum.accumulate(eq, axis=1)
    dd = ((peak - eq) / peak).max(axis=1) * 100
    losing = sample < 0
    streaks = np.zeros(paths, dtype=int)
    cur = np.zeros(paths, dtype=int)
    for j in range(horizon):
        cur = np.where(losing[:, j], cur + 1, 0)
        streaks = np.maximum(streaks, cur)
    final = eq[:, -1]
    return {
        "ok": True, "paths": paths, "horizon": horizon,
        "dd_p50": float(np.percentile(dd, 50)), "dd_p95": float(np.percentile(dd, 95)), "dd_p99": float(np.percentile(dd, 99)),
        "final_p05": float(np.percentile(final, 5)), "final_p50": float(np.percentile(final, 50)), "final_p95": float(np.percentile(final, 95)),
        "prob_loss": float((final < start_equity).mean() * 100), "prob_ruin": float((dd >= ruin_dd_pct).mean() * 100),
        "streak_p50": float(np.percentile(streaks, 50)), "streak_p95": float(np.percentile(streaks, 95)),
        "dd_values": dd, "sample_curves": eq[:40],
    }


def settings_for_backtest(s: Settings, **overrides) -> Settings:
    return replace(s, **overrides)
