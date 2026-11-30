"""Barra lateral: todos los parámetros terminan en un único ``Settings``."""
from __future__ import annotations

import streamlit as st

from ..config import ENTRY_TIMEFRAMES, MODE_PRESETS, MODES, STRATEGIES, STRATEGY_HELP, Settings

KEY = "cfg_"


def _init_defaults(saved: Settings) -> None:
    """Carga una sola vez los valores guardados (los mismos que usa el worker)."""
    if st.session_state.get(KEY + "init"):
        return
    ints = {"min_score", "max_signals_per_day", "leverage"}
    floats = {"rr_target", "min_rr_net", "max_sl_atr", "min_sl_atr", "account_usd", "risk_pct", "fee_pct",
              "slippage_bps", "fvg_min_atr", "fvg_max_dist_atr", "max_hold_hours", "max_daily_loss_r"}
    for k, v in saved.to_dict().items():
        if k in ints:
            v = int(v)
        elif k in floats:
            v = float(v)
        st.session_state.setdefault(KEY + k, v)
    if st.session_state[KEY + "leverage"] not in (1, 2, 3, 5, 10, 20, 25, 50):
        st.session_state[KEY + "leverage"] = 10
    st.session_state[KEY + "init"] = True


def render_sidebar(saved: Settings) -> Settings:
    _init_defaults(saved)
    sb = st.sidebar
    sb.markdown("### ₿ BTC Intraday Pro")

    sb.selectbox("Estrategia", STRATEGIES, key=KEY + "strategy", help="Estrategia principal de la vista Operativa.")
    sb.caption(STRATEGY_HELP[st.session_state[KEY + "strategy"]])
    sb.radio("Timeframe de entrada", ENTRY_TIMEFRAMES, key=KEY + "entry_tf", horizontal=True)
    mode = sb.selectbox("Modo", MODES, key=KEY + "mode")
    preset = MODE_PRESETS.get(mode)
    if preset:  # el preset manda: lo reflejamos en los controles
        for k, v in preset.items():
            st.session_state[KEY + k] = v
    locked = preset is not None

    with sb.expander("🎯 Reglas de entrada", expanded=not locked):
        st.slider("Score mínimo", 1, 10, key=KEY + "min_score", disabled=locked)
        st.number_input("RR objetivo (TP = riesgo × RR)", 1.0, 6.0, step=0.1, key=KEY + "rr_target", disabled=locked)
        st.number_input("RR neto mínimo", 0.5, 5.0, step=0.1, key=KEY + "min_rr_net", disabled=locked,
                        help="Después de comisiones y slippage de entrada y salida.")
        st.number_input("SL máximo (ATR 15M)", 0.5, 6.0, step=0.1, key=KEY + "max_sl_atr", disabled=locked)
        st.number_input("SL mínimo (ATR 15M)", 0.1, 3.0, step=0.1, key=KEY + "min_sl_atr")
        if locked:
            st.caption("Elegí «Personalizado» para editar estas reglas.")

    with sb.expander("💰 Cuenta y riesgo", expanded=True):
        st.number_input("Cuenta (USDT)", 10.0, 10_000_000.0, step=50.0, key=KEY + "account_usd")
        st.number_input("Riesgo por trade (%)", 0.05, 5.0, step=0.05, key=KEY + "risk_pct")
        st.select_slider("Apalancamiento máx.", options=[1, 2, 3, 5, 10, 20, 25, 50], key=KEY + "leverage")
        c1, c2 = st.columns(2)
        c1.number_input("Comisión % / lado", 0.0, 0.2, step=0.005, format="%.3f", key=KEY + "fee_pct")
        c2.number_input("Slippage bps / lado", 0.0, 20.0, step=0.5, key=KEY + "slippage_bps")

    with sb.expander("⏰ Filtros", expanded=False):
        st.toggle("Solo killzones (07–10 y 13–16 UTC)", key=KEY + "session_filter")
        st.toggle("Evitar fines de semana", key=KEY + "avoid_weekends")
        st.toggle("Exigir FVG 15M a favor", key=KEY + "require_fvg")
        c1, c2 = st.columns(2)
        c1.number_input("FVG mín. (ATR)", 0.05, 2.0, step=0.05, key=KEY + "fvg_min_atr")
        c2.number_input("Dist. máx. FVG (ATR)", 0.1, 5.0, step=0.1, key=KEY + "fvg_max_dist_atr")

    with sb.expander("🛡️ Gestión intradía", expanded=False):
        st.number_input("Salida por tiempo (horas)", 0.5, 48.0, step=0.5, key=KEY + "max_hold_hours")
        st.number_input("Máx. señales por día", 1, 20, step=1, key=KEY + "max_signals_per_day")
        st.number_input("Stop diario (R)", 0.5, 20.0, step=0.5, key=KEY + "max_daily_loss_r")

    sb.divider()
    if sb.button("🔄 Actualizar datos"):
        st.session_state["refresh_nonce"] = st.session_state.get("refresh_nonce", 0) + 1
    sb.toggle("Auto-actualizar cada 60 s", key="auto_refresh")

    values = {k[len(KEY):]: v for k, v in st.session_state.items() if isinstance(k, str) and k.startswith(KEY) and k != KEY + "init"}
    merged = {**saved.to_dict(), **values}
    return Settings.from_dict(merged)
