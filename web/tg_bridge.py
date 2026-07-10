"""Durable-мост входящих Telegram-сообщений Летописца.

Зачем: у telegram-плагина нет очереди - он шлёт уведомление в claude-сессию на
каждое сообщение, и под нагрузкой (сообщения впритык) одно застревает в очереди
ввода TUI не-отправленным → тишина. Этот мост заменяет приём плагина устойчивой
очередью: ничего не теряется и подаётся в сессию строго по одному, когда она idle.

Архитектура (один процесс, два потока, общая очередь - файлы на диске):
  ПОЛЛЕР  - единственный потребитель getUpdates (long-poll). Каждое прошедшее
            access-гейт сообщение пишет в inbox/<update_id>.json и ТОЛЬКО ПОТОМ
            двигает offset (на диск). Падение/рестарт → ничего не потеряно.
  ДИСПЕТЧЕР - берёт самый старый queued-файл, ЖДЁТ idle сессии (парсинг tmux-пейна),
            подаёт в неё короткую строку-ссылку на файл через send-keys (без
            многострочного текста и экранирования), ждёт завершения хода, помечает
            done. Зависшее «processing» при рестарте переедет в queued заново.

Исходящее (ответы/реакции) делает сам агент через web/tg.py и image.py.
Запускать БЕЗ плагина (claude без --channels), иначе двойной поллер = 409.

Env (по умолчанию): TG_BRIDGE_HOME=<корень проекта>, TMUX_SESSION=chronicler.
Токен и access.json - там же, где у плагина (~/.claude/channels/telegram/).
"""
from __future__ import annotations
import os
import re
import sys
import json
import time
import pathlib
import threading
import subprocess
import traceback
import httpx

HOME = pathlib.Path(os.environ.get("TG_BRIDGE_HOME") or pathlib.Path(__file__).resolve().parent.parent)
TG_DIR = pathlib.Path.home() / ".claude" / "channels" / "telegram"
TG_ENV = TG_DIR / ".env"
ACCESS = TG_DIR / "access.json"
STATE = HOME / "tg"
INBOX = STATE / "inbox"
DONE = STATE / "done"
FAILED = STATE / "failed"        # карантин: элемент, сбоивший MAX_ATTEMPTS раз (очередь идёт дальше)
OFFSET_FILE = STATE / "offset"
TMUX = os.environ.get("TMUX_SESSION", "chronicler")
OWNER_FALLBACK = os.environ.get("OWNER_TELEGRAM_ID", "")

POLL_TIMEOUT = 25          # long-poll, c
IDLE_POLL = 2.0            # как часто опрашивать пейн, c
TURN_MAX = 300            # «тихий» лимит, c: НЕ idle и НЕ busy дольше этого = ход застрял
HARD_MAX = 1800           # абсолютный потолок на ход, c (защита от реально зависшей сессии)
MAX_ATTEMPTS = 3          # сколько раз пробуем сбойный элемент, прежде чем убрать в failed/
BUSY_MARK = "esc to interrupt"
IDLE_MARK = "? for shortcuts"

_bot_username = ""


