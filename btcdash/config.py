"""Configuración central: parámetros operativos, presets y lectura de secretos."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields, replace

# ---------------------------------------------------------------------------
# Timeframes
# ---------------------------------------------------------------------------
TF_MS = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
}


def tf_ms(tf: str) -> int:
    try:
        return TF_MS[tf]
    except KeyError as exc:  # pragma: no cover - error de programación
        raise ValueError(f"Timeframe no soportado: {tf}") from exc


# ---------------------------------------------------------------------------
# Estrategias y modos
# ---------------------------------------------------------------------------
STRATEGIES = [
    "Tendencia + Liquidez",
    "Pullback EMA50",
    "Sweep de Liquidez",
    "Ruptura de Estructura",
    "Reversión Extrema",
    "FVG + Tendencia",
]

STRATEGY_HELP = {
    "Tendencia + Liquidez": "4H y 1H alineados; entrada a favor con el precio del lado correcto de la EMA20 de 15M.",
    "Pullback EMA50": "Tendencia en 1H; el precio retrocede a la EMA50 de 15M y la vela de entrada cierra a favor.",
    "Sweep de Liquidez": "La vela barre un nivel de liquidez (día anterior / sesión) y cierra de vuelta del otro lado.",
    "Ruptura de Estructura": "Cierre por encima/debajo del rango de 20 velas con volumen relativo ≥ 1.2x.",
    "Reversión Extrema": "RSI 15M en extremo (≤30 / ≥70) con mecha de rechazo marcada en la vela de entrada.",
    "FVG + Tendencia": "Precio dentro o cerca de un FVG abierto de 15M, alineado con la tendencia de 1H/15M.",
}

# min_score, rr_target, min_rr_net, max_sl_atr
MODE_PRESETS = {
    "Conservador": dict(min_score=8, rr_target=2.2, min_rr_net=1.6, max_sl_atr=2.0),
    "Normal": dict(min_score=7, rr_target=2.0, min_rr_net=1.4, max_sl_atr=2.5),
    "Agresivo": dict(min_score=6, rr_target=1.6, min_rr_net=1.2, max_sl_atr=2.5),
    "Scalping": dict(min_score=5, rr_target=1.4, min_rr_net=1.0, max_sl_atr=1.5),
}
MODES = list(MODE_PRESETS) + ["Personalizado"]

ENTRY_TIMEFRAMES = ["5m", "15m"]
CONTEXT_TIMEFRAMES = ["15m", "1h", "4h"]


@dataclass
class Settings:
    # Mercado
    exchange: str = "okx"
    symbol: str = "BTC/USDT:USDT"
    entry_tf: str = "5m"

    # Estrategia
    strategy: str = "Sweep de Liquidez"
    mode: str = "Normal"
    min_score: int = 7
    rr_target: float = 2.0
    min_rr_net: float = 1.4          # RR neto, después de comisiones y slippage
    max_sl_atr: float = 2.5          # SL máximo permitido, en ATR de 15M
    min_sl_atr: float = 0.5          # SL mínimo (evita stops dentro del ruido)

    # Riesgo / cuenta
    account_usd: float = 1000.0
    risk_pct: float = 0.5            # porcentaje: 0.5 = 0.5 % de la cuenta por trade
    leverage: float = 10.0
    fee_pct: float = 0.05            # comisión taker por lado, en %
    slippage_bps: float = 1.0        # slippage por lado, en puntos básicos

    # Filtros
    session_filter: bool = True      # operar solo en killzones (UTC)
    sessions_utc: list = field(default_factory=lambda: [[7, 10], [13, 16]])
    avoid_weekends: bool = True
    require_fvg: bool = False
    fvg_min_atr: float = 0.20
    fvg_max_dist_atr: float = 1.50

    # Gestión intradía
    max_hold_hours: float = 8.0
    max_signals_per_day: int = 4
    max_daily_loss_r: float = 3.0

    # Alertas (worker)
    # Por defecto el worker vigila solo las que dieron expectativa neta >= 0 en el
    # backtest de 180 días (ver README). Se cambia desde la pestaña Sistema.
    watch_strategies: list = field(default_factory=lambda: ["Sweep de Liquidez", "Ruptura de Estructura"])
    alert_valid: bool = True
    alert_forming: bool = False
    alert_results: bool = True
    alert_bias: bool = True
    alert_daily_summary: bool = True
    alert_market_update: bool = True   # reporte de mercado con plan operativo
    market_update_minutes: int = 5
    forming_gap: int = 1

    # Presentación
    tz: str = "America/Argentina/Buenos_Aires"

    # -- derivados -----------------------------------------------------------
    @property
    def risk_fraction(self) -> float:
        """Riesgo por trade como fracción (0.005 = 0.5 %)."""
        return float(self.risk_pct) / 100.0

    @property
    def fee_fraction(self) -> float:
        return float(self.fee_pct) / 100.0

    @property
    def slippage_fraction(self) -> float:
        return float(self.slippage_bps) / 10_000.0

    @property
    def max_hold_bars(self) -> int:
        return max(1, int(self.max_hold_hours * 3_600_000 // tf_ms(self.entry_tf)))

    def with_mode(self, mode: str | None = None) -> "Settings":
        """Devuelve una copia con el preset del modo aplicado."""
        mode = mode or self.mode
        preset = MODE_PRESETS.get(mode)
        if not preset:
            return replace(self, mode=mode)
        return replace(self, mode=mode, **preset)

    def for_strategy(self, strategy: str) -> "Settings":
        return replace(self, strategy=strategy)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict | None) -> "Settings":
        if not data:
            return cls()
        allowed = {f.name for f in fields(cls)}
        clean = {k: v for k, v in data.items() if k in allowed}
        s = cls(**clean)
        if s.strategy not in STRATEGIES:
            s.strategy = STRATEGIES[0]
        s.watch_strategies = [x for x in s.watch_strategies if x in STRATEGIES] or list(STRATEGIES)
        if s.entry_tf not in ENTRY_TIMEFRAMES:
            s.entry_tf = "5m"
        return s


# ---------------------------------------------------------------------------
# Secretos: Streamlit secrets si existe, si no variables de entorno.
# ---------------------------------------------------------------------------
def get_secret(name: str, default: str = "") -> str:
    value = os.environ.get(name, "")
    if value:
        return value.strip()
    try:  # Streamlit es opcional (el worker no lo necesita)
        import streamlit as st  # noqa: WPS433

        value = st.secrets.get(name, "")
    except Exception:
        value = ""
    return str(value or default).strip()
