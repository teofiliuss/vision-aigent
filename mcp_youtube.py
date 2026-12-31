# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Малък локален MCP сървър (stdio, JSON-RPC 2.0) за YouTube субтитри.

Инструменти (само четене):
  get_transcript  — текстът (субтитрите) на видео, вкл. автоматични, на български/руски/английски или друг език
  list_transcripts — кои субтитри има видеото
  video_info      — заглавие, канал, продължителност (чрез yt-dlp, без сваляне)

Пуска се от mcp_client.py. Само стандартна библиотека + youtube-transcript-api (и по желание yt-dlp).
"""
from __future__ import annotations

import json
import re
import sys

SERVER_INFO = {"name": "vision-youtube", "version": "1.0.0"}
MAX_CHARS = 60000

TOOLS = [
    {"name": "get_transcript",
     "description": "Връща субтитрите/текста на YouTube видео (вкл. автоматично генерирани, на български, руски, английски или друг език). "
                    "Ползвай го за резюме, превод или въпроси по видео. Само четене.",
     "inputSchema": {"type": "object", "properties": {
         "url": {"type": "string", "description": "Адрес на видеото (youtube.com/watch?v=…, youtu.be/…, shorts) или само ID"},
         "languages": {"type": "array", "items": {"type": "string"},
                       "description": "Предпочитани езици по ред, напр. [\"ru\", \"bg\", \"en\"]. По подразбиране: езикът на видеото, после bg, ru, en"},
         "with_timestamps": {"type": "boolean", "description": "Добавя време [мм:сс] пред всеки ред"}},
         "required": ["url"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "list_transcripts",
     "description": "Показва какви субтитри има YouTube видео (език, ръчни или автоматични). Само четене.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "video_info",
     "description": "Заглавие, канал, продължителност и дата на YouTube видео (без сваляне). Само четене.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
     "annotations": {"readOnlyHint": True}},
]

_ID_RX = re.compile(r"^[A-Za-z0-9_-]{11}$")


def video_id(url: str) -> str:
    u = (url or "").strip()
    if _ID_RX.match(u):
        return u
    m = re.search(r"(?:v=|/shorts/|youtu\.be/|/embed/|/live/|/v/)([A-Za-z0-9_-]{11})", u)
    if m:
        return m.group(1)
    raise ValueError("Не разпознавам адрес на YouTube видео: " + u[:200])


def _api():
    from youtube_transcript_api import YouTubeTranscriptApi
    return YouTubeTranscriptApi()


def _fmt_ts(sec: float) -> str:
    sec = int(sec or 0)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _pick(tlist, languages):
    items = list(tlist)
    if not items:
        raise RuntimeError("Видеото няма субтитри.")
    langs = [str(x).lower() for x in (languages or []) if str(x).strip()]
    if langs:
        for code in langs:  # ръчни преди автоматични за всеки желан език
            for t in items:
                if t.language_code.lower().split("-")[0] == code.split("-")[0] and not t.is_generated:
                    return t
        for code in langs:
            for t in items:
                if t.language_code.lower().split("-")[0] == code.split("-")[0]:
                    return t
    # желаният език липсва: първо английски, после ръчни, накрая каквото има
    for code in (["en"] if langs else []):
        for t in items:
            if t.language_code.lower().split("-")[0] == code:
                return t
    manual = [t for t in items if not t.is_generated]
    if manual:
        return manual[0]
    return items[0]


def get_transcript(args: dict) -> str:
    vid = video_id(str(args.get("url") or ""))
    api = _api()
    tlist = api.list(vid)
    t = _pick(tlist, args.get("languages"))
    fetched = t.fetch()
    stamps = bool(args.get("with_timestamps"))
    lines = []
    for sn in fetched:
        text = (getattr(sn, "text", "") or "").replace("\n", " ").strip()
        if not text:
            continue
        lines.append((f"[{_fmt_ts(getattr(sn, 'start', 0))}] " if stamps else "") + text)
    body = "\n".join(lines) if stamps else " ".join(lines)
    head = (f"Видео: https://www.youtube.com/watch?v={vid}\nСубтитри: {t.language} ({t.language_code}), "
            f"{'автоматични' if t.is_generated else 'ръчни'}; {len(lines)} реда.\n\n")
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS] + "\n… (субтитрите са съкратени)"
    return head + body


def list_transcripts(args: dict) -> str:
    vid = video_id(str(args.get("url") or ""))
    rows = []
    for t in _api().list(vid):
        rows.append(f"- {t.language} ({t.language_code}) — {'автоматични' if t.is_generated else 'ръчни'}"
                    + (", може превод" if getattr(t, "is_translatable", False) else ""))
    return f"Субтитри на https://www.youtube.com/watch?v={vid}:\n" + ("\n".join(rows) or "(няма)")


def video_info(args: dict) -> str:
    vid = video_id(str(args.get("url") or ""))
    try:
        import yt_dlp
    except ImportError:
        return "yt-dlp не е инсталиран."
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
    dur = int(info.get("duration") or 0)
    subs = sorted(set(list((info.get("subtitles") or {}).keys()) + list((info.get("automatic_captions") or {}).keys())))
    return (f"Заглавие: {info.get('title')}\nКанал: {info.get('channel') or info.get('uploader')}\n"
            f"Продължителност: {_fmt_ts(dur)}\nДата: {info.get('upload_date')}\nГледания: {info.get('view_count')}\n"
            f"Език: {info.get('language') or '?'}\nСубтитри (кодове): {', '.join(subs[:40])}")


FUNCS = {"get_transcript": get_transcript, "list_transcripts": list_transcripts, "video_info": video_info}


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        sys.stdin.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        mid = msg.get("id")
        method = msg.get("method")
        if mid is None:
            continue  # известие
        if method == "initialize":
            pv = (msg.get("params") or {}).get("protocolVersion") or "2024-11-05"
            _send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": pv, "capabilities": {"tools": {}},
                                                           "serverInfo": SERVER_INFO}})
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": mid, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            p = msg.get("params") or {}
            fn = FUNCS.get(p.get("name"))
            if not fn:
                _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "няма такъв инструмент"}})
                continue
            try:
                text = fn(p.get("arguments") or {})
                _send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}], "isError": False}})
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:500]}"
                _send({"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": "Грешка: " + err}], "isError": True}})
        else:
            _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "методът не се поддържа"}})


if __name__ == "__main__":
    main()
