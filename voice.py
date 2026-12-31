# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""VISION AIgent — глас: Gemini TTS (безплатен ключ, ~10 заявки/ден на модел),
резервно Microsoft Edge TTS (bg-BG-BorislavNeural) и накрая гласът на браузъра.
Аудиото се кешира в voice-cache (едни и същи текст+глас не се синтезират повторно)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
import wave
from datetime import datetime
from pathlib import Path

import agent

CACHE_DIR = agent.HERE / "voice-cache"
CACHE_MAX_FILES = 400
CACHE_MAX_BYTES = 300 * 1024 * 1024
NAME_RE = re.compile(r"^[0-9a-f]{40}\.(wav|mp3|ogg)$")

GEMINI_TTS_MODELS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts",
                     "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
GEMINI_VOICES = [
    ("Charon", "Charon — дълбок, спокоен (препоръчан)"),
    ("Iapetus", "Iapetus — ясен, изискан"),
    ("Orus", "Orus — твърд, уверен"),
    ("Algenib", "Algenib — плътен, леко дрезгав"),
    ("Rasalgethi", "Rasalgethi — разказвач"),
    ("Sadaltager", "Sadaltager — знаещ"),
    ("Alnilam", "Alnilam — стабилен"),
    ("Fenrir", "Fenrir — енергичен"),
    ("Umbriel", "Umbriel — непринуден"),
]
# Стил: кратко описание (Gemini 3.8 TTS го приема отделно от текста — „speech_metadata.style“),
# така моделът НЕ чете инструкцията на глас. Текстът се подава дословно.
STYLES = {
    "jarvis": ("Вижън — изискан иконом със сух хумор",
               "calm, velvety, refined butler; deep warm baritone; dry British wit with a subtle amused smile; "
               "measured, unhurried pace; clear diction"),
    "calm": ("Спокоен разказвач", "calm, warm, deep and unhurried storyteller"),
    "witty": ("Остроумен и весел", "lively, witty and playful, with a smile in the voice"),
    "neutral": ("Неутрален", "natural and clear"),
}
EDGE_VOICES = [("bg-BG-BorislavNeural", "Борислав (мъжки)"), ("bg-BG-KalinaNeural", "Калина (женски)")]
EL_MODELS = [("eleven_flash_v2_5", "Flash v2.5 — бърз и евтин"),
             ("eleven_multilingual_v2", "Multilingual v2 — по-естествен (2× кредити)"),
             ("eleven_v3", "v3 — най-изразителен (2× кредити, по-бавен)")]
EL_FALLBACK_VOICES = [("UcGGwCMBEQAIYpXt4nTS", "Boris (BG)"), ("Ywe24jn5elUzaO9vm6vG", "Georgi (BG)"),
                      ("JBFqnCBsd6RMkjVDRZzb", "George"), ("nPczCjzI2devNBz1zQrb", "Brian"),
                      ("EXAVITQu4vr4xnSDxMaL", "Sarah")]
ENGINES = [("auto", "Авто: ElevenLabs → Edge → браузър"), ("elevenlabs", "ElevenLabs"), ("gemini", "Само Gemini"),
           ("edge", "Microsoft Edge глас (Борислав)"), ("browser", "Гласът на браузъра")]
DEFAULTS = {"engine": "auto", "gemini_voice": "Charon", "style": "jarvis", "edge_voice": "bg-BG-BorislavNeural",
            "rate": "-4%", "pitch": "-6Hz", "gemini_max_chars": 900,
            "el_voice": "UcGGwCMBEQAIYpXt4nTS", "el_model": "eleven_flash_v2_5", "el_max_chars": 900}
_EL_VOICES: dict = {"at": 0.0, "rows": None}

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


