"""Motor de decisión: estrategias, scorecards, niveles y validación.

Entrada: una fila de ``features.build_features`` (dict) + ``Settings``.
Salida: ``Evaluation`` con dirección, estado (VÁLIDA / EN FORMACIÓN / SIN SETUP),
niveles, RR neto y la lista exacta de motivos. Es la misma función para el
dashboard, el backtest y el worker de alertas.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import pandas as pd

from .config import STRATEGIES, Settings
from .features import LEVEL_COLUMNS, LEVEL_NAMES
from .risk import rr_gross, rr_net

VALID, FORMING, NONE = "VALIDA", "EN_FORMACION", "SIN_SETUP"
STATUS_LABEL = {VALID: "✅ Señal válida", FORMING: "🟡 En formación", NONE: "⚪ Sin setup"}
DIR_LABEL = {"LONG": "LONG ▲", "SHORT": "SHORT ▼"}


def _f(row: dict, key: str, default: float = math.nan) -> float:
    v = row.get(key, default)
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(v) else v


def _sign(direction: str) -> int:
    return 1 if direction == "LONG" else -1


# ---------------------------------------------------------------------------
# Lecturas de contexto
# ---------------------------------------------------------------------------
def atr15(row: dict) -> float:
    a = _f(row, "m15_atr")
    return a if a > 0 else _f(row, "atr")


def levels(row: dict) -> dict:
    out = {}
    for c in LEVEL_COLUMNS:
        v = _f(row, c)
        if not math.isnan(v):
            out[LEVEL_NAMES[c]] = v
    return out


def nearest_level(price: float, lv: dict, side: str):
    """Nivel más cercano por arriba (``up``) o por abajo (``down``)."""
    cands = {k: v for k, v in lv.items() if (v > price if side == "up" else v < price)}
    if not cands:
        return None, math.nan
    name = min(cands, key=lambda k: abs(cands[k] - price))
    return name, cands[name]


def sweep_signal(row: dict, lv: dict):
    """Barrida: la vela perfora un nivel y cierra de vuelta. Devuelve (dir, nombre, nivel)."""
    hi, lo, cl, prev = _f(row, "high"), _f(row, "low"), _f(row, "close"), _f(row, "prev_close")
    best = (None, None, math.nan)
    best_depth = 0.0
    for name, L in lv.items():
        if lo < L < cl and prev > L and (L - lo) > best_depth:
            best, best_depth = ("LONG", name, L), L - lo
        if hi > L > cl and prev < L and (hi - L) > best_depth:
            best, best_depth = ("SHORT", name, L), hi - L
    return best


def fvg_for(row: dict, direction: str, max_dist_atr: float):
    """FVG abierto de 15M en la dirección. Devuelve (zona|None, dist_atr, válido)."""
    key = "bull" if direction == "LONG" else "bear"
    lo, hi = _f(row, f"m15_fvg_{key}_lo"), _f(row, f"m15_fvg_{key}_hi")
    if math.isnan(lo) or math.isnan(hi):
        return None, math.nan, False
    price, a = _f(row, "close"), atr15(row)
    dist = 0.0 if lo <= price <= hi else min(abs(price - lo), abs(price - hi))
    dist_atr = dist / a if a > 0 else math.nan
    # un FVG alcista es soporte: el precio debe estar encima o dentro (y viceversa)
    side_ok = price >= lo if direction == "LONG" else price <= hi
    valid = side_ok and (dist == 0 or (not math.isnan(dist_atr) and dist_atr <= max_dist_atr))
    return {"lo": lo, "hi": hi}, dist_atr, valid


def market_bias(row: dict) -> dict:
    h4, h1, m15 = int(_f(row, "h4_trend", 0)), int(_f(row, "h1_trend", 0)), int(_f(row, "m15_trend", 0))
    score = 2 * h4 + 2 * h1 + m15
    if h4 == 1 and h1 == 1:
        label = "ALCISTA"
    elif h4 == -1 and h1 == -1:
        label = "BAJISTA"
    elif score > 0:
        label = "MIXTO ALCISTA"
    elif score < 0:
        label = "MIXTO BAJISTA"
    else:
        label = "NEUTRAL"
    return {"label": label, "score": score, "h4": h4, "h1": h1, "m15": m15, "entry": int(_f(row, "trend", 0))}


def in_session(ts_ms: int, sessions_utc: list) -> bool:
    t = pd.Timestamp(ts_ms, unit="ms", tz="UTC")
    h = t.hour + t.minute / 60
    return any(a <= h < b for a, b in sessions_utc)


def is_weekend(ts_ms: int) -> bool:
    return pd.Timestamp(ts_ms, unit="ms", tz="UTC").weekday() >= 5


# ---------------------------------------------------------------------------
# Scorecards (0..10)
# ---------------------------------------------------------------------------
def trend_scorecard(row: dict, d: str, s: Settings) -> tuple[int, list]:
    sg = _sign(d)
    price, a = _f(row, "close"), atr15(row)
    rsi15 = _f(row, "m15_rsi")
    lv = levels(row)
    t_name, t_lvl = nearest_level(price, lv, "up" if d == "LONG" else "down")
    room_ok = t_name is None or (a > 0 and abs(t_lvl - price) >= 0.5 * a)
    _, _, fvg_ok = fvg_for(row, d, s.fvg_max_dist_atr)
    brk = _f(row, "close") > _f(row, "hh20") if d == "LONG" else _f(row, "close") < _f(row, "ll20")
    checks = [
        ("Tendencia 4H a favor", int(_f(row, "h4_trend", 0)) == sg, 2),
        ("Tendencia 1H a favor", int(_f(row, "h1_trend", 0)) == sg, 2),
        ("Tendencia 15M a favor", int(_f(row, "m15_trend", 0)) == sg, 1),
        (f"Tendencia {s.entry_tf} a favor", int(_f(row, "trend", 0)) == sg, 1),
        ("RSI 15M del lado correcto (50)", (rsi15 > 50) if d == "LONG" else (rsi15 < 50), 1),
        ("Ruptura de rango de 20 velas", bool(brk), 1),
        ("Espacio hasta la próxima liquidez ≥ 0.5 ATR", bool(room_ok), 1),
        ("FVG de 15M a favor", bool(fvg_ok), 1),
    ]
    return sum(p for _, ok, p in checks if ok), checks


def reversion_scorecard(row: dict, d: str, s: Settings) -> tuple[int, list]:
    sg = _sign(d)
    a = atr15(row)
    rsi15 = _f(row, "m15_rsi")
    close, ema20 = _f(row, "close"), _f(row, "m15_ema20")
    wick = _f(row, "lower_wick") if d == "LONG" else _f(row, "upper_wick")
    body = _f(row, "body")
    extreme = (rsi15 <= 30) if d == "LONG" else (rsi15 >= 70)
    very = (rsi15 <= 25) if d == "LONG" else (rsi15 >= 75)
    stretch = a > 0 and (ema20 - close if d == "LONG" else close - ema20) >= 1.5 * a
    sw_dir, _, _ = sweep_signal(row, levels(row))
    checks = [
        ("RSI 15M en extremo (≤30 / ≥70)", bool(extreme), 3),
        ("RSI 15M muy extremo (≤25 / ≥75)", bool(very), 1),
        ("Mecha de rechazo ≥ 1.5x cuerpo y ≥ 0.3 ATR", bool(wick >= 1.5 * body and a > 0 and wick >= 0.3 * a), 2),
        ("Estiramiento ≥ 1.5 ATR desde EMA20 15M", bool(stretch), 1),
        ("Barrida de liquidez a favor", sw_dir == d, 1),
        ("4H no en tendencia en contra", int(_f(row, "h4_trend", 0)) != -sg, 1),
        ("Volumen climático (≥ 1.5x)", _f(row, "vol_ratio", 0) >= 1.5, 1),
    ]
    return sum(p for _, ok, p in checks if ok), checks


# ---------------------------------------------------------------------------
# Gatillos por estrategia: (ok, detalle, ancla de SL o None)
# ---------------------------------------------------------------------------
def trigger(strategy: str, row: dict, d: str, s: Settings):
    sg = _sign(d)
    a = atr15(row)
    close, open_ = _f(row, "close"), _f(row, "open")
    hi, lo = _f(row, "high"), _f(row, "low")
    if strategy == "Tendencia + Liquidez":
        e20 = _f(row, "m15_ema20")
        aligned = int(_f(row, "h4_trend", 0)) == sg and int(_f(row, "h1_trend", 0)) == sg
        side = close > e20 if d == "LONG" else close < e20
        ok = aligned and side and int(_f(row, "trend", 0)) != -sg
        return ok, ("4H+1H alineados y precio del lado de la EMA20 15M" if ok else "4H/1H no alineados o precio contra EMA20 15M"), None
    if strategy == "Pullback EMA50":
        e50 = _f(row, "m15_ema50")
        near = a > 0 and abs(close - e50) <= 0.8 * a
        touched = (lo <= e50 + 0.25 * a) if d == "LONG" else (hi >= e50 - 0.25 * a)
        candle = (close > open_ and close > e50) if d == "LONG" else (close < open_ and close < e50)
        ok = int(_f(row, "h1_trend", 0)) == sg and near and touched and candle
        return ok, ("Retroceso a EMA50 15M con vela a favor" if ok else "Sin retroceso limpio a la EMA50 15M"), None
    if strategy == "Sweep de Liquidez":
        sw_dir, name, L = sweep_signal(row, levels(row))
        ok = sw_dir == d
        anchor = lo if d == "LONG" else hi
        return ok, (f"Barrida de {name} ({L:,.0f})" if ok else "Sin barrida de liquidez a favor"), (anchor if ok else None)
    if strategy == "Ruptura de Estructura":
        lvl = _f(row, "hh20") if d == "LONG" else _f(row, "ll20")
        prev = _f(row, "prev_close")
        fresh = (close > lvl and prev <= lvl) if d == "LONG" else (close < lvl and prev >= lvl)
        ok = fresh and _f(row, "vol_ratio", 0) >= 1.2
        return ok, (f"Ruptura de {lvl:,.0f} con volumen" if ok else "Sin ruptura fresca con volumen ≥ 1.2x"), None
    if strategy == "Reversión Extrema":
        rsi15 = _f(row, "m15_rsi")
        wick = _f(row, "lower_wick") if d == "LONG" else _f(row, "upper_wick")
        extreme = (rsi15 <= 30) if d == "LONG" else (rsi15 >= 70)
        ok = extreme and wick >= 1.5 * _f(row, "body")
        anchor = lo if d == "LONG" else hi
        return ok, ("RSI extremo + mecha de rechazo" if ok else "Sin RSI extremo con rechazo"), (anchor if ok else None)
    if strategy == "FVG + Tendencia":
        zone, _, valid = fvg_for(row, d, s.fvg_max_dist_atr)
        trend_ok = int(_f(row, "h1_trend", 0)) == sg or int(_f(row, "m15_trend", 0)) == sg
        ok = valid and trend_ok
        anchor = (zone["lo"] if d == "LONG" else zone["hi"]) if zone else None
        return ok, ("Precio en/cerca de FVG 15M con tendencia" if ok else "Sin FVG 15M válido con tendencia"), (anchor if ok else None)
    raise ValueError(f"Estrategia desconocida: {strategy}")


# ---------------------------------------------------------------------------
# Evaluación
# ---------------------------------------------------------------------------
@dataclass
class Evaluation:
    strategy: str
    direction: str
    status: str
    score: int
    opp_score: int
    bar_ms: int
    entry: float
    sl: float
    tp: float
    tp1: float
    risk_pts: float
    rr_gross: float
    rr_net: float
    sl_atr: float
    atr15: float
    trigger_ok: bool
    trigger_detail: str
    checks: list = field(default_factory=list)
    blockers: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    target_name: str | None = None
    target_level: float = math.nan
    bias: dict = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return self.status == VALID

    def to_dict(self) -> dict:
        return asdict(self)


def _levels_for(row: dict, d: str, s: Settings, anchor):
    entry, a = _f(row, "close"), atr15(row)
    buf = 0.1 * a
    swing = _f(row, "swing_low") if d == "LONG" else _f(row, "swing_high")
    if anchor is None or (d == "LONG" and anchor >= entry) or (d == "SHORT" and anchor <= entry):
        anchor = swing
    sl = anchor - buf if d == "LONG" else anchor + buf
    risk = (entry - sl) if d == "LONG" else (sl - entry)
    if a > 0 and risk < s.min_sl_atr * a:
        risk = s.min_sl_atr * a
        sl = entry - risk if d == "LONG" else entry + risk
    tp = entry + risk * s.rr_target if d == "LONG" else entry - risk * s.rr_target
    return entry, sl, tp, risk


def evaluate_direction(row: dict, s: Settings, d: str, strategy: str, context: dict | None = None) -> Evaluation:
    context = context or {}
    a = atr15(row)
    card = reversion_scorecard if strategy == "Reversión Extrema" else trend_scorecard
    score, checks = card(row, d, s)
    opp = "SHORT" if d == "LONG" else "LONG"
    opp_score, _ = card(row, opp, s)
    trig_ok, trig_detail, anchor = trigger(strategy, row, d, s)
    entry, sl, tp, risk = _levels_for(row, d, s, anchor)
    rg = rr_gross(entry, sl, tp, d)
    rn = rr_net(entry, sl, tp, d, s.fee_fraction, s.slippage_fraction)
    sl_atr = risk / a if a > 0 else math.nan
    lv = levels(row)
    t_name, t_lvl = nearest_level(entry, lv, "up" if d == "LONG" else "down")
    bar_ms = int(_f(row, "ts", 0))

    blockers: list = []
    warnings: list = []
    if not (a > 0) or math.isnan(_f(row, "h1_trend")) or math.isnan(_f(row, "m15_rsi")):
        blockers.append("Datos insuficientes para calcular contexto (falta historia)")
    if not trig_ok:
        blockers.append(f"Falta gatillo: {trig_detail}")
    if score < s.min_score:
        blockers.append(f"Score {score}/10 < mínimo {s.min_score}")
    if card is trend_scorecard and score <= opp_score:
        blockers.append(f"{d} no supera al lado contrario ({score} vs {opp_score})")
    if math.isnan(rn) or rn < s.min_rr_net:
        blockers.append(f"RR neto {rn:.2f} < mínimo {s.min_rr_net:.2f} (comisiones incluidas)")
    if not math.isnan(sl_atr) and sl_atr > s.max_sl_atr:
        blockers.append(f"SL a {sl_atr:.2f} ATR > máximo {s.max_sl_atr:.2f} ATR")
    if t_name and a > 0 and abs(t_lvl - entry) < 0.35 * a:
        blockers.append(f"Entrada pegada a liquidez: {t_name} ({t_lvl:,.0f})")
    if s.session_filter and bar_ms and not in_session(bar_ms, s.sessions_utc):
        blockers.append("Fuera de killzone (Londres / NY)")
    if s.avoid_weekends and bar_ms and is_weekend(bar_ms):
        blockers.append("Fin de semana")
    if s.require_fvg and not fvg_for(row, d, s.fvg_max_dist_atr)[2]:
        blockers.append("Filtro FVG activo y no hay FVG 15M a favor")
    for b in context.get("blockers", []):
        blockers.append(b)
    if t_name and not math.isnan(t_lvl) and ((d == "LONG" and t_lvl < tp) or (d == "SHORT" and t_lvl > tp)):
        warnings.append(f"Liquidez antes del TP: {t_name} ({t_lvl:,.0f}) — considerar parcial")
    warnings.extend(context.get("warnings", []))

    if not blockers:
        status = VALID
    else:
        structural = [b for b in blockers if b.startswith(("Fuera de", "Fin de semana"))]
        near = score >= s.min_score - s.forming_gap
        if near and len(blockers) - len(structural) <= 2 and (trig_ok or score >= s.min_score):
            status = FORMING
        else:
            status = NONE

    return Evaluation(
        strategy=strategy, direction=d, status=status, score=int(score), opp_score=int(opp_score), bar_ms=bar_ms,
        entry=entry, sl=sl, tp=tp, tp1=entry + risk if d == "LONG" else entry - risk, risk_pts=risk, rr_gross=rg, rr_net=rn, sl_atr=sl_atr, atr15=a,
        trigger_ok=bool(trig_ok), trigger_detail=trig_detail, checks=[(c, bool(ok), p) for c, ok, p in checks],
        blockers=blockers, warnings=warnings, target_name=t_name, target_level=t_lvl, bias=market_bias(row),
    )


_RANK = {VALID: 2, FORMING: 1, NONE: 0}


def evaluate(row: dict, s: Settings, strategy: str | None = None, context: dict | None = None) -> Evaluation:
    """Evalúa ambas direcciones y devuelve la mejor (estado, luego gatillo, luego score)."""
    strategy = strategy or s.strategy
    if strategy not in STRATEGIES:
        raise ValueError(f"Estrategia desconocida: {strategy}")
    long_e = evaluate_direction(row, s, "LONG", strategy, context)
    short_e = evaluate_direction(row, s, "SHORT", strategy, context)

    def key(e: Evaluation):
        return (_RANK[e.status], e.trigger_ok, e.score - e.opp_score if e.strategy != "Reversión Extrema" else e.score)

    if key(long_e) == key(short_e):
        bias = market_bias(row)["score"]
        if bias != 0:
            return long_e if bias > 0 else short_e
        return long_e if _f(row, "close") >= _f(row, "m15_ema200", _f(row, "close")) else short_e
    return max((long_e, short_e), key=key)


def evaluate_all(row: dict, s: Settings, strategies: list | None = None, context: dict | None = None) -> list:
    return [evaluate(row, s, st, context) for st in (strategies or STRATEGIES)]
