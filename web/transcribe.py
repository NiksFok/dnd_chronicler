"""Транскрибация через Deepgram (prerecorded + диаризация).

Стримит файл (не грузит целиком в память — важно на 1.9 ГБ RAM при многочасовых
записях). Рендерит диаризованный markdown: реплики по спикерам с таймкодами.
"""
from __future__ import annotations
import os
import pathlib
import httpx

DG_URL = "https://api.deepgram.com/v1/listen"


def _cfg() -> tuple[str, dict]:
    key = os.environ["DEEPGRAM_API_KEY"]
    params = {
        "model": os.environ.get("DEEPGRAM_MODEL", "nova-2"),
        "language": os.environ.get("DEEPGRAM_LANG", "ru"),
        "diarize": "true",
        "punctuate": "true",
        "smart_format": "true",
        "paragraphs": "true",
    }
    return key, params


def _file_iter(path: pathlib.Path, chunk: int = 1024 * 1024):
    with path.open("rb") as f:
        while b := f.read(chunk):
            yield b


def transcribe_file(path: pathlib.Path, timeout: float = 1800.0) -> dict:
    key, params = _cfg()
    headers = {"Authorization": f"Token {key}", "Content-Type": "application/octet-stream"}
    r = httpx.post(DG_URL, params=params, headers=headers, content=_file_iter(path), timeout=timeout)
    r.raise_for_status()
    return r.json()


def transcribe_url(url: str, timeout: float = 1800.0) -> dict:
    """Для смоук-теста (Deepgram умеет тянуть аудио по URL)."""
    key, params = _cfg()
    headers = {"Authorization": f"Token {key}", "Content-Type": "application/json"}
    r = httpx.post(DG_URL, params=params, headers=headers, json={"url": url}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _ts(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 60:02d}:{sec % 60:02d}"


def render_markdown(resp: dict, source_name: str) -> str:
    """Диаризованный транскрипт: каждый абзац подписан спикером и таймкодом."""
    out = [f"# Транскрипт (сырой, диаризованный) — {source_name}", ""]
    try:
        alt = resp["results"]["channels"][0]["alternatives"][0]
    except (KeyError, IndexError):
        return "\n".join(out) + "\n_(пустой ответ Deepgram)_\n"

    paras = (alt.get("paragraphs") or {}).get("paragraphs")
    if paras:
        for p in paras:
            spk = p.get("speaker")
            spk_label = f"Speaker {spk}" if spk is not None else "Speaker ?"
            start = _ts(p.get("start"))
            text = " ".join(s.get("text", "") for s in p.get("sentences", []))
            out.append(f"**{spk_label}** [{start}]: {text}")
            out.append("")
    else:
        # запасной путь: собрать по словам, переключая на смене спикера
        words = alt.get("words") or []
        cur = None
        buf: list[str] = []
        start = "00:00"
        for w in words:
            spk = w.get("speaker")
            if spk != cur:
                if buf:
                    out.append(f"**Speaker {cur}** [{start}]: {' '.join(buf)}")
                    out.append("")
                cur = spk
                buf = []
                start = _ts(w.get("start"))
            buf.append(w.get("punctuated_word") or w.get("word", ""))
        if buf:
            out.append(f"**Speaker {cur}** [{start}]: {' '.join(buf)}")
    return "\n".join(out) + "\n"
