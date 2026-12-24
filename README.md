# Trading Bot

**Four small, readable trading bots that run on a free Alpaca *paper* (demo) account and learn from their own mistakes: a stocks bot, a crypto bot, a trend-following bot and a coordinator that acts as a portfolio-wide safety brake.**

> ⚠️ **Paper trading only. Not financial advice.** The crypto bot refuses to start if live mode is switched on. In our own simulations the stocks bot *loses* (−16 % over 2016-2026) and the crypto dip-buying strategy has no proven edge. Use this repository to learn, experiment and test ideas, not to make money.

Built on top of the MIT-licensed `trader-*` skills (see [`README_SKILLS.md`](README_SKILLS.md) and [`LICENSE`](LICENSE)).

## The bots

| Bot | File | What it does |
|---|---|---|
| **Stocks** | `bot/service.py` | Opening-range breakout on US stocks. Sizes every position from a maximum loss per trade and per day, places bracket orders (stop + target), flat by the close, Telegram alerts. Every setup it sees is logged in `bot/learn.py` so it can later compare what it expected with what happened. |
| **Crypto** | `bot/crypto.py` | Buys sharp dips (default: a drop of ≥ 7 % within 1 hour) on ~32 coins, with a +6 % target, a −5 % stop and a 4-hour time limit. Has a **market-regime filter** (no dip buying while BTC is below its 200-day average), **protections** (pause after a losing streak), **exit confirmation** against the real bid (ignores fake prints) and a cap on new buys per scan. |
| **Trend** | `bot/trend.py` | Holds each asset only while it closes above its 200-day moving average. |
| **Coordinator** | `bot/coordinator.py` | Watches all accounts: brakes everything if the day's loss reaches 5 %, sends a daily summary, alerts if a bot crashes or goes silent, and sends a weekly "lessons" review. |

## How the bots learn from mistakes

- `bot/lessons.py` groups every closed trade by exit reason, size of the dip and BTC regime. It flags "target" exits that actually lost money (fake prints) and buying bursts, and it records the signals that the filters **blocked**, so you can check later whether blocking was right.
- Each crypto trade stores its best and worst moment (`mfe` / `mae`), so you can ask "what would a different stop have done?".
- The coordinator sends this review every Saturday. **It only proposes changes; it never changes parameters by itself.**
- Rule of the project: no behaviour change without a simulation that uses real costs and is split into a selection period (A) and a checking period (B).

## Quick start

