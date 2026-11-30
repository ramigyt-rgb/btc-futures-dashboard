"""Gráficos Plotly."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from ..engine import Evaluation, levels
from .style import AMBER, GREEN, MUTED, ORANGE, RED

LAYOUT = dict(template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
              margin=dict(l=10, r=10, t=30, b=10), hovermode="x unified",
              legend=dict(orientation="h", yanchor="bottom", y=1.01, x=0))


def _local(ts_ms, tz):
    return pd.to_datetime(ts_ms, unit="ms", utc=True).dt.tz_convert(tz).dt.tz_localize(None)


def price_chart(feat: pd.DataFrame, tz: str, bars: int = 250, ev: Evaluation | None = None,
                fvg_zones: list | None = None, signals: pd.DataFrame | None = None,
                show_emas: bool = True, show_vwap: bool = True, show_levels: bool = True) -> go.Figure:
    d = feat.tail(bars).copy()
    x = _local(d["ts"], tz)
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.66, 0.16, 0.18], vertical_spacing=0.02)
    fig.add_trace(go.Candlestick(x=x, open=d["open"], high=d["high"], low=d["low"], close=d["close"], name="Precio",
                                 increasing_line_color=GREEN, decreasing_line_color=RED, showlegend=False), 1, 1)
    if show_emas:
        for col, color, name in (("ema20", "#38bdf8", "EMA20"), ("ema50", AMBER, "EMA50"), ("ema200", "#a78bfa", "EMA200")):
            fig.add_trace(go.Scatter(x=x, y=d[col], name=name, line=dict(color=color, width=1.2)), 1, 1)
    if show_vwap and "vwap" in d:
        fig.add_trace(go.Scatter(x=x, y=d["vwap"], name="VWAP", line=dict(color="#e2e8f0", width=1, dash="dot")), 1, 1)

    x0, x1 = x.iloc[0], x.iloc[-1]
    if fvg_zones:
        start_ts = pd.Timestamp(int(d["ts"].iloc[0]), unit="ms", tz="UTC")
        for z in fvg_zones:
            zs = pd.Timestamp(z["start"]).tz_localize("UTC") if pd.Timestamp(z["start"]).tzinfo is None else pd.Timestamp(z["start"])
            ze = z["end"]
            ze = (pd.Timestamp(ze).tz_localize("UTC") if pd.Timestamp(ze).tzinfo is None else pd.Timestamp(ze)) if ze is not None else None
            if ze is not None and ze < start_ts:
                continue
            fx0 = max(zs, start_ts).tz_convert(tz).tz_localize(None)
            fx1 = ze.tz_convert(tz).tz_localize(None) if ze is not None else x1
            color = "rgba(34,197,94,0.13)" if z["dir"] == 1 else "rgba(239,68,68,0.13)"
            if z["status"] != "abierto":
                color = "rgba(148,163,184,0.08)"
            fig.add_shape(type="rect", x0=fx0, x1=fx1, y0=z["lo"], y1=z["hi"], fillcolor=color, line_width=0, row=1, col=1)

    if show_levels:
        for name, lvl in levels(d.iloc[-1].to_dict()).items():
            fig.add_shape(type="line", x0=x0, x1=x1, y0=lvl, y1=lvl, line=dict(color=MUTED, width=1, dash="dash"), row=1, col=1)
            fig.add_annotation(x=x1, y=lvl, text=name, showarrow=False, xanchor="right", yanchor="bottom",
                               font=dict(size=10, color=MUTED), row=1, col=1)

    if ev is not None and not math.isnan(ev.sl):
        for y, color, label in ((ev.entry, "#e2e8f0", "Entrada"), (ev.sl, RED, "SL"), (ev.tp, GREEN, "TP")):
            fig.add_shape(type="line", x0=x0, x1=x1, y0=y, y1=y, line=dict(color=color, width=1.5), row=1, col=1)
            fig.add_annotation(x=x0, y=y, text=f"{label} {y:,.0f}", showarrow=False, xanchor="left", yanchor="bottom",
                               font=dict(size=11, color=color), row=1, col=1)

    if signals is not None and not signals.empty:
        s = signals[signals["bar_ms"] >= int(d["ts"].iloc[0])]
        for direction, sym, color in (("LONG", "triangle-up", GREEN), ("SHORT", "triangle-down", RED)):
            ss = s[s["direction"] == direction]
            if not ss.empty:
                fig.add_trace(go.Scatter(x=_local(ss["bar_ms"], tz), y=ss["entry"], mode="markers", name=f"Señal {direction}",
                                         marker=dict(symbol=sym, size=12, color=color, line=dict(width=1, color="white")),
                                         text=ss["strategy"] + " · " + ss["status"], hoverinfo="text+y"), 1, 1)

    colors = np.where(d["close"] >= d["open"], "rgba(34,197,94,0.5)", "rgba(239,68,68,0.5)")
    fig.add_trace(go.Bar(x=x, y=d["volume"], marker_color=colors, name="Volumen", showlegend=False), 2, 1)
    fig.add_trace(go.Scatter(x=x, y=d["rsi"], name="RSI", line=dict(color=ORANGE, width=1.2), showlegend=False), 3, 1)
    for lvl in (30, 50, 70):
        fig.add_shape(type="line", x0=x0, x1=x1, y0=lvl, y1=lvl, line=dict(color=MUTED, width=1, dash="dot"), row=3, col=1)
    fig.update_layout(**LAYOUT, height=720, xaxis_rangeslider_visible=False)
    fig.update_yaxes(title_text="RSI", range=[0, 100], row=3, col=1)
    return fig


def equity_chart(eq: pd.DataFrame, tz: str, start_equity: float) -> go.Figure:
    x = _local(eq["ts"], tz)
    peak = eq["equity"].cummax()
    dd = (eq["equity"] / peak - 1) * 100
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.72, 0.28], vertical_spacing=0.04)
    fig.add_trace(go.Scatter(x=x, y=eq["equity"], name="Equity", line=dict(color=ORANGE, width=2)), 1, 1)
    fig.add_shape(type="line", x0=x.iloc[0], x1=x.iloc[-1], y0=start_equity, y1=start_equity,
                  line=dict(color=MUTED, dash="dot"), row=1, col=1)
    fig.add_trace(go.Scatter(x=x, y=dd, name="Drawdown %", line=dict(color=RED, width=1), fill="tozeroy",
                             fillcolor="rgba(239,68,68,0.15)"), 2, 1)
    fig.update_layout(**LAYOUT, height=420)
    lo, hi = min(eq["equity"].min(), start_equity), max(eq["equity"].max(), start_equity)
    pad = max((hi - lo) * 0.08, start_equity * 0.002)
    fig.update_yaxes(range=[lo - pad, hi + pad], title_text="USDT", row=1, col=1)
    fig.update_yaxes(title_text="DD %", row=2, col=1)
    return fig


def bars_chart(df: pd.DataFrame, x: str, y: str, title: str) -> go.Figure:
    colors = [GREEN if v >= 0 else RED for v in df[y]]
    fig = go.Figure(go.Bar(x=df[x].astype(str), y=df[y], marker_color=colors))
    fig.update_layout(**LAYOUT, height=280, title=title, showlegend=False)
    return fig


def mc_chart(mc: dict) -> go.Figure:
    fig = make_subplots(rows=1, cols=2, subplot_titles=("Curvas simuladas", "Distribución del drawdown máx. (%)"))
    for curve in mc["sample_curves"]:
        fig.add_trace(go.Scatter(y=curve, mode="lines", line=dict(width=1, color="rgba(249,115,22,0.25)"), showlegend=False), 1, 1)
    fig.add_trace(go.Histogram(x=mc["dd_values"], nbinsx=40, marker_color=RED, showlegend=False), 1, 2)
    fig.update_layout(**LAYOUT, height=340)
    return fig
