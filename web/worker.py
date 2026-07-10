"""Фоновый воркер Летописца: очередь джобов транскрибации.

Поллит jobs/*.json (status=queued) → транскрибирует каждый файл (Deepgram) →
кладёт диаризованные транскрипты в vault/campaigns/<slug>/transcripts/session-NN/ →
триггерит разбор в живой Claude-сессии (tmux send-keys) → обновляет статус.
Долгая транскрибация вынесена из веб-процесса, чтобы не блокировать загрузки.
"""
from __future__ import annotations
import os
import json
import time
import pathlib
import subprocess
import traceback
import httpx
import transcribe as T

BASE = pathlib.Path(os.environ.get("CHRONICLER_HOME") or pathlib.Path(__file__).resolve().parent.parent)
JOBS = BASE / "jobs"
VAULT = BASE / "vault"
TG_DIR = pathlib.Path.home() / ".claude" / "channels" / "telegram"
TG_ACCESS = TG_DIR / "access.json"
TG_ENV = TG_DIR / ".env"
POLL = int(os.environ.get("WORKER_POLL", "20"))
TMUX_SESSION = os.environ.get("TMUX_SESSION", "chronicler")


def _chat_id() -> str:
    try:
        allow = (json.loads(TG_ACCESS.read_text()).get("allowFrom") or [])
        return str(allow[0]) if allow else ""
    except Exception:
        return ""


def _token() -> str:
    try:
        for line in TG_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def notify(text: str) -> None:
    """Прямое уведомление пользователю в Telegram (прогресс/ошибки воркера)."""
    token, chat = _token(), _chat_id()
    if not token or not chat:
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data={"chat_id": chat, "text": text},
            timeout=15.0,
        )
    except Exception:
        pass


def _set(job_path: pathlib.Path, job: dict, status: str, **extra) -> None:
    job["status"] = status
    job.update(extra)
    job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")


def _trigger_session(slug: str, session: int, tdir: str, roster: str, chat_id: str) -> None:
    roster_line = roster or "см. ростер в registry.yaml"
    instr = (
        f"[АВТО-ДЖОБ] Разбери игровую сессию по скиллу letopisec. "
        f"Кампания slug: {slug}. Сессия №{session}. "
        f"Диаризованные транскрипты лежат в: {tdir}. "
        f"Ростер на сессию: {roster_line}. "
        f"Шаги: прочитай vault/registry.yaml и резолвни кампанию по slug -> load_campaign -> "
        f"атрибутируй спикеров по ростеру -> двойная запись (gamemaster + vault/campaigns/{slug}) -> "
        f"профили игроков -> MEMORY/MOC -> пришли саммари в Telegram через telegram reply на chat_id "
        f"{chat_id}. Сначала короткое сообщение в тот же чат, что начал разбор сессии {session}."
    )
    subprocess.run(["tmux", "send-keys", "-t", TMUX_SESSION, "-l", instr], check=False)
    subprocess.run(["tmux", "send-keys", "-t", TMUX_SESSION, "Enter"], check=False)


def process(job_path: pathlib.Path) -> None:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    slug, session = job["slug"], int(job["session"])
    sess = f"session-{session:02d}"
    tdir = VAULT / "campaigns" / slug / "transcripts" / sess
    tdir.mkdir(parents=True, exist_ok=True)

    n = len(job["files"])
    _set(job_path, job, "transcribing", total=n, done=0, current="")
    notify(f"📥 Получил {n} файл(ов) — «{slug}», сессия {session}. Транскрибирую, это займёт несколько минут…")
    for i, fmeta in enumerate(job["files"], 1):
        name = fmeta["name"]
        src = pathlib.Path(job["dir"]) / name
        _set(job_path, job, "transcribing", total=n, done=i - 1, current=name)
        if src.suffix.lower() in (".txt", ".md"):
            (tdir / f"raw-{name}.md").write_text(
                src.read_text(encoding="utf-8", errors="replace"), encoding="utf-8"
            )
        else:
            resp = T.transcribe_file(src)
            (tdir / f"raw-{name}.md").write_text(T.render_markdown(resp, name), encoding="utf-8")
            notify(f"🎧 Транскрибирован файл {i}/{n}: {name}")
        _set(job_path, job, "transcribing", total=n, done=i, current=name)

    _set(job_path, job, "transcribed", transcripts=str(tdir), total=n, done=n)
    notify(f"📝 Транскрибация готова ({n} файл(ов)). Передаю Летописцу на разбор…")
    _trigger_session(slug, session, str(tdir), job.get("roster", ""), _chat_id())
    _set(job_path, job, "parsing")


def next_queued() -> pathlib.Path | None:
    if not JOBS.exists():
        return None
    for p in sorted(JOBS.glob("*.json")):
        try:
            if json.loads(p.read_text())["status"] == "queued":
                return p
        except Exception:
            continue
    return None


def main() -> None:
    while True:
        p = next_queued()
        if p:
            try:
                process(p)
            except Exception:
                try:
                    tb = traceback.format_exc()
                    err_tail = (tb.strip().splitlines() or ["?"])[-1][:300]
                    job = json.loads(p.read_text())
                    _set(p, job, "error", error=tb[-1500:])
                    notify(
                        f"⚠️ Брат, спасай: упала транскрибация (сессия {job.get('session','?')}, "
                        f"slug {job.get('slug','?')}).\nОшибка: {err_tail}\n"
                        f"Подробности — в jobs/{p.name} и логах воркера."
                    )
                except Exception:
                    pass
        time.sleep(POLL)


if __name__ == "__main__":
    main()
