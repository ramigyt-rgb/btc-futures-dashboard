# ₿ BTC Intraday Pro

Dashboard y sistema de alertas para operar **futuros perpetuos BTCUSDT intradía** (5m / 15m), con contexto
multi-timeframe (15m · 1h · 4h), seis estrategias, gestión de riesgo con costos reales, backtest sin
look-ahead y alertas 24/7 por Telegram / Discord.

> Herramienta de análisis. No ejecuta órdenes ni es asesoramiento financiero.

## Arquitectura

```
app.py                     entrada de Streamlit
btcdash/
  config.py                Settings (todos los parámetros), presets de modo, secretos
  data/provider.py         OKX vía ccxt (velas, funding, OI, libro: un solo exchange) + mercado sintético
  data/store.py            Postgres (DATABASE_URL) o SQLite: velas, señales, trades, alertas, config
  data/sync.py             descarga paginada e incremental de velas
  indicators.py            EMA, RSI y ATR de Wilder, VWAP diario
  features.py              features multi-timeframe SIN look-ahead, niveles de liquidez, FVG
  engine.py                estrategias, scorecards, SL/TP, RR neto y motivos de bloqueo
  risk.py                  tamaño de posición (riesgo como fracción), costos, RR neto
  backtest.py              backtest realista, walk-forward, Monte Carlo
  journal.py               diario de señales (misma simulación de salida que el backtest), límites diarios
  alerts.py                Telegram / Discord, mensajes, envío deduplicado
  worker.py                corrida de alertas 24/7 (python -m btcdash.worker)
  ui/                      Streamlit: barra lateral, pestañas, gráficos
tests/                     pytest: no look-ahead, riesgo, backtest, worker, smoke test de la app
.github/workflows/         CI + Alertas 24/7 cada 5 minutos
```

**Una sola lógica.** La vista en vivo, el backtest y el worker usan la misma función `engine.evaluate()` sobre
el mismo DataFrame de features. Lo que ves en pantalla es lo que se testeó y lo que dispara las alertas.

## Reglas clave

* Solo se decide sobre **velas cerradas**; los timeframes superiores entran recién cuando su vela cerró.
* **RR neto**: el RR mínimo se mide después de comisión taker y slippage de entrada y salida.
* **Riesgo como fracción** internamente (0.5 % → 0.005). Pasar un porcentaje crudo lanza un error.
* Backtest: entrada en la apertura de la vela siguiente, SL antes que TP si ambos caen en la misma vela, gaps
  ejecutan en la apertura, salida por tiempo, una posición a la vez, límite de señales y stop diario en R.
* Killzones por defecto 07–10 y 13–16 UTC (Londres y NY), sin fines de semana.

### Estrategias

| Estrategia | Gatillo | Scorecard |
|---|---|---|
| Tendencia + Liquidez | 4H y 1H alineados, precio del lado de la EMA20 15M | tendencia |
| Pullback EMA50 | tendencia 1H, toque de EMA50 15M y vela a favor | tendencia |
| Sweep de Liquidez | barrida de máx/mín de día anterior o sesión y cierre de vuelta | tendencia |
| Ruptura de Estructura | cierre fuera del rango de 20 velas con volumen ≥ 1.2x | tendencia |
| Reversión Extrema | RSI 15M ≤ 30 / ≥ 70 con mecha de rechazo | reversión |
| FVG + Tendencia | precio en/cerca de FVG 15M abierto, con tendencia 1H/15M | tendencia |

Modos: **Conservador**, **Normal**, **Agresivo**, **Scalping** (presets de score mínimo, RR objetivo, RR neto mínimo
y SL máximo) o **Personalizado**.

## Resultados reales (OKX, 180 días hasta el 30/11/2026)

Backtest de cada estrategia por separado, modo Normal, comisión 0.05 % + slippage 1 bps por lado:

