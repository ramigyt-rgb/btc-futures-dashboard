"""Recursos compartidos y cachés de Streamlit."""
from __future__ import annotations

import json

import streamlit as st

from ..backtest import run_backtest, walk_forward
from ..config import Settings
from ..data.provider import get_provider
from ..data.store import Store
from ..market import MarketState, load_backtest_features, load_market


@st.cache_resource(show_spinner=False)
def store() -> Store:
    return Store()


@st.cache_resource(show_spinner=False)
def provider(exchange: str):
    return get_provider(exchange)


@st.cache_data(ttl=30, show_spinner=False, max_entries=8)
def market(exchange: str, symbol: str, entry_tf: str, fvg_min_atr: float, nonce: int = 0) -> MarketState:
    s = Settings(exchange=exchange, symbol=symbol, entry_tf=entry_tf, fvg_min_atr=fvg_min_atr)
    return load_market(provider(exchange), store(), s)


@st.cache_data(ttl=900, show_spinner=False, max_entries=4)
def backtest_features(exchange: str, symbol: str, entry_tf: str, fvg_min_atr: float, days: int):
    s = Settings(exchange=exchange, symbol=symbol, entry_tf=entry_tf, fvg_min_atr=fvg_min_atr)
    return load_backtest_features(provider(exchange), store(), s, days)


@st.cache_data(ttl=900, show_spinner=False, max_entries=8)
def backtest(settings_json: str, days: int, strategies: tuple):
    s = Settings.from_dict(json.loads(settings_json))
    feat, start = backtest_features(s.exchange, s.symbol, s.entry_tf, s.fvg_min_atr, days)
    return run_backtest(feat, s, list(strategies), start)


@st.cache_data(ttl=900, show_spinner=False, max_entries=4)
def walkforward(settings_json: str, days: int, folds: int):
    s = Settings.from_dict(json.loads(settings_json))
    feat, start = backtest_features(s.exchange, s.symbol, s.entry_tf, s.fvg_min_atr, days)
    return walk_forward(feat, s, folds, start)
