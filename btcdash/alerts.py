"""Canales de alerta (Telegram / Discord), mensajes y envío deduplicado."""
from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass

import pandas as pd
import requests

from .config import get_secret
from .engine import DIR_LABEL, Evaluation


def _n(v, d=0) -> str:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    return "—" if math.isnan(v) else f"{v:,.{d}f}"


def _when(ms: int, tz: str) -> str:
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").tz_convert(tz).strftime("%d/%m %H:%M")


@dataclass
class Notifier:
    telegram_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook: str = ""
    timeout: float = 10.0

    @classmethod
    def from_env(cls) -> "Notifier":
        return cls(get_secret("TELEGRAM_BOT_TOKEN"), get_secret("TELEGRAM_CHAT_ID"), get_secret("DISCORD_WEBHOOK_URL"))

    @property
    def channels(self) -> list:
        out = []
        if self.telegram_token and self.telegram_chat_id:
            out.append("telegram")
        if self.discord_webhook:
            out.append("discord")
        return out

    def send(self, text_html: str) -> dict:
        """Envía a todos los canales configurados. Devuelve {canal: (ok, detalle)}."""
        res = {}
        if self.telegram_token and self.telegram_chat_id:
            try:
                r = requests.post(
                    f"https://api.telegram.org/bot{self.telegram_token}/sendMessage",
                    json={"chat_id": self.telegram_chat_id, "text": text_html, "parse_mode": "HTML",
                          "disable_web_page_preview": True},
                    timeout=self.timeout,
                )
                ok = r.ok and r.json().get("ok", False)
                res["telegram"] = (ok, "ok" if ok else r.text[:300])
            except Exception as exc:
                res["telegram"] = (False, str(exc)[:300])
        if self.discord_webhook:
            try:
                plain = re.sub(r"</?b>", "**", text_html)
                plain = html.unescape(re.sub(r"<[^>]+>", "", plain))
                r = requests.post(self.discord_webhook, json={"content": plain[:1900]}, timeout=self.timeout)
                res["discord"] = (r.ok, "ok" if r.ok else r.text[:300])
            except Exception as exc:
                res["discord"] = (False, str(exc)[:300])
        return res


def send_once(store, notifier: Notifier, key: str, kind: str, text: str) -> tuple[bool, dict]:
    """Envía si la clave no se usó antes. Si ningún canal funcionó, libera la clave
    para reintentar en la próxima corrida."""
    if not notifier.channels:
        return False, {"_": (False, "sin canales configurados")}
    if not store.claim_alert(key, kind, text):
        return False, {"_": (False, "ya enviada")}
    res = notifier.send(text)
    ok_channels = [c for c, (ok, _) in res.items() if ok]
    if ok_channels:
        store.set_alert_channels(key, ",".join(ok_channels))
        return True, res
    store.release_alert(key)
    return False, res


# ---------------------------------------------------------------------------
# Mensajes
# ---------------------------------------------------------------------------
def esc(x) -> str:
    return html.escape(str(x), quote=False)


def msg_signal(evs: list, symbol: str, tz: str, price: float, qty: float | None = None) -> str:
    e: Evaluation = evs[0]
    strategies = ", ".join(esc(x.strategy) for x in evs)
    lines = [
        f"{'🟢' if e.direction == 'LONG' else '🔴'} <b>SEÑAL VÁLIDA · {DIR_LABEL[e.direction]}</b>",
        f"{esc(symbol)} · {strategies}",
        "",
        f"Entrada ≈ <b>{_n(e.entry)}</b>  (precio {_n(price)})",
        f"SL <b>{_n(e.sl)}</b>  ·  TP <b>{_n(e.tp)}</b>",
        f"Riesgo {_n(e.risk_pts)} pts ({e.sl_atr:.2f} ATR15) · RR neto <b>{e.rr_net:.2f}</b>",
        f"Score {e.score}/10 · Sesgo {esc(e.bias.get('label', ''))}",
    ]
    if qty:
        lines.append(f"Tamaño sugerido: {qty:.4f} BTC")
    if e.target_name:
        lines.append(f"Próxima liquidez: {esc(e.target_name)} {_n(e.target_level)}")
    if e.warnings:
        lines += [""] + [f"⚠️ {esc(w)}" for w in e.warnings[:3]]
    lines += ["", f"Gatillo: {esc(e.trigger_detail)}", f"Vela {_when(e.bar_ms, tz)}"]
    return "\n".join(lines)