| Estrategia | 5m: trades · expectativa neta | 15m: trades · expectativa neta |
|---|---|---|
| Sweep de Liquidez | 7 · **+0.95 R** | 12 · **+0.16 R** |
| Ruptura de Estructura | 40 · +0.06 R | 2 · −1.10 R |
| Tendencia + Liquidez | 92 · −0.01 R (bruta +0.13) | 62 · −0.15 R |
| FVG + Tendencia | 114 · −0.27 R | 91 · −0.23 R |
| Reversión Extrema | 14 · −0.45 R | 11 · −0.43 R |
| Pullback EMA50 | 8 · −0.18 R | 6 · −0.74 R |

Lectura honesta: las comisiones se comen la mayor parte del edge intradía, y la única estrategia positiva tiene
muy pocas operaciones como para darla por buena. Por eso el worker vigila por defecto solo *Sweep de Liquidez* y
*Ruptura de Estructura*. Volvé a correr el backtest y el walk-forward desde el dashboard antes de arriesgar dinero.

## Puesta en marcha

### Local

```bash
pip install -r requirements-dev.txt
streamlit run app.py
pytest -q
# sin internet / demo:
BTCDASH_PROVIDER=synthetic streamlit run app.py
```

### Streamlit Cloud

Main file: `app.py`. En *Settings → Secrets* (ver `.streamlit/secrets.toml.example`):

```toml
ACCESS_KEY = "una-clave-larga"        # sin esto el acceso queda abierto
TELEGRAM_BOT_TOKEN = "..."
TELEGRAM_CHAT_ID = "..."
DATABASE_URL = "postgresql://..."     # recomendado: diario permanente y compartido con el worker
```

### Alertas 24/7 (GitHub Actions)

1. *Settings → Secrets and variables → Actions → Secrets*: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
   (opcional `DISCORD_WEBHOOK_URL`, `DATABASE_URL`).
   Token: hablale a **@BotFather** en Telegram → `/newbot`. Chat ID: mandale un mensaje a tu bot y abrí
   `https://api.telegram.org/bot<TOKEN>/getUpdates` (campo `chat.id`), o usá «Buscar mi chat ID» en la pestaña Sistema.
2. El workflow **Alertas 24/7** queda corriendo en bucles de ~50 min (uno en cola detrás del otro) y analiza a los
   ~12 s de cada cierre de vela de 5m. También se puede lanzar a mano desde *Actions → Run workflow*.
3. Configuración del worker:
   * con `DATABASE_URL`: desde el dashboard, pestaña **Sistema → Guardar para el worker**;
   * sin base compartida: variable de repositorio `BTCDASH_SETTINGS_JSON`, por ejemplo
     `{"watch_strategies": ["Pullback EMA50", "Sweep de Liquidez"], "mode": "Conservador", "min_score": 8}`.
   Sin `DATABASE_URL` el estado del worker se guarda en SQLite dentro del cache de Actions.

Qué avisa:

* **Reporte cada 5 minutos** (al cierre de cada vela): precio, sesgo 4H/1H/15M/5m, RSI, ATR, VWAP, funding y el
  plan operativo de la mejor estrategia vigilada — ✅ OPERABLE o ⛔ NO OPERAR, entrada, SL, **TP1 (1R: parcial 50 % y
  SL a break-even)**, **TP2 (RR objetivo)**, RR neto, tamaño en BTC y riesgo en USDT, bloqueos y liquidez más cercana
  arriba y abajo. Se desactiva con `alert_market_update` (pestaña Sistema).
* Además: señales válidas (con entrada, SL, TP, RR neto y tamaño), resultado de cada señal (TP / SL / tiempo),
cambio de sesgo 4H/1H, límite diario alcanzado, resumen del día y errores del worker (máx. 1 por hora).
Opcional: setups en formación.

En un VPS: `python -m btcdash.worker --loop 60`.

## Variables de entorno

| Variable | Uso |
|---|---|
| `DATABASE_URL` | Postgres. Si falta, SQLite en `BTCDASH_DB_PATH` (default `data/btcdash.sqlite`) |
| `ACCESS_KEY` | clave del dashboard |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `DISCORD_WEBHOOK_URL` | canales de alerta |
| `BTCDASH_PROVIDER` | `exchange` (default) o `synthetic` |
| `BTCDASH_SETTINGS_JSON` | overrides de configuración para el worker |
