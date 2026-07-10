"""Генерация картинок-сцен рекапа: бэкенд OpenAI API ИЛИ Codex CLI (подписка ChatGPT).

Два бэкенда (--backend):
  - api  : прямые вызовы OpenAI API (платно по токенам). С референсами — /v1/images/edits
           (multipart, до 16 image[]), без — /v1/images/generations. Нужен OPENAI_API_KEY.
  - codex: тот же gpt-image-2, но через локальный Codex CLI, залогиненный ПОДПИСКОЙ ChatGPT
           (лимиты плана вместо поштучной оплаты API). Референсы — флаг `-i`. Codex отдаёт
           картинку инлайн в session-лог (на диск не пишет), поэтому PNG достаём сами из
           ~/.codex/sessions/.../rollout-*.jsonl. ВАЖНО: при codex-бэкенде OPENAI_API_KEY
           вычищается из окружения дочернего процесса, иначе Codex уйдёт на платный API.

Тонкий хелпер (без SDK). Единый акварельно-эскизный стиль зашит префиксом промпта
(--no-style отключает). Идемпотентность по хэшу (prompt+refs+size+quality+backend) — тот же
кадр не перегенерится. Env из web/.env или окружения.

CLI:
  image.py --backend codex --prompt-file scene.txt \
           --refs portraits/Герой.jpg,portraits/Спутница.jpg \
           --out media/<slug>/session-07/scene-1.png --size 1536x1024 --quality medium \
           [--chat-id -100... --caption "Сцена 1: ..."] [--force] [--no-style]
"""
from __future__ import annotations
import os
import re
import sys
import time
import base64
import pathlib
import hashlib
import argparse
import subprocess
import httpx

GEN_URL = "https://api.openai.com/v1/images/generations"
EDIT_URL = "https://api.openai.com/v1/images/edits"
WEB_ENV = pathlib.Path(__file__).resolve().parent / ".env"
TG_ENV = pathlib.Path.home() / ".claude" / "channels" / "telegram" / ".env"
# Маркер начала base64 PNG в session-логе Codex (iVBORw0KGgo == \x89PNG\r\n в base64).
_PNG_B64_RE = re.compile(rb"iVBORw0KGgo[A-Za-z0-9+/]+=*")


class CodexError(RuntimeError):
    """Codex-бэкенд не смог отдать картинку (лимит/таймаут/нет бинаря/нет PNG в логе)."""

# Единый стиль всех сцен рекапа: акварель/эскиз, узнаваемые, но не фотореалистичные образы.
STYLE_PREFIX = (
    "Loose watercolor and ink wash illustration, expressive rough brushstrokes, "
    "visible paper grain, soft bleeding washes, some edges left unfinished and sketchy, "
    "muted earthy fantasy palette, hand-painted storybook chronicle art, "
    "painterly and atmospheric, NOT photorealistic, NOT 3d render. Scene: "
)


def _load_env(path: pathlib.Path) -> None:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


def _tg_token() -> str:
    if os.environ.get("TELEGRAM_BOT_TOKEN"):
        return os.environ["TELEGRAM_BOT_TOKEN"]
    try:
        for line in TG_ENV.read_text(encoding="utf-8").splitlines():
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def _digest(prompt: str, refs: list[pathlib.Path], size: str, quality: str, backend: str) -> str:
    h = hashlib.sha256()
    h.update(prompt.encode("utf-8"))
    h.update(f"|{backend}|{size}|{quality}|".encode("utf-8"))
    for r in refs:
        h.update(f"|{r.name}".encode("utf-8"))
    return h.hexdigest()


def generate(prompt: str, refs: list[pathlib.Path], out: pathlib.Path, *,
             size: str, quality: str, backend: str = "api", force: bool = False) -> bool:
    """Сгенерировать картинку → out (png). True если сгенерировано, False если из кэша.

    backend: "api" (OpenAI API, платно) | "codex" (Codex CLI на подписке ChatGPT)."""
    digest = _digest(prompt, refs, size, quality, backend)
    sidecar = out.with_suffix(out.suffix + ".sha256")
    if not force and out.exists() and sidecar.exists() and sidecar.read_text().strip() == digest:
        return False

    out.parent.mkdir(parents=True, exist_ok=True)
    if backend == "codex":
        try:
            _generate_codex(prompt, refs, out, size=size)
            _clear_fallback_flag()  # codex жив - снимаем режим лимита
        except CodexError as e:
            # Гибрид: codex сбойнул (лимит/таймаут/нет картинки/нет бинаря) - откат на платный API,
            # чтобы рисование во время игры не падало. Заметно в stderr. Ставим флаг лимита для §10.
            print(f"[codex недоступен, откат на api] {e}", file=sys.stderr)
            _set_fallback_flag(str(e))
            _generate_api(prompt, refs, out, size=size, quality=quality)
    else:
        _generate_api(prompt, refs, out, size=size, quality=quality)
    sidecar.write_text(digest, encoding="utf-8")
    return True


