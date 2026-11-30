"""Estilos y helpers de formato para la UI."""
from __future__ import annotations

import math

import pandas as pd
import streamlit as st

GREEN, RED, AMBER, MUTED, ORANGE = "#22c55e", "#ef4444", "#f59e0b", "#94a3b8", "#f97316"

CSS = """
<style>
.block-container {padding-top: 1.6rem; padding-bottom: 2rem; max-width: 1500px;}
[data-testid="stMetricValue"] {font-size: 1.35rem;}
[data-testid="stMetricLabel"] p {color: #94a3b8;}
.bd-badge {display:inline-block;padding:4px 12px;border-radius:999px;font-weight:700;font-size:0.95rem;}
.bd-valid {background:rgba(34,197,94,.15);color:#22c55e;border:1px solid rgba(34,197,94,.5);}
.bd-forming {background:rgba(245,158,11,.15);color:#f59e0b;border:1px solid rgba(245,158,11,.5);}
.bd-none {background:rgba(148,163,184,.12);color:#cbd5e1;border:1px solid rgba(148,163,184,.4);}
.bd-long {color:#22c55e;font-weight:800;}
.bd-short {color:#ef4444;font-weight:800;}
.bd-title {font-size:1.6rem;font-weight:800;margin:0;}
.bd-sub {color:#94a3b8;font-size:.9rem;margin-top:-4px;}
.bd-check {margin:2px 0;font-size:.92rem;}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def num(v, d: int = 0, suffix: str = "") -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    if math.isnan(v) or math.isinf(v):
        return "∞" if (isinstance(v, float) and math.isinf(v)) else "—"
    return f"{v:,.{d}f}{suffix}"


def pct(v, d: int = 2) -> str:
    return num(v, d, " %")


def when(ms, tz: str, fmt: str = "%d/%m %H:%M") -> str:
    try:
        return pd.Timestamp(int(ms), unit="ms", tz="UTC").tz_convert(tz).strftime(fmt)
    except Exception:
        return "—"


def status_badge(status: str) -> str:
    from ..engine import FORMING, STATUS_LABEL, VALID

    cls = "bd-valid" if status == VALID else "bd-forming" if status == FORMING else "bd-none"
    return f'<span class="bd-badge {cls}">{STATUS_LABEL[status]}</span>'


def direction_html(direction: str) -> str:
    return f'<span class="bd-long">LONG ▲</span>' if direction == "LONG" else '<span class="bd-short">SHORT ▼</span>'


def trend_icon(v) -> str:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return "⚪"
    return "🟢" if v > 0 else "🔴" if v < 0 else "⚪"
