"""Aplicación Streamlit: acceso, barra lateral y pestañas."""
from __future__ import annotations

import hmac
import time

import streamlit as st

from .. import __version__
from ..config import Settings, get_secret
from ..worker import SETTINGS_KEY
from . import state, views
from .style import inject_css


def _check_access() -> bool:
    key = get_secret("ACCESS_KEY")
    if not key or st.session_state.get("auth_ok"):
        return True
    _, mid, _ = st.columns([1, 1.1, 1])
    with mid:
        st.markdown("<div style='margin-top:12vh;text-align:center'><div style='font-size:52px;color:#f97316;font-weight:900'>₿</div>"
                    "<h2 style='margin:0'>BTC Intraday Pro</h2><p style='color:#94a3b8'>Acceso privado</p></div>",
                    unsafe_allow_html=True)
        with st.form("login"):
            pw = st.text_input("Clave de acceso", type="password")
            if st.form_submit_button("Ingresar", type="primary"):
                if hmac.compare_digest(pw.encode(), key.encode()):
                    st.session_state["auth_ok"] = True
                    st.rerun()
                st.error("Clave incorrecta.")
    return False


def _auto_refresh(seconds: int = 60) -> None:
    st.session_state["_last_full_run"] = time.time()

    @st.fragment(run_every=seconds)
    def _tick():
        if time.time() - st.session_state.get("_last_full_run", 0) >= seconds - 5:
            st.rerun()

    _tick()


def main() -> None:
    inject_css()
    if not _check_access():
        st.stop()

    store = state.store()
    saved = Settings.from_dict(store.kv_get(SETTINGS_KEY) or {})
    from .sidebar import render_sidebar

    s = render_sidebar(saved).with_mode()
    if not get_secret("ACCESS_KEY"):
        st.sidebar.caption("🔓 Acceso abierto: definí ACCESS_KEY en Secrets para protegerlo.")
    st.sidebar.caption(f"v{__version__} · {s.exchange.upper()} · {s.symbol}")

    try:
        with st.spinner("Cargando mercado…"):
            m = state.market(s.exchange, s.symbol, s.entry_tf, s.fvg_min_atr, st.session_state.get("refresh_nonce", 0))
    except Exception as exc:
        st.error(f"No se pudieron cargar datos de {s.exchange.upper()}: {exc}")
        st.stop()
    if m.features.empty:
        st.error("El exchange no devolvió velas suficientes.")
        st.stop()

    tabs = st.tabs(["📍 Operativa", "📈 Gráfico", "🧪 Backtest", "📒 Diario", "⚙️ Sistema"])
    with tabs[0]:
        views.tab_operativa(m, s)
    with tabs[1]:
        views.tab_grafico(m, s)
    with tabs[2]:
        views.tab_backtest(s)
    with tabs[3]:
        views.tab_diario(m, s)
    with tabs[4]:
        views.tab_sistema(s)

    if st.session_state.get("auto_refresh"):
        _auto_refresh(60)
