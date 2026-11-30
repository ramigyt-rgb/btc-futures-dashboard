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
