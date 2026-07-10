"""Озвучка рекапа через ElevenLabs (eleven_v3) и доставка в Telegram.

Тонкий httpx-хелпер по стилю transcribe.py: берёт аудио-сценарий (текст),
синтезирует речь настроенным голосом → mp3 → опционально шлёт в Telegram
через Bot API sendAudio (плеер с названием).

Вызывается Летописцем из Bash (см. SKILL.md §9). Env читается из web/.env
(рядом со скриптом) ИЛИ из окружения — чтобы работать и под systemd, и при
ручном вызове агентом.

Экономия: идемпотентность по хэшу текста — если рядом с --out уже лежит mp3
с тем же хэшем (sidecar .sha256), повторный запрос к API не делается.

CLI:
  voice.py --text-file script.txt --out media/<slug>/session-07/recap.mp3 \
           --title "Сессия 7 — Хозяин леса" [--chat-id <chat_id>] [--caption "..."] [--force]
"""
from __future__ import annotations
import os
import sys
import pathlib
import hashlib
import argparse
import httpx

TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
TG_DIR = pathlib.Path.home() / ".claude" / "channels" / "telegram"
TG_ENV = TG_DIR / ".env"
WEB_ENV = pathlib.Path(__file__).resolve().parent / ".env"


def _load_env(path: pathlib.Path) -> None:
    """Подгрузить KEY=VALUE из .env, НЕ перетирая уже заданное в окружении."""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)
    except FileNotFoundError:
        pass


def _tg_token() -> str:
    """Токен бота: сперва из окружения, иначе из telegram/.env (как в worker.py)."""
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        for line in TG_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def synthesize(text: str, out: pathlib.Path, *, force: bool = False) -> bool:
    """Синтез речи → mp3 в out. Возвращает True если сгенерировано, False если взято из кэша."""
    key = os.environ.get("ELEVENLABS_API_KEY")
    voice_id = os.environ.get("ELEVENLABS_VOICE_ID")
    if not key or not voice_id:
        sys.exit("Нет ELEVENLABS_API_KEY / ELEVENLABS_VOICE_ID (web/.env или окружение).")
    model = os.environ.get("ELEVENLABS_MODEL", "eleven_multilingual_v2")

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    sidecar = out.with_suffix(out.suffix + ".sha256")
    if not force and out.exists() and sidecar.exists() and sidecar.read_text().strip() == digest:
        return False  # тот же сценарий уже озвучен — экономим вызов API

    out.parent.mkdir(parents=True, exist_ok=True)
    headers = {"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"}
    params = {"output_format": os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "mp3_44100_128")}
    body = {
        "text": text,
        "model_id": model,
        # Настройки голоса передаются ПОКАЖДЫМ запросом (в API не наследуются из веб-кабинета).
        # Дефолты подобраны под неспешный мужской голос-рассказчик на multilingual_v2.
        "voice_settings": {
            "stability": float(os.environ.get("ELEVENLABS_STABILITY", "0.51")),
            "similarity_boost": float(os.environ.get("ELEVENLABS_SIMILARITY", "0.67")),
            "style": float(os.environ.get("ELEVENLABS_STYLE", "0.38")),
            "use_speaker_boost": os.environ.get("ELEVENLABS_SPEAKER_BOOST", "true").strip().lower()
            in ("1", "true", "yes"),
            "speed": float(os.environ.get("ELEVENLABS_SPEED", "0.9")),
        },
    }
    r = httpx.post(
        TTS_URL.format(voice_id=voice_id), params=params, headers=headers, json=body, timeout=180.0
    )
    if r.status_code >= 400:
        sys.exit(f"ElevenLabs {r.status_code}: {r.text[:500]}")
    out.write_bytes(r.content)
    sidecar.write_text(digest, encoding="utf-8")
    return True


def send_audio(out: pathlib.Path, chat_id: str, title: str, caption: str = "") -> None:
    token = _tg_token()
    if not token:
        sys.exit("Нет TELEGRAM_BOT_TOKEN — не могу отправить аудио.")
    with out.open("rb") as f:
        data = {"chat_id": chat_id, "title": title or out.stem, "performer": "Летописец"}
        if caption:
            data["caption"] = caption[:1024]
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendAudio",
            data=data,
            files={"audio": (out.name, f, "audio/mpeg")},
            timeout=120.0,
        )
    if r.status_code >= 400:
        sys.exit(f"Telegram sendAudio {r.status_code}: {r.text[:500]}")


def main() -> None:
    _load_env(WEB_ENV)
    ap = argparse.ArgumentParser(description="ElevenLabs TTS озвучка рекапа.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text-file", type=pathlib.Path, help="Файл с аудио-сценарием (UTF-8).")
    g.add_argument("--text", help="Текст аудио-сценария напрямую.")
    ap.add_argument("--out", type=pathlib.Path, required=True, help="Куда сохранить mp3.")
    ap.add_argument("--title", default="", help="Название трека (видно в плеере Telegram).")
    ap.add_argument("--caption", default="", help="Подпись под аудио (опц.).")
    ap.add_argument("--chat-id", default="", help="Если задан — отправить аудио в этот чат.")
    ap.add_argument("--force", action="store_true", help="Перегенерировать, игнорируя кэш.")
    args = ap.parse_args()

    text = args.text if args.text is not None else args.text_file.read_text(encoding="utf-8")
    text = text.strip()
    if not text:
        sys.exit("Пустой аудио-сценарий.")

    generated = synthesize(text, args.out, force=args.force)
    print(f"{'сгенерировано' if generated else 'из кэша'}: {args.out}")
    if args.chat_id:
        send_audio(args.out, args.chat_id, args.title, args.caption)
        print(f"отправлено в Telegram chat {args.chat_id}")


if __name__ == "__main__":
    main()
