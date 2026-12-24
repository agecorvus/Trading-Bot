# Setup in 5 minutes

You only need two things: free **Alpaca paper-trading keys** and (optionally) a **Telegram bot token**. Everything else is already configured with sensible, small defaults.

## 1. Alpaca (paper account, no real money)
1. Create a free account at <https://alpaca.markets>.
2. In the dashboard switch to the **Paper** environment.
3. Open *API Keys* → *Generate*. Copy the **Key ID** and the **Secret Key**. Use paper keys only.

## 2. Telegram (optional, for alerts)
1. In Telegram open **@BotFather**, send `/newbot`, choose a name. It replies with a **token**.
2. Send any message to your new bot. (The setup script finds your chat id by itself.)

Without Telegram the bots still work; messages are written to `logs/outbox.log`.

## 3. Run the assistant
```bash
git clone https://github.com/agecorvus/Trading-Bot.git && cd Trading-Bot
mkdir -p trader/state logs && cp config.example.json trader/config.json
python3 bot/configure.py
```
It asks for the keys (typing is hidden), writes `.env` with mode 600, and tests Alpaca and Telegram. Run `python3 bot/configure.py --check` any time to re-test.

You can also fill `.env` by hand from `.env.example`. **Never commit `.env`** (it is in `.gitignore`).

## 4. Start the bots
Each bot is a long-running process: `python3 bot/crypto.py`, `python3 bot/service.py`, `python3 bot/trend.py`, `python3 bot/coordinator.py`. On Linux, create one systemd *user* service per bot with `Restart=always`. Check everything with `python3 bot/panel.py`.

## Safety
- Paper mode is the default. The crypto bot refuses to start if live mode is switched on.
- If a key or token ever leaks (a screenshot, a chat), regenerate it right away in Alpaca / BotFather.
- Change one setting at a time and compare against a simulation before trusting it.