def _generate_api(prompt: str, refs: list[pathlib.Path], out: pathlib.Path, *,
                  size: str, quality: str) -> None:
    """Бэкенд OpenAI API (платно по токенам)."""
    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        sys.exit("Нет OPENAI_API_KEY (web/.env или окружение).")
    model = os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-2")
    headers = {"Authorization": f"Bearer {key}"}
    if refs:
        files = [("image[]", (r.name, r.read_bytes(), "image/jpeg")) for r in refs]
        data = {"model": model, "prompt": prompt, "size": size, "quality": quality}
        r = httpx.post(EDIT_URL, headers=headers, data=data, files=files, timeout=300.0)
    else:
        body = {"model": model, "prompt": prompt, "size": size, "quality": quality, "n": 1}
        r = httpx.post(GEN_URL, headers={**headers, "Content-Type": "application/json"},
                       json=body, timeout=300.0)
    if r.status_code >= 400:
        sys.exit(f"OpenAI {r.status_code}: {r.text[:700]}")
    b64 = r.json()["data"][0]["b64_json"]
    out.write_bytes(base64.b64decode(b64))


def _codex_home() -> pathlib.Path:
    return pathlib.Path(os.environ.get("CODEX_HOME") or (pathlib.Path.home() / ".codex"))


def _fallback_flag_path() -> pathlib.Path:
    """Маркер «codex упёрся в лимит» рядом с image.py. Скилл §10 читает его → режим строгого порога."""
    return pathlib.Path(__file__).resolve().parent / ".codex_fallback.flag"


def _set_fallback_flag(reason: str) -> None:
    try:
        _fallback_flag_path().write_text(f"{int(time.time())}\t{reason[:300]}", encoding="utf-8")
    except OSError:
        pass


def _clear_fallback_flag() -> None:
    try:
        _fallback_flag_path().unlink()
    except (FileNotFoundError, OSError):
        pass


def _newest_rollout(since: float) -> pathlib.Path | None:
    """Самый свежий rollout-*.jsonl, изменённый не раньше `since` (минус секунда на запас)."""
    sessions = _codex_home() / "sessions"
    newest, newest_mtime = None, 0.0
    for f in sessions.rglob("rollout-*.jsonl"):
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if m >= since - 1.0 and m > newest_mtime:
            newest, newest_mtime = f, m
    return newest


def _extract_png(rollout: pathlib.Path) -> bytes | None:
    """Достать самый большой base64-PNG из session-лога Codex и декодировать."""
    data = rollout.read_bytes()
    best = b""
    for mo in _PNG_B64_RE.finditer(data):
        if len(mo.group(0)) > len(best):
            best = mo.group(0)
    if not best:
        return None
    pad = len(best) % 4
    if pad:
        best += b"=" * (4 - pad)
    try:
        return base64.b64decode(best)
    except Exception:
        return None


