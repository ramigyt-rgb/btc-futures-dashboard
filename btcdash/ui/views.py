"""Pestañas del dashboard."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from ..alerts import Notifier, send_once, telegram_chats
from ..backtest import breakdown, monte_carlo
from ..config import STRATEGIES, Settings, tf_ms
from ..data.provider import now_ms
from ..engine import FORMING, STATUS_LABEL, VALID, evaluate, evaluate_all, levels
from ..features import fvg_zones_for_chart
from ..journal import guard_blockers, journal_metrics
from ..market import MarketState
from ..risk import position_size
from ..worker import HEARTBEAT_KEY, SETTINGS_KEY
from . import charts, state
from .style import direction_html, num, pct, status_badge, trend_icon, when


# ---------------------------------------------------------------------------
# Operativa
# ---------------------------------------------------------------------------
def _header(m: MarketState, s: Settings, row: dict) -> None:
    raw = m.frames[s.entry_tf]
    day_ago = raw[raw["ts"] <= raw["ts"].iloc[-1] - 86_400_000]
    chg = (m.last_price / float(day_ago["close"].iloc[-1]) - 1) * 100 if not day_ago.empty else math.nan
    d = m.derivatives
    bias = evaluate(row, s).bias
    c = st.columns(7)
    c[0].metric("Precio", num(m.last_price, 1), pct(chg) if not math.isnan(chg) else None)
    c[1].metric("Sesgo", bias["label"])
    c[2].metric("4H · 1H · 15M · " + s.entry_tf, f"{trend_icon(bias['h4'])} {trend_icon(bias['h1'])} {trend_icon(bias['m15'])} {trend_icon(bias['entry'])}")
    c[3].metric("ATR 15M", num(row.get("m15_atr"), 0) + " pts")
    c[4].metric("Funding", pct(d.funding_rate * 100, 4) if not math.isnan(d.funding_rate) else "—")
    c[5].metric("Open interest", num(d.open_interest_usd / 1e9, 2) + " B" if not math.isnan(d.open_interest_usd) else "—")
    c[6].metric("Spread · Libro", f"{num(d.spread_bps, 2)} bps · {num(d.book_imbalance * 100, 0)}%" if not math.isnan(d.spread_bps) else "—")
    age = m.data_age_sec
    if age > 2 * tf_ms(s.entry_tf) / 1000 + 60:
        st.warning(f"Datos atrasados: la última vela cerrada tiene {age / 60:.0f} min. Revisá la conexión con el exchange.")
    if d.errors:
        st.caption("Derivados no disponibles: " + " · ".join(e[:80] for e in d.errors))


def _setup_card(ev, s: Settings, price: float) -> None:
    with st.container(border=True):
        st.markdown(f"<p class='bd-title'>{ev.strategy} &nbsp; {direction_html(ev.direction)}</p>"
                    f"<p class='bd-sub'>Vela {when(ev.bar_ms, s.tz)} · {s.entry_tf} · modo {s.mode}</p>",
                    unsafe_allow_html=True)
        st.markdown(status_badge(ev.status), unsafe_allow_html=True)
        st.write("")
        plan = position_size(ev.entry, ev.sl, s.account_usd, s.risk_fraction, s.leverage, s.fee_fraction,
                             s.slippage_fraction, ev.direction)
        c = st.columns(4)
        c[0].metric("Entrada", num(ev.entry, 1))
        c[1].metric("Stop loss", num(ev.sl, 1), f"{num(ev.risk_pts, 0)} pts · {num(ev.sl_atr, 2)} ATR", delta_color="off")
        c[2].metric("Take profit", num(ev.tp, 1), f"RR bruto {num(ev.rr_gross, 2)}", delta_color="off")
        c[3].metric("RR neto", num(ev.rr_net, 2), f"mín {s.min_rr_net:.2f}", delta_color="off")
        c = st.columns(4)
        c[0].metric("Score", f"{ev.score}/10", f"contrario {ev.opp_score}", delta_color="off")
        c[1].metric("Tamaño", f"{plan.qty:.4f} BTC", f"{num(plan.notional, 0)} USDT", delta_color="off")
        c[2].metric("Margen", f"{num(plan.margin, 0)} USDT", f"x{s.leverage:g}", delta_color="off")
        c[3].metric("Riesgo real", f"{num(plan.risk_usd, 2)} USDT", f"objetivo {num(plan.risk_target_usd, 2)}", delta_color="off")
        if plan.capped_by_leverage:
            st.warning("El tamaño quedó limitado por el apalancamiento máximo: el riesgo real es menor al objetivo.")
        left, right = st.columns(2)
        with left:
            st.markdown("**Por qué no (bloqueos)**" if ev.blockers else "**Sin bloqueos**")
            for b in ev.blockers:
                st.markdown(f"<p class='bd-check'>⛔ {b}</p>", unsafe_allow_html=True)
            for w in ev.warnings:
                st.markdown(f"<p class='bd-check'>⚠️ {w}</p>", unsafe_allow_html=True)
            st.caption(f"Gatillo: {ev.trigger_detail}")
        with right:
            st.markdown("**Scorecard**")
            for label, ok, pts in ev.checks:
                st.markdown(f"<p class='bd-check'>{'✅' if ok else '▫️'} {label} <span style='color:#64748b'>(+{pts})</span></p>",
                            unsafe_allow_html=True)


def tab_operativa(m: MarketState, s: Settings) -> None:
    row = m.last_row
    store = state.store()
    _header(m, s, row)
    blockers, today = guard_blockers(store, s)
    ctx = {"blockers": blockers}
    ev = evaluate(row, s, s.strategy, ctx)
    left, right = st.columns([1.35, 1])
    with left:
        _setup_card(ev, s, m.last_price)
    with right:
        with st.container(border=True):
            st.markdown("**Todas las estrategias** (misma vela)")
            evs = evaluate_all(row, s, STRATEGIES, ctx)
            table = pd.DataFrame([{
                "Estrategia": e.strategy, "Estado": STATUS_LABEL[e.status], "Dir": e.direction, "Score": e.score,
                "RR neto": round(e.rr_net, 2) if not math.isnan(e.rr_net) else None,
                "Bloqueo principal": e.blockers[0] if e.blockers else "—",
            } for e in evs])
            st.dataframe(table, hide_index=True)
        with st.container(border=True):
            st.markdown("**Niveles de liquidez**")
            a = ev.atr15
            lv = sorted(levels(row).items(), key=lambda kv: -kv[1])
            if lv:
                st.dataframe(pd.DataFrame([{"Nivel": k, "Precio": round(v, 1), "Distancia (ATR)": round((v - m.last_price) / a, 2) if a > 0 else None}
                                           for k, v in lv]), hide_index=True)
            else:
                st.caption("Sin niveles publicados todavía.")
        with st.container(border=True):
            st.markdown("**Hoy**")
            c = st.columns(3)
            c[0].metric("Señales", f"{today['created']}/{s.max_signals_per_day}")
            c[1].metric("Resultado", f"{today['day_r']:+.2f} R")
            c[2].metric("Abiertas", today["open"])
            if blockers:
                st.error(" · ".join(blockers))


# ---------------------------------------------------------------------------
# Gráfico
# ---------------------------------------------------------------------------
def tab_grafico(m: MarketState, s: Settings) -> None:
    c = st.columns([1, 1, 1, 1, 1, 2])
    bars = c[0].selectbox("Velas", [120, 250, 400, 600], index=1, key="chart_bars")
    show_emas = c[1].toggle("EMAs", True, key="chart_emas")
    show_vwap = c[2].toggle("VWAP", True, key="chart_vwap")
    show_lv = c[3].toggle("Liquidez", True, key="chart_lv")
    show_fvg = c[4].toggle("FVG 15M", True, key="chart_fvg")
    show_plan = c[5].toggle("Plan SL/TP de la estrategia", True, key="chart_plan")
    ev = evaluate(m.last_row, s, s.strategy) if show_plan else None
    zones = None
    if show_fvg and "15m" in m.frames:
        zones = fvg_zones_for_chart(m.frames["15m"].iloc[:-1], s.fvg_min_atr)
    sig = state.store().signals(since_ms=int(m.features["ts"].iloc[-min(len(m.features), bars)]))
    fig = charts.price_chart(m.features, s.tz, bars, ev, zones, sig, show_emas, show_vwap, show_lv)
    st.plotly_chart(fig, config={"displaylogo": False})
    st.caption(f"Horario {s.tz}. Solo velas cerradas; la vela en formación no se usa para decidir.")


# ---------------------------------------------------------------------------
# Backtest
# ---------------------------------------------------------------------------
def _metric_row(mt: dict) -> None:
    c = st.columns(6)
    c[0].metric("Operaciones", mt["trades"], f"{mt['trades_per_week']:.1f}/semana", delta_color="off")
    c[1].metric("Winrate", pct(mt["winrate"], 1))
    c[2].metric("Profit factor", num(mt["profit_factor"], 2))
    c[3].metric("Expectativa", f"{num(mt['expectancy_r'], 3)} R", f"bruta {num(mt['expectancy_r_gross'], 3)} R", delta_color="off")
    c[4].metric("Retorno", pct(mt["return_pct"], 2), f"{num(mt['net_pnl'], 0)} USDT", delta_color="off")
    c[5].metric("Drawdown máx.", pct(mt["max_dd_pct"], 2), f"racha −{mt['max_loss_streak']}", delta_color="off")


def tab_backtest(s: Settings) -> None:
    st.markdown("Mismas reglas que en vivo: entrada en la apertura de la vela siguiente, comisiones y slippage, "
                "SL antes que TP si caen en la misma vela, salida por tiempo y límites diarios.")
    c = st.columns([1, 2.5, 1])
    days = c[0].selectbox("Período", [30, 60, 90, 180, 365], index=2, format_func=lambda d: f"{d} días", key="bt_days")
    strats = c[1].multiselect("Estrategias (una posición a la vez)", STRATEGIES, default=[s.strategy], key="bt_strats")
    c[2].write("")
    run = c[2].button("▶️ Correr backtest", type="primary")
    if run:
        st.session_state["bt_req"] = (s.to_json(), days, tuple(strats or [s.strategy]))
    req = st.session_state.get("bt_req")
    if not req:
        st.info("Elegí período y estrategias y apretá «Correr backtest». La primera vez descarga la historia (puede tardar ~1 min).")
        return
    with st.spinner("Descargando historia y simulando…"):
        try:
            res = state.backtest(*req)
        except Exception as exc:
            st.error(f"No se pudo correr el backtest: {exc}")
            return
    if req[0] != s.to_json() or req[1] != days:
        st.caption("Resultados con los parámetros del momento en que se corrió. Volvé a correrlo para aplicar cambios.")
    mt = res.metrics
    _metric_row(mt)
    if mt["trades"] == 0:
        st.warning("Ninguna operación cumplió las reglas en el período. Probá otro modo, más días o desactivar filtros.")
        return
    st.caption(f"Comisiones pagadas: {num(mt['fees_usd'], 2)} USDT · SQN {num(mt['sqn'], 2)} · "
               f"duración media {num(mt['avg_bars'] * tf_ms(res.settings.entry_tf) / 60000, 0)} min")
    st.plotly_chart(charts.equity_chart(res.equity, s.tz, res.settings.account_usd), config={"displaylogo": False})

    t1, t2, t3, t4 = st.tabs(["Operaciones", "Por estrategia / hora", "Walk-forward", "Monte Carlo"])
    with t1:
        tr = res.trades.copy()
        tr["entrada_hora"] = pd.to_datetime(tr["entry_ms"], unit="ms", utc=True).dt.tz_convert(s.tz).dt.strftime("%d/%m %H:%M")
        st.dataframe(tr[["entrada_hora", "strategy", "direction", "entry", "sl", "tp", "exit", "outcome", "r", "pnl_usd", "score"]]
                     .rename(columns={"strategy": "estrategia", "direction": "dir", "outcome": "salida"}).iloc[::-1],
                     hide_index=True, column_config={
                         "entry": st.column_config.NumberColumn(format="%.1f"), "sl": st.column_config.NumberColumn(format="%.1f"),
                         "tp": st.column_config.NumberColumn(format="%.1f"), "exit": st.column_config.NumberColumn(format="%.1f"),
                         "r": st.column_config.NumberColumn("R", format="%.2f"), "pnl_usd": st.column_config.NumberColumn("PnL", format="%.2f")})
        st.download_button("⬇️ Descargar CSV", res.trades.to_csv(index=False).encode(), "backtest_trades.csv", "text/csv")
    with t2:
        a, b = st.columns(2)
        by_s = breakdown(res.trades, "strategy")
        by_d = breakdown(res.trades, "direction")
        a.dataframe(pd.concat([by_s, by_d]), hide_index=True)
        b.plotly_chart(charts.bars_chart(breakdown(res.trades, "hour", s.tz), "grupo", "total_R", f"R total por hora de entrada ({s.tz})"),
                       config={"displaylogo": False})
        st.plotly_chart(charts.bars_chart(breakdown(res.trades, "weekday", s.tz), "grupo", "total_R", "R total por día"),
                        config={"displaylogo": False})
    with t3:
        st.markdown("Corre **cada estrategia por separado**, divide el período en ventanas y en cada ventana opera la "
                    "estrategia que mejor le fue en la ventana anterior. Mide si elegir por el pasado funciona fuera de muestra.")
        folds = st.slider("Ventanas", 3, 8, 4, key="wf_folds")
        if st.button("Correr walk-forward"):
            with st.spinner("Simulando 6 estrategias…"):
                wf, summ = state.walkforward(s.to_json(), req[1], folds)
            c = st.columns(3)
            c[0].metric("Trades fuera de muestra", summ["oos_trades"])
            c[1].metric("Expectativa OOS", f"{num(summ['oos_expectancy_r'], 3)} R")
            c[2].metric("Total OOS", f"{num(summ['oos_total_r'], 2)} R")
            st.dataframe(wf, hide_index=True)
            per = pd.DataFrame([{"estrategia": k, "trades": v["trades"], "winrate_%": v["winrate"], "expectativa_R": v["expectancy_r"],
                                 "PF": v["profit_factor"], "DD_%": v["max_dd_pct"]} for k, v in summ["per_strategy"].items()])
            st.dataframe(per.sort_values("expectativa_R", ascending=False), hide_index=True)
    with t4:
        c = st.columns(4)
        horizon = c[0].number_input("Próximos trades", 20, 1000, 100, 10, key="mc_h")
        paths = c[1].number_input("Escenarios", 500, 20000, 5000, 500, key="mc_p")
        ruin = c[2].number_input("Umbral de ruina (DD %)", 5.0, 90.0, 25.0, 5.0, key="mc_r")
        risk = c[3].number_input("Riesgo por trade %", 0.05, 5.0, float(s.risk_pct), 0.05, key="mc_risk")
        mc = monte_carlo(res.trades["r"].tolist(), s.account_usd, risk / 100, int(paths), int(horizon), ruin)
        if not mc["ok"]:
            st.info(mc["reason"])
        else:
            c = st.columns(5)
            c[0].metric("DD mediano", pct(mc["dd_p50"], 1))
            c[1].metric("DD p95", pct(mc["dd_p95"], 1))
            c[2].metric("Prob. de ruina", pct(mc["prob_ruin"], 1))
            c[3].metric("Prob. de perder", pct(mc["prob_loss"], 1))
            c[4].metric("Racha perdedora p95", f"{mc['streak_p95']:.0f}")
            st.caption(f"Equity final: p5 {num(mc['final_p05'], 0)} · mediana {num(mc['final_p50'], 0)} · p95 {num(mc['final_p95'], 0)} USDT")
            st.plotly_chart(charts.mc_chart(mc), config={"displaylogo": False})


# ---------------------------------------------------------------------------
# Diario
# ---------------------------------------------------------------------------
def tab_diario(m: MarketState, s: Settings) -> None:
    store = state.store()
    st.markdown("#### Señales registradas")
    st.caption("Las registra el worker 24/7 y se cierran solas con la misma lógica del backtest (TP, SL o tiempo).")
    sig = store.signals()
    jm = journal_metrics(sig)
    c = st.columns(5)
    c[0].metric("Cerradas", jm["n"])
    c[1].metric("Winrate", pct(jm["winrate"], 1))
    c[2].metric("Expectativa", f"{num(jm['exp_r'], 3)} R")
    c[3].metric("Total", f"{num(jm['total_r'], 2)} R")
    c[4].metric("Abiertas", int((sig["status"] == "OPEN").sum()) if not sig.empty else 0)
    if sig.empty:
        st.info("Todavía no hay señales. Activá el worker (pestaña Sistema) para que registre y avise 24/7.")
    else:
        view = sig.copy()
        view["vela"] = view["bar_ms"].map(lambda v: when(v, s.tz))
        view["cierre"] = view["exit_ms"].map(lambda v: when(v, s.tz) if pd.notna(v) else "—")
        st.dataframe(view[["vela", "strategy", "direction", "entry", "sl", "tp", "rr_net", "score", "status", "exit_price", "r_multiple", "cierre"]]
                     .rename(columns={"strategy": "estrategia", "direction": "dir", "status": "estado", "r_multiple": "R"}),
                     hide_index=True, column_config={c: st.column_config.NumberColumn(format="%.1f") for c in ("entry", "sl", "tp", "exit_price")})

    st.divider()
    st.markdown("#### Mis trades (registro manual)")
    with st.form("new_trade", clear_on_submit=True):
        ev = evaluate(m.last_row, s, s.strategy)
        c = st.columns(6)
        direction = c[0].selectbox("Dirección", ["LONG", "SHORT"], index=0 if ev.direction == "LONG" else 1)
        entry = c[1].number_input("Entrada", value=float(round(m.last_price, 1)), step=10.0)
        sl0 = ev.sl if not math.isnan(ev.sl) else m.last_price * 0.99
        tp0 = ev.tp if not math.isnan(ev.tp) else m.last_price * 1.02
        sl = c[2].number_input("SL", value=float(round(sl0, 1)), step=10.0)
        tp = c[3].number_input("TP", value=float(round(tp0, 1)), step=10.0)
        qty = c[4].number_input("Cantidad BTC", value=0.01, min_value=0.0001, step=0.001, format="%.4f")
        strat = c[5].selectbox("Estrategia", STRATEGIES, index=STRATEGIES.index(s.strategy))
        notes = st.text_input("Notas")
        if st.form_submit_button("➕ Registrar trade"):
            store.add_trade({"symbol": s.symbol, "direction": direction, "entry": entry, "sl": sl, "tp": tp, "qty": qty,
                             "leverage": s.leverage, "strategy": strat, "notes": notes})
            st.success("Trade registrado.")
    trades = store.trades()
    if trades.empty:
        st.caption("Sin trades manuales.")
        return
    open_t = trades[trades["status"] == "OPEN"]
    for t in open_t.to_dict("records"):
        sg = 1 if t["direction"] == "LONG" else -1
        pnl = (m.last_price - t["entry"]) * sg * t["qty"]
        risk = abs(t["entry"] - t["sl"]) * t["qty"]
        with st.container(border=True):
            c = st.columns([2, 1, 1, 1, 1.4])
            c[0].markdown(f"{direction_html(t['direction'])} **{t['strategy']}** · {when(t['opened_ms'], s.tz)}", unsafe_allow_html=True)
            c[1].metric("Entrada", num(t["entry"], 1))
            c[2].metric("PnL", f"{num(pnl, 2)} USDT")
            c[3].metric("R actual", num(pnl / risk if risk else math.nan, 2))
            exit_px = c[4].number_input("Precio de cierre", value=float(round(m.last_price, 1)), key=f"exit_{t['id']}")
            if c[4].button("Cerrar", key=f"close_{t['id']}"):
                pnl_c = (exit_px - t["entry"]) * sg * t["qty"]
                fees = (t["entry"] + exit_px) * t["qty"] * s.fee_fraction
                store.update_trade(t["id"], status="CLOSED", exit_price=exit_px, closed_ms=now_ms(),
                                   pnl_usd=pnl_c - fees, r_multiple=(pnl_c - fees) / risk if risk else None)
                st.rerun()
    closed = trades[trades["status"] == "CLOSED"]
    if not closed.empty:
        st.markdown("**Cerrados**")
        c = st.columns(3)
        c[0].metric("Trades", len(closed))
        c[1].metric("PnL neto", f"{num(closed['pnl_usd'].sum(), 2)} USDT")
        c[2].metric("Expectativa", f"{num(pd.to_numeric(closed['r_multiple'], errors='coerce').mean(), 2)} R")
        st.dataframe(closed[["opened_ms", "direction", "strategy", "entry", "exit_price", "qty", "pnl_usd", "r_multiple", "notes"]]
                     .assign(opened_ms=lambda x: x["opened_ms"].map(lambda v: when(v, s.tz))), hide_index=True)


# ---------------------------------------------------------------------------
# Sistema
# ---------------------------------------------------------------------------
def tab_sistema(s: Settings) -> None:
    store = state.store()
    hb = store.kv_get(HEARTBEAT_KEY)
    c = st.columns(3)
    with c[0].container(border=True):
        st.markdown("**Worker 24/7**")
        if not hb:
            st.warning("Sin datos del worker en esta base. Ver instrucciones abajo.")
        else:
            age = (now_ms() - int(hb.get("started_ms", 0))) / 60000
            (st.success if hb.get("ok") and age < 20 else st.error)(
                f"Última corrida hace {age:.0f} min · {'OK' if hb.get('ok') else 'ERROR'} · {hb.get('duration_s', '?')} s")
            if hb.get("error"):
                st.code(hb["error"])
            st.caption(f"Canales: {', '.join(hb.get('channels') or []) or 'ninguno'} · Enviadas: {', '.join(hb.get('sent') or []) or '—'}")
    with c[1].container(border=True):
        st.markdown("**Almacenamiento**")
        st.write(f"{store.backend} · `{store.location}`")
        if store.backend == "sqlite":
            st.caption("SQLite local: en Streamlit Cloud se borra al reiniciar. Configurá DATABASE_URL (Postgres) para "
                       "que el diario sea permanente y compartido con el worker.")
    with c[2].container(border=True):
        st.markdown("**Alertas desde el dashboard**")
        n = Notifier.from_env()
        st.write("Canales: " + (", ".join(n.channels) or "ninguno (faltan secrets)"))
        if st.button("📲 Enviar alerta de prueba", disabled=not n.channels):
            key = f"test:{now_ms()}"
            ok, res = send_once(store, n, key, "prueba", "🚀 <b>BTC Intraday Pro</b>: alertas funcionando.")
            (st.success if ok else st.error)(str(res))
        if n.telegram_token and not n.telegram_chat_id and st.button("🔎 Buscar mi chat ID"):
            chats = telegram_chats(n.telegram_token)
            if chats:
                st.success("Copiá el ID en TELEGRAM_CHAT_ID: " + " · ".join(f"{t} → `{i}`" for i, t in chats))
            else:
                st.info("Mandale cualquier mensaje a tu bot en Telegram y volvé a apretar.")

    with st.container(border=True):
        st.markdown("**Configuración que usa el worker**")
        saved = Settings.from_dict(store.kv_get(SETTINGS_KEY) or {})
        st.caption("El worker lee la configuración guardada en la base. Guardá la actual de la barra lateral y elegí qué vigilar.")
        c = st.columns([3, 1, 1, 1, 1, 1, 1])
        watch = c[0].multiselect("Estrategias vigiladas", STRATEGIES, default=saved.watch_strategies, key="w_watch")
        a_upd = c[6].toggle("Reporte c/5 min", saved.alert_market_update, key="w_upd",
                            help="Plan operativo (entrada, SL, TP1, TP2, tamaño, liquidez) al cierre de cada vela.")
        a_valid = c[1].toggle("Señales", saved.alert_valid, key="w_valid")
        a_form = c[2].toggle("En formación", saved.alert_forming, key="w_form")
        a_res = c[3].toggle("Resultados", saved.alert_results, key="w_res")
        a_bias = c[4].toggle("Sesgo", saved.alert_bias, key="w_bias")
        a_sum = c[5].toggle("Resumen diario", saved.alert_daily_summary, key="w_sum")
        if st.button("💾 Guardar para el worker", type="primary"):
            data = s.to_dict()
            data.update(watch_strategies=watch or list(STRATEGIES), alert_valid=a_valid, alert_forming=a_form,
                        alert_results=a_res, alert_bias=a_bias, alert_daily_summary=a_sum,
                        alert_market_update=a_upd)
            store.kv_set(SETTINGS_KEY, data)
            st.success("Guardado. La próxima corrida del worker usa esta configuración.")
        if store.backend == "sqlite":
            st.caption("Con SQLite el worker de GitHub Actions no ve esta base: usá DATABASE_URL o la variable "
                       "BTCDASH_SETTINGS_JSON del repositorio.")

    with st.expander("📜 Alertas enviadas"):
        al = store.alerts()
        if al.empty:
            st.caption("Ninguna todavía.")
        else:
            al["enviada"] = al["sent_ms"].map(lambda v: when(v, s.tz))
            st.dataframe(al[["enviada", "kind", "channels", "message"]], hide_index=True)

    with st.expander("⚙️ Cómo activar las alertas 24/7"):
        st.markdown(
            """
1. Telegram: hablale a **@BotFather** → `/newbot` → copiá el token. Mandale un mensaje a tu bot y obtené tu
   chat ID (botón «Buscar mi chat ID» si cargaste solo el token en los Secrets de Streamlit).
   En GitHub → *Settings → Secrets and variables → Actions* cargá `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`.
2. Recomendado: creá una base Postgres gratis (Supabase o Neon) y cargá `DATABASE_URL` **en GitHub y en los
   Secrets de Streamlit**. Así el dashboard ve el diario y la configuración del worker.
3. El workflow **Alertas 24/7** queda corriendo en bucles de ~50 min y manda el reporte al cierre de cada vela
   de 5 minutos (podés lanzarlo a mano desde *Actions → Alertas 24/7 → Run workflow*).
            """
        )
