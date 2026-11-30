"""Worker de alertas 24/7.

Una corrida (``python -m btcdash.worker``):

1. Sincroniza velas y calcula features (solo velas cerradas).
2. Resuelve señales abiertas del diario (TP / SL / tiempo) y avisa el resultado.
3. Aplica límites diarios (cantidad de señales y stop en R).
4. Evalúa las estrategias vigiladas; registra y avisa señales válidas.
5. Opcional: setups en formación, cambio de sesgo, resumen diario.
6. Guarda un heartbeat que el dashboard muestra en «Sistema».

Pensado para correr cada 5 minutos (GitHub Actions, cron, systemd...). Las alertas
se deduplican en la base, así una corrida repetida no manda dos veces lo mismo.
``--loop N`` lo deja corriendo y repite cada N segundos (para un VPS).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback

from .alerts import (Notifier, msg_bias, msg_daily, msg_error, msg_forming, msg_guard, msg_market_update, msg_result,
                     msg_signal, pick_primary, send_once)
from .config import Settings
from .data.provider import get_provider, now_ms
from .data.store import Store
from .engine import FORMING, VALID, evaluate_all
from .journal import day_stats, guard_blockers, has_open, local_day, record_signal, resolve_open
from .market import load_market
from .risk import position_size

SETTINGS_KEY = "settings"
HEARTBEAT_KEY = "worker_heartbeat"


def load_settings(store) -> Settings:
    data = store.kv_get(SETTINGS_KEY) or {}
    env = os.environ.get("BTCDASH_SETTINGS_JSON", "").strip()
    if env:
        try:
            data.update(json.loads(env))
        except json.JSONDecodeError:
            print("BTCDASH_SETTINGS_JSON inválido; se ignora", file=sys.stderr)
    return Settings.from_dict(data)


def run_once(provider=None, store=None, notifier=None, settings: Settings | None = None, verbose: bool = True) -> dict:
    t0 = time.time()
    store = store or Store()
    notifier = notifier or Notifier.from_env()
    s = settings or load_settings(store)
    provider = provider or get_provider(s.exchange)
    report: dict = {"ok": True, "started_ms": now_ms(), "sent": [], "resolved": [], "valid": [], "forming": [],
                    "channels": notifier.channels, "strategies": s.watch_strategies}

    def log(msg):
        if verbose:
            print(msg, flush=True)

    try:
        m = load_market(provider, store, s, with_derivatives=s.alert_market_update)
        if m.features.empty:
            raise RuntimeError("No hay velas cerradas para analizar")
        row = m.last_row
        report["bar_ms"] = int(row["ts"])
        report["price"] = m.last_price
        now = m.fetched_ms

        # 1) resultados del diario
        for sig in resolve_open(store, s, now):
            report["resolved"].append({k: sig[k] for k in ("id", "strategy", "status", "r_multiple")})
            if s.alert_results:
                ok, _ = send_once(store, notifier, f"res:{sig['id']}", "resultado", msg_result(sig, s.tz))
                if ok:
                    report["sent"].append(f"resultado {sig['status']}")

        # 2) límites diarios
        blockers, today = guard_blockers(store, s, now)
        report["today"] = today
        if blockers:
            send_once(store, notifier, f"guard:{today['day']}", "limite_diario", msg_guard(today["day"], " · ".join(blockers)))

        # 3) evaluación
        evs = evaluate_all(row, s, s.watch_strategies, {"blockers": blockers})
        valid = [e for e in evs if e.status == VALID]
        for direction in ("LONG", "SHORT"):
            group = [e for e in valid if e.direction == direction and not has_open(store, e.strategy)]
            recorded = [e for e in group if record_signal(store, e, s)]
            if not recorded:
                continue
            report["valid"].extend(f"{e.strategy} {e.direction}" for e in recorded)
            if s.alert_valid:
                best = max(recorded, key=lambda e: (e.score, e.rr_net))
                plan = position_size(best.entry, best.sl, s.account_usd, s.risk_fraction, s.leverage,
                                     s.fee_fraction, s.slippage_fraction, direction)
                text = msg_signal([best] + [e for e in recorded if e is not best], s.symbol, s.tz, m.last_price, plan.qty)
                ok, res = send_once(store, notifier, f"sig:{s.symbol}:{best.bar_ms}:{direction}", "señal", text)
                if ok:
                    report["sent"].append(f"señal {direction}")
                log(f"señal {direction}: {[e.strategy for e in recorded]} -> {res}")

        if s.alert_forming:
            hour = int(row["ts"]) // 3_600_000
            for e in evs:
                if e.status == FORMING:
                    report["forming"].append(f"{e.strategy} {e.direction}")
                    send_once(store, notifier, f"form:{e.strategy}:{e.direction}:{hour}", "en_formacion",
                              msg_forming(e, s.symbol, s.tz))

        # 3b) reporte periódico con plan operativo (una vez por bloque de N minutos)
        if s.alert_market_update and evs:
            block_ms = max(1, int(s.market_update_minutes)) * 60_000
            bucket = int(row["close_ms"]) // block_ms
            primary = pick_primary(evs)
            plan = position_size(primary.entry, primary.sl, s.account_usd, s.risk_fraction, s.leverage,
                                 s.fee_fraction, s.slippage_fraction, primary.direction)
            text = msg_market_update(row, evs, m.last_price, s, today, m.derivatives, plan.qty, plan.risk_usd)
            ok, _ = send_once(store, notifier, f"upd:{s.symbol}:{bucket}", "reporte", text)
            if ok:
                report["sent"].append("reporte")

        # 4) cambio de sesgo (solo entre estados firmes)
        bias = evs[0].bias if evs else {}
        last_bias = store.kv_get("last_bias")
        label = bias.get("label")
        if label in ("ALCISTA", "BAJISTA", "NEUTRAL") or last_bias is None:
            if s.alert_bias and last_bias and label != last_bias:
                send_once(store, notifier, f"bias:{int(row['ts'])}", "sesgo", msg_bias(last_bias, bias, s.symbol, m.last_price))
            if label in ("ALCISTA", "BAJISTA", "NEUTRAL"):
                store.kv_set("last_bias", label)

        # 5) resumen del día anterior (primera corrida del día local)
        if s.alert_daily_summary:
            yesterday = local_day(now - 86_400_000, s.tz)
            if store.kv_get("last_summary_day") != yesterday:
                ok, _ = send_once(store, notifier, f"summary:{yesterday}", "resumen", msg_daily(yesterday, day_stats(store, s, yesterday)))
                store.kv_set("last_summary_day", yesterday)

        # 6) mantenimiento: la base no crece sin límite
        for tf in m.frames:
            store.prune_candles(s.symbol, tf, now - 400 * 86_400_000)

    except Exception as exc:  # el heartbeat registra el error y avisa como mucho 1 vez por hora
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
        log(traceback.format_exc())
        try:
            send_once(store, notifier, f"err:{now_ms() // 3_600_000}", "error", msg_error(report["error"]))
        except Exception:
            pass

    report["duration_s"] = round(time.time() - t0, 2)
    try:
        store.kv_set(HEARTBEAT_KEY, report)
    except Exception:
        pass
    log(json.dumps({k: v for k, v in report.items() if k != "today"}, ensure_ascii=False, default=str))
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Worker de alertas BTC intradía")
    ap.add_argument("--loop", type=int, default=0,
                    help="repetir cada N segundos, alineado al minuto (0 = una corrida)")
    ap.add_argument("--duration", type=int, default=0,
                    help="con --loop: terminar después de N segundos (0 = sin límite)")
    args = ap.parse_args(argv)
    store = Store()
    print(f"Store: {store.backend} ({store.location})", flush=True)
    if args.loop <= 0:
        return 0 if run_once(store=store)["ok"] else 1
    return run_loop(store, args.loop, args.duration)


def run_loop(store, every: int, duration: int = 0, offset: float = 12.0, provider=None, notifier=None,
             clock=time.time, sleep=time.sleep) -> int:
    """Corre cada ``every`` segundos, ``offset`` s después de cada cierre de período
    (así cada vela de 5m se analiza a los ~12 s de cerrar). Mantiene la conexión."""
    every = max(30, int(every))
    start = clock()
    provider = provider
    notifier = notifier or Notifier.from_env()
    failures = 0
    while True:
        s = load_settings(store)
        provider = provider or get_provider(s.exchange)
        ok = run_once(provider=provider, store=store, notifier=notifier, settings=s)["ok"]
        failures = 0 if ok else failures + 1
        now = clock()
        nxt = (now // every + 1) * every + offset
        if duration and nxt - start > duration:
            return 0 if failures == 0 else 1
        sleep(max(1.0, nxt - now))


if __name__ == "__main__":
    sys.exit(main())
