import math

import numpy as np
import pandas as pd
import pytest

from btcdash.backtest import metrics, monte_carlo, run_backtest, simulate_exit, walk_forward
from btcdash.config import STRATEGIES, Settings, tf_ms
from btcdash.engine import FORMING, NONE, VALID, evaluate, evaluate_all
from btcdash.features import build_features
from btcdash.indicators import atr, rsi
from btcdash.risk import position_size, rr_gross, rr_net

from conftest import DAY, END_MS


def test_indicators_ranges(features):
    r = features["rsi"].dropna()
    assert r.between(0, 100).all()
    assert (features["atr"].dropna() > 0).all()
    assert set(features["trend"].unique()) <= {-1, 0, 1}


def test_features_have_context(features):
    tail = features.tail(50)
    for c in ("h4_trend", "h1_trend", "m15_rsi", "m15_atr", "lvl_pdh"):
        assert tail[c].notna().all(), c


def test_no_lookahead(frames):
    """Truncar los datos en T no puede cambiar ninguna fila con cierre <= T."""
    full = build_features(frames, "5m")
    cut = END_MS - 3 * DAY - 37 * 60_000  # en medio de una vela de 4H y de una sesión
    trunc = {tf: df[df["ts"] + tf_ms(tf) <= cut] for tf, df in frames.items()}
    part = build_features(trunc, "5m")
    a = full[full["close_ms"] <= cut].reset_index(drop=True)
    b = part.reset_index(drop=True)
    assert len(a) == len(b) > 1000
    cols = [c for c in a.columns if c != "time" and pd.api.types.is_numeric_dtype(a[c])]
    pd.testing.assert_frame_equal(a[cols].tail(800).reset_index(drop=True), b[cols].tail(800).reset_index(drop=True),
                                  check_exact=False, rtol=1e-9, atol=1e-9)


def test_htf_uses_only_closed_candles(features, frames):
    # el contexto 4H de cada fila debe venir de una vela 4H cerrada antes del cierre de la fila
    assert (features["h4_close_ms"] <= features["close_ms"]).all()
    assert (features["h1_close_ms"] <= features["close_ms"]).all()


def test_position_size_uses_fraction():
    plan = position_size(100_000, 99_500, 1_000, 0.01, 20)
    assert plan.qty == pytest.approx(10 / 500)
    assert plan.risk_usd == pytest.approx(10)
    with pytest.raises(ValueError):
        position_size(100_000, 99_500, 1_000, 1.0, 20)  # 1.0 = 100 %: error, no un trade gigante


def test_position_capped_by_leverage():
    plan = position_size(100_000, 99_990, 1_000, 0.02, 2)
    assert plan.capped_by_leverage
    assert plan.notional == pytest.approx(2_000)
    assert plan.risk_usd < plan.risk_target_usd


def test_rr_net_below_gross():
    g = rr_gross(100_000, 99_500, 101_000, "LONG")
    n = rr_net(100_000, 99_500, 101_000, "LONG", 0.0005, 0.0001)
    assert g == pytest.approx(2.0)
    assert n < g
    assert rr_net(100_000, 100_500, 99_000, "SHORT", 0, 0) == pytest.approx(2.0)


def _bars(rows):
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"]).assign(ts=lambda d: np.arange(len(d)) * 300_000)


def test_simulate_exit_cases():
    assert simulate_exit(_bars([[100, 103, 99.5, 102], [102, 106, 101, 105]]), "LONG", 98, 105, 10)[0] == "TP"
    assert simulate_exit(_bars([[100, 101, 97, 98]]), "LONG", 98, 105, 10)[0] == "SL"
    # ambos en la misma vela -> SL (conservador)
    assert simulate_exit(_bars([[100, 106, 97, 101]]), "LONG", 98, 105, 10)[0] == "SL"
    # gap por debajo del SL -> sale en la apertura, peor que el SL
    out = simulate_exit(_bars([[96, 97, 95, 96]]), "LONG", 98, 105, 10)
    assert out[0] == "SL" and out[1] == 96
    assert simulate_exit(_bars([[100, 101, 99, 100]] * 3), "SHORT", 103, 95, 3)[0] == "TIEMPO"
    assert simulate_exit(_bars([[100, 101, 99, 100]] * 2), "SHORT", 103, 95, 3)[0] == "ABIERTA"