# ------------------------------------------------------------------ text
_SPEECH_URL = re.compile(r"(?:(?:https?://|ftp://|www\.)[^\s<>\"'«»„“”]+)", re.I)
_SPEECH_LINK_END = r"\(((?:[^()\n]|\([^()\n]*\))*)\)"
_SPEECH_QUOTES = set("\"'«»‘’‚‛“”„‟‹›＂＇《》〈〉「」『』")
_SPEECH_DECOR = set("*`~#|_\\^•·▪▫‣◦⁃∙⋅○●□■◇◆→⇒➔➜➤➢☆★✦✧✓✔✕✖✗✘❤♥♡")
_SPEECH_KEEP_SYMBOLS = set("°+-=<>−×÷≤≥≠±≈%")


def _speech_url(m: re.Match) -> str:
    url = m.group(0)
    tail = ""
    while url and url[-1] in ".,;:!?)]}":
        if url[-1] == ")" and url.count("(") >= url.count(")"):
            break
        tail = url[-1] + tail
        url = url[:-1]
    return " връзка " + tail


def _speech_code_blocks(t: str) -> str:
    fence = re.compile(r"`{3,}|~{3,}")
    out = []
    pos = 0
    while True:
        start = fence.search(t, pos)
        if not start:
            out.append(t[pos:])
            break
        marker = start.group(0)
        out.append(t[pos:start.start()])
        close = re.compile(re.escape(marker[0]) + "{" + str(len(marker)) + r",}").search(t, start.end())
        out.append("\nкод.\n")
        if not close:
            break
        pos = close.end()
    return "".join(out)