def msg_forming(e: Evaluation, symbol: str, tz: str) -> str:
    falta = "\n".join(f"• {esc(b)}" for b in e.blockers[:4])
    return (f"🟡 <b>SETUP EN FORMACIÓN · {DIR_LABEL[e.direction]}</b>\n{esc(symbol)} · {esc(e.strategy)}\n"
            f"Score {e.score}/10 · RR neto {e.rr_net:.2f}\nEntrada teórica {_n(e.entry)} · SL {_n(e.sl)} · TP {_n(e.tp)}\n\n"
            f"Falta:\n{falta}\n\nVela {_when(e.bar_ms, tz)}")


def msg_result(sig: dict, tz: str) -> str:
    icon = {"TP": "✅", "SL": "❌", "TIEMPO": "⏱️"}.get(sig["status"], "ℹ️")
    return (f"{icon} <b>RESULTADO {esc(sig['status'])} · {DIR_LABEL.get(sig['direction'], sig['direction'])}</b>\n"
            f"{esc(sig['strategy'])}\nEntrada {_n(sig['entry'])} → salida {_n(sig['exit_price'])}\n"
            f"Resultado: <b>{float(sig['r_multiple']):+.2f} R</b> (neto)\nAbierta {_when(sig['bar_ms'], tz)} · "
            f"cerrada {_when(sig['exit_ms'], tz)}")


def msg_bias(old: str, new: dict, symbol: str, price: float) -> str:
    arrow = lambda v: "🟢" if v > 0 else "🔴" if v < 0 else "⚪"  # noqa: E731
    return (f"🔄 <b>CAMBIO DE SESGO: {esc(old)} → {esc(new['label'])}</b>\n{esc(symbol)} · precio {_n(price)}\n"
            f"4H {arrow(new['h4'])}  1H {arrow(new['h1'])}  15M {arrow(new['m15'])}")


def msg_daily(day: str, stats: dict) -> str:
    if not stats["n"]:
        return f"📊 <b>Resumen {esc(day)}</b>\nSin señales cerradas."
    return (f"📊 <b>Resumen {esc(day)}</b>\nSeñales cerradas: {stats['n']} · Ganadas {stats['wins']}\n"
            f"Resultado: <b>{stats['total_r']:+.2f} R</b> · Expectativa {stats['exp_r']:+.2f} R\n"
            f"Abiertas: {stats['open']}")


def msg_guard(day: str, reason: str) -> str:
    return f"🛑 <b>Límite diario alcanzado ({esc(day)})</b>\n{esc(reason)}\nNo se emiten más señales válidas hoy."


def msg_error(err: str) -> str:
    return f"⚠️ <b>Worker con errores</b>\n<code>{esc(err)[:800]}</code>"


def _arrow(v) -> str:
    try:
        v = int(v)
    except (TypeError, ValueError):
        return "⚪"
    return "🟢" if v > 0 else "🔴" if v < 0 else "⚪"


def pick_primary(evs: list):
    """Plan principal: válida > en formación > sin setup; luego gatillo y score."""
    from .engine import FORMING, VALID

    rank = {VALID: 2, FORMING: 1}
    return max(evs, key=lambda e: (rank.get(e.status, 0), e.trigger_ok, e.score, e.rr_net if e.rr_net == e.rr_net else -9))


