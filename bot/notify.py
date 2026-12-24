#!/usr/bin/env python3
"""Telegram (Bot API, biblioteca estándar). Con TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_ID en .env
envía por Telegram; sin ellos deja el mensaje en logs/outbox.log. Nunca registra el token:
los errores no arrastran la URL (que lo contiene)."""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alpaca as alp  # noqa: E402

OUTBOX = os.path.join(ROOT, "logs", "outbox.log")
MAX_LEN = 4000  # Telegram admite 4096 caracteres por mensaje


class TelegramError(Exception):
    pass


def creds(env=None):
    env = alp.load_env() if env is None else env
    return env.get("TELEGRAM_BOT_TOKEN"), env.get("TELEGRAM_CHAT_ID")


def api(method, body, env=None, timeout=20, sleep=time.sleep):
    token, _ = creds(env)
    if not token:
        raise TelegramError("Telegram sin configurar")
    req = urllib.request.Request("https://api.telegram.org/bot%s/%s" % (token, method),
                                 data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    for attempt in range(3):                   # Telegram resets connections now and then: retry on network errors only
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                doc = json.loads(r.read().decode())
            break
        except urllib.error.HTTPError as e:
            try:
                desc = json.loads(e.read().decode()).get("description", "")
            except Exception:  # noqa: BLE001
                desc = ""
            raise TelegramError("Telegram %s: HTTP %d %s" % (method, e.code, desc[:120])) from None
        except (urllib.error.URLError, OSError) as e:
            if attempt == 2:
                raise TelegramError("sin conexión con Telegram: %s" % getattr(e, "reason", e)) from None
            sleep(2 * (attempt + 1))
    if not doc.get("ok"):
        raise TelegramError("Telegram %s: %s" % (method, doc.get("description", "error")))
    return doc.get("result")


def chunks(text, n=MAX_LEN):
    out, cur = [], ""
    for line in text.splitlines(True):
        if len(cur) + len(line) > n and cur:
            out.append(cur)
            cur = ""
        cur += line
    return out + ([cur] if cur else [])


def keyboard(buttons):
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in buttons]}


def send(text, buttons=None, env=None):
    """buttons: [[(texto, callback_data), ...], ...]. Devuelve el message_id del último trozo,
    o 'outbox' si Telegram no está configurado."""
    token, chat = creds(env)
    if not (token and chat):
        os.makedirs(os.path.dirname(OUTBOX), exist_ok=True)
        with open(OUTBOX, "a", encoding="utf-8") as fh:
            fh.write("=== %s (Telegram sin configurar)\n%s\n" % (dt.datetime.now().isoformat(timespec="seconds"), text))
            if buttons:
                fh.write("[botones] %s\n" % " | ".join(b[0] for row in buttons for b in row))
        return "outbox"
    parts = chunks(text)
    mid = None
    for i, part in enumerate(parts):
        body = {"chat_id": chat, "text": part, "disable_web_page_preview": True}
        if buttons and i == len(parts) - 1:
            body["reply_markup"] = keyboard(buttons)
        mid = api("sendMessage", body, env)["message_id"]
    return mid


def edit(message_id, text, buttons=None, env=None):
    _, chat = creds(env)
    body = {"chat_id": chat, "message_id": message_id, "text": text[:MAX_LEN], "disable_web_page_preview": True,
            "reply_markup": keyboard(buttons or [])}
    try:
        return api("editMessageText", body, env)
    except TelegramError as e:
        if "not modified" in str(e):
            return None
        raise


def answer(callback_id, text="", env=None):
    try:
        api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]}, env)
    except TelegramError:
        pass  # una respuesta perdida a un botón no es grave


def updates(offset, timeout=20, env=None):
    return api("getUpdates", {"offset": offset, "timeout": timeout,
                              "allowed_updates": ["message", "callback_query"]}, env, timeout=timeout + 10)


if __name__ == "__main__":
    print(send(" ".join(sys.argv[1:]) or "Prueba de BotTrading"))