def sanitize_speech(text: str) -> str:
    """Prepare a separate copy of a message for speech; never alter displayed text."""
    import html
    import unicodedata

    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = t.replace("\u2028", "\n").replace("\u2029", "\n")
    t = _speech_code_blocks(t)
    t = html.unescape(t) if re.search(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);", t) else t
    t = re.sub(r"<!--.*?-->", " ", t, flags=re.S)

    # Inline code: keep the contents.
    t = re.sub(r"(`+)(.+?)\1", lambda m: m.group(2), t, flags=re.S)

    # HTML formatting and line breaks.
    t = re.sub(r"<\s*(?:br\s*/?|/(?:p|div|li|h[1-6]|tr|blockquote|ul|ol))\s*>", "\n", t, flags=re.I)
    t = re.sub(r"<\s*/?\s*(?:p|div|li|h[1-6]|tr|td|th|table|ul|ol|blockquote|b|strong|i|em|u|s|del|code|pre|span|a|img|details|summary|sub|sup|hr)(?:\s+[^<>]*?)?\s*/?>", " ", t, flags=re.I)

    # Reference definitions, images and links.
    t = re.sub(r"(?m)^[ \t]{0,3}\[[^\]\n]+\]:[ \t]*\S+.*$", "", t)
    def image(m):
        alt = m.group(1).strip()
        return " " + (alt if alt and not _SPEECH_URL.fullmatch(alt) else "") + " "
    t = re.sub(r"!\[([^\]\n]*)\]" + _SPEECH_LINK_END, image, t)
    t = re.sub(r"!\[([^\]\n]*)\]\[[^\]\n]*\]", image, t)

    def link(m):
        label = m.group(1).strip()
        if _SPEECH_URL.fullmatch(label):
            return " връзка "
        return label
    t = re.sub(r"\[((?:[^\[\]\n]|\[[^\]\n]*\])+)\]" + _SPEECH_LINK_END, link, t)
    t = re.sub(r"\[([^\]\n]+)\]\[[^\]\n]*\]", lambda m: m.group(1), t)
    t = re.sub(r"<(?:https?://|ftp://|www\.)[^>\n]+>", " връзка ", t, flags=re.I)
    t = _SPEECH_URL.sub(_speech_url, t)
    t = re.sub(r"(?i)(?<![\w@./-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|org|net|bg|eu|io|ai|dev|app|info|ru|uk|de|gg|me|co)(?![\w@-])(?:/[^\s<>)]*)?", _speech_url, t)

    # Escaped Markdown punctuation.
    t = re.sub(r"\\([\\`*_{}\[\]()#+\-.!>|~])", r"\1", t)

    lines = []
    raw_lines = t.split("\n")
    for i, line in enumerate(raw_lines):
        s = line.strip()
        if not s:
            continue
        # Horizontal rules and setext heading underlines.
        if re.fullmatch(r"(?:[-*_=]\s*){3,}", s) or re.fullmatch(r"[─━═┄┈_·•*#~\- ]{3,}", s):
            continue
        # Table separator rows.
        if "|" in s and re.fullmatch(r"[\s|:\-]+", s) and "-" in s:
            continue

        s = re.sub(r"^(?:>[ \t]*)+", "", s)
        s = re.sub(r"^#{1,6}(?:[ \t]+|$)", "", s)
        s = re.sub(r"[ \t]+#+[ \t]*$", "", s) if line.lstrip().startswith("#") else s
        for _ in range(3):
            before = s
            s = re.sub(r"^(?:>[ \t]*)+", "", s)
            s = re.sub(r"^[-*+•·▪▫‣◦⁃●○■□◆◇►▶➤➢]\s+", "", s)
            s = re.sub(r"^(?:[•▪▫‣◦⁃●◆►])\s*", "", s)
            s = re.sub(r"^\[(?: |x|X)\][ \t]*", "", s)
            s = re.sub(r"^(\d+[.)])[ \t]*\r?", r"\1 ", s)
            if s == before:
                break

        if "|" in s:
            cells = re.split(r"(?<!\\)\|", s.strip().strip("|"))
            s = ", ".join(c.strip() for c in cells if c.strip())
        if s:
            lines.append(s)
    t = "\n".join(lines)

    # Emphasis. Underscores inside identifiers separate words rather than joining them.
    t = re.sub(r"(?<!\w)(_{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", t, flags=re.S)
    t = re.sub(r"~~(.+?)~~", r"\1", t, flags=re.S)
    t = re.sub(r"~~", "", t)
    t = re.sub(r"(?<=\w)_+(?=\w)", " ", t)
    t = t.replace("*", "").replace("`", "")

    # Preserve apostrophes inside words (English contractions, names).
    out = []
    chars = t
    for i, c in enumerate(chars):
        cp = ord(c)
        cat = unicodedata.category(c)
        if c == "\n":
            out.append(c)
            continue
        if c in "'’ʼ":
            prev = chars[i - 1] if i else ""
            nxt = chars[i + 1] if i + 1 < len(chars) else ""
            if prev and nxt and unicodedata.category(prev)[0] == "L" and unicodedata.category(nxt)[0] == "L":
                out.append(c)
            continue
        if c in _SPEECH_QUOTES:
            continue
        if c.isspace():
            out.append(" ")
            continue
        if c in "ℹ‼⁉":
            if c == "‼":
                out.append("!!")
            elif c == "⁉":
                out.append("!?")
            continue
        if c in _SPEECH_KEEP_SYMBOLS or cat == "Sc":
            out.append(c)
            continue
        # Keycaps retain their digits; remove only the enclosing mark and emoji selectors.
        if cp in (0x20E3, 0x200D, 0x200C, 0x200B, 0x2060, 0xFEFF, 0x00AD) or 0xFE00 <= cp <= 0xFE0F or 0xE0000 <= cp <= 0xE01EF:
            # Zero-width non-joiner can be meaningful in Persian and Indic scripts.
            if cp == 0x200C:
                prev = chars[i - 1] if i else ""
                nxt = chars[i + 1] if i + 1 < len(chars) else ""
                if prev and nxt and unicodedata.category(prev)[0] in "LM" and unicodedata.category(nxt)[0] in "LM":
                    out.append(c)
            continue
        if c in _SPEECH_DECOR:
            out.append(" " if c in "•·▪▫‣◦⁃∙⋅■□◆◇→⇒" else "")
            continue
        if cat[0] in "LN":
            out.append(c)
            continue
        if cat[0] == "M":
            if cat == "Me" or 0x1F3FB <= cp <= 0x1F3FF:
                continue
            out.append(c)
            continue
        if cat[0] in "SC":
            out.append(" ")
            continue
        if cat[0] == "P":
            # Keep ordinary punctuation, including punctuation from other languages.
            if c in ".,;:!?…()[]/\\@&-–—،؛؟。、，．；：！？（）【】¿¡־׃۔।॥":
                out.append(c if c not in "[]【】" else ("(" if c in "[【" else ")"))
            else:
                out.append(" ")
            continue
        out.append(" ")
    t = "".join(out)

    spoken = []
    for line in t.split("\n"):
        s = re.sub(r"[^\S\n]+", " ", line).strip()
        s = re.sub(r"\(\s*\)", "", s)
        s = re.sub(r"\(\s+", "(", s)
        s = re.sub(r"\s+\)", ")", s)
        s = re.sub(r"\s+([.,;:!?…])", r"\1", s)
        s = re.sub(r",(?:\s*,)+", ",", s)
        s = re.sub(r"^[,;]\s*", "", s).strip()
        if not s or not any(unicodedata.category(c)[0] in "LN" or unicodedata.category(c) == "Sc" or c in "%°" for c in s):
            continue
        spoken.append(s)

    result = ""
    for s in spoken:
        if result:
            end = result.rstrip(")")
            if end and end[-1] in ".!?,;:…。！？؟،、；：":
                result += " "
            else:
                result += ". "
        result += s
    return re.sub(r"\s+", " ", result).strip()


