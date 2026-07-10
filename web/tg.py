"""Исходящие Telegram-хелперы Летописца (Bot API, без SDK).

Заменяют outbound-инструменты плагина (reply/react/edit/download), когда приём
сообщений ведёт собственный durable-мост `tg_bridge.py`, а плагин больше не запущен.
Фото шлёт `image.py`; этот модуль - текст, реакции, правки, скачивание вложений.

Токен берётся из окружения TELEGRAM_BOT_TOKEN или из ~/.claude/channels/telegram/.env.

CLI:
  tg.py send   --chat-id <id> --text "..." [--reply-to <message_id>]
  tg.py react  --chat-id <id> --message-id <id> [--emoji 👀]
  tg.py edit   --chat-id <id> --message-id <id> --text "..."
  tg.py get    --file-id <id> --out <path>        # скачать вложение
Любая команда печатает JSON-результат Bot API в stdout; ненулевой код при ошибке.
"""
from __future__ import annotations
import os
import sys
import json
import pathlib
import argparse
import httpx

TG_ENV = pathlib.Path.home() / ".claude" / "channels" / "telegram" / ".env"
TG_MAX = 4096  # хардкап Telegram на длину текста


def _token() -> str:
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        for line in TG_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass
    sys.exit("Нет TELEGRAM_BOT_TOKEN (env или ~/.claude/channels/telegram/.env).")


def _api(method: str, **data) -> dict:
    token = _token()
    r = httpx.post(f"https://api.telegram.org/bot{token}/{method}",
                   data={k: v for k, v in data.items() if v is not None}, timeout=30.0)
    body = r.json()
    if r.status_code >= 400 or not body.get("ok"):
        sys.exit(f"Telegram {method} {r.status_code}: {json.dumps(body, ensure_ascii=False)[:600]}")
    return body


def send(chat_id: str, text: str, reply_to: str | None = None) -> dict:
    """Отправить текст. Длинный текст бьём на куски по TG_MAX, чтобы не упасть."""
    if not text.strip():
        sys.exit("Пустой текст.")
    chunks = [text[i:i + TG_MAX] for i in range(0, len(text), TG_MAX)]
    last: dict = {}
    for n, chunk in enumerate(chunks):
        last = _api("sendMessage", chat_id=chat_id, text=chunk,
                    reply_to_message_id=(reply_to if n == 0 else None))
    return last


def react(chat_id: str, message_id: str, emoji: str) -> dict:
    # Telegram принимает только свой фиксированный набор эмодзи-реакций (👀 и ✍️ входят).
    reaction = json.dumps([{"type": "emoji", "emoji": emoji}], ensure_ascii=False)
    return _api("setMessageReaction", chat_id=chat_id, message_id=message_id, reaction=reaction)


def edit(chat_id: str, message_id: str, text: str) -> dict:
    return _api("editMessageText", chat_id=chat_id, message_id=message_id, text=text[:TG_MAX])


def download(file_id: str, out: pathlib.Path) -> dict:
    info = _api("getFile", file_id=file_id)
    file_path = info["result"]["file_path"]
    token = _token()
    out.parent.mkdir(parents=True, exist_ok=True)
    with httpx.stream("GET", f"https://api.telegram.org/file/bot{token}/{file_path}", timeout=120.0) as r:
        if r.status_code >= 400:
            sys.exit(f"Telegram file download {r.status_code}")
        with out.open("wb") as f:
            for buf in r.iter_bytes():
                f.write(buf)
    return {"ok": True, "path": str(out)}


def main() -> None:
    ap = argparse.ArgumentParser(description="Исходящие Telegram-хелперы Летописца.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("send", help="Отправить текст.")
    s.add_argument("--chat-id", required=True)
    s.add_argument("--text", required=True)
    s.add_argument("--reply-to", default=None)

    r = sub.add_parser("react", help="Поставить эмодзи-реакцию.")
    r.add_argument("--chat-id", required=True)
    r.add_argument("--message-id", required=True)
    r.add_argument("--emoji", default="👀")

    e = sub.add_parser("edit", help="Отредактировать своё сообщение.")
    e.add_argument("--chat-id", required=True)
    e.add_argument("--message-id", required=True)
    e.add_argument("--text", required=True)

    g = sub.add_parser("get", help="Скачать вложение по file_id.")
    g.add_argument("--file-id", required=True)
    g.add_argument("--out", type=pathlib.Path, required=True)

    a = ap.parse_args()
    if a.cmd == "send":
        out = send(a.chat_id, a.text, a.reply_to)
    elif a.cmd == "react":
        out = react(a.chat_id, a.message_id, a.emoji)
    elif a.cmd == "edit":
        out = edit(a.chat_id, a.message_id, a.text)
    elif a.cmd == "get":
        out = download(a.file_id, a.out)
    print(json.dumps(out, ensure_ascii=False)[:800])


if __name__ == "__main__":
    main()
