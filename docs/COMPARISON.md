# Comparison with other open-source trading bots

Reviewed on 2026-12-24 (shallow clones; structure, documentation and key modules, not every line):
[freqtrade](https://github.com/freqtrade/freqtrade), [freqtrade-strategies](https://github.com/freqtrade/freqtrade-strategies),
[binance-trade-bot](https://github.com/ccxt/binance-trade-bot), [gekko](https://github.com/askmike/gekko) and
[Superalgos](https://github.com/Superalgos/Superalgos).

## What they have in common

| Idea | freqtrade | binance-trade-bot | gekko | Superalgos |
|---|---|---|---|---|
| Demo / paper mode before real money | `dry-run` | no (real only) | `paperTrader` with fees | simulation in the designer |
| Backtesting on historical data | yes, plus hyperopt | `backtest.py` | importers + backtest | yes |
| Notifications / remote control | Telegram, webhook, REST API | Apprise (Telegram...) | plugins | social network + web UI |
| State in a database | SQLite | SQLite | files | files |
| Strategy separate from the engine | `IStrategy` | `strategies/` | `strategies/` | visual tree |
| Fees in the maths | yes | yes | yes (`feeUsing`) | yes |

## What freqtrade had and we lacked

1. **Protections** (`StoplossGuard`, `MaxDrawdown`, `LowProfitPairs`, `CooldownPeriod`): stop buying after a bad streak. → `bot/protections.py`, stateless (computed from the trade journal, so they survive restarts).
2. **Best/worst price of each trade** (`max_rate` / `min_rate`). → every journal entry now has `mfe` and `mae`.
3. **Dynamic exits**: breakeven, trailing stop, decaying ROI table. → `bot/cexits.py`, **but off by default**: they did worse in our simulation.
4. **Look-ahead analysis**. → our simulator always enters at the open of the candle *after* the signal and uses measured costs.
5. **Status commands** (`/status`, `/profit`). → `bot/panel.py`.

## What we did not copy

- **binance-trade-bot** rotates between coins by price ratio and has **no stop**: it is always invested. Not what you want in a long bear market.
- **gekko** is abandoned and has no risk protections.
- **Superalgos** is a huge visual platform, very hard to audit line by line.
- **freqtrade-strategies** are ~30 indicator strategies; many depend on parameters optimised for one period, which is exactly the risk we measure here (no combination won in both periods).

## What they lack and this project has

1. **Market regime**: no dip buying while BTC is below its 200-day average.
2. **Exit confirmation with the real bid**: a sell is ignored if the last print is a fake outlier.
3. **Cross-bot coordinator**: a common brake when the whole portfolio loses ≥ 5 % in a day, and alerts when a bot hangs.
4. **Learning from errors without ML**: `bot/lessons.py` classifies losses, detects fake-print "target" exits and buying bursts, and records **blocked** signals to check afterwards whether blocking was right.
5. **Evidence rule**: no behaviour change without a simulation split into a selection period (A) and a checking period (B), with real costs.

## Simulation results (crypto, 2025-06 → 2026-12, 32 coins, real costs)

Rules: dip ≥ 7 % in 1 h, target +6 %, stop −5 %, 4 h, 10 % of capital per trade, 8 positions. Period A until 2026-03-31, period B from 2026-04-01. Capital 10,000 $.

| Variant | Period A | Period B |
|---|---|---|
| fixed exits, no filter | +402 $ | **−511 $** |
| fixed exits + regime filter | −45 $ | **+13 $** |
| + "3 losses in 24 h" protection | +52 $ | +4 $ |
| trailing 3 %/1.5 % + filter | −68 $ | −163 $ |
| breakeven + trailing + filter | −72 $ | −347 $ |
| decaying ROI + filter | −89 $ | −86 $ |

Honest reading: **buying dips has no proven edge**; the regime filter does not create one, it only avoids trading when the market is bad. Dynamic exits did not help, so they are off. None of this guarantees profit.

## Second round: more projects reviewed
[backtesting.py](https://github.com/kernc/backtesting.py), [jesse](https://github.com/jesse-ai/jesse), [OctoBot](https://github.com/Drakkar-Software/OctoBot), [QuantConnect Lean](https://github.com/QuantConnect/Lean) (risk and portfolio models) and [PyPortfolioOpt](https://github.com/PyPortfolio/PyPortfolioOpt).

| Idea seen there | What we did |
|---|---|
| Standard performance statistics (SQN, Sharpe, Sortino, Calmar, Kelly, profit factor) in backtesting.py and jesse | `bot/metrics.py`, shown in the panel and the weekly report, with an honest verdict that refuses to judge with fewer than 30 trades |
| Risk-parity / inverse-volatility weights (Lean, PyPortfolioOpt) and fixed-risk sizing | `bot/sizing.py` (tested building blocks, not live) |
| Portfolio-level drawdown stop and per-security trailing stop (Lean `Risk/`) | We already have the portfolio brake (coordinator) and `bot/cexits.py`; a simulation said trailing hurts this strategy, so it stays off |
| One-command onboarding (OctoBot) | `bot/configure.py`: asks only for Alpaca paper keys and a Telegram token, tests both |
| Heavy ML / reinforcement learning (qlib, FinRL) | Deliberately not added: too easy to overfit a small data set; we prefer simple rules checked out of sample |