def _has_speech(t: str) -> bool:
    import unicodedata
    return any(unicodedata.category(c)[0] in "LN" for c in t)


def clean_text(text: str, limit: int = 2500) -> str:
    t = sanitize_speech(text)
    if len(t) > limit:
        cut = t[:limit]
        p = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind("\n"))
        t = (cut[:p + 1] if p > limit * 0.5 else cut) + " … Останалото е в текста, сър."
    return t



# ------------------------------------------------------------------ cache
def _cache_path(key: str, ext: str) -> Path:
    return CACHE_DIR / f"{key}.{ext}"


def _find_cached(key: str) -> Path | None:
    for ext in ("wav", "mp3"):
        p = _cache_path(key, ext)
        if p.exists() and p.stat().st_size > 1000:
            return p
    return None


def _store(key: str, ext: str, data: bytes) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = _cache_path(key, ext)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(p)
    _trim_cache()
    return p


def _trim_cache() -> None:
    try:
        files = sorted((f for f in CACHE_DIR.iterdir() if NAME_RE.match(f.name)), key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files)
        while files and (len(files) > CACHE_MAX_FILES or total > CACHE_MAX_BYTES):
            f = files.pop(0)
            total -= f.stat().st_size
            f.unlink(missing_ok=True)
    except Exception:
        pass


def cache_file(name: str) -> Path | None:
    if not NAME_RE.match(name or ""):
        return None
    p = CACHE_DIR / name
    return p if p.exists() else None