Requirements: Python 3.10+, a free [Alpaca](https://alpaca.markets) **paper** account. No third-party Python packages are needed.

```bash
git clone https://github.com/agecorvus/Trading-Bot.git
cd Trading-Bot
mkdir -p trader/state logs
cp config.example.json trader/config.json   # limits for the stocks bot
python3 bot/configure.py                    # asks ONLY for your Alpaca paper keys and a Telegram bot token
python3 -m unittest discover -s bot/tests   # all tests should pass
python3 bot/panel.py                        # status of every bot
```
Step-by-step guide with where to get the keys: [`docs/SETUP.md`](docs/SETUP.md). Nothing secret is ever stored in the repository.

Each bot is an independent long-running process. On Linux the simplest way is one systemd *user* service per bot (`Restart=always`) running e.g. `python3 bot/crypto.py`. `.env`, `trader/`, `logs/` and databases are in `.gitignore`, so your keys and data stay on your machine.

## Configuration

| File | What you can change |
|---|---|
| `config.example.json` → `trader/config.json` | Budget, max loss per trade and per day, entry/exit times, number of trades (stocks bot). |
| `bot/settings.json` | Minimum probability to enter, max positions, compounding, automatic paper buys/sells. |
| `bot/crypto.json` | Coins, `drop_pct` (dip that triggers a buy), `target_pct`, `stop_pct`, `hold_minutes`, `position_pct`, `cooldown_minutes`, `max_new_per_scan`, `confirm_exit_pct`, `regime_filter` (`enabled`, `min_ratio`), `protections`, and the optional `exits`. |

### Protections (`bot/protections.py`)
Inspired by freqtrade. Computed from the trade journal, so they survive restarts.
- `guard`: after N losing trades in a window, stop buying for X minutes. **On by default.**
- `drawdown` and `pair`: pause after a drawdown, or pause a single coin after repeated losses. Off in the default config because they made the simulation worse.

### Dynamic exits (`bot/cexits.py`)
Breakeven, trailing stop and a target that decays over time, enabled with an `exits` key in `crypto.json`. **Off by default**: in our simulation they did worse than a plain fixed stop and target. They are there so you can test them on your own data.

### Performance metrics (`bot/metrics.py`)
Win rate, profit factor, expectancy, SQN, Sharpe/Sortino per trade, max drawdown, Calmar and Kelly fraction from the trade journal, plus a plain verdict ("too few trades", "no edge", "possible edge"). Shown in the panel and in the weekly lessons report. `bot/sizing.py` has building blocks for inverse-volatility weights and fixed-risk position size (not wired into the live bots).

### Per-coin trend filter
Before buying a dip the crypto bot checks that BTC *and the coin itself* trade above their own 200-day average (`regime_filter.per_coin`, on by default). The coordinator refreshes the market regime every 5 minutes and sends a Telegram message when the filter flips. Optional `RVOL_MIN` env var in `bot/backtest.py` lets you study a relative-volume filter on stock breakouts.

### Self-healing (`bot/heartbeat.py`, `bot/watchdog.py`)
Every bot writes a heartbeat each loop turn. If a service stops, or is alive in systemd but stuck (no heartbeat), the coordinator's watchdog restarts that service (max 3 times per 6 h), sends a Telegram alert and writes an incident file with the log tail to `trader/state/incidents/`, so a person (or an AI assistant) can diagnose what a restart did not fix. It never edits code or config. To stop a bot on purpose without it being restarted, list its service name in `trader/state/watchdog-ignore`.

### Status panel
`python3 bot/panel.py` (or `--json`) shows every bot, its last log activity, crypto capital and open positions, active locks, the BTC regime and any problem such as a stopped or silent bot.

## Backtesting and research

- `bot/backtest.py --from YYYY-MM-DD --to YYYY-MM-DD [--replays N] [--roto PCT]` replays the stocks strategy on historical Alpaca bars.
- `research/sim.py`, `research/sim2_cripto.py`: crypto simulator with real fees and spreads. Download candles with `python3 research/dl_cripto.py research/data`, then run `python3 research/sim2_cripto.py`.
- [`docs/COMPARISON.md`](docs/COMPARISON.md): comparison with freqtrade, binance-trade-bot, gekko and Superalgos: what they have in common, what we borrowed, and what we add.

## Results so far (honest)

On 32 coins, 2025-06 → 2026-12, real costs, 10,000 $ demo account:

| Variant | Period A | Period B |
|---|---|---|
| Fixed exits, no filter | +402 $ | **−511 $** |
| Fixed exits + regime filter | −45 $ | **+13 $** |
| + "3 losses in 24 h" protection | +52 $ | +4 $ |
| Trailing stop + filter | −68 $ | −163 $ |
| Breakeven + trailing + filter | −72 $ | −347 $ |

The regime filter is what helps: it avoids trading when the market is bad. It does not create an edge by itself. Test any change in demo for weeks before even thinking about real money; that decision is yours.

## Project layout

```
bot/            the bots, protections, panel, lessons, backtester and tests
research/       crypto simulator and data downloader
docs/           comparison with other open-source trading bots
trader-*/       the original day-trading skills (scanner, risk, exit planner, ...)
```

## Contributing / license

Issues and pull requests are welcome. Please keep it paper-only and include a simulation when you change behaviour. MIT license, see [`LICENSE`](LICENSE).
