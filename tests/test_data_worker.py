import pandas as pd

from btcdash.alerts import Notifier, send_once
from btcdash.config import Settings, tf_ms
from btcdash.data import SyntheticProvider, Store, sync_candles
from btcdash.journal import record_signal, resolve_open, signal_id
from btcdash.worker import HEARTBEAT_KEY, SETTINGS_KEY, load_settings, run_once

from conftest import DAY, END_MS


class FakeNotifier(Notifier):
    def __init__(self, ok=True):
        super().__init__("token", "chat", "")
        self.ok = ok
        self.sent = []

    def send(self, text_html):
        self.sent.append(text_html)
        return {"telegram": (self.ok, "ok" if self.ok else "fail")}


def test_sync_paginates_and_is_incremental(store):
    p = SyntheticProvider(seed=1, page_limit=100, end_ms=END_MS)
    df = sync_candles(p, store, "X", "5m", 10 * DAY, end_ms=END_MS)
    assert len(df) >= 10 * 288 - 1
    assert df["ts"].diff().dropna().eq(tf_ms("5m")).all()
    calls = p.calls
    sync_candles(p, store, "X", "5m", 10 * DAY, end_ms=END_MS)
    assert p.calls - calls <= 2           # la segunda vez solo pide lo nuevo
    df2 = sync_candles(p, store, "X", "5m", 20 * DAY, end_ms=END_MS)  # extiende hacia atrás
    assert len(df2) >= 20 * 288 - 1


def test_store_kv_and_alert_dedupe(store):
    store.kv_set("a", {"x": 1})
    assert store.kv_get("a") == {"x": 1}
    assert store.claim_alert("k1", "t", "m")
    assert not store.claim_alert("k1", "t", "m")
    n = FakeNotifier(ok=False)
    ok, _ = send_once(store, n, "k2", "t", "hola")
    assert not ok and store.claim_alert("k2", "t", "m")  # se liberó para reintentar


def test_settings_roundtrip():
    s = Settings(strategy="Pullback EMA50", risk_pct=0.7)
    s2 = Settings.from_dict(s.to_dict())
    assert s2 == s
    assert Settings.from_dict({"strategy": "nope", "basura": 1}).strategy in Settings().watch_strategies
    assert Settings().with_mode("Conservador").min_score == 8


def test_worker_runs_and_dedupes(store):
    n = FakeNotifier()
    s = Settings(session_filter=False, avoid_weekends=False, min_score=5, min_rr_net=0.8, alert_forming=True)
    r1 = run_once(SyntheticProvider(seed=3), store, n, s, verbose=False)
    assert r1["ok"], r1.get("error")
    first = len(n.sent)
    r2 = run_once(SyntheticProvider(seed=3), store, n, s, verbose=False)
    assert r2["ok"]
    assert len(n.sent) == first          # misma vela -> nada nuevo
    hb = store.kv_get(HEARTBEAT_KEY)
    assert hb and hb["ok"]


def test_worker_reports_errors(store):
    class Broken:
        page_limit = 100

        def fetch_ohlcv(self, *a, **k):
            raise RuntimeError("exchange caído")

    n = FakeNotifier()
    r = run_once(Broken(), store, n, Settings(), verbose=False)
    assert not r["ok"] and "exchange caído" in r["error"]
    assert any("Worker con errores" in m for m in n.sent)


def test_journal_resolves_signal(store):
    p = SyntheticProvider(seed=5, page_limit=300, end_ms=END_MS)
    df = sync_candles(p, store, "BTC/USDT:USDT", "5m", 3 * DAY, end_ms=END_MS)
    bar = df.iloc[100]
    s = Settings(max_hold_hours=2)

    class E:  # evaluación mínima
        strategy, direction, bar_ms = "Pullback EMA50", "LONG", int(bar["ts"])
        entry, sl, tp = float(bar["close"]), float(bar["close"]) * 0.5, float(bar["close"]) * 2
        rr_net, score, trigger_detail, warnings, checks = 2.0, 7, "", [], []

    sid = record_signal(store, E, s)
    assert sid == signal_id(s.symbol, s.entry_tf, E.strategy, "LONG", E.bar_ms)
    assert record_signal(store, E, s) is None      # idempotente
    closed = resolve_open(store, s, now=END_MS)
    assert len(closed) == 1 and closed[0]["status"] == "TIEMPO"
    assert store.signals(status="OPEN").empty


def test_load_settings_env_override(store, monkeypatch):
    store.kv_set(SETTINGS_KEY, Settings(min_score=9).to_dict())
    monkeypatch.setenv("BTCDASH_SETTINGS_JSON", '{"risk_pct": 0.25}')
    s = load_settings(store)
    assert s.min_score == 9 and s.risk_pct == 0.25