def _lock_for(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _hash(*parts) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ engines
def _pcm_to_wav(pcm: bytes, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _gemini_key() -> str:
    p = agent.load_config()["providers"].get("gemini") or {}
    return (p.get("api_key") or "").strip()


def _blocked(model: str) -> bool:
    st = agent.MODEL_STATE.get(f"gemini/{model}") or {}
    return bool(st) and st.get("until", datetime.now()) > datetime.now() and st.get("kind") in (
        "quota_day", "not_found", "no_free", "rate_minute", "rate", "auth")


def gemini_tts(text: str, voice: str, style: str) -> tuple[bytes, str]:
    text = sanitize_speech(text)
    if not _has_speech(text):
        raise RuntimeError("няма текст за четене")
    key = _gemini_key()
    if not key:
        raise RuntimeError("няма Gemini ключ")
    style_text = STYLES.get(style, STYLES["jarvis"])[1]
    outcomes = []
    for m in GEMINI_TTS_MODELS:
        if _blocked(m):
            outcomes.append(f"{m}: {agent.model_note('gemini', m) or 'временно недостъпен'}")
            continue
        new_api = m.startswith("gemini-3.8")
        if new_api:
            # Interactions API: текстът е дословен транскрипт, стилът е отделно поле
            url = "https://generativelanguage.googleapis.com/v1beta/interactions"
            body = {"model": m,
                    "input": [{"type": "user_input", "content": [{"type": "text", "text": text,
                               "annotations": [{"type": "speech_metadata", "style": style_text}]}]}],
                    "response_format": {"type": "audio"},
                    "generation_config": {"speech_config": [{"voice": voice}]}}
        else:
            # по-старите preview модели: кратка насока „Say …:“ пред текста
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
            body = {"contents": [{"parts": [{"text": f"Say in Bulgarian, {style_text}:\n{text}"}]}],
                    "generationConfig": {"responseModalities": ["AUDIO"],
                                         "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "x-goog-api-key": key}, method="POST")
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                d = json.loads(r.read().decode("utf-8"))
            if new_api:
                part = None
                for st in d.get("steps") or []:
                    if st.get("type") == "model_output":
                        for c in st.get("content") or []:
                            if c.get("type") == "audio" and c.get("data"):
                                part = {"data": c["data"], "mimeType": c.get("mime_type") or c.get("mimeType") or "audio/wav"}
                if part is None and isinstance(d.get("output_audio"), dict):
                    part = {"data": d["output_audio"]["data"], "mimeType": d["output_audio"].get("mime_type") or "audio/wav"}
                if part is None:
                    raise RuntimeError("няма аудио в отговора: " + json.dumps(d, ensure_ascii=False)[:200])
            else:
                part = d["candidates"][0]["content"]["parts"][0]["inlineData"]
            raw = base64.b64decode(part["data"])
            mime = str(part.get("mimeType") or "").lower()
            if "wav" in mime or raw[:4] == b"RIFF":
                data = raw
            else:
                mr = re.search(r"rate=(\d+)", mime)
                data = _pcm_to_wav(raw, int(mr.group(1)) if mr else 24000)
            agent.MODEL_STATE.pop(f"gemini/{m}", None)
            agent.log_event("tts", engine="gemini", model=m, voice=voice, chars=len(text), sec=round(time.time() - t0, 1))
            return data, m
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            kind, retry = agent.classify_error(e.code, raw)
            agent._remember_state("gemini", m, kind, retry)
            outcomes.append(f"{m}: {agent.ERR_TEXT.get(kind, kind)} [{e.code}]")
            agent.log_event("tts_error", engine="gemini", model=m, code=e.code, error_kind=kind)
            if kind == "auth":
                break
        except Exception as e:
            outcomes.append(f"{m}: {type(e).__name__}")
            agent.log_event("tts_error", engine="gemini", model=m, error=str(e)[:200])
    raise RuntimeError("Gemini глас: " + "; ".join(outcomes))


def edge_available() -> bool:
    # Разпространяваната версия не ползва edge-tts. Остават ElevenLabs (ключ на потребителя) и гласът на браузъра.
    return False


def edge_tts_synth(text: str, voice: str, rate: str, pitch: str) -> bytes:
    text = sanitize_speech(text)
    if not _has_speech(text):
        raise RuntimeError("няма текст за четене")
    import edge_tts

    async def go() -> bytes:
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                buf.extend(chunk["data"])
        return bytes(buf)

    t0 = time.time()
    data = asyncio.run(go())
    if len(data) < 1000:
        raise RuntimeError("Edge върна празно аудио")
    agent.log_event("tts", engine="edge", voice=voice, chars=len(text), sec=round(time.time() - t0, 1))
    return data


# ------------------------------------------------------------------ ElevenLabs
def _el_key() -> str:
    v = agent.load_config().get("voice")
    key = str(v.get("elevenlabs_key") or "").strip() if isinstance(v, dict) else ""
    return key or os.environ.get("ELEVENLABS_API_KEY", "").strip()


def _el_request(path: str, body: dict | None = None, timeout: float = 45.0) -> bytes:
    if body is not None and path.startswith("/v1/text-to-speech/") and "text" in body:
        body = dict(body, text=sanitize_speech(body["text"]))
    req = urllib.request.Request("https://api.elevenlabs.io" + path,
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"xi-api-key": _el_key(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode("utf-8", "replace")).get("detail")
            msg = d.get("message") if isinstance(d, dict) else str(d)
        except Exception:
            msg = ""
        raise RuntimeError(f"HTTP {e.code} {str(msg or '')[:160]}")


def el_voices() -> list[tuple[str, str]]:
    if not _el_key():
        return EL_FALLBACK_VOICES
    if _EL_VOICES["rows"] and time.time() - _EL_VOICES["at"] < 600:
        return _EL_VOICES["rows"]
    try:
        data = json.loads(_el_request("/v1/voices", timeout=15).decode("utf-8"))
        rows = []
        for v in data.get("voices") or []:
            lang = str((v.get("labels") or {}).get("language") or "")
            label = str(v.get("name") or v.get("voice_id")) + (" (BG)" if lang == "bg" else "")
            rows.append((lang != "bg", label, v["voice_id"]))
        rows = [(i, n) for _, n, i in sorted(rows)]
    except Exception:
        rows = []
    _EL_VOICES.update(at=time.time(), rows=rows or EL_FALLBACK_VOICES)
    return _EL_VOICES["rows"]


def el_synth(text: str, voice: str, model: str) -> bytes:
    text = sanitize_speech(text)
    if not _has_speech(text):
        raise RuntimeError("няма текст за четене")
    body = {"text": text, "model_id": model}
    if model == "eleven_flash_v2_5" and re.search(r"[а-я]", text, re.I) and not re.search(r"[ыэё]", text, re.I):
        body["language_code"] = "bg"
    t0 = time.time()
    data = _el_request(f"/v1/text-to-speech/{voice}?output_format=mp3_44100_64", body)
    if len(data) < 1000:
        raise RuntimeError("празно аудио")
    agent.log_event("tts", engine="elevenlabs", model=model, voice=voice, chars=len(text), sec=round(time.time() - t0, 1))
    return data


def save_el_key(body: dict) -> tuple[int, dict]:
    clear = bool(body.get("clear"))
    key = str(body.get("key") or "").strip()
    if not clear and (not 8 <= len(key) <= 400 or not key.isascii() or any(c.isspace() for c in key)):
        return 400, {"ok": False, "error": "bad_key"}

    def change(saved):
        v = saved.get("voice") if isinstance(saved.get("voice"), dict) else {}
        v["elevenlabs_key"] = "" if clear else key
        saved["voice"] = v

    agent._edit_saved_config(change)
    _EL_VOICES.update(at=0.0, rows=None)
    agent.log_event("key_cleared" if clear else "key_set", provider="elevenlabs")
    return 200, {"ok": True, "has_key": bool(_el_key())}


# ------------------------------------------------------------------ Telegram voice (ogg/opus)
def to_ogg_opus(path: Path) -> bytes:
    """mp3/wav → ogg/opus с PyAV (идва с faster-whisper, не трябва отделен ffmpeg)."""
    import av
    buf = io.BytesIO()
    with av.open(str(path)) as src, av.open(buf, "w", format="ogg") as dst:
        out = dst.add_stream("libopus", rate=48000)
        out.layout = "mono"
        rs = av.AudioResampler(format="s16", layout="mono", rate=48000)
        for frame in src.decode(audio=0):
            for f in rs.resample(frame):
                for pkt in out.encode(f):
                    dst.mux(pkt)
        for f in rs.resample(None):
            for pkt in out.encode(f):
                dst.mux(pkt)
        for pkt in out.encode(None):
            dst.mux(pkt)
    return buf.getvalue()


def params_from_ui(ui: dict, text: str) -> dict:
    return {"text": text, "engine": ui.get("voice_engine"), "style": ui.get("voice_style"),
            "gemini_voice": ui.get("voice_gemini"), "edge_voice": ui.get("voice_edge"), "rate": ui.get("voice_rate"),
            "gemini_max_chars": ui.get("voice_gemini_max"), "el_voice": ui.get("voice_el_voice"),
            "el_model": ui.get("voice_el_model"), "el_max_chars": ui.get("voice_el_max")}


def ogg_reply(text: str, ui: dict) -> bytes | None:
    params = params_from_ui(ui, text)
    if params.get("engine") == "browser":
        params["engine"] = "edge"
    res = synth(dict(params, fast=True))
    url = res.get("url")
    f = cache_file(url[len("/voice/"):]) if url else None
    return to_ogg_opus(f) if f else None


# ------------------------------------------------------------------ main
def _opt(params: dict, name: str):
    v = params.get(name)
    return DEFAULTS[name] if v in (None, "") else v


def _valid_rate(v: str, unit: str, default: str) -> str:
    return v if re.fullmatch(r"[+-]\d{1,2}" + unit, str(v or "")) else default


def synth(params: dict) -> dict:
    text = clean_text(params.get("text") or "")
    if not _has_speech(text):
        return {"ok": False, "error": "няма текст за четене"}
    engine = _opt(params, "engine")
    gvoice = _opt(params, "gemini_voice")
    if gvoice not in [v for v, _ in GEMINI_VOICES]:
        gvoice = DEFAULTS["gemini_voice"]
    style = _opt(params, "style")
    if style not in STYLES:
        style = "jarvis"
    evoice = _opt(params, "edge_voice")
    if evoice not in [v for v, _ in EDGE_VOICES]:
        evoice = DEFAULTS["edge_voice"]
    rate = _valid_rate(_opt(params, "rate"), "%", DEFAULTS["rate"])
    pitch = _valid_rate(_opt(params, "pitch"), "Hz", DEFAULTS["pitch"])
    try:
        gmax = int(params.get("gemini_max_chars") or DEFAULTS["gemini_max_chars"])
    except Exception:
        gmax = DEFAULTS["gemini_max_chars"]
    notes = []
    if engine == "browser":
        return {"ok": True, "engine": "browser", "text": text}

    if engine in ("auto", "elevenlabs"):
        has = bool(_el_key())
        try:
            elmax = int(params.get("el_max_chars") or DEFAULTS["el_max_chars"])
        except Exception:
            elmax = DEFAULTS["el_max_chars"]
        if not has:
            if engine == "elevenlabs":
                notes.append("няма ElevenLabs ключ — чете Edge")
                engine = "edge"
        elif engine == "auto" and len(text) > elmax:
            notes.append(f"дълъг текст ({len(text)} знака) — чете Edge, за да пестим ElevenLabs кредити")
            engine = "edge"
        else:
            voice = str(_opt(params, "el_voice"))
            if not re.fullmatch(r"[A-Za-z0-9]{10,40}", voice):
                voice = DEFAULTS["el_voice"]
            model = _opt(params, "el_model")
            if model not in [m for m, _ in EL_MODELS]:
                model = DEFAULTS["el_model"]
            key = _hash("eleven", model, voice, text)
            with _lock_for(key):
                hit = _find_cached(key)
                if not hit:
                    try:
                        hit = _store(key, "mp3", el_synth(text, voice, model))
                        cached = False
                    except Exception as e:
                        notes.append("ElevenLabs: " + str(e)[:200])
                        agent.log_event("tts_error", engine="elevenlabs", error=str(e)[:200])
                else:
                    cached = True
            if hit:
                name = dict(el_voices()).get(voice, voice)
                return {"ok": True, "engine": "elevenlabs", "voice": name, "url": "/voice/" + hit.name, "cached": cached}
            engine = "edge"

    if engine == "gemini" or (engine == "auto" and not params.get("fast")):  # разговор/Telegram: без бавния Gemini
        if engine == "auto" and len(text) > gmax:
            notes.append(f"дълъг текст ({len(text)} знака) — чете Edge, за да пазим дневния лимит на Gemini")
        else:
            key = _hash("gemini-v2", gvoice, style, text)
            with _lock_for(key):
                hit = _find_cached(key)
                if hit:
                    return {"ok": True, "engine": "gemini", "voice": gvoice, "url": "/voice/" + hit.name, "cached": True}
                try:
                    data, model = gemini_tts(text, gvoice, style)
                    p = _store(key, "wav", data)
                    return {"ok": True, "engine": "gemini", "model": model, "voice": gvoice,
                            "url": "/voice/" + p.name, "cached": False}
                except Exception as e:
                    notes.append(str(e))
                    if engine == "gemini":
                        return {"ok": True, "engine": "browser", "text": text, "note": "; ".join(notes)}

    if engine in ("auto", "edge"):
        if edge_available():
            key = _hash("edge", evoice, rate, pitch, text)
            with _lock_for(key):
                hit = _find_cached(key)
                if hit:
                    return {"ok": True, "engine": "edge", "voice": evoice, "url": "/voice/" + hit.name,
                            "cached": True, "note": "; ".join(notes)}
                try:
                    data = edge_tts_synth(text, evoice, rate, pitch)
                    p = _store(key, "mp3", data)
                    return {"ok": True, "engine": "edge", "voice": evoice, "url": "/voice/" + p.name,
                            "cached": False, "note": "; ".join(notes)}
                except Exception as e:
                    notes.append("Edge глас: " + str(e)[:200])
                    agent.log_event("tts_error", engine="edge", error=str(e)[:200])
        else:
            notes.append("Edge глас: модулът edge-tts не е инсталиран")
    return {"ok": True, "engine": "browser", "text": text, "note": "; ".join(notes)}


def options() -> dict:
    return {
        "ok": True,
        "engines": [{"id": i, "label": l} for i, l in ENGINES],
        "gemini_voices": [{"id": i, "label": l} for i, l in GEMINI_VOICES],
        "styles": [{"id": k, "label": v[0]} for k, v in STYLES.items()],
        "edge_voices": [{"id": i, "label": l} for i, l in EDGE_VOICES],
        "defaults": DEFAULTS,
        "gemini_key": bool(_gemini_key()),
        "el_key": bool(_el_key()),
        "el_voices": [{"id": i, "label": l} for i, l in el_voices()],
        "el_models": [{"id": i, "label": l} for i, l in EL_MODELS],
        "edge": edge_available(),
        "gemini_models": [{"id": m, "note": agent.model_note("gemini", m)} for m in GEMINI_TTS_MODELS],
    }


def handle(method: str, path: str, body: dict, query: dict):
    if method == "GET" and path == "/agent/voice/options":
        return 200, options()
    if method == "POST" and path == "/agent/voice/tts":
        return 200, synth(body or {})
    if method == "POST" and path == "/agent/voice/key":
        return save_el_key(body or {})
    if method == "POST" and path == "/agent/voice/stt/warm":
        import stt
        stt.warm()
        return 200, {"ok": True}
    if method == "POST" and path == "/agent/voice/stt":
        import stt
        try:
            data = base64.b64decode(str((body or {}).get("audio") or "").split(",")[-1], validate=False)
        except Exception:
            data = b""
        if not data or len(data) > 20_000_000:
            return 400, {"ok": False, "error": "няма аудио или е твърде голямо"}
        return 200, stt.transcribe(data, str(body.get("lang") or "auto"))
    return 404, {"ok": False, "error": "not found"}