def msg_market_update(row: dict, evs: list, price: float, s, today: dict, deriv=None, qty: float | None = None,
                      risk_usd: float | None = None) -> str:
    """Reporte periódico con el plan operativo concreto de la vela recién cerrada."""
    from .engine import STATUS_LABEL, VALID, levels, nearest_level

    e = pick_primary(evs)
    a = e.atr15
    bias = e.bias
    icon = {"VALIDA": "🟢", "EN_FORMACION": "🟡"}.get(e.status, "⚪")
    sign = "+" if e.direction == "LONG" else "−"
    lines = [
        f"📊 <b>BTC {_n(price, 1)}</b> · vela {esc(s.entry_tf)} {_when(e.bar_ms, s.tz)}",
        f"Sesgo <b>{esc(bias.get('label', ''))}</b> · 4H {_arrow(bias.get('h4'))} 1H {_arrow(bias.get('h1'))} "
        f"15M {_arrow(bias.get('m15'))} {esc(s.entry_tf)} {_arrow(bias.get('entry'))}",
        f"RSI15 {_n(row.get('m15_rsi'), 0)} · ATR15 {_n(a, 0)} pts · VWAP {_n(row.get('vwap'))}",
    ]
    if deriv is not None and deriv.funding_rate == deriv.funding_rate:
        lines.append(f"Funding {deriv.funding_rate * 100:.4f}% · libro {_n(deriv.book_imbalance * 100, 0)}%")
    lines += [
        "",
        f"{icon} <b>{esc(e.strategy)} · {DIR_LABEL[e.direction]}</b> — {esc(STATUS_LABEL[e.status])} ({e.score}/10)",
        ("✅ <b>OPERABLE</b> — señal válida" if e.status == VALID else "⛔ <b>NO OPERAR todavía</b> — plan teórico si se activa"),
        f"Entrada <b>{_n(e.entry)}</b>",
        f"SL <b>{_n(e.sl)}</b> ({'−' if e.direction == 'LONG' else '+'}{_n(e.risk_pts)} pts · {e.sl_atr:.2f} ATR)",
        f"TP1 <b>{_n(e.tp1)}</b> (1R → parcial 50% y SL a break-even)",
        f"TP2 <b>{_n(e.tp)}</b> ({sign}{_n(abs(e.tp - e.entry))} pts · {s.rr_target:.1f}R) · RR neto {e.rr_net:.2f}",
    ]
    if qty:
        lines.append(f"Tamaño {qty:.4f} BTC · riesgo {_n(risk_usd, 2)} USDT ({s.risk_pct:g}%) · x{s.leverage:g} máx.")
    if e.status != VALID and e.blockers:
        lines.append("Bloqueos: " + " · ".join(esc(b) for b in e.blockers[:3]))
    for w in e.warnings[:2]:
        lines.append(f"⚠️ {esc(w)}")

    lv = levels(row)
    up_n, up_v = nearest_level(price, lv, "up")
    dn_n, dn_v = nearest_level(price, lv, "down")
    lines.append("")
    if up_n:
        lines.append(f"🧲 Arriba: {esc(up_n)} {_n(up_v)} (+{(up_v - price) / a:.1f} ATR)" if a > 0 else f"🧲 Arriba: {esc(up_n)} {_n(up_v)}")
    if dn_n:
        lines.append(f"🧲 Abajo: {esc(dn_n)} {_n(dn_v)} (−{(price - dn_v) / a:.1f} ATR)" if a > 0 else f"🧲 Abajo: {esc(dn_n)} {_n(dn_v)}")

    others = [x for x in evs if x is not e]
    if others:
        lines.append("Otras: " + " · ".join(f"{esc(x.strategy)} {x.direction} {x.score}/10" for x in others[:3]))
    lines.append(f"Hoy: {today.get('created', 0)}/{s.max_signals_per_day} señales · {today.get('day_r', 0):+.2f} R")
    return "\n".join(lines)


def telegram_chats(token: str) -> list:
    """Chats que le escribieron al bot (para obtener TELEGRAM_CHAT_ID). [(id, nombre)]"""
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=10)
        out = {}
        for u in r.json().get("result", []):
            msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
            chat = msg.get("chat") or {}
            if chat.get("id") is not None:
                out[chat["id"]] = chat.get("title") or chat.get("username") or chat.get("first_name") or "chat"
        return list(out.items())
    except Exception:
        return []
