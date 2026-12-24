# Bots de trading (solo demo / paper)

Cuatro bots sobre las habilidades `trader-*` de este repositorio (licencia MIT, ver `LICENSE`). Funcionan **solo con cuentas demo (paper) de Alpaca**: si se activa `LIVE`, el bot de cripto se niega a arrancar. No es consejo de inversión. En las simulaciones propias el bot de acciones pierde (−16 % en 2016-2026), así que úsalo para aprender y experimentar, no con dinero real.

| Bot | Archivo | Qué hace |
|---|---|---|
| Acciones | `bot/service.py` | Rotura del rango de apertura, riesgo, stops y avisos por Telegram. Registra cada setup en `bot/learn.py`. |
| Cripto | `bot/crypto.py` | Compra caídas ≥ N % en 1 h. Filtro de régimen (BTC contra su media de 200 días), confirmación de salidas con el bid real y máximo de compras nuevas por revisión. |
| Tendencia | `bot/trend.py` | Mantiene cada activo mientras cierre sobre su media de 200 días. |
| Coordinador | `bot/coordinator.py` | Freno si las cuentas pierden ≥ 5 % en el día, resumen diario y revisión semanal de errores (`bot/lessons.py`). |

## Puesta en marcha
```bash
mkdir -p trader/state logs
cp config.example.json trader/config.json     # límites del bot de acciones
cp .env.example .env                          # claves PAPER de Alpaca y Telegram (nunca las subas)
python3 -m unittest discover -s bot/tests     # deben pasar todos
python3 bot/crypto.py estado                  # estado del bot de cripto
```
Cada bot es un servicio independiente (por ejemplo, un servicio de usuario de systemd que ejecute `python3 bot/crypto.py`).
Los archivos `.env`, `trader/`, `logs/` y las bases de datos están en `.gitignore`: tus claves y tus datos se quedan en tu equipo.

## Qué puedes cambiar
- `config.example.json` → `trader/config.json`: presupuesto, pérdida máxima por operación y por día, horas de entrada y salida, número de operaciones.
- `bot/settings.json`: probabilidad mínima para entrar, máximo de posiciones, interés compuesto, compras y ventas automáticas en paper.
- `bot/crypto.json`: monedas, `drop_pct` (caída que dispara la compra), `target_pct`, `stop_pct`, `hold_minutes`, `position_pct`, `cooldown_minutes`, `max_new_per_scan`, `confirm_exit_pct` y `regime_filter` (`enabled`, `min_ratio`).

## Cómo aprenden de sus errores
- `bot/lessons.py revision` agrupa las operaciones por motivo de salida, tamaño de la caída y régimen de BTC. Marca salidas «objetivo» con pérdida (precio falso) y compras en racha, y guarda las señales que el filtro bloqueó para comprobar qué habrían dado.
- El coordinador manda esa revisión cada sábado. **Solo propone**: nunca cambia parámetros por su cuenta; decides tú.
- `bot/backtest.py --from AAAA-MM-DD --to AAAA-MM-DD [--replays N] [--roto %]` repite la estrategia de acciones sobre velas históricas de Alpaca.

## Protecciones, panel y salud (nuevo)
- `bot/protections.py`: protecciones al estilo freqtrade (`guard`: tras N pérdidas seguidas no compra durante X min; `drawdown`; `pair`). Se configuran en `bot/crypto.json` → `protections`. Por defecto solo está activa `guard`, porque en la simulación las otras dos empeoraron.
- `bot/cexits.py`: breakeven, trailing stop y objetivo que baja con el tiempo. **Apagado por defecto** (clave `exits` en `crypto.json`): en la simulación empeoró. Está para que lo pruebes con tus datos.
- `bot/panel.py` (`python3 bot/panel.py`): estado de los 4 bots, protecciones activas, régimen de BTC y problemas (servicio parado o bot «mudo»). El coordinador avisa por Telegram si un bot se cuelga.
- Cada operación de cripto guarda `mfe` y `mae` (mejor y peor momento) para que `lessons.py` pueda decir qué habría pasado con otro stop.

## Simulación cripto y comparativa
- `research/sim.py`, `research/sim2_cripto.py`: simulador con comisiones y diferencial reales. Descarga velas con `python3 research/dl_cripto.py research/data` (carpeta `data` junto a los scripts) y ejecuta `python3 research/sim2_cripto.py`.
- `docs/COMPARATIVA.md`: qué hacen freqtrade, binance-trade-bot, gekko y Superalgos, qué hemos tomado, qué añadimos y los resultados (honestos: el rebote tras caída no tiene ventaja demostrada).

## Avisos
- Datos de ejemplo y límites pequeños (cuenta de 90 $). Ajústalos a tu caso.
- Prueba cualquier cambio en demo durante semanas y compáralo con las simulaciones antes de pensar en dinero real. Eso es decisión tuya.
