"""Riesgo: tamaño de posición, costos y RR neto.

Convención: ``risk_fraction`` es una fracción (0.005 = 0.5 %). La UI muestra
porcentajes y convierte con ``Settings.risk_fraction``; nunca se pasa un % crudo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class PositionPlan:
    qty: float               # BTC
    notional: float          # USDT
    margin: float            # USDT
    risk_usd: float          # pérdida si toca SL (incluye costos)
    risk_target_usd: float
    capped_by_leverage: bool
    liq_price_est: float     # estimación simple (margen aislado, sin mantenimiento)


def round_trip_cost_pts(entry: float, fee_fraction: float, slippage_fraction: float) -> float:
    """Costo de entrar y salir, en puntos de precio por 1 BTC."""
    return entry * 2 * (fee_fraction + slippage_fraction)


def rr_gross(entry: float, sl: float, tp: float, direction: str) -> float:
    risk = (entry - sl) if direction == "LONG" else (sl - entry)
    reward = (tp - entry) if direction == "LONG" else (entry - tp)
    return reward / risk if risk > 0 else math.nan


def rr_net(entry: float, sl: float, tp: float, direction: str, fee_fraction: float, slippage_fraction: float) -> float:
    """RR después de costos: (beneficio - costos) / (riesgo + costos)."""
    risk = (entry - sl) if direction == "LONG" else (sl - entry)
    reward = (tp - entry) if direction == "LONG" else (entry - tp)
    if not (risk > 0):
        return math.nan
    cost = round_trip_cost_pts(entry, fee_fraction, slippage_fraction)
    return (reward - cost) / (risk + cost)


def position_size(entry: float, sl: float, account_usd: float, risk_fraction: float, leverage: float,
                  fee_fraction: float = 0.0, slippage_fraction: float = 0.0, direction: str = "LONG") -> PositionPlan:
    if not (0 < risk_fraction <= 0.2):
        raise ValueError(f"risk_fraction fuera de rango (¿pasaste un porcentaje?): {risk_fraction}")
    target = account_usd * risk_fraction
    max_notional = account_usd * max(leverage, 1e-9)
    dist = abs(entry - sl)
    if not (entry > 0 and dist > 0):
        return PositionPlan(0.0, 0.0, 0.0, 0.0, target, False, math.nan)
    per_btc_loss = dist + round_trip_cost_pts(entry, fee_fraction, slippage_fraction)
    qty = target / per_btc_loss
    capped = qty * entry > max_notional
    if capped:
        qty = max_notional / entry
    notional = qty * entry
    margin = notional / leverage if leverage > 0 else notional
    liq = entry * (1 - 1 / leverage) if direction == "LONG" else entry * (1 + 1 / leverage)
    return PositionPlan(qty, notional, margin, qty * per_btc_loss, target, capped, liq)
