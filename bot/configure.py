#!/usr/bin/env python3
"""Interactive setup: the only things you have to provide are your Alpaca PAPER keys and a Telegram bot token.

    python3 bot/configure.py            # asks for the values (input is hidden), writes .env with mode 600, tests both
    python3 bot/configure.py --check    # tests what is already in .env, changes nothing

Where to get them:
  * Alpaca: create a free account at https://alpaca.markets, switch to the PAPER environment,
    then "API Keys" -> generate. You get a Key ID and a Secret Key. Use PAPER keys only.
  * Telegram: open Telegram, talk to @BotFather, send /newbot, follow the steps; it gives you a token.
    Then send any message to your new bot. This script finds your chat id by itself.
Secrets are never printed, logged or committed (.env is in .gitignore).
"""
import getpass
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca as alp  # noqa: E402
import notify  # noqa: E402

ENV = os.path.join(ROOT, ".env")
KEYS = ["ALPACA_PAPER_KEY_ID", "ALPACA_PAPER_SECRET_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]


def write_env(values, path=ENV):
    """Merge `values` into .env keeping other lines; file is created with mode 600."""
    lines, seen = [], set()
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh.read().splitlines():
                k = line.split("=", 1)[0].strip()
                if k in values:
                    lines.append("%s=%s" % (k, values[k])); seen.add(k)
                else:
                    lines.append(line)
    for k, v in values.items():
        if k not in seen:
            lines.append("%s=%s" % (k, v))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def find_chat_id(token):
    """Chat id of the last person who wrote to the bot, or None."""
    req = urllib.request.Request("https://api.telegram.org/bot%s/getUpdates" % token)
    with urllib.request.urlopen(req, timeout=20) as r:
        doc = json.loads(r.read().decode())
    for upd in reversed(doc.get("result", [])):
        msg = upd.get("message") or upd.get("channel_post") or {}
        if msg.get("chat", {}).get("id") is not None:
            return str(msg["chat"]["id"])
    return None


def test_alpaca(env):
    try:
        acc = alp.Alpaca(env=dict(env, LIVE="false"), config={"paper": True}).account()  # always paper
        return True, "Alpaca OK (paper account, status %s)" % acc.get("status", "?")
    except Exception as e:  # noqa: BLE001
        return False, "Alpaca failed: %s" % type(e).__name__


def test_telegram(env):
    if not env.get("TELEGRAM_BOT_TOKEN"):
        return False, "Telegram not configured (optional: messages go to logs/outbox.log)"
    try:
        notify.api("sendMessage", {"chat_id": env.get("TELEGRAM_CHAT_ID"), "text": "Trading Bot: Telegram works."}, env=env)
        return True, "Telegram OK (check your chat)"
    except Exception as e:  # noqa: BLE001
        return False, "Telegram failed: %s" % type(e).__name__


def check():
    env = alp.load_env()
    missing = [k for k in KEYS if not env.get(k)]
    for ok, msg in (test_alpaca(env), test_telegram(env)):
        print(("[ok] " if ok else "[!!] ") + msg)
    if missing:
        print("Missing in .env: " + ", ".join(missing))
    return 0


def main():
    if "--check" in sys.argv:
        return check()
    print(__doc__.split("Where to get them:")[1].split("Secrets are")[0])
    env = {}
    env["ALPACA_PAPER_KEY_ID"] = getpass.getpass("Alpaca PAPER Key ID: ").strip()
    env["ALPACA_PAPER_SECRET_KEY"] = getpass.getpass("Alpaca PAPER Secret Key: ").strip()
    tok = getpass.getpass("Telegram bot token (Enter to skip): ").strip()
    if tok:
        env["TELEGRAM_BOT_TOKEN"] = tok
        input("Now send any message to your bot in Telegram, then press Enter... ")
        try:
            chat = find_chat_id(tok)
        except Exception as e:  # noqa: BLE001
            chat = None; print("Could not read updates: %s" % type(e).__name__)
        if not chat:
            chat = input("Chat id not found; type it (or Enter to skip): ").strip()
        if chat:
            env["TELEGRAM_CHAT_ID"] = chat
    if not (env["ALPACA_PAPER_KEY_ID"] and env["ALPACA_PAPER_SECRET_KEY"]):
        print("Alpaca keys are required. Nothing written."); return 1
    write_env(env)
    print(".env written (mode 600).")
    return check()


if __name__ == "__main__":
    sys.exit(main())