def test_evaluate_invariants(features):
    s = Settings(session_filter=False, avoid_weekends=False)
    for row in features.tail(300).iloc[::25].to_dict("records"):
        for e in evaluate_all(row, s):
            assert e.status in (VALID, FORMING, NONE)
            assert 0 <= e.score <= 10
            if e.direction == "LONG":
                assert e.sl < e.entry < e.tp
            else:
                assert e.tp < e.entry < e.sl
            if e.status == VALID:
                assert not e.blockers and e.rr_net >= s.min_rr_net and e.score >= s.min_score


def test_session_and_weekend_block(features):
    s = Settings(session_filter=True, avoid_weekends=True)
    for row in features.to_dict("records")[-2000::50]:
        t = pd.Timestamp(int(row["ts"]), unit="ms", tz="UTC")
        e = evaluate(row, s)
        h = t.hour + t.minute / 60
        if not (7 <= h < 10 or 13 <= h < 16) or t.weekday() >= 5:
            assert e.status != VALID


def test_daily_guard_context_blocks(features):
    s = Settings(session_filter=False, avoid_weekends=False)
    e = evaluate(features.iloc[-1].to_dict(), s, context={"blockers": ["Límite diario"]})
    assert e.status != VALID


def test_backtest_rules(features):
    s = Settings(session_filter=False, avoid_weekends=False, min_score=6, min_rr_net=1.0)
    res = run_backtest(features, s, list(STRATEGIES), start_ms=int(features["ts"].iloc[0]) + 5 * DAY)
    t = res.trades
    assert len(t) > 5
    assert (t["entry_ms"] > t["signal_ms"]).all()               # se entra después de la señal
    assert (t["entry_ms"].iloc[1:].values > t["exit_ms"].iloc[:-1].values).all()  # sin solapamiento
    assert res.metrics["expectancy_r"] < res.metrics["expectancy_r_gross"]  # los costos restan
    assert res.metrics["fees_usd"] > 0
    per_day = pd.to_datetime(t["signal_ms"], unit="ms", utc=True).dt.tz_convert(s.tz).dt.date.value_counts()
    assert per_day.max() <= s.max_signals_per_day


def test_fees_reduce_results(features):
    base = Settings(session_filter=False, avoid_weekends=False, min_score=6, min_rr_net=0.8)
    cheap = run_backtest(features, Settings(**{**base.to_dict(), "fee_pct": 0.0, "slippage_bps": 0.0}))
    pricey = run_backtest(features, Settings(**{**base.to_dict(), "fee_pct": 0.1, "slippage_bps": 5.0}))
    if cheap.metrics["trades"] and pricey.metrics["trades"]:
        assert pricey.metrics["expectancy_r"] < cheap.metrics["expectancy_r"] + 1e-9


def test_metrics_and_montecarlo():
    t = pd.DataFrame({"r": [2, -1, -1, 2, 1.5, -1], "r_gross": [2.1, -0.9, -0.9, 2.1, 1.6, -0.9],
                      "equity": [1020, 1010, 1000, 1020, 1035, 1025], "fees_usd": [1] * 6, "bars": [5] * 6})
    m = metrics(t, 1000)
    assert m["trades"] == 6 and m["winrate"] == pytest.approx(50)
    assert m["profit_factor"] == pytest.approx(5.5 / 3)
    mc = monte_carlo(t["r"], 1000, 0.01, paths=500, horizon=50)
    assert mc["ok"] and 0 <= mc["prob_ruin"] <= 100 and mc["dd_p95"] >= mc["dd_p50"]


def test_walk_forward_runs(features):
    s = Settings(session_filter=False, avoid_weekends=False, min_score=6, min_rr_net=1.0)
    wf, summary = walk_forward(features, s, folds=3)
    assert len(wf) == 3
    assert set(summary["per_strategy"]) == set(STRATEGIES)
