# Comparativa con otros bots de código abierto

Revisados el 2026-12-24 (clones superficiales; se miró la estructura, la documentación y los módulos clave, no todo el código):
[freqtrade](https://github.com/freqtrade/freqtrade), [freqtrade-strategies](https://github.com/freqtrade/freqtrade-strategies),
[binance-trade-bot](https://github.com/ccxt/binance-trade-bot), [gekko](https://github.com/askmike/gekko) y
[Superalgos](https://github.com/Superalgos/Superalgos).

## Qué tienen en común

| Idea | freqtrade | binance-trade-bot | gekko | Superalgos |
|---|---|---|---|---|
| Modo demo / papel antes de dinero real | `dry-run` | no (solo real) | `paperTrader` con comisión | simulación en el diseñador |
| Backtest con datos históricos | sí, más optimizador (hyperopt) | `backtest.py` | `importers` + backtest | sí |
| Notificaciones / control remoto | Telegram, webhook, API REST | Apprise (Telegram…) | plugins | red social + interfaz web |
| Estado en base de datos | SQLite | SQLite | ficheros | ficheros |
| Estrategia separada del motor | `IStrategy` | `strategies/` | `strategies/` | árbol visual |
| Comisiones en el cálculo | sí | sí | sí (`feeUsing`) | sí |

## Lo que tiene freqtrade y nos faltaba

1. **Protecciones** (`plugins/protections`): `StoplossGuard`, `MaxDrawdown`, `LowProfitPairs`, `CooldownPeriod`. Paran las compras tras una racha mala.
   → Añadido en `bot/protections.py` (sin estado: se calculan desde el diario de operaciones, así sobreviven a reinicios).
2. **Máximo y mínimo de cada operación** (`max_rate` / `min_rate`): permite saber después qué habría pasado con otro stop.
   → Añadido: el diario guarda `mfe` y `mae` (mejor y peor momento, en %).
3. **Salidas dinámicas**: breakeven, trailing stop, tabla ROI que baja con el tiempo.
   → Añadido en `bot/cexits.py`, **pero apagado**: en nuestra simulación empeoró (ver abajo).
4. **Análisis de sesgo de futuro** (`optimize/analysis/lookahead.py`): comprueba que una estrategia no «ve» el futuro.
   → Nuestro simulador entra siempre en la **apertura de la vela siguiente** a la señal, y los costes son los medidos en Alpaca.
5. **Panel de estado**: `/status`, `/profit`, `/performance`.
   → Añadido `bot/panel.py`: los 4 bots, protecciones, régimen de BTC y problemas en un vistazo.

## Lo que tienen otros y no hemos copiado

- **binance-trade-bot** rota entre monedas por relación de precios y **no tiene stop**: siempre está dentro de alguna moneda. Con mercados bajistas largos eso es justo lo que no queremos.
- **gekko** está abandonado y sin protecciones de riesgo.
- **Superalgos** es una plataforma enorme y visual; muy difícil de auditar línea a línea.
- **freqtrade-strategies** son ~30 estrategias de indicadores. Muchas dependen de parámetros optimizados sobre un periodo concreto: es justo el riesgo que medimos aquí (ver «ninguna combinación gana en las dos partes»).

## Lo que les falta a ellos y tiene este proyecto

1. **Régimen de mercado**: no comprar caídas si BTC está bajo su media de 200 días (`lessons.regimen()`).
2. **Confirmar la salida con el precio real**: si el último precio es una operación suelta falsa (el bid está a >1 % de distancia) no se vende (`confirm_exit`).
3. **Coordinador entre bots**: un freno común si la cartera entera pierde ≥5 % en un día, y aviso si un bot se cuelga (`coordinator.py`, `panel.salud()`).
4. **Aprender de los errores sin ML**: `lessons.py` clasifica pérdidas por motivo, detecta salidas «objetivo» con pérdida, ráfagas de compras, y guarda las señales **bloqueadas** para comprobar después si el bloqueo acertó.
5. **Regla de evidencia**: ningún cambio de comportamiento sin simulación con partes A (elegir) y B (comprobar) y con costes reales.

## Resultado de la simulación (cripto, 2025-06 → 2026-12, 32 monedas, costes reales)

Reglas del bot: caída ≥7 % en 1 h, objetivo +6 %, stop −5 %, 4 h, 10 % del capital, 8 posiciones. Parte A hasta 2026-03-31, parte B desde 2026-04-01. Capital 10.000 $.

| Variante | Parte A | Parte B |
|---|---|---|
| salidas fijas, sin filtro | +402 $ | **−511 $** |
| salidas fijas + filtro de régimen | −45 $ | **+13 $** |
| + protección «3 pérdidas en 24 h» | +52 $ | +4 $ |
| trailing 3 %/1,5 % + filtro | −68 $ | −163 $ |
| breakeven + trailing + filtro | −72 $ | −347 $ |
| ROI decreciente + filtro | −89 $ | −86 $ |

Lectura honesta: **el rebote tras caída no tiene ventaja demostrada**; el filtro de régimen no la crea, solo evita operar cuando el mercado es malo. Las salidas dinámicas no ayudaron y por eso están apagadas. Nada de esto garantiza ganancias.