def _generate_codex(prompt: str, refs: list[pathlib.Path], out: pathlib.Path, *, size: str) -> None:
    """Бэкенд Codex CLI на подписке ChatGPT. gpt-image-2 встроенным image_gen, PNG достаём из лога."""
    codex = os.environ.get("CODEX_BIN", "codex")
    instr = (
        "Use ONLY your built-in image generation tool (gpt-image-2) to create EXACTLY ONE image. "
        + ("Use the attached reference image(s) in image-edit / reference mode so the depicted "
           "characters stay clearly recognizable from the references. " if refs else "")
        + f"Render at {size} (width x height). Do NOT write any code, do NOT call any external API, "
          "do NOT try to save files. Just produce the single image. Scene description:\n" + prompt
    )
    # Промпт подаём через stdin, НЕ позиционным аргументом: флаг -i вариадичный и съел бы
    # промпт как ещё одну картинку. Поэтому -i ставим последним, prompt уходит в stdin.
    cmd = [codex, "exec", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check",
           "-C", "/tmp"]
    for r in refs:
        cmd += ["-i", str(r)]

    env = dict(os.environ)
    env.pop("OPENAI_API_KEY", None)  # без ключа Codex идёт по подписке ChatGPT, не по платному API

    started = time.time()
    try:
        proc = subprocess.run(cmd, env=env, input=instr.encode("utf-8"),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=600)
    except FileNotFoundError:
        raise CodexError("Codex CLI не найден (codex не в PATH). Установи @openai/codex и залогинься подпиской.")
    except subprocess.TimeoutExpired:
        raise CodexError("Codex exec: таймаут 600с при генерации.")

    rollout = _newest_rollout(started)
    if rollout is None:
        tail = (proc.stdout or b"")[-700:].decode("utf-8", "replace")
        raise CodexError(f"не нашёл session-лог после генерации. вывод codex: {tail}")
    png = _extract_png(rollout)
    if png is None:
        tail = (proc.stdout or b"")[-700:].decode("utf-8", "replace")
        raise CodexError(f"картинка не найдена в логе {rollout.name} (rc={proc.returncode}). "
                         f"вывод codex: {tail}")
    out.write_bytes(png)


def send_photo(out: pathlib.Path, chat_id: str, caption: str = "") -> None:
    token = _tg_token()
    if not token:
        sys.exit("Нет TELEGRAM_BOT_TOKEN — не могу отправить фото.")
    with out.open("rb") as f:
        data = {"chat_id": chat_id}
        if caption:
            data["caption"] = caption[:1024]
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data=data, files={"photo": (out.name, f, "image/png")}, timeout=120.0,
        )
    if r.status_code >= 400:
        sys.exit(f"Telegram sendPhoto {r.status_code}: {r.text[:500]}")


def main() -> None:
    _load_env(WEB_ENV)
    ap = argparse.ArgumentParser(description="GPT Image 2 — сцена рекапа.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--prompt-file", type=pathlib.Path, help="Файл с описанием сцены (UTF-8).")
    g.add_argument("--prompt", help="Описание сцены напрямую.")
    ap.add_argument("--refs", default="", help="Референс-портреты через запятую (для узнаваемости героев).")
    ap.add_argument("--out", type=pathlib.Path, required=True, help="Куда сохранить png.")
    ap.add_argument("--backend", choices=["api", "codex"],
                    default=os.environ.get("OPENAI_IMAGE_BACKEND", "api"),
                    help="api (OpenAI API, платно) | codex (Codex CLI на подписке ChatGPT). "
                         "Дефолт из OPENAI_IMAGE_BACKEND или api.")
    ap.add_argument("--size", default="1536x1024", help="1024x1024 | 1024x1536 | 1536x1024 | auto.")
    ap.add_argument("--quality", default="medium", help="low | medium | high (только api).")
    ap.add_argument("--caption", default="", help="Подпись-аннотация под картинкой.")
    ap.add_argument("--chat-id", default="", help="Если задан — отправить фото в этот чат.")
    ap.add_argument("--no-style", action="store_true", help="Не добавлять акварельный префикс стиля.")
    ap.add_argument("--force", action="store_true", help="Перегенерировать, игнорируя кэш.")
    args = ap.parse_args()

    scene = (args.prompt if args.prompt is not None
             else args.prompt_file.read_text(encoding="utf-8")).strip()
    if not scene:
        sys.exit("Пустое описание сцены.")
    prompt = scene if args.no_style else STYLE_PREFIX + scene

    refs: list[pathlib.Path] = []
    for p in (s.strip() for s in args.refs.split(",") if s.strip()):
        rp = pathlib.Path(p)
        if not rp.exists():
            sys.exit(f"Референс не найден: {rp}")
        refs.append(rp)

    made = generate(prompt, refs, args.out, size=args.size, quality=args.quality,
                    backend=args.backend, force=args.force)
    print(f"{'сгенерировано' if made else 'из кэша'} [{args.backend}]: {args.out}"
          + (f" (референсов: {len(refs)})" if refs else ""))
    if args.chat_id:
        send_photo(args.out, args.chat_id, args.caption)
        print(f"отправлено в Telegram chat {args.chat_id}")


if __name__ == "__main__":
    main()