def _token() -> str:
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    for line in TG_ENV.read_text(encoding="utf-8").splitlines():
        if line.startswith("TELEGRAM_BOT_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("Нет TELEGRAM_BOT_TOKEN.")


def _api(method: str, **params):
    r = httpx.get(f"https://api.telegram.org/bot{_token()}/{method}", params=params,
                  timeout=POLL_TIMEOUT + 10)
    return r.json()


def _load_access() -> dict:
    try:
        return json.loads(ACCESS.read_text(encoding="utf-8"))
    except Exception:
        return {"dmPolicy": "allowlist", "allowFrom": [], "groups": {}}


def _owner_id(access: dict) -> str:
    allow = access.get("allowFrom") or []
    return str(allow[0]) if allow else OWNER_FALLBACK


def _notify_owner(text: str) -> None:
    """Техотбивка владельцу о сбое моста (best-effort)."""
    owner = _owner_id(_load_access())
    if not owner:
        return
    try:
        httpx.post(f"https://api.telegram.org/bot{_token()}/sendMessage",
                   data={"chat_id": owner, "text": text[:4000]}, timeout=15)
    except Exception:
        pass


# ---------- access-гейт ----------
def _mentions_bot(msg: dict) -> bool:
    """@упоминание бота ИЛИ реплай на его сообщение."""
    text = msg.get("text") or msg.get("caption") or ""
    for ent in (msg.get("entities") or []) + (msg.get("caption_entities") or []):
        if ent.get("type") == "mention":
            frag = text[ent["offset"]: ent["offset"] + ent["length"]]
            if frag.lstrip("@").lower() == _bot_username.lower():
                return True
        if ent.get("type") == "text_mention" and (ent.get("user") or {}).get("is_bot"):
            return True
    if _bot_username and ("@" + _bot_username.lower()) in text.lower():
        return True
    rt = msg.get("reply_to_message") or {}
    if (rt.get("from") or {}).get("username", "").lower() == _bot_username.lower():
        return True
    return False


def _gate(msg: dict, access: dict) -> bool:
    """True если сообщение надо доставить агенту."""
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    if not chat or not frm:
        return False
    sender = str(frm.get("id"))
    ctype = chat.get("type")
    if ctype == "private":
        # ЛС: только из allowlist (владелец/ГМ). Пейринг новых ведём отдельно.
        return sender in [str(x) for x in (access.get("allowFrom") or [])]
    if ctype in ("group", "supergroup"):
        gid = str(chat.get("id"))
        policy = (access.get("groups") or {}).get(gid)
        if policy is None:
            return False
        if policy.get("requireMention", True) and not _mentions_bot(msg):
            return False
        allow = policy.get("allowFrom") or []
        if allow and sender not in [str(x) for x in allow]:
            return False
        return True
    return False


# ---------- очередь / запись ----------
def _read_offset() -> int:
    try:
        return int(OFFSET_FILE.read_text().strip())
    except Exception:
        return 0


def _write_offset(v: int) -> None:
    tmp = OFFSET_FILE.with_suffix(".tmp")
    tmp.write_text(str(v))
    tmp.replace(OFFSET_FILE)


def _enqueue(update: dict) -> None:
    """Записать прошедшее гейт сообщение в inbox (durable) ДО сдвига offset."""
    msg = update.get("message") or update.get("edited_message") or {}
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    att = None
    for kind in ("voice", "audio", "document", "photo"):
        if kind in msg:
            obj = msg[kind][-1] if kind == "photo" else msg[kind]
            att = {"kind": kind, "file_id": obj.get("file_id"),
                   "mime": obj.get("mime_type"), "name": obj.get("file_name")}
            break
    rec = {
        "update_id": update["update_id"],
        "chat_id": str(chat.get("id")),
        "chat_type": chat.get("type"),
        "user_id": str(frm.get("id")),
        "username": frm.get("username") or frm.get("first_name") or str(frm.get("id")),
        "message_id": str(msg.get("message_id")),
        "text": msg.get("text") or msg.get("caption") or "",
        "attachment": att,
        "ts": msg.get("date"),
        "status": "queued",
    }
    INBOX.mkdir(parents=True, exist_ok=True)
    path = INBOX / f"{update['update_id']:020d}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def poller() -> None:
    offset = _read_offset()
    while True:
        try:
            resp = _api("getUpdates", offset=offset, timeout=POLL_TIMEOUT,
                        allowed_updates=json.dumps(["message", "edited_message", "channel_post"]))
            if not resp.get("ok"):
                sys.stderr.write(f"getUpdates not ok: {json.dumps(resp, ensure_ascii=False)[:200]}\n")
                time.sleep(3)
                continue
            access = _load_access()
            for upd in resp["result"]:
                offset = upd["update_id"] + 1
                msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post")
                if msg:
                    c = msg.get("chat", {})
                    f = msg.get("from", {})
                    gated = _gate(msg, access)
                    sys.stderr.write(
                        f"rx upd={upd['update_id']} chat={c.get('id')}/{c.get('type')} "
                        f"title={c.get('title')!r} from={f.get('id')}/{f.get('username')} "
                        f"text={(msg.get('text') or msg.get('caption') or '')[:40]!r} gated={gated}\n")
                    if gated:
                        _enqueue(upd)      # durable ДО сдвига offset на диске
                _write_offset(offset)      # отметили обработанным только после записи
        except Exception:
            sys.stderr.write("poller error:\n" + traceback.format_exc())
            time.sleep(5)


# ---------- подача в сессию ----------
def _pane() -> str:
    try:
        return subprocess.run(["tmux", "capture-pane", "-p", "-t", TMUX, "-S", "-20"],
                              capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def _session_idle() -> bool:
    p = _pane()
    if not p:
        return False
    return (IDLE_MARK in p) and (BUSY_MARK not in p)


def _send_keys(text: str) -> None:
    subprocess.run(["tmux", "send-keys", "-t", TMUX, "-l", text], check=False, timeout=10)
    time.sleep(0.4)
    subprocess.run(["tmux", "send-keys", "-t", TMUX, "Enter"], check=False, timeout=10)


def _wait_turn(start: float) -> bool:
    """Ждать завершения хода агента. Пока сессия РЕАЛЬНО работает (BUSY_MARK -
    идёт картинка/озвучка/длинный ответ) - ждём сколько нужно, не дёргая очередь.
    Сдвигаем дальше, только если ход НЕ прогрессирует: не idle и не busy дольше
    TURN_MAX (застрял на запросе прав/в странном состоянии) либо превышен HARD_MAX."""
    soft = start + TURN_MAX
    hard = start + HARD_MAX
    while True:
        p = _pane()
        if p and (IDLE_MARK in p) and (BUSY_MARK not in p):
            return True                       # ход завершён
        now = time.time()
        if now >= hard:
            return False                      # абсолютный потолок - двигаем очередь
        if p and (BUSY_MARK in p):
            soft = now + TURN_MAX             # реально работает - продлеваем «тихий» лимит
        elif now >= soft:
            return False                      # не idle и не busy дольше TURN_MAX = застрял
        time.sleep(IDLE_POLL)


def _oldest_queued() -> pathlib.Path | None:
    if not INBOX.exists():
        return None
    files = sorted(p for p in INBOX.glob("*.json") if not p.name.endswith(".tmp"))
    return files[0] if files else None


def _quarantine(path: pathlib.Path, rec: dict, err: str) -> None:
    """Убрать сбойный элемент в failed/ - очередь идёт дальше, элемент можно переиграть руками."""
    FAILED.mkdir(parents=True, exist_ok=True)
    rec["status"] = "failed"
    rec["last_error"] = err[:800]
    try:
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    try:
        path.replace(FAILED / path.name)
    except Exception:
        pass
    sys.stderr.write(f"dispatcher: GIVE UP {path.name} -> failed/ ({err[:200]})\n")
    _notify_owner(f"⚠️ Мост: элемент {path.name} не обработан за {MAX_ATTEMPTS} попыток, "
                  f"убран в failed/. Очередь идёт дальше.\n{err[:300]}")


def _process_one(path: pathlib.Path) -> None:
    """Обработать ОДИН элемент очереди. Любой сбой здесь не валит цикл диспетчера."""
    # читаем запись; битый JSON ретраить бессмысленно - сразу в карантин
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        _quarantine(path, {"note": "unreadable json"}, traceback.format_exc())
        return
    try:
        rec["status"] = "processing"
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

        instr = (
            f"[ВХОДЯЩЕЕ telegram] Обработай сообщение из файла {path} - прочитай его "
            f"(chat_id, user_id, username, text, attachment), действуй по скиллу letopisec "
            f"(резолв канала: ЛС владельца/ГМ или группа), отвечай/реагируй через web/tg.py "
            f"(send/react) и web/image.py на chat_id из файла. Это durable-очередь: один файл - один ход."
        )
        _send_keys(instr)
        time.sleep(3.0)                      # дать сессии войти в ход
        done = _wait_turn(time.time())
        if not done:
            _notify_owner(f"⚠️ Мост: ход по {path.name} застрял (нет прогресса >{TURN_MAX}с "
                          f"или >{HARD_MAX}с всего), двигаю очередь дальше. Глянь сессию.")
        rec["status"] = "done"
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        path.replace(DONE / path.name)
    except Exception:
        # сбой обработки (tmux/IO и пр.): ограниченный ретрай, потом карантин - очередь не виснет
        err = traceback.format_exc()
        sys.stderr.write(f"dispatcher error on {path.name}:\n" + err)
        rec["attempts"] = int(rec.get("attempts", 0)) + 1
        if rec["attempts"] < MAX_ATTEMPTS:
            rec["status"] = "queued"
            rec["last_error"] = err[:800]
            try:
                path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
            sys.stderr.write(f"dispatcher: retry {path.name} "
                             f"(attempt {rec['attempts']}/{MAX_ATTEMPTS})\n")
            time.sleep(2.0)
        else:
            _quarantine(path, rec, err)


def dispatcher() -> None:
    DONE.mkdir(parents=True, exist_ok=True)
    FAILED.mkdir(parents=True, exist_ok=True)
    # при старте: «processing» -> снова «queued» (переживший рестарт ход переиграем)
    for p in INBOX.glob("*.json"):
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
            if rec.get("status") == "processing":
                rec["status"] = "queued"
                p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    while True:
        try:
            path = _oldest_queued()
            if path is None:
                time.sleep(1.0)
                continue
            # дождаться idle сессии (без таймаута - очередь ждёт, это нормально)
            while not _session_idle():
                time.sleep(IDLE_POLL)
            _process_one(path)               # изолировано: сбой одного не валит очередь
        except Exception:
            # страховка верхнего уровня (напр. сбой _session_idle) - не дать циклу умереть
            sys.stderr.write("dispatcher loop error:\n" + traceback.format_exc())
            time.sleep(3)


def main() -> None:
    global _bot_username
    STATE.mkdir(parents=True, exist_ok=True)
    me = _api("getMe")
    if me.get("ok"):
        _bot_username = me["result"]["username"]
        sys.stderr.write(f"tg_bridge: poll as @{_bot_username}\n")
    else:
        raise SystemExit(f"getMe failed: {me}")
    tp = threading.Thread(target=poller, daemon=True)
    td = threading.Thread(target=dispatcher, daemon=True)
    tp.start()
    td.start()
    tp.join()
    td.join()


if __name__ == "__main__":
    main()
