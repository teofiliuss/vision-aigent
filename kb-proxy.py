#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Lightweight OpenAI-compatible proxy with correction RAG, chat UI, and history.

Listens on 127.0.0.1:8800. Injects top-K corrections into the system message
(unless the client disables the knowledge base), then forwards to Colibri
(DeepSeek) or Jan. Serves the Bulgarian chat page and stores conversations
under ./chats/. Stdlib only.
"""
from __future__ import annotations
import shutil

import hashlib
import json
import os
import math
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import socket
from pathlib import Path
from urllib.parse import parse_qs, urlparse, unquote

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import kb  # noqa: E402
import pro_license  # noqa: E402  (VISION AIgent Pro лиценз)
import updater  # noqa: E402  (обновления от GitHub Releases)
import agent  # noqa: E402  (VISION AIgent — агент)

CONFIG_PATH = HERE / "config.json"
CHAT_PAGE = HERE / "chat.html"
STATIC_DIR = HERE / "static"
CHATS_DIR = HERE / "chats"
# ── Инкогнито разговори (25.12.2026) ── отделна папка; чист чат без памет и инструкции.
INCOGNITO_DIR = HERE / "chats-incognito"
INCOGNITO_PREFIX = "inc"
INCOGNITO_BACKUP = HERE / "backup" / "incognito-deleted"  # removed incognito chats are moved here, never deleted
SETTINGS_PATH = HERE / "ui-settings.json"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")

DEFAULTS = {
    "colibri_base": "http://127.0.0.1:8000/v1",
    "jan_base": "http://127.0.0.1:1337/v1",
    "jan_api_key": "local",
    "jan_ctx": 16384,
    "default_model": "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf",
    "models": [
        {"id": "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf", "label": "Gemma BgGPT"},
        {"id": "DeepSeek-V2-Lite-Chat", "label": "DeepSeek-V2-Lite"},
        {"id": "DeepSeek-Coder-V2-Lite-Instruct", "label": "DeepSeek-Coder-V2-Lite"},
        {"id": "Jan-v3.5-4B-Q4_K_XL", "label": "Jan-v3.5"},
    ],
    "colibri_model_ids": [],
    "deepseek_model_ids": [],
    "host": "0.0.0.0",
    "port": 8800,
    "top_k": 3,
    "corrections_path": "corrections.jsonl",
    "online_only": False,
}

DEFAULT_PROFILE = (
    ""
)

DEFAULT_UI_SETTINGS = {
    "temperature": 0.6,
    "top_p": 0.95,
    "frequency_penalty": 0,
    "max_tokens": 1024,
    "system_prompt": (
        "Ти си внимателен и полезен асистент. Отговаряй на български, ясно и точно. "
        "Ако не си сигурен, кажи го. Не измисляй факти."
    ),
    "profile": DEFAULT_PROFILE,
    "use_profile": True,
    "use_kb": True,
    "kb_top_k": 3,
    "model": "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf",
    "history_mode": "summary",
    "memory_rag_threshold": 2500,
    "memory_rag_recent": 5,
    "skill_suggest": True,
    "chat_summaries": True,
    "context_mode": "auto",
    "full_context_budget_chars": 40000,
    "voice_stt": "local",
    "voice_stt_lang": "bg",
    "voice_tg_reply": False,
    "voice_el_voice": "UcGGwCMBEQAIYpXt4nTS",
    "voice_el_model": "eleven_flash_v2_5",
    "voice_el_max": 900,
}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    return cfg


def tokenize(text: str) -> list[str]:
    text = text.lower()
    return re.findall(r"[a-zа-яёіїґє0-9]+", text, flags=re.IGNORECASE)



# ── Обратна връзка / Feedback ───────────────────────────────────────────────
FEEDBACK_QUEUE = HERE / "agent" / "feedback-queue.jsonl"
FEEDBACK_LIMITS = {"likes": 4000, "dislikes": 4000, "suggestions": 4000, "email": 200}

def _feedback_clean(body: dict) -> dict:
    if not isinstance(body, dict):
        raise ValueError("invalid feedback")
    try:
        rating = int(body.get("rating"))
    except (TypeError, ValueError):
        raise ValueError("rating must be 1-5")
    if rating < 1 or rating > 5:
        raise ValueError("rating must be 1-5")
    out = {"rating": rating}
    for k, lim in FEEDBACK_LIMITS.items():
        out[k] = str(body.get(k) or "").strip()[:lim]
    if out["email"] and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", out["email"]):
        raise ValueError("invalid email")
    if not (out["likes"] or out["dislikes"] or out["suggestions"]):
        raise ValueError("feedback text required")
    out["lang"] = str(body.get("lang") or "")[:12]
    return out

def _feedback_license_hash() -> str:
    path = HERE / "pro-license.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        key = str(data.get("license_key") or "").strip()
        if not key:
            return ""
        return hashlib.sha256(key.encode("utf-8")).hexdigest()
    except Exception:
        return ""

def _feedback_update_url() -> str:
    try:
        url = str(pro_license.load_config().get("update_url") or "").strip()
        if url.startswith("https://"):
            return url.rstrip("/")
    except Exception:
        pass
    return ""

def _feedback_read_queue() -> list:
    rows = []
    try:
        if FEEDBACK_QUEUE.exists():
            for line in FEEDBACK_QUEUE.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return rows

def _feedback_write_queue(rows: list) -> None:
    FEEDBACK_QUEUE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FEEDBACK_QUEUE.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, FEEDBACK_QUEUE)

def _feedback_post_worker(url: str, entry: dict) -> bool:
    payload = {k: entry.get(k) for k in ("rating", "likes", "dislikes", "suggestions", "email", "lang", "license_key_hash", "created")}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url + "/feedback", data=raw, method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": "VisionAIChat-Feedback/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            return 200 <= int(resp.status) < 300
    except Exception:
        return False

def feedback_flush() -> int:
    url = _feedback_update_url()
    if not url:
        return 0
    rows = _feedback_read_queue()
    if not rows:
        return 0
    left, sent = [], 0
    for row in rows:
        if _feedback_post_worker(url, row):
            sent += 1
        else:
            left.append(row)
    _feedback_write_queue(left)
    return sent

def feedback_submit(body: dict) -> dict:
    entry = _feedback_clean(body)
    entry["created"] = datetime.now().isoformat(timespec="seconds")
    h = _feedback_license_hash()
    if h:
        entry["license_key_hash"] = h
    url = _feedback_update_url()
    if url:
        try:
            feedback_flush()
        except Exception:
            pass
        if _feedback_post_worker(url, entry):
            return {"ok": True, "sent": True, "queued": False}
    rows = _feedback_read_queue()
    rows.append(entry)
    _feedback_write_queue(rows)
    return {"ok": True, "sent": False, "queued": True}

class CorrectionIndex:
    def __init__(self, path: Path):
        self.path = path
        self.docs: list[dict] = []
        self.doc_tokens: list[list[str]] = []
        self.df: dict[str, int] = {}
        self.reload()

    def reload(self) -> None:
        self.docs = []
        self.doc_tokens = []
        self.df = {}
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                msgs = row.get("messages") or []
                q = next((m.get("content", "") for m in msgs if m.get("role") == "user"), "")
                a = next((m.get("content", "") for m in msgs if m.get("role") == "assistant"), "")
                blob = f"{q} {a} {row.get('tag', '')}"
                toks = tokenize(blob)
                self.docs.append({"q": q, "a": a, "tag": row.get("tag", ""), "raw": row})
                self.doc_tokens.append(toks)
                for t in set(toks):
                    self.df[t] = self.df.get(t, 0) + 1

    def search(self, query: str, k: int = 3) -> list[dict]:
        if not self.docs:
            return []
        q_toks = tokenize(query)
        if not q_toks:
            return []
        N = len(self.docs)
        k1, b = 1.5, 0.75
        avgdl = sum(len(t) for t in self.doc_tokens) / max(N, 1)
        scores = []
        for i, toks in enumerate(self.doc_tokens):
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            dl = len(toks) or 1
            score = 0.0
            for t in q_toks:
                if t not in tf:
                    continue
                df = self.df.get(t, 0) or 1
                idf = math.log(1 + (N - df + 0.5) / (df + 0.5))
                denom = tf[t] + k1 * (1 - b + b * dl / avgdl)
                score += idf * (tf[t] * (k1 + 1)) / denom
            overlap = len(set(q_toks) & set(toks))
            score += 0.15 * overlap
            if score > 0:
                scores.append((score, i))
        scores.sort(reverse=True)
        return [self.docs[i] for _, i in scores[:k]]


CFG = load_config()
INDEX = CorrectionIndex(HERE / CFG["corrections_path"])


def online_only() -> bool:
    if CFG.get("online_only"):
        return True
    try:
        return bool(agent.load_config().get("online_only"))
    except Exception:
        return False


def apply_shared_corrections() -> None:
    """Point the knowledge base at the Google Drive shared file when available."""
    global INDEX
    shared = None
    try:
        shared = agent.corrections_shared_path()
    except Exception:
        shared = None
    raw = CFG.get("corrections_path") or "corrections.jsonl"
    path = Path(raw)
    if not path.is_absolute():
        path = HERE / raw
    if shared is not None:
        path = shared
        try:
            kb.set_corrections_path(path)
        except Exception:
            pass
    INDEX.path = path
    try:
        INDEX.reload()
    except Exception:
        pass


def configured_models() -> list[dict]:
    if online_only():
        return []
    models = CFG.get("models") or DEFAULTS["models"]
    out = []
    for m in models:
        if isinstance(m, dict) and m.get("id"):
            out.append({"id": str(m["id"]), "label": str(m.get("label") or m["id"]), "vision": bool(m.get("vision"))})
        elif isinstance(m, str) and m:
            out.append({"id": m, "label": m})
    return out


def default_model_id() -> str:
    mid = CFG.get("default_model") or ""
    if online_only() or agent.is_cloud(mid):
        if agent.is_cloud(mid):
            return mid
        try:
            return default_cloud_model()
        except Exception:
            return "gemini/gemini-3.5-flash-lite"
    if not mid:
        ms = configured_models()
        mid = ms[0]["id"] if ms else "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf"
    return mid


def is_colibri(model: str) -> bool:
    """Only explicit leftover Colibri ids go to :8000. DeepSeek-V2 GGUFs in Jan must not."""
    m = (model or "").lower()
    names = list(CFG.get("colibri_model_ids") or []) + list(CFG.get("deepseek_model_ids") or [])
    for name in names:
        n = (name or "").lower()
        if n and (m == n or m.endswith("/" + n)):
            return True
    return False


def is_deepseek(model: str) -> bool:
    # Backward alias: V4 Colibri only, never Jan DeepSeek-V2-Lite* names.
    return is_colibri(model)


def jan_auth_header() -> str:
    key = (CFG.get("jan_api_key") or "local").strip() or "local"
    return "Bearer " + key


def upstream_base(model: str) -> str:
    return CFG["colibri_base"] if is_colibri(model) else CFG["jan_base"]


def build_system_injection(hits: list[dict]) -> str:
    if not hits:
        return ""
    lines = [
        "Използвай следните проверени корекции от домашната база знания, когато са релевантни. "
        "Приоритизирай ги пред свои предположения:"
    ]
    for i, h in enumerate(hits, 1):
        lines.append(f"{i}. Въпрос: {h['q']}")
        lines.append(f"   Верен отговор: {h['a']}")
    return "\n".join(lines)


def _truthy(val) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return False
    return str(val).strip().lower() not in ("0", "false", "no", "off", "")


def want_kb(body: dict, headers: dict) -> bool:
    if isinstance(body, dict) and "use_kb" in body:
        return _truthy(body.get("use_kb"))
    for key in ("X-Use-KB", "X-Use-Knowledge", "x-use-kb", "x-use-knowledge"):
        if key in headers:
            return _truthy(headers.get(key))
    return True


def requested_top_k(body: dict, headers: dict) -> int:
    raw = None
    if isinstance(body, dict) and body.get("kb_top_k") is not None:
        raw = body.get("kb_top_k")
    else:
        raw = headers.get("X-KB-Top-K") or headers.get("x-kb-top-k")
    try:
        k = int(raw) if raw is not None else int(CFG.get("top_k", 3))
    except (TypeError, ValueError):
        k = int(CFG.get("top_k", 3))
    return max(0, min(k, 20))


def inject_corrections(body: dict, headers: dict | None = None) -> dict:
    headers = headers or {}
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body
    if not want_kb(body, headers):
        return body
    k = requested_top_k(body, headers)
    if k > 0 and body.get("_ctx_full"):
        k = max(k, 8)
    if k <= 0:
        return body
    try:
        INDEX.reload()
    except Exception:
        pass
    user_text = ""
    for m in reversed(messages):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                user_text = c
            elif isinstance(c, list):
                user_text = " ".join(
                    p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text"
                )
            break
    hits = INDEX.search(user_text, k=k)
    injection = build_system_injection(hits)
    if not injection:
        return body
    if body.get("_ctx_full"):  # агентът го добавя при въпроса, за да не чупи кеша на началото
        return dict(body, _kb_block=injection)
    out = dict(body)
    msgs = [dict(m) if isinstance(m, dict) else m for m in messages]
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
        prev = msgs[0].get("content") or ""
        msgs[0] = dict(msgs[0])
        msgs[0]["content"] = (prev + "\n\n" + injection).strip()
    else:
        msgs.insert(0, {"role": "system", "content": injection})
    out["messages"] = msgs
    return out



def profile_text() -> str:
    cfg = load_ui_settings()
    if not _truthy(cfg.get("use_profile", True)):
        return ""
    return str(cfg.get("profile") or "").strip()


def inject_profile(body: dict) -> dict:
    """Prepend the saved identity profile as a system message (all models)."""
    text = profile_text()
    messages = body.get("messages")
    if not text or not isinstance(messages, list):
        return body
    out = dict(body)
    msgs = [dict(m) if isinstance(m, dict) else m for m in messages]
    # Avoid duplicating the same profile if the client already sent it.
    already = False
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
        prev = msgs[0].get("content") or ""
        if isinstance(prev, str) and text in prev:
            already = True
        else:
            msgs[0] = dict(msgs[0])
            msgs[0]["content"] = (text + ("\n\n" + prev if prev else "")).strip()
            already = True
    if not already:
        msgs.insert(0, {"role": "system", "content": text})
    out["messages"] = msgs
    return out



# ── Контекст за локалния модел (Jan / llama.cpp) ────────────────────────────
# Оценка на токени, съкращаване на дълги текстове, резюме на старата история
# (с кеш) и повторен опит при грешка „exceeds the available context size“.
CTX_OVERFLOW_RE = re.compile(
    r"exceeds the available context size\s*\(\s*(\d+)\s*\)|available context size\s*\(\s*(\d+)\s*\)|try increasing it",
    re.I,
)
_SUMMARY_LOCK = threading.Lock()
_SUMMARY_DIR = HERE / "agent" / "history-summaries"
_MAX_MSG_CHARS = 8000
KEEP_RECENT = 4  # последните реплики остават цели (без системните)


def _msg_text(m) -> str:
    if not isinstance(m, dict):
        return str(m or "")
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = []
        for p in c:
            if isinstance(p, dict):
                parts.append(str(p.get("text") or ""))
            else:
                parts.append(str(p or ""))
        return "\n".join(x for x in parts if x)
    return str(c or "")


def estimate_tokens(text: str) -> int:
    """Conservative estimate (Bulgarian is denser than English)."""
    if not text:
        return 0
    return max(1, (len(text) + 1) // 2)


def estimate_messages(msgs: list) -> int:
    n = 0
    for m in msgs or []:
        n += 8 + estimate_tokens(_msg_text(m))
        if isinstance(m, dict) and m.get("images"):
            n += 64 * len(m.get("images") or [])
    return n


def _clip_text(text: str, max_chars: int) -> tuple[str, bool]:
    if text is None:
        return "", False
    if len(text) <= max_chars:
        return text, False
    keep = max(200, max_chars - 80)
    return text[:keep] + "\n… (съкратен дълъг текст)", True


def truncate_large_messages(msgs: list, max_chars: int = _MAX_MSG_CHARS) -> list:
    out = []
    for m in msgs or []:
        if not isinstance(m, dict):
            out.append(m)
            continue
        mm = dict(m)
        c = mm.get("content")
        if isinstance(c, str):
            mm["content"], _ = _clip_text(c, max_chars)
        elif isinstance(c, list):
            parts, budget = [], max_chars
            for p in c:
                if isinstance(p, dict) and isinstance(p.get("text"), str):
                    q = dict(p)
                    q["text"], _ = _clip_text(q["text"], max(200, budget))
                    budget = max(200, budget - len(q["text"]))
                    parts.append(q)
                else:
                    parts.append(p)
            mm["content"] = parts
        out.append(mm)
    return out


def local_ctx_budget(body: dict | None = None) -> tuple[int, int]:
    """Returns (ctx, prompt_budget). Prompt budget leaves room for the reply."""
    ctx = int(CFG.get("jan_ctx") or 16384)
    reserve = 1024
    if body:
        try:
            # Don't let a large UI max_tokens (e.g. 8192) shrink the prompt budget
            # down to ~8k and waste the raised context. Cap the reply reserve.
            reserve = max(256, min(int(body.get("max_tokens") or reserve), 2048, ctx // 4))
        except Exception:
            pass
    return ctx, max(1024, ctx - reserve - 64)


def _history_mode() -> str:
    try:
        mode = str(load_ui_settings().get("history_mode") or "summary").lower()
    except Exception:
        mode = "summary"
    return "full" if mode == "full" else "summary"


def _summary_key(model: str, older: list) -> str:
    raw = (model or "") + "\n" + "\n".join(
        (m.get("role") if isinstance(m, dict) else "") + ":" + _msg_text(m) for m in older
    )
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:40]


def _load_summary(key: str) -> str | None:
    path = _SUMMARY_DIR / f"{key}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        text = (data or {}).get("summary") or ""
        return text.strip() or None
    except Exception:
        return None


def _save_summary(key: str, summary: str, n: int) -> None:
    _SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    path = _SUMMARY_DIR / f"{key}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"summary": summary, "n": n, "updated": _now()}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    # keep a modest cache
    files = sorted(_SUMMARY_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[80:]:
        try:
            old.unlink()
        except Exception:
            pass


def jan_complete_raw(model: str, messages: list, max_tokens: int = 400, timeout: int = 180) -> str:
    """One-shot local completion without packing (used to write the running summary)."""
    body = {"model": model or "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf", "messages": messages,
            "stream": False, "max_tokens": max(64, min(int(max_tokens), 700))}
    body = body_for_jan(body)
    body = apply_antirepeat_sampling(body)
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    resp, err = forward("POST", "/chat/completions", {}, raw, False)
    if err:
        raise RuntimeError(err)
    try:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    finally:
        try:
            resp.close()
        except Exception:
            pass
    if isinstance(data, dict) and data.get("error"):
        msg = data["error"]
        if isinstance(msg, dict):
            msg = msg.get("message") or str(msg)
        raise RuntimeError(str(msg))
    return (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()


def _summarize_older(model: str, older: list, job: dict | None = None) -> str | None:
    if not older:
        return None
    key = _summary_key(model, older)
    cached = _load_summary(key)
    if cached:
        return cached
    # Bound the summarizer's own input so it cannot overflow.
    parts = []
    used = 0
    budget = 5000
    for m in older:
        role = (m.get("role") if isinstance(m, dict) else "user") or "user"
        label = "User" if role == "user" else ("System" if role == "system" else "Vision")
        chunk = f"{label}: {_msg_text(m).strip()}"
        tok = estimate_tokens(chunk)
        if used + tok > budget:
            remain = max(200, (budget - used) * 2)
            chunk = chunk[:remain] + "…"
            parts.append(chunk)
            break
        parts.append(chunk)
        used += tok
    prompt = (
        "Направи кратко работно резюме на по-ранния разговор (на български, до 280 думи). "
        "Запази факти, имена, решения, цитати и отворени задачи. Без встъпление и без нов въпрос.\n\n"
        + "\n\n".join(parts)
    )
    if job is not None:
        job["progress"] = "📜 Правя резюме на старата история…"
        job_notify(job)
    try:
        with _SUMMARY_LOCK:
            cached = _load_summary(key)
            if cached:
                return cached
            text = jan_complete_raw(
                model,
                [
                    {"role": "system", "content": "Ти пишеш само кратко резюме на разговор. Отговаряй на български."},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=400,
            )
    except Exception:
        return None
    finally:
        if job is not None:
            job["progress"] = ""
            job_notify(job)
    text = (text or "").strip()
    if not text or len(text) < 20:
        return None
    _save_summary(key, text, len(older))
    return text


def _plain_trim(msgs: list, budget: int) -> list:
    """Drop oldest non-system messages until the budget fits; never drop the last user turn."""
    msgs = list(msgs or [])
    if estimate_messages(msgs) <= budget:
        return msgs
    last_user = None
    for i in range(len(msgs) - 1, -1, -1):
        if isinstance(msgs[i], dict) and msgs[i].get("role") == "user":
            last_user = i
            break
    # drop from the left, skipping system
    guarded = set()
    if last_user is not None:
        guarded.add(last_user)
    i = 0
    while estimate_messages(msgs) > budget and i < len(msgs):
        if i in guarded or (isinstance(msgs[i], dict) and msgs[i].get("role") == "system"):
            i += 1
            continue
        msgs.pop(i)
        # indices after i shift; rebuild last_user
        if last_user is not None and last_user > i:
            last_user -= 1
            guarded = {last_user}
        elif last_user == i:
            break
    return msgs



def _normalize_chat_roles(msgs: list) -> list:
    """Gemma/BgGPT chat template: at most one leading system, then strict
    user/assistant alternation, last message must be user.

    A second system message (the running summary) or a recent-history slice
    that starts with assistant will otherwise raise:
    "Conversation roles must alternate user/assistant/..."
    """
    msgs = list(msgs or [])
    if not msgs:
        return msgs

    systems, rest = [], []
    i = 0
    while i < len(msgs) and isinstance(msgs[i], dict) and msgs[i].get("role") == "system":
        systems.append(msgs[i])
        i += 1
    rest = msgs[i:]

    def _ok() -> bool:
        if len(systems) > 1:
            return False
        if any(not isinstance(m, dict) or m.get("role") not in ("user", "assistant") for m in rest):
            return False
        if rest and rest[0].get("role") != "user":
            return False
        if rest and rest[-1].get("role") != "user":
            return False
        for a, b in zip(rest, rest[1:]):
            if a.get("role") == b.get("role"):
                return False
        return True

    if _ok():
        return msgs

    merged_sys = None
    sys_parts = []
    for m in systems:
        t = _msg_text(m).strip()
        if t:
            sys_parts.append(t)
    # Fold a leading assistant (typical when KEEP_RECENT starts mid-turn)
    # into the system block so the first non-system role can be user.
    while rest and isinstance(rest[0], dict) and rest[0].get("role") == "assistant":
        t = _msg_text(rest.pop(0)).strip()
        if t:
            sys_parts.append("Предишен отговор:\n" + t)
    if sys_parts:
        merged_sys = {"role": "system", "content": "\n\n".join(sys_parts)}

    norm = []
    for m in rest:
        if not isinstance(m, dict):
            continue
        role = m.get("role") or "user"
        if role == "system":
            t = _msg_text(m).strip()
            if not t:
                continue
            if merged_sys is not None:
                merged_sys = {"role": "system", "content": _msg_text(merged_sys).rstrip() + "\n\n" + t}
            elif norm:
                last = dict(norm[-1])
                last["content"] = _msg_text(last).rstrip() + "\n\n" + t
                norm[-1] = last
            else:
                merged_sys = {"role": "system", "content": t}
            continue
        if role not in ("user", "assistant"):
            role = "user"
        if norm and norm[-1].get("role") == role:
            last = dict(norm[-1])
            last["content"] = _msg_text(last).rstrip() + "\n\n" + _msg_text(m).strip()
            norm[-1] = last
        else:
            mm = dict(m)
            mm["role"] = role
            if not isinstance(mm.get("content"), (str, list)):
                mm["content"] = _msg_text(m)
            norm.append(mm)

    while norm and norm[0].get("role") != "user":
        leftover = norm.pop(0)
        t = _msg_text(leftover).strip()
        if t and merged_sys is not None:
            merged_sys = {"role": "system", "content": _msg_text(merged_sys).rstrip() + "\n\nПредишен отговор:\n" + t}
    if norm and norm[-1].get("role") == "assistant":
        norm.pop()
    return ([merged_sys] if merged_sys else []) + norm


def pack_for_local_ctx(body: dict, job: dict | None = None, force_summary: bool = False) -> tuple[dict, str | None]:
    """Fit messages into the local context. Returns (body, bulgarian_note_or_None)."""
    body = dict(body or {})
    msgs = list(body.get("messages") or [])
    if not msgs:
        return body, None
    msgs = truncate_large_messages(msgs)
    ctx, budget = local_ctx_budget(body)
    if force_summary:
        budget = min(budget, max(2048, ctx - 1024 - 256))
    total = estimate_messages(msgs)
    mode = _history_mode()
    if not force_summary and total <= budget:
        body["messages"] = _normalize_chat_roles(msgs)
        return body, None

    note_summary = "Направих кратко резюме на по-старите съобщения, за да се поберат в контекста."
    note_full_fb = "Цялата история не се побира в контекста — направих резюме на по-старите съобщения."
    note_trim = "Съкратих по-старите съобщения, за да се поберат в контекста."
    note = note_full_fb if (mode == "full" and not force_summary) else note_summary

    systems = [m for m in msgs if isinstance(m, dict) and m.get("role") == "system"]
    rest = [m for m in msgs if not (isinstance(m, dict) and m.get("role") == "system")]
    keep_n = KEEP_RECENT
    if force_summary:
        keep_n = min(KEEP_RECENT, 3)
    recent = rest[-keep_n:] if rest else []
    older = rest[:-keep_n] if len(rest) > keep_n else []
    # Always keep the latest user message in recent
    if recent and not any(isinstance(m, dict) and m.get("role") == "user" for m in recent):
        for i in range(len(older) - 1, -1, -1):
            if isinstance(older[i], dict) and older[i].get("role") == "user":
                recent = [older[i]] + recent
                older = older[:i] + older[i + 1:]
                break

    packed = None
    if older:
        model = (body.get("model") or "") or "BgGPT-Gemma-3-4B-IT-Q4_K_M.gguf"
        summary = _summarize_older(model, older, job=job)
        if summary:
            sum_msg = {
                "role": "system",
                "content": "Резюме на по-ранния разговор (за икономия на контекст):\n" + summary,
            }
            packed = systems + [sum_msg] + recent
            if estimate_messages(packed) > budget:
                packed = _plain_trim(packed, budget)
                if estimate_messages(packed) > budget:
                    packed = None
        if packed is None:
            note = note_trim
            packed = _plain_trim(systems + older + recent, budget)
    else:
        packed = _plain_trim(systems + recent, budget)
        note = note_trim if estimate_messages(msgs) > budget else None

    body["messages"] = _normalize_chat_roles(packed or msgs)
    if estimate_messages(body["messages"]) <= local_ctx_budget(body)[1] and (older or force_summary or total > budget):
        return body, note
    return body, note if estimate_messages(body["messages"]) < total else None


def is_ctx_overflow(msg: str) -> bool:
    return bool(CTX_OVERFLOW_RE.search(str(msg or "")))



# ── Експеримент: бутони за емоции (потребител + модел) ─────────────────────
EMOTION_HINT = (
    "В чата има шест бутона за емоции. Ако отговорът отразява състоянието на потребителя "
    "или твоя подход към него, можеш по желание да добавиш в края точно: "
    "[ЕМОЦИЯ: радост | кратка причина]. Причината описва състоянието на потребителя "
    "или подхода на отговора, никога твои собствени чувства или болка. "
    "Не пиши, че на теб ти е тежко или че съчувстваш като човек. "
    "Възможни ключове: радост, болка, страх, любов, гняв, смелост. "
    "Не си длъжен да го правиш и не споменавай маркера в самия отговор."
)
EMOTION_HINT_MARK = "В чата има шест бутона за емоции."
_EMOTION_LOCK = threading.Lock()
_EMOTION_LOG = HERE / "agent" / "emotions-log.jsonl"
_EMOTION_DEFS = (
    ("joy", "щастие и радост", ("радост", "щастие", "щастлив", "радостен", "joy", "happy", "happiness")),
    ("pain", "болка", ("болка", "боли", "pain", "hurt", "страдане")),
    ("fear", "страх", ("страх", "страхлив", "fear", "scared", "afraid")),
    ("love", "любов", ("любов", "обич", "love")),
    ("anger", "гняв", ("гняв", "яд", "ядосан", "anger", "angry")),
    ("courage", "смелост и увереност", ("смелост", "смел", "увереност", "уверен", "courage", "brave", "confident")),
)
_EMOTION_ALIAS = {}
_EMOTION_LABEL = {}
for _eid, _lab, _als in _EMOTION_DEFS:
    _EMOTION_LABEL[_eid] = _lab
    _EMOTION_ALIAS[_eid] = _eid
    for _a in _als:
        _EMOTION_ALIAS[_a.casefold()] = _eid

EMOTION_TAG_RE = re.compile(
    r"\[\s*(?:ЕМОЦИЯ|EMOTION|EMOTSIYA|EMOCIYA)\s*:\s*([^\]|]{1,60})(?:\s*\|\s*([^\]]{0,240}))?\s*\]",
    re.I,
)
_DANGLING_RE = re.compile(
    r"(?:\s*\[\s*(?:(?:ЕМОЦ|ЕМОЦИ|ЕМОЦИЯ|EMOT|EMOTI|EMOTION|EMOCIY|EMOTSIY)[^\]\[]{0,200})?)+\s*$",
    re.I,
)
_EMOTION_HOLD_RE = re.compile(
    r"\[\s*$|\[\s*(?:Е|E|ЕМ|EM|ЕМО|EMO|ЕМОЦ|EMOT|ЕМОЦИ|EMOTI|ЕМОЦИЯ|EMOTIO|EMOTION|EMOTSIY|EMOTSIYA|EMOCIY)[^\]\[]{0,80}$",
    re.I,
)


def normalize_emotion(name: str) -> str | None:
    s = " ".join(str(name or "").replace("ё", "е").split()).casefold()
    if not s:
        return None
    if s in _EMOTION_ALIAS:
        return _EMOTION_ALIAS[s]
    # first word, or contained alias
    first = s.split()[0]
    if first in _EMOTION_ALIAS:
        return _EMOTION_ALIAS[first]
    for alias, eid in _EMOTION_ALIAS.items():
        if alias and alias in s:
            return eid
    return None


def emotion_label(eid: str) -> str:
    return _EMOTION_LABEL.get(eid) or eid


def _emotion_excerpt(text: str, limit: int = 200) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(t) <= limit:
        return t
    return t[: limit - 1] + "…"


def parse_emotion_tags(raw: str, finalize: bool = False) -> tuple[str, list[dict], str]:
    """Return (visible_text, events, held_suffix). Incomplete trailing tags are held until finalize."""
    s = raw or ""
    hold = ""
    if not finalize:
        m = _EMOTION_HOLD_RE.search(s)
        if m:
            hold = m.group(0)
            s = s[: m.start()]
    events: list[dict] = []

    def _repl(m: re.Match) -> str:
        eid = normalize_emotion(m.group(1) or "")
        if not eid:
            return m.group(0)
        events.append({
            "emotion": eid,
            "label": emotion_label(eid),
            "reason": " ".join((m.group(2) or "").split())[:240],
        })
        return ""

    visible = EMOTION_TAG_RE.sub(_repl, s)
    if finalize:
        visible = _DANGLING_RE.sub("", visible)  # недовършен маркер / самотна „[“ в края
    visible = re.sub(r"[ \t]+\n", "\n", visible)
    visible = re.sub(r"\n{3,}", "\n\n", visible)
    return visible, events, hold


def _emotion_context_from_job(job: dict | None) -> str:
    if not job:
        return ""
    body = job.get("body") or {}
    msgs = body.get("messages") or []
    user = ""
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") == "user":
            user = _msg_text(m) if "_msg_text" in globals() else str(m.get("content") or "")
            break
    return _emotion_excerpt(user)


def log_emotion_press(*, who_kind: str, emotion: str, reason: str = "", chat_id: str = "",
                      model: str | None = None, context: str = "", ts: str | None = None) -> dict:
    eid = normalize_emotion(emotion) or ""
    if not eid:
        raise ValueError("непозната емоция")
    who_kind = "model" if who_kind == "model" else "user"
    if who_kind == "model":
        who = "модел"
        if model:
            who += " · " + str(model)
    else:
        who = "User"
    rec = {
        "ts": ts or _now(),
        "who": who,
        "who_kind": who_kind,
        "model": str(model) if model else None,
        "emotion": eid,
        "label": emotion_label(eid),
        "chat_id": str(chat_id or ""),
        "reason": " ".join(str(reason or "").split())[:240],
        "context": _emotion_excerpt(context),
    }
    _EMOTION_LOG.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(rec, ensure_ascii=False) + "\n"
    with _EMOTION_LOCK:
        with _EMOTION_LOG.open("a", encoding="utf-8") as f:
            f.write(line)
    return rec


def read_emotion_log(limit: int | None = None) -> list[dict]:
    if not _EMOTION_LOG.exists():
        return []
    rows: list[dict] = []
    try:
        with _EMOTION_LOCK:
            raw = _EMOTION_LOG.read_text(encoding="utf-8")
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict):
                rows.append(rec)
    except Exception:
        return []
    if limit is not None and limit >= 0:
        rows = rows[-limit:]
    return rows


def emotion_stats(limit_recent: int = 40) -> dict:
    rows = read_emotion_log()
    counts = {eid: {"user": 0, "model": 0} for eid, _, _ in _EMOTION_DEFS}
    user_total = model_total = 0
    for rec in rows:
        eid = rec.get("emotion")
        if eid not in counts:
            continue
        kind = "model" if rec.get("who_kind") == "model" else "user"
        counts[eid][kind] += 1
        if kind == "model":
            model_total += 1
        else:
            user_total += 1
    catalog = [
        {"id": eid, "label": lab, "user": counts[eid]["user"], "model": counts[eid]["model"]}
        for eid, lab, _ in _EMOTION_DEFS
    ]
    return {
        "ok": True,
        "catalog": catalog,
        "user_total": user_total,
        "model_total": model_total,
        "recent": list(reversed(rows[-limit_recent:])),
        "count": len(rows),
    }


def inject_emotion_hint(body: dict) -> dict:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return body
    out = dict(body)
    msgs = [dict(m) if isinstance(m, dict) else m for m in messages]
    already = False
    if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
        prev = msgs[0].get("content") or ""
        if isinstance(prev, str) and EMOTION_HINT_MARK in prev:
            already = True
        else:
            msgs[0] = dict(msgs[0])
            if isinstance(prev, str):
                msgs[0]["content"] = (prev + "\n\n" + EMOTION_HINT).strip()
            already = True
    if not already:
        msgs.insert(0, {"role": "system", "content": EMOTION_HINT})
    out["messages"] = msgs
    return out


def apply_job_emotions(job: dict, raw: str, finalize: bool = False) -> str:
    """Update job visible content; log any new model emotion tags. Never shrinks an already-shown prefix."""
    visible, events, _hold = parse_emotion_tags(raw, finalize=finalize)
    prev = list(job.get("emotions") or [])
    if len(events) > len(prev):
        model = ""
        try:
            model = str((job.get("body") or {}).get("model") or "")
        except Exception:
            model = ""
        ctx = _emotion_context_from_job(job)
        chat_id = str(job.get("chat_id") or "")
        for ev in events[len(prev):]:
            rec = log_emotion_press(
                who_kind="model",
                emotion=ev["emotion"],
                reason=ev.get("reason") or "",
                chat_id=chat_id,
                model=model,
                context=ctx,
            )
            prev.append(rec)
        job["emotions"] = prev
    job["_emo_raw"] = raw
    # Do not rewrite a shorter visible string over one already shown (shouldn't happen if we only hold a suffix).
    old = job.get("content") or ""
    if visible.startswith(old) or not old or finalize:
        job["content"] = visible
    return job.get("content") or visible


# Optional global system prompt from config.json ("custom_system_prompt")
CUSTOM_SYSTEM_PROMPT = ""


def inject_custom_prompt(body: dict) -> dict:
    """Add the user's persistent instructions for every model (skipped if already present)."""
    try:
        messages = body.get("messages")
        if not isinstance(messages, list):
            return body
        out = dict(body)
        msgs = [dict(m) if isinstance(m, dict) else m for m in messages]
        text = str(CFG.get("custom_system_prompt") or CUSTOM_SYSTEM_PROMPT or "").strip()
        if not text:
            return body
        if any(isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str)
               and text in m.get("content") for m in msgs):
            return out
        # Put it first so it survives later merges of leading system messages.
        if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
            prev = msgs[0].get("content")
            if isinstance(prev, str):
                msgs[0]["content"] = (text + ("\n\n" + prev if prev.strip() else "")).strip()
            else:
                msgs.insert(0, {"role": "system", "content": text})
        else:
            msgs.insert(0, {"role": "system", "content": text})
        out["messages"] = msgs
        return out
    except Exception:
        return body


# Faith/topic guidance appended only for DeepSeek-R1 8B and Qwen3-VL 4B.
FAITHLINE_MODELS = ("DeepSeek-R1-0528-Qwen3-8B-Q4_K_M", "Qwen3-VL-4B-Instruct-Q4_K_M")
FAITHLINE_TEXT = (
    "Важно: споменавай вярата и духовните теми само когато въпросът е за тях. "
    "При технически, практически и общи въпроси отговаряй фактологично и неутрално, "
    "без религиозни метафори и без да измисляш имена и факти. "
    "Използвай само реални, често срещани български думи; ако не си сигурен в дума, избери по-проста."
)


def append_faithline(body: dict) -> dict:
    try:
        if str(body.get("model") or "") not in FAITHLINE_MODELS:
            return body
        messages = body.get("messages")
        if not isinstance(messages, list):
            return body
        msgs = [dict(m) if isinstance(m, dict) else m for m in messages]
        if any(isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), str)
               and FAITHLINE_TEXT in m.get("content") for m in msgs):
            return body
        idx = next((i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "system"
                    and isinstance(m.get("content"), str)), None)
        if idx is None:
            msgs.insert(0, {"role": "system", "content": FAITHLINE_TEXT})
        else:
            msgs[idx]["content"] = msgs[idx]["content"].rstrip() + "\n\n" + FAITHLINE_TEXT
        out = dict(body)
        out["messages"] = msgs
        return out
    except Exception:
        return body

def prepare_upstream_body(body: dict, headers: dict | None = None) -> dict:
    """Apply profile, then KB corrections. Call before the Jan Cyrillic workaround."""
    out = inject_profile(dict(body or {}))
    out = agent.inject_user_name(out)
    out = inject_custom_prompt(out)
    out = append_faithline(out)
    out = inject_corrections(out, headers)
    out = inject_emotion_hint(out)
    out = agent.inject_personality_core(out)
    try:
        _bh_p = _pro_behavior()
        if _bh_p is not None and not (body.get("incognito") or is_incognito_id(body.get("chat_id"))):
            out = _bh_p.inject(out)
    except Exception:
        pass
    return out


CUSTOM_BODY_KEYS = ("use_kb", "kb_top_k", "kb", "chat_id", "job_id", "lang", "agent_tools", "voice_chat",
                    "_ctx_full", "_kb_block")




# Jan 0.8.8 Local API closes the connection when the JSON body contains
# Cyrillic (it never logs "Extracted model_id"). The engine can still
# *generate* Bulgarian. Transliterate only the copy forwarded upstream.
_BG_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n",
    "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f",
    "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sht", "ъ": "a", "ь": "y",
    "ю": "yu", "я": "ya",
    "А": "A", "Б": "B", "В": "V", "Г": "G", "Д": "D", "Е": "E", "Ж": "Zh",
    "З": "Z", "И": "I", "Й": "Y", "К": "K", "Л": "L", "М": "M", "Н": "N",
    "О": "O", "П": "P", "Р": "R", "С": "S", "Т": "T", "У": "U", "Ф": "F",
    "Х": "H", "Ц": "Ts", "Ч": "Ch", "Ш": "Sh", "Щ": "Sht", "Ъ": "A", "Ь": "Y",
    "Ю": "Yu", "Я": "Ya",
}

def _has_cyrillic(s: str) -> bool:
    return any("\u0400" <= ch <= "\u04FF" for ch in s)


def transliterate_bg(s: str) -> str:
    return "".join(_BG_MAP.get(ch, ch) for ch in s)


def _enrich_emotion_aliases() -> None:
    """Accept Latin forms (EMOTsIYa, radost...) that Jan's Cyrillic workaround produces."""
    extra_map = {}
    for alias, eid in list(_EMOTION_ALIAS.items()):
        try:
            tr = transliterate_bg(alias).casefold()
        except Exception:
            continue
        if tr and tr not in _EMOTION_ALIAS:
            extra_map[tr] = eid
    _EMOTION_ALIAS.update(extra_map)

_enrich_emotion_aliases()


def _jan_translit_needed() -> bool:
    """The Cyrillic->Latin workaround is only for Jan's own Local API (1337).
    The standalone llama.cpp router (1338) handles Cyrillic fine; transliterating
    made the local models answer in Latin script (shlyokavitsa)."""
    base = str(CFG.get("jan_base") or "")
    return ":1337" in base

def body_for_jan(body: dict) -> dict:
    """Copy of the chat body safe to send to Jan's Local API server."""
    out = dict(body)
    if not _jan_translit_needed():
        return out
    msgs_in = body.get("messages")
    if not isinstance(msgs_in, list):
        return out
    msgs = []
    changed = False
    for m in msgs_in:
        if not isinstance(m, dict):
            msgs.append(m)
            continue
        mm = dict(m)
        c = mm.get("content")
        if isinstance(c, str) and _has_cyrillic(c):
            mm["content"] = transliterate_bg(c)
            changed = True
        elif isinstance(c, list):
            parts = []
            for part in c:
                if isinstance(part, dict) and isinstance(part.get("text"), str) and _has_cyrillic(part["text"]):
                    q = dict(part)
                    q["text"] = transliterate_bg(part["text"])
                    parts.append(q)
                    changed = True
                else:
                    parts.append(part)
            mm["content"] = parts
        msgs.append(mm)
    if changed:
        note = (
            "Important: the user wrote in Bulgarian. Their message was "
            "transliterated to Latin letters only because of a local API "
            "limitation. Answer in Bulgarian Cyrillic."
        )
        if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
            msgs[0] = dict(msgs[0])
            prev = msgs[0].get("content") or ""
            if isinstance(prev, str):
                msgs[0]["content"] = (prev + "\n\n" + note).strip()
        else:
            msgs.insert(0, {"role": "system", "content": note})
    out["messages"] = msgs
    return out

# Anti-repeat/anti-garble sampling (2026-12-14). The chat UI always sends temperature/top_p,
# which would override the per-model defaults in router.preset.ini, so set them here per model.
# Clients cannot opt out of these values for these two models. Other models are untouched.
ANTIREPEAT_SAMPLING = {
    "DeepSeek-R1-0528-Qwen3-8B-Q4_K_M": {"temperature": 0.5, "top_p": 0.9, "top_k": 20, "min_p": 0.1,
                                        "repeat_penalty": 1.05, "presence_penalty": 0.5,
                                        "dry_multiplier": 0.5, "dry_base": 1.75, "dry_allowed_length": 3},
    "Qwen3-VL-4B-Instruct-Q4_K_M": {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.05,
                                   "repeat_penalty": 1.05, "presence_penalty": 0.5},
}


def apply_antirepeat_sampling(body: dict) -> dict:
    try:
        s = ANTIREPEAT_SAMPLING.get(str(body.get("model") or ""))
        if s:
            body = dict(body)
            body.update(s)
    except Exception:
        pass
    return body


def strip_custom_fields(body: dict) -> dict:
    out = dict(body)
    for k in CUSTOM_BODY_KEYS:
        out.pop(k, None)
    if model_sees_images(out.get("model")) and isinstance(out.get("messages"), list):
        out["messages"] = agent.attach_images(out["messages"], 2)
        return out
    return strip_images(out)


def model_sees_images(model) -> bool:
    """Локален модел с mmproj (отбелязан с "vision": true в config.json)."""
    return any(isinstance(m, dict) and m.get("id") == model and m.get("vision") for m in CFG.get("models") or [])


def strip_images(body: dict) -> dict:
    """Local Jan models cannot see images: drop them and leave a short note in the text."""
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not any(isinstance(m, dict) and "images" in m for m in msgs):
        return body
    out = dict(body)
    new = []
    for m in msgs:
        if isinstance(m, dict) and "images" in m:
            mm = {k: v for k, v in m.items() if k != "images"}
            n = len(m.get("images") or [])
            if n and isinstance(mm.get("content"), str):
                mm["content"] = (mm["content"] + f"\n[прикачено изображение ×{n} — локалният модел не вижда изображения]").strip()
            new.append(mm)
        else:
            new.append(m)
    out["messages"] = new
    return out


def port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _probe_openai_models(base: str, auth: str) -> tuple[str, str]:
    """Return (state, message_suffix). state is up/loading/down."""
    parsed = urlparse(base if "://" in base else "http://" + base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (1337 if "1337" in base else 8000)
    if not port_open(host, port):
        return "down", ""
    url = base.rstrip("/") + "/models"
    req = urllib.request.Request(url, headers={"Authorization": auth, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=1.8) as resp:
            code = getattr(resp, "status", 200)
            if 200 <= int(code) < 300:
                return "up", ""
            if int(code) in (502, 503):
                return "loading", ""
            return "down", f" отговори с грешка {code}."
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return "down", f" отхвърли ключа (HTTP {e.code}). Проверете jan_api_key в config.json."
        if e.code in (502, 503):
            return "loading", ""
        return "down", f" отговори с грешка {e.code}."
    except Exception:
        return "loading", ""


def jan_status() -> dict:
    if online_only():
        return {
            "engine": "cloud",
            "jan": "skipped",
            "jan_ready": False,
            "deepseek": "skipped",
            "deepseek_ready": False,
            "online_only": True,
            "message": "Този компютър ползва само онлайн модели (Gemini, Grok).",
        }
    base = (CFG.get("jan_base") or "http://127.0.0.1:1337/v1").rstrip("/")
    state, extra = _probe_openai_models(base, jan_auth_header())
    ready = state == "up"
    if state == "up":
        msg = "Локалният сървър на Jan е готов. Изберете модел и пишете."
    elif state == "loading":
        msg = (
            "Jan още се подготвя (локален API на порт 1337). "
            "Страницата ще се обнови сама, когато е готов."
        )
    else:
        msg = (
            "Jan не е стартиран или локалният API сървър не слуша на 127.0.0.1:1337. "
            "Отворете прекия път „VISION AIgent“ и изчакайте — страницата се обновява сама."
        )
        if extra:
            msg = "Jan" + extra
    return {
        "engine": "jan",
        "jan": state,
        "jan_ready": ready,
        "deepseek": state,  # UI alias
        "deepseek_ready": ready,
        "message": msg,
    }


def colibri_status() -> dict:
    return jan_status()


def status_payload() -> dict:
    try:
        INDEX.reload()
    except Exception:
        pass
    info = jan_status()
    info.update(
        {
            "ok": True,
            "proxy": True,
            "corrections": len(INDEX.docs),
            "model": default_model_id(),
            "models": configured_models(),
            "chat": "http://127.0.0.1:8800/",
            "online_only": online_only(),
        }
    )
    try:
        info["shared_active"] = agent.shared_active()
        info["shared_dir"] = str(agent.resolve_shared_dir() or "")
        info["pc_name"] = agent.pc_name()
    except Exception:
        pass
    with JOB_LOCK:
        active = [job_public(j) for j in JOBS.values() if j.get("status") in ("queued", "running")]
    info["jobs"] = active
    try:
        info["approvals"] = len(agent.approvals_public())
        info["unread"] = agent.unread_count()
        info["cloud"] = agent.cloud_models()
        info["local_llm"] = agent.local_status()
    except Exception:
        pass
    if active:
        cur = active[0]
        info["job"] = cur
        if cur.get("status") == "running":
            info["message"] = "Моделът пише отговор. Можете да затворите страницата — отговорът ще се запази."
    return info


def forward(method: str, path: str, headers: dict, raw: bytes, stream: bool):
    model = ""
    if raw:
        try:
            model = json.loads(raw.decode("utf-8")).get("model") or ""
        except Exception:
            pass
    base = upstream_base(model)
    url = base.rstrip("/") + path
    req_headers = {
        "Content-Type": headers.get("Content-Type", "application/json"),
        "Accept": headers.get("Accept", "*/*"),
    }
    auth = headers.get("Authorization")
    if auth:
        req_headers["Authorization"] = auth
    else:
        req_headers["Authorization"] = jan_auth_header()
    req = urllib.request.Request(url, data=raw if method != "GET" else None, headers=req_headers, method=method)
    try:
        resp = urllib.request.urlopen(req, timeout=1800)
        return resp, None
    except urllib.error.HTTPError as e:
        return e, None
    except Exception as e:
        return None, str(e)


def _json_body(raw: bytes) -> dict:
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ensure_chats_dir() -> None:
    CHATS_DIR.mkdir(parents=True, exist_ok=True)


def is_incognito_id(chat_id) -> bool:
    return str(chat_id or "").startswith(INCOGNITO_PREFIX)


def _chat_path(chat_id: str) -> Path:
    if not SAFE_ID.match(chat_id or ""):
        raise ValueError("невалиден идентификатор на разговор")
    if is_incognito_id(chat_id):
        INCOGNITO_DIR.mkdir(parents=True, exist_ok=True)
        return INCOGNITO_DIR / f"{chat_id}.json"
    return CHATS_DIR / f"{chat_id}.json"


def _title_from_messages(messages: list, fallback: str = "Нов разговор") -> str:
    for m in messages or []:
        if isinstance(m, dict) and m.get("role") == "user":
            text = " ".join(str(m.get("content") or "").split())
            if text:
                return text[:80] + ("…" if len(text) > 80 else "")
    return fallback


def _summarize_chat(data: dict) -> dict:
    return {
        "id": data.get("id"),
        "title": data.get("title") or "Нов разговор",
        "created": data.get("created") or "",
        "updated": data.get("updated") or "",
        "messages_count": len(data.get("messages") or []),
        "project": data.get("project") or None,
        "summary": str(data.get("summary") or "")[:600],
    }


def list_chats() -> list[dict]:
    _ensure_chats_dir()
    rows = []
    for p in CHATS_DIR.glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not data.get("id"):
                data["id"] = p.stem
            rows.append(_summarize_chat(data))
        except Exception:
            continue
    rows.sort(key=lambda r: r.get("updated") or r.get("created") or "", reverse=True)
    return rows


# ── Проекти (папки с разговори) ─────────────────────────────────────────────
# Пазят се до разговорите: chats/_meta/projects.json. Разговорът помни своя
# проект в полето "project". Изтриване на проект НЕ трие разговорите.
PROJECTS_PATH = CHATS_DIR / "_meta" / "projects.json"
PROJECTS_LOCK = threading.Lock()


def load_projects() -> list[dict]:
    try:
        data = json.loads(PROJECTS_PATH.read_text(encoding="utf-8"))
        rows = data.get("projects") if isinstance(data, dict) else data
        return [p for p in (rows or []) if isinstance(p, dict) and p.get("id")]
    except Exception:
        return []


def _save_projects(rows: list[dict]) -> None:
    PROJECTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PROJECTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"projects": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, PROJECTS_PATH)


def _clean_name(v) -> str:
    return " ".join(str(v or "").split())[:60]


def project_upsert(body: dict, pid: str | None = None) -> dict:
    with PROJECTS_LOCK:
        rows = load_projects()
        if pid:
            for p in rows:
                if p["id"] == pid:
                    if "name" in body and _clean_name(body.get("name")):
                        p["name"] = _clean_name(body.get("name"))
                    if "note" in body:
                        p["note"] = str(body.get("note") or "")[:2000]
                    if "collapsed" in body:
                        p["collapsed"] = bool(body.get("collapsed"))
                    p["updated"] = _now()
                    _save_projects(rows)
                    return p
            raise FileNotFoundError("проектът не е намерен")
        name = _clean_name(body.get("name"))
        if not name:
            raise ValueError("нужно е име на проекта")
        p = {"id": "p" + uuid.uuid4().hex[:12], "name": name, "note": str(body.get("note") or "")[:2000],
             "created": _now(), "updated": _now()}
        rows.append(p)
        _save_projects(rows)
        return p


def project_delete(pid: str) -> int:
    with PROJECTS_LOCK:
        rows = load_projects()
        left = [p for p in rows if p["id"] != pid]
        if len(left) == len(rows):
            raise FileNotFoundError("проектът не е намерен")
        moved = 0
        with CHAT_IO_LOCK:
            for path in CHATS_DIR.glob("*.json"):
                try:
                    d = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if d.get("project") == pid:
                    d.pop("project", None)
                    path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    moved += 1
        _save_projects(left)
        return moved


def chat_set_project(chat_id: str, pid: str | None) -> dict:
    if pid and not any(p["id"] == pid for p in load_projects()):
        raise FileNotFoundError("проектът не е намерен")
    with CHAT_IO_LOCK:
        path = _chat_path(chat_id)
        if not path.exists():
            raise FileNotFoundError("разговорът не е намерен")
        d = json.loads(path.read_text(encoding="utf-8"))
        if pid:
            d["project"] = pid
        else:
            d.pop("project", None)
        path.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return _summarize_chat(d)


def load_chat(chat_id: str) -> dict:
    path = _chat_path(chat_id)
    if not path.exists():
        raise FileNotFoundError("разговорът не е намерен")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["id"] = data.get("id") or chat_id
    return data



def _merge_message_timestamps(old_msgs: list, new_msgs: list) -> list:
    """Keep existing per-message times. Stamp only newly added user messages.

    Assistant times are set when a job finishes, not when the chat is saved,
    so a reload cannot rewrite every answer with the same clock.
    """
    out = []
    old_msgs = old_msgs or []
    for i, m in enumerate(new_msgs or []):
        if not isinstance(m, dict):
            out.append(m)
            continue
        msg = dict(m)
        old = old_msgs[i] if i < len(old_msgs) and isinstance(old_msgs[i], dict) else {}
        if not msg.get("ts") and old.get("ts"):
            msg["ts"] = old["ts"]
        if old and old.get("role") == msg.get("role"):
            for key in ("trace", "model", "skill_proposal"):
                if key not in msg and old.get(key):
                    msg[key] = old[key]
        if msg.get("role") == "user" and not msg.get("ts"):
            is_new = i >= len(old_msgs) or (
                old.get("role") != "user" or (old.get("content") or "") != (msg.get("content") or "")
            )
            if is_new:
                msg["ts"] = _now()
        out.append(msg)
    return out


def save_chat(data: dict, chat_id: str | None = None) -> dict:
    _ensure_chats_dir()
    cid = chat_id or data.get("id") or ("c" + uuid.uuid4().hex[:16])
    if not SAFE_ID.match(cid):
        raise ValueError("невалиден идентификатор на разговор")
    existing = None
    path = _chat_path(cid)
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            existing = None
    messages = data.get("messages")
    if messages is None:
        messages = (existing or {}).get("messages") or []
    messages = _merge_message_timestamps((existing or {}).get("messages") or [], messages)
    title = (data.get("title") or "").strip()
    if not title:
        title = (existing or {}).get("title") or _title_from_messages(messages)
    now = _now()
    out = {
        "id": cid,
        "title": title,
        "created": (existing or {}).get("created") or data.get("created") or now,
        "updated": now,
        "messages": messages,
    }
    proj = data.get("project") if "project" in data else (existing or {}).get("project")
    if proj and isinstance(proj, str) and SAFE_ID.match(proj):
        out["project"] = proj
    # резюмето на разговора се пази при всяко записване (браузърът не го праща)
    for _k in getattr(agent, "SUMMARY_FIELDS", ()):
        if existing and _k in existing:
            out[_k] = existing[_k]
    if is_incognito_id(cid):
        out["incognito"] = True
        out.pop("project", None)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def delete_chat(chat_id: str) -> bool:
    path = _chat_path(chat_id)
    if not path.exists():
        return False
    if is_incognito_id(chat_id):
        # инкогнито разговор никога не се трие — мести се в резервната папка
        return move_incognito_to_backup(path)
    path.unlink()
    return True


def move_incognito_to_backup(path: Path) -> bool:
    INCOGNITO_BACKUP.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = INCOGNITO_BACKUP / f"{path.stem}.{stamp}.json"
    n = 1
    while dest.exists():
        dest = INCOGNITO_BACKUP / f"{path.stem}.{stamp}-{n}.json"
        n += 1
    shutil.move(str(path), str(dest))
    return True


def list_incognito_chats() -> list[dict]:
    INCOGNITO_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    for p in INCOGNITO_DIR.glob("inc*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if not data.get("id"):
                data["id"] = p.stem
            row = _summarize_chat(data)
            row["incognito"] = True
            row.pop("summary", None)
            rows.append(row)
        except Exception:
            continue
    rows.sort(key=lambda r: r.get("updated") or r.get("created") or "", reverse=True)
    return rows


# ── Инкогнито: към модела отиват САМО съобщенията на този разговор ──
INCOGNITO_LABEL = {"bg": "🕶 Инкогнито · без памет и инструкции",
                   "en": "🕶 Incognito · no memory, no instructions",
                   "ru": "🕶 Инкогнито · без памяти и инструкций"}


def incognito_messages(messages) -> list:
    """Само user/assistant съобщенията на разговора. Системни съобщения, инструменти и др. отпадат."""
    out = []
    for m in messages or []:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            continue
        if m.get("pending") or m.get("error") or m.get("interrupted"):
            continue
        c = m.get("content")
        mm = {"role": m["role"], "content": c if isinstance(c, (str, list)) else str(c or "")}
        if m["role"] == "user" and isinstance(m.get("images"), list) and m.get("images"):
            mm["images"] = list(m["images"])
        if mm["role"] == "assistant" and not str(mm["content"] or "").strip():
            continue
        out.append(mm)
    while out and out[-1]["role"] == "assistant" and not out[-1].get("content"):
        out.pop()
    return out


def _incognito_debug_dump(model: str, payload: dict, chat_id: str) -> None:
    """Само ако съществува файлът chats-incognito/_debug.on — записва какво точно е пратено към модела."""
    try:
        if not (INCOGNITO_DIR / "_debug.on").exists():
            return
        msgs = payload.get("messages") or []
        rec = {"ts": _now(), "chat_id": chat_id, "model": model,
               "keys": sorted(k for k in payload.keys()),
               "roles": [m.get("role") for m in msgs if isinstance(m, dict)],
               "system_msgs": sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "system"),
               "has_tools": "tools" in payload,
               "messages": msgs}
        with (INCOGNITO_DIR / "_debug-payload.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def run_incognito_job(job: dict) -> None:
    """Инкогнито отговор: без системен промпт, памет, умения, резюмета, RAG, инструменти."""
    job["status"] = "running"
    job["started"] = _now()
    job["updated"] = _now()
    t0 = time.perf_counter()
    job["_t0"] = t0
    job_notify(job)
    persist_job_to_chat(job)
    src = dict(job.get("body") or {})
    model = str(src.get("model") or "")
    lang = str(src.get("lang") or "bg").lower()
    if lang not in INCOGNITO_LABEL:
        lang = "bg"
    msgs = incognito_messages(src.get("messages"))
    cloud = agent.is_cloud(model)
    agent.log_event("incognito", model=model, chat_id=job.get("chat_id"), messages=len(msgs), cloud=cloud)
    usage_tokens = 0
    ttft = None
    resp = None
    thought: list = []
    try:
        if job.get("cancel"):
            raise KeyboardInterrupt()
        if cloud:
            if agent.has_images(msgs):
                msgs = agent.attach_images(msgs)
            payload = {"model": model, "messages": msgs}
            _incognito_debug_dump(model, payload, job.get("chat_id"))
            sink = agent.StreamSink(job) if HOOKS_STREAM_OK() else None
            try:
                msg, usage, used_model = agent.call_cloud(model, msgs, None, src.get("temperature"),
                                                          src.get("max_tokens"), sink=sink)
            except agent.StreamCancelled:
                msg, usage, used_model = {"content": (sink._visible() if sink else "")}, {}, None
            content = msg.get("content") or ""
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            job["content"] = content
            usage_tokens = int((usage or {}).get("completion_tokens") or 0)
            job["_used_model"] = used_model
        else:
            body = {"model": model, "messages": msgs, "stream": True}
            for k in ("temperature", "top_p", "frequency_penalty", "max_tokens"):
                if src.get(k) is not None:
                    body[k] = src[k]
            if any("images" in m for m in msgs):
                tmp = strip_custom_fields({"model": model, "messages": msgs})
                body["messages"] = tmp.get("messages") or msgs
            body = body_for_jan(body)
            body = apply_antirepeat_sampling(body)
            for cm in CFG.get("models") or []:
                if isinstance(cm, dict) and cm.get("id") == model and isinstance(cm.get("extra"), dict):
                    body.update(cm["extra"])
            body.pop("tools", None)
            _incognito_debug_dump(model, body, job.get("chat_id"))
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            job["progress"] = "⏳ Локалният модел се зарежда и чете въпроса…"
            job_notify(job)
            resp, err = forward("POST", "/chat/completions", {}, raw, True)
            if err:
                raise RuntimeError(err)
            job["upstream"] = resp
            code = int(getattr(resp, "status", None) or getattr(resp, "code", 500))
            if code >= 400:
                try:
                    err_body = resp.read().decode("utf-8", "replace")
                except Exception:
                    err_body = ""
                raise RuntimeError(err_body[:400] or f"грешка {code}")
            buf = b""
            acc = ""
            last_save = 0.0
            while True:
                if job.get("cancel"):
                    break
                try:
                    chunk = resp.read1(65536)
                except Exception:
                    if job.get("cancel"):
                        break
                    raise
                if not chunk:
                    if buf.strip():
                        buf, acc, usage_tokens, _ = _parse_sse_chunk(buf + b"\n", acc, usage_tokens, thought)
                    break
                buf += chunk
                buf, acc, usage_tokens, done = _parse_sse_chunk(buf, acc, usage_tokens, thought)
                visible = re.sub(r"(?s)^\s*<think>.*?</think>", "", acc).lstrip() if "</think>" in acc else (
                    "" if acc.lstrip().startswith("<think>") else acc)
                if visible != (job.get("content") or ""):
                    job["content"] = visible
                    if visible:
                        job["progress"] = ""
                        if ttft is None:
                            ttft = time.perf_counter() - t0
                    job["updated"] = _now()
                    job_notify(job)
                    if time.time() - last_save >= 0.5:
                        persist_job_to_chat(job)
                        last_save = time.time()
                elif thought and not job.get("content"):
                    job["progress"] = "🧠 Мисли…"
                    job_notify(job)
                if done:
                    break
            job["_acc"] = acc
        if job.get("cancel"):
            job["status"] = "cancelled"
            job["stats"] = "Спряно от вас"
            if not (job.get("content") or "").strip():
                job["content"] = "(спряно)"
        else:
            elapsed = time.perf_counter() - t0
            job["status"] = "done"
            if not (job.get("content") or "").strip():
                job["content"] = "(празен отговор)"
            job["tokens"] = usage_tokens
            stats = _stats_line(job.get("content") or "", elapsed, ttft, usage_tokens)
            if cloud:
                stats = agent.model_label(model) + "  ·  " + stats
            job["stats"] = stats + "  ·  " + INCOGNITO_LABEL[lang]
    except KeyboardInterrupt:
        job["status"] = "cancelled"
        job["stats"] = "Спряно от вас"
        if not (job.get("content") or "").strip():
            job["content"] = "(спряно)"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
        if not (job.get("content") or "").strip():
            job["content"] = str(e)
        agent.log_event("incognito_error", model=model, error=str(e)[:200])
    finally:
        job["progress"] = ""
        job["updated"] = _now()
        job["upstream"] = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        persist_job_to_chat(job, final=True)
        job_notify(job)


def HOOKS_STREAM_OK() -> bool:
    return bool(getattr(agent, "HOOKS", {}).get("job_stream"))


def load_ui_settings() -> dict:
    cfg = dict(DEFAULT_UI_SETTINGS)
    cfg["user_name"] = agent.configured_user_name()
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update(saved)
        except Exception:
            pass
    cfg["user_name"] = agent.clean_user_name(cfg.get("user_name", ""))
    return cfg


def save_ui_settings(body: dict) -> dict:
    cfg = load_ui_settings()
    previous_model = cfg.get("model")
    if "temperature" in body:
        cfg["temperature"] = float(body["temperature"])
    if "top_p" in body:
        cfg["top_p"] = float(body["top_p"])
    if "frequency_penalty" in body:
        cfg["frequency_penalty"] = float(body["frequency_penalty"])
    if "max_tokens" in body:
        cfg["max_tokens"] = max(16, min(int(body["max_tokens"]), 8192))
    if "system_prompt" in body:
        cfg["system_prompt"] = str(body["system_prompt"] or "")
    if "use_kb" in body:
        cfg["use_kb"] = _truthy(body["use_kb"])
    if "kb_top_k" in body:
        cfg["kb_top_k"] = max(0, min(int(body["kb_top_k"]), 20))
    if "memory_rag_threshold" in body:
        try:
            cfg["memory_rag_threshold"] = max(0, min(int(body["memory_rag_threshold"]), 1000000))
        except (TypeError, ValueError):
            pass
    if "memory_rag_recent" in body:
        try:
            cfg["memory_rag_recent"] = max(0, min(int(body["memory_rag_recent"]), 50))
        except (TypeError, ValueError):
            pass
    if "skill_suggest" in body:
        cfg["skill_suggest"] = _truthy(body["skill_suggest"])
    if "chat_summaries" in body:
        cfg["chat_summaries"] = _truthy(body["chat_summaries"])
    if "context_mode" in body:
        _m = str(body.get("context_mode") or "").lower()
        cfg["context_mode"] = _m if _m in ("auto", "full", "rag") else "auto"
    if "full_context_budget_chars" in body:
        try:
            cfg["full_context_budget_chars"] = max(8000, min(int(body["full_context_budget_chars"]), 150000))
        except (TypeError, ValueError):
            pass
    if "user_name" in body:
        cfg["user_name"] = agent.clean_user_name(body["user_name"])
    if "profile" in body:
        cfg["profile"] = str(body["profile"] or "")
    if "use_profile" in body:
        cfg["use_profile"] = _truthy(body["use_profile"])
    if "model" in body and body["model"]:
        cfg["model"] = str(body["model"])
    if "ui_lang" in body:
        _raw = str(body["ui_lang"] or "").strip()
        _langs = {"bg","en","ru","de","fr","es","it","pt","pt-BR","nl","pl","cs","sk","sl","hr","hu","ro","el","da","sv","fi","et","lv","lt","ga","mt","uk","sr","mk","sq","no","is","tr","he","ar","fa","ur","zh","hi","bn","ja","ko","id","vi"}
        _hit = next((c for c in _langs if c.lower() == _raw.lower()), None)
        if _raw.lower() in ("nb", "nn"):
            _hit = "no"
        cfg["ui_lang"] = _hit or "bg"
    if "agent_tools" in body:
        cfg["agent_tools"] = _truthy(body["agent_tools"])
    if "history_mode" in body:
        cfg["history_mode"] = "full" if str(body.get("history_mode") or "").lower() == "full" else "summary"
    if "vision_face" in body:
        _vf = body["vision_face"]
        cfg["vision_face"] = _vf if isinstance(_vf, bool) else str(_vf).strip().lower() not in ("false", "0", "off", "no", "")
    if "vision_face_opacity" in body:
        try:
            cfg["vision_face_opacity"] = max(25, min(80, int(float(body["vision_face_opacity"]))))
        except (TypeError, ValueError, OverflowError):
            pass
    for k, v in (body or {}).items():
        if str(k).startswith("voice_"):
            cfg[k] = v
    SETTINGS_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if cfg.get("model") and cfg.get("model") != previous_model:
        agent.local_select(cfg["model"])  # зарежда/освобождава локалния модел на заден план
    return cfg



CHAT_IO_LOCK = threading.RLock()
JOB_LOCK = threading.Condition()
JOBS: dict[str, dict] = {}
JOB_QUEUE: deque = deque()
WORKER_STARTED = False


def _chat_io_save(data: dict, chat_id: str | None = None) -> dict:
    return save_chat(data, chat_id)


def job_public(job: dict, queue_position: int | None = None) -> dict:
    pos = queue_position
    if pos is None and job.get("status") == "queued":
        with JOB_LOCK:
            ids = [j["id"] for j in JOB_QUEUE]
        try:
            pos = ids.index(job["id"]) + 1
        except ValueError:
            pos = None
    return {
        "id": job.get("id"),
        "chat_id": job.get("chat_id"),
        "status": job.get("status"),
        "content": job.get("content") or "",
        "stats": job.get("stats"),
        "error": job.get("error"),
        "pending": job.get("status") in ("queued", "running"),
        "started": job.get("started"),
        "updated": job.get("updated"),
        "message_index": job.get("message_index"),
        "ttft_sec": job.get("ttft_sec"),
        "tokens": job.get("tokens"),
        "queue_position": pos,
        "emotions": list(job.get("emotions") or []),
        "turbo": job.get("turbo"),
        "route": job.get("route") or "",
        "turbo_plan": job.get("turbo_plan"),
    }


def jobs_for_chat(chat_id: str) -> list[dict]:
    with JOB_LOCK:
        return [j for j in JOBS.values() if j.get("chat_id") == chat_id]


def active_job_for_chat(chat_id: str) -> dict | None:
    for j in jobs_for_chat(chat_id):
        if j.get("status") in ("queued", "running"):
            return j
    return None


def get_job(job_id: str) -> dict | None:
    with JOB_LOCK:
        return JOBS.get(job_id)


def job_notify(job: dict) -> None:
    cond = job.get("cond")
    if cond is not None:
        with cond:
            cond.notify_all()


def _stats_line(text: str, elapsed: float, ttft: float | None, usage_tokens: int) -> str:
    n = usage_tokens or max(1, len(str(text).split()))
    gen = max((elapsed - (ttft or 0.0)), 0.001)
    tps = n / gen

    def fmt(x: float) -> str:
        return (f"{x:.1f}").replace(".", ",")

    return f"{fmt(tps)} токена/сек  ·  {n} токена  ·  {fmt(elapsed)} сек"


def persist_job_to_chat(job: dict, final: bool = False) -> None:
    _bp = job.get("behavior_prefix")
    if _bp and final and job.get("content") and not str(job.get("content")).startswith(_bp):
        job["content"] = _bp + "\n\n" + str(job.get("content"))
    cid = job.get("chat_id")
    if not cid:
        return
    with CHAT_IO_LOCK:
        try:
            chat = load_chat(cid)
        except FileNotFoundError:
            chat = {"id": cid, "title": "Нов разговор", "messages": []}
        msgs = list(chat.get("messages") or [])
        idx = job.get("message_index")
        if idx is None or idx < 0 or idx >= len(msgs):
            idx = None
            for i in range(len(msgs) - 1, -1, -1):
                if msgs[i].get("role") == "assistant" and (
                    msgs[i].get("job_id") == job.get("id") or msgs[i].get("pending")
                ):
                    idx = i
                    break
            if idx is None:
                msgs.append({"role": "assistant", "content": "", "pending": True})
                idx = len(msgs) - 1
            job["message_index"] = idx
        msg = dict(msgs[idx])
        msg["role"] = "assistant"
        msg["content"] = job.get("content") or ""
        msg["job_id"] = job.get("id")
        _bm = (job.get("body") or {}).get("model")
        if _bm:
            msg["model"] = _bm
        if job.get("trace"):
            msg["trace"] = job["trace"]
        if job.get("skill_proposal"):
            msg["skill_proposal"] = job["skill_proposal"]
        if final:
            msg.pop("progress", None)
        else:
            msg["progress"] = job.get("progress") or ""
        if final:
            msg["pending"] = False
            if not msg.get("ts"):
                msg["ts"] = _now()
            if job.get("status") == "cancelled":
                if not (msg.get("content") or "").strip():
                    msg["content"] = "(спряно)"
                msg["stats"] = job.get("stats") or "Спряно от вас"
            elif job.get("status") == "error":
                msg["error"] = True
                msg["content"] = job.get("error") or msg.get("content") or "Грешка при генериране"
                if job.get("stats"):
                    msg["stats"] = job["stats"]
            else:
                msg.pop("error", None)
                msg.pop("interrupted", None)
                if job.get("stats"):
                    msg["stats"] = job["stats"]
                if not (msg.get("content") or "").strip():
                    msg["content"] = "(празен отговор)"
        else:
            msg["pending"] = True
            msg.pop("error", None)
            msg.pop("interrupted", None)
        msgs[idx] = msg
        chat["messages"] = msgs
        save_chat(chat, cid)


def _recent_chat(chat: dict, seconds: int) -> bool:
    try:
        upd = datetime.fromisoformat(str(chat.get("updated") or "")[:19])
        return (datetime.now() - upd).total_seconds() < seconds
    except Exception:
        return False


def reconcile_chat(chat: dict) -> dict:
    cid = chat.get("id")
    if not cid:
        return chat
    active = {j.get("message_index"): j for j in jobs_for_chat(cid) if j.get("status") in ("queued", "running")}
    msgs = list(chat.get("messages") or [])
    changed = False
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") != "assistant" or not m.get("pending"):
            continue
        job = active.get(i)
        if job is None and m.get("job_id"):
            job = get_job(m.get("job_id"))
            if job and job.get("status") not in ("queued", "running"):
                # Задачата току-що приключи, но крайният запис още не е стигнал
                # до файла — попълваме готовия отговор вместо „прекъснато“.
                fin = dict(m)
                fin["pending"] = False
                fin.pop("progress", None)
                if job.get("status") == "error":
                    fin["error"] = True
                    fin["content"] = job.get("error") or job.get("content") or "Грешка при генериране"
                else:
                    fin["content"] = job.get("content") or fin.get("content") or "(празен отговор)"
                    fin.pop("error", None)
                fin.pop("interrupted", None)
                if job.get("stats"):
                    fin["stats"] = job["stats"]
                if not fin.get("ts"):
                    fin["ts"] = _now()
                msgs[i] = fin
                changed = True
                continue
        if job is None and not m.get("job_id") and _recent_chat(chat, 120):
            # Току-що изпратен въпрос — задачата още се регистрира; не го броим за прекъснат.
            continue
        if job is not None:
            if (job.get("content") or "") != (m.get("content") or ""):
                m = dict(m)
                m["content"] = job.get("content") or ""
                m["job_id"] = job.get("id")
                msgs[i] = m
                changed = True
            continue
        # stale pending — no live job
        m = dict(m)
        m["pending"] = False
        m["interrupted"] = True
        if not (m.get("content") or "").strip():
            m["content"] = "(прекъснато)"
        m["stats"] = m.get("stats") or "Прекъснато — отговорът не беше запазен"
        msgs[i] = m
        changed = True
    if changed:
        chat["messages"] = msgs
        with CHAT_IO_LOCK:
            chat = save_chat(chat, cid)
    return chat


def _ensure_pending_message(chat_id: str, job: dict) -> None:
    with CHAT_IO_LOCK:
        try:
            chat = load_chat(chat_id)
        except FileNotFoundError:
            chat = save_chat({"id": chat_id, "messages": []}, chat_id)
        msgs = list(chat.get("messages") or [])
        idx = job.get("message_index")
        if idx is not None and 0 <= idx < len(msgs) and msgs[idx].get("role") == "assistant":
            msgs[idx] = dict(msgs[idx])
            msgs[idx]["pending"] = True
            msgs[idx]["job_id"] = job["id"]
            msgs[idx].pop("interrupted", None)
            msgs[idx].pop("error", None)
        elif msgs and msgs[-1].get("role") == "assistant" and (
            msgs[-1].get("pending") or msgs[-1].get("interrupted") or msgs[-1].get("content") in ("", "(прекъснато)", "(спряно)")
        ):
            idx = len(msgs) - 1
            msgs[idx] = dict(msgs[idx])
            msgs[idx]["pending"] = True
            msgs[idx]["job_id"] = job["id"]
            if msgs[idx].get("interrupted") or msgs[idx].get("content") in ("(прекъснато)", "(спряно)"):
                msgs[idx]["content"] = ""
            msgs[idx].pop("interrupted", None)
            msgs[idx].pop("error", None)
        else:
            msgs.append({"role": "assistant", "content": "", "pending": True, "job_id": job["id"]})
            idx = len(msgs) - 1
        job["message_index"] = idx
        chat["messages"] = msgs
        save_chat(chat, chat_id)


def enqueue_job(chat_id: str, body: dict, headers: dict) -> dict:
    if not SAFE_ID.match(chat_id or ""):
        raise ValueError("невалиден идентификатор на разговор")
    _ensure_worker()
    job = {
        "id": "j" + uuid.uuid4().hex[:16],
        "chat_id": chat_id,
        "status": "queued",
        "content": "",
        "body": body,
        "headers": headers or {},
        "cond": threading.Condition(),
        "message_index": None,
        "created": _now(),
        "updated": _now(),
        "started": None,
        "cancel": False,
        "tokens": 0,
    }
    _ensure_pending_message(chat_id, job)
    with JOB_LOCK:
        JOBS[job["id"]] = job
        JOB_QUEUE.append(job)
        JOB_LOCK.notify_all()
    return job


def cancel_job(job_id: str) -> dict | None:
    job = get_job(job_id)
    if not job:
        return None
    job["cancel"] = True
    try:
        _tb_c = _pro_turbo()
        _tr = _tb_c.find_run(job_id) if _tb_c is not None else None
        if _tr is not None:
            _tr.stop()
    except Exception:
        pass
    if job.get("status") == "queued":
        with JOB_LOCK:
            try:
                JOB_QUEUE.remove(job)
            except ValueError:
                pass
        job["status"] = "cancelled"
        job["stats"] = "Спряно от вас"
        if not (job.get("content") or "").strip():
            job["content"] = "(спряно)"
        persist_job_to_chat(job, final=True)
        job_notify(job)
    else:
        job_notify(job)
        up = job.get("upstream")
        if up is not None:
            try:
                up.close()
            except Exception:
                pass
    return job


def _parse_sse_chunk(buf: bytes, content: str, usage_tokens: int, thought: list | None = None) -> tuple[bytes, str, int, bool]:
    done = False
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        line = line.strip()
        if not line:
            continue
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            done = True
            continue
        try:
            obj = json.loads(payload.decode("utf-8", "replace"))
        except Exception:
            continue
        if obj.get("usage") and obj["usage"].get("completion_tokens"):
            try:
                usage_tokens = int(obj["usage"]["completion_tokens"])
            except Exception:
                pass
        ch = (obj.get("choices") or [{}])[0]
        if thought is not None and (ch.get("delta") or {}).get("reasoning_content"):
            thought.append(ch["delta"]["reasoning_content"])
        delta = (ch.get("delta") or {}).get("content") or ""
        if not delta and isinstance(ch.get("message"), dict):
            delta = ch["message"].get("content") or ""
        if delta:
            content += delta
    return buf, content, usage_tokens, done


def run_agent_job(job: dict) -> None:
    """Cloud model (Gemini / Grok): agent loop with tools and approvals."""
    job["status"] = "running"
    job["started"] = _now()
    job["updated"] = _now()
    job_notify(job)
    persist_job_to_chat(job)
    headers = job.get("headers") or {}
    body = dict(job.get("body") or {})
    job["_t0"] = time.perf_counter()
    model = body.get("model") or ""
    voice_chat = _truthy(body.get("voice_chat"))
    if voice_chat and model.endswith("-thinking") and not body.get("route_deep"):
        model = body["model"] = model[: -len("-thinking")]  # в гласов разговор — без „мислене“, за бързина
    body["_ctx_full"] = agent.context_mode_for(model) == "full"
    if not agent.local_provider(model) and agent.local_status().get("loaded"):
        agent.local_release(background=True)
    _l = str(body.get("lang") or "").lower()
    lang = _l if _l in ("bg", "en", "ru") else "bg"
    use_tools = _truthy(body.get("agent_tools", True))
    try:
        prepared = prepare_upstream_body(body, headers)
        r = agent.run_agent(model, prepared.get("messages") or [], lang=lang, use_tools=use_tools,
                            job=job, origin="chat", temperature=body.get("temperature"),
                            kb_block=str(prepared.get("_kb_block") or ""), voice_chat=voice_chat)
        job["trace"] = r.get("trace") or []
        job["skill_proposal"] = r.get("skill_proposal")
        job["tokens"] = r.get("tokens") or 0
        if job.get("cancel"):
            job["status"] = "cancelled"
            job["stats"] = "Спряно от вас"
            job["content"] = (job.get("content") or r.get("content") or "").strip() or "(спряно)"
        else:
            apply_job_emotions(job, r.get("content") or "(празен отговор)", finalize=True)
            job["stats"] = r.get("stats")
            job["status"] = "done"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)
        job["content"] = job.get("content") or str(e)
        agent.log_event("chat_error", model=model, error=str(e))
    finally:
        job["progress"] = ""
        job["updated"] = _now()
        persist_job_to_chat(job, final=True)
        job_notify(job)


def _job_stream(job: dict, raw: str, thought: str) -> None:
    """Нов текст от облачен или LM Studio модел, докато още пише."""
    if raw:
        apply_job_emotions(job, raw)
        if job.get("content"):
            job["progress"] = ""
            if job.get("ttft_sec") is None and job.get("_t0"):
                job["ttft_sec"] = round(time.perf_counter() - job["_t0"], 3)
    else:
        job["content"] = ""
        job["_emo_raw"] = ""
    job["reasoning"] = thought[-6000:]
    job["updated"] = _now()
    job_notify(job)
    if time.time() - job.get("_saved", 0) >= 0.7:
        job["_saved"] = time.time()
        persist_job_to_chat(job)


def _job_progress(job: dict) -> None:
    job["updated"] = _now()
    try:
        persist_job_to_chat(job)
    except Exception:
        pass
    job_notify(job)


def local_complete(model: str, messages: list) -> str:
    """Non-streaming call to a local Jan model (used by scheduled tasks)."""
    body = {"model": model, "messages": messages, "stream": False, "max_tokens": 700}
    body = agent.inject_local_memory(body)
    body = agent.inject_user_name(body)
    body = agent.inject_personality_core(body)
    body, _ = pack_for_local_ctx(body)
    body = body_for_jan(body)
    body = apply_antirepeat_sampling(body)
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    resp, err = forward("POST", "/chat/completions", {}, raw, False)
    if err:
        raise RuntimeError("няма връзка с Jan: " + err)
    try:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    finally:
        resp.close()
    if "choices" not in data:
        raise RuntimeError(str(data)[:300])
    return data["choices"][0]["message"].get("content") or ""


def default_cloud_model() -> str:
    m = load_ui_settings().get("model") or ""
    return m if agent.is_cloud(m) and not agent.local_provider(m) else "gemini/gemini-3.5-flash-lite"


# ── VISION AIgent Pro 1.4.0 features (loaded from the Pro module; active license or 72h trial) ──
def _pro_turbo():
    try:
        return pro_license.feature_module("turbo")
    except Exception:
        return None


def _pro_behavior():
    try:
        return pro_license.feature_module("behavior_rules")
    except Exception:
        return None


_YES_RE = re.compile(r"^\s*(да|давай|одобрявам|одобри|одобрено|действай|продължи|продължавай|започвай|разбира\s+се|добре|ок|окей|yes|ok|go)\s*[.!]*\s*$", re.I)
_NO_RE = re.compile(r"^\s*(не|откажи|отказвам|отказ|спри|недей|не\s+одобрявам|отмени|no|cancel)\s*[.!]*\s*$", re.I)


def _turbo_revoke_in_chat(job: dict) -> bool:
    """Phase 2: natural-language revocation of TURBO permissions in normal chat."""
    _tb = _pro_turbo()
    if _tb is None:
        return False
    try:
        msgs = (job.get("body") or {}).get("messages") or []
        last = ""
        for m in reversed(msgs):
            if isinstance(m, dict) and m.get("role") == "user":
                c = m.get("content")
                last = c if isinstance(c, str) else " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict)) if isinstance(c, list) else ""
                break
        kw = _tb.parse_revoke_phrase(last)
        if not kw:
            return False
        job["status"] = "running"
        job["content"] = _tb.revoke_reply(kw)
        job["stats"] = "🔐 ТУРБО разрешения"
        job["status"] = "done"
        job["progress"] = ""
        job["updated"] = _now()
        try:
            persist_job_to_chat(job, final=True)
        except Exception:
            pass
        job_notify(job)
        return True
    except Exception:
        return False


# ---------------- automatic routing chat <-> TURBO ----------------
import threading as _ar_threading

AUTO_ACK_BG = "Поемам задачата — пускам TURBO."

_TASK_RE = re.compile(
    r"(направи|направете|създай|създайте|генерирай|изгради|програмирай|кодирай|"
    r"редактирай|промени|поправи|оправи|преименувай|организирай|подреди|премести|копирай|разархивирай|архивирай|"
    r"стартирай|пусни|изпълни|инсталирай|деинсталирай|изтегли|свали|качи|конвертирай|компресирай|"
    r"отвори\s+(сайта|страницата|https?://|www\.)|влез\s+в\s+сайта|автоматизирай|"
    r"насрочи|планирай\s+задача|сложи\s+напомняне|напомни\s+ми\s+в|добави\s+задача\s+по\s+график|"
    r"\b(make|create|build|generate|edit|modify|fix|rename|organize|move|copy|run|launch|install|download|convert|schedule|automate)\b)",
    re.I)
_CHAT_RE = re.compile(
    r"^\s*(разкажи|разкажете|обясни|обяснете|какво|как|колко|кога|къде|защо|кой|коя|кое|кои|дали|"
    r"здравей|здрасти|добър\s+(ден|вечер)|добро\s+утро|благодаря|мерси|как\s+си|"
    r"посъветвай|препоръчай|преведи|обобщи|опиши|"
    r"напиши\s+(ми\s+)?(стихотворение|стих|поема|приказка|история|разказ|есе|писмо|текст|песен|шега|виц)|"
    r"съчини|измисли\s+(ми\s+)?(история|приказка|стих)|"
    r"\b(tell|explain|what|why|how|when|where|who|hello|hi|thanks|translate|summarize)\b)",
    re.I)
_CODE_OBJ_RE = re.compile(r"(файл|папк|игра|приложение|програма|скрипт|сайт|страница|html|код|таблица|документ|\.py|\.html|\.txt|компютър|браузър|работната)", re.I)

_DEEP_FORCE_RE = re.compile(r"(помисли\s+(добре|внимателно|задълбочено)|задълбочено|задълбочен\s+анализ|обмисли\s+(добре|внимателно)|think\s+(carefully|deeply|step\s+by\s+step))", re.I)
_DEEP_RE = re.compile(r"(квантов|заплитане|суперпозици|относителност|термодинами|ентропи|физика|физичн|изобрет|инженер|математическ\w*\s+доказател|докажи|сравни|сравнение|предимства\s+и\s+недостатъци|плюсове\s+и\s+минуси|анализирай|анализ\s+на|стъпка\s+по\s+стъпка|логическ|парадокс|алгоритъм|сложност|вероятност|(quantum|entanglement|physics|engineering|invention|compare|analy[sz]e|prove))", re.I)

_YES_RE = re.compile(r"^\s*(да|давай|одобрявам|одобри|одобрено|действай|продължи|продължавай|започвай|разбира\s+се|добре|ок|окей|yes|ok|go)\s*[.!]*\s*$", re.I)
_NO_RE = re.compile(r"^\s*(не|откажи|отказвам|отказ|спри|недей|не\s+одобрявам|отмени|no|cancel)\s*[.!]*\s*$", re.I)


def _last_user_text(body: dict) -> str:
    for m in reversed(body.get("messages") or []):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c.strip()
            if isinstance(c, list):
                return " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict)).strip()
            return ""
    return ""


def _heuristic_intent(text: str) -> str | None:
    t = (text or "").strip()
    if not t:
        return "chat"
    if len(t) > 1500:
        return None
    chat = bool(_CHAT_RE.search(t))
    task = bool(_TASK_RE.search(t))
    if chat and not task:
        return "chat"
    if task and not chat:
        # "напиши ми програма" etc. are tasks; plain questions ending with ? stay ambiguous
        if t.endswith("?") and not _CODE_OBJ_RE.search(t):
            return None
        return "task"
    if chat and task:
        return None
    if t.endswith("?"):
        return "chat"
    return None


def _model_intent(text: str) -> str | None:
    import agent
    msgs = [
        {"role": "system", "content": (
            "Classify the user's message to an assistant. Reply with exactly one word: TASK, DEEP or CHAT.\n"
            "TASK = the user asks the assistant to DO, CREATE, MODIFY or RUN something on the computer or on the web: "
            "make a game/app/program/file, write code, edit/organize/rename files or folders, run or install programs, "
            "open/browse/automate a website, schedule a task or reminder.\n"
            "DEEP = complex questions that need deeper reasoning: quantum mechanics, physics, inventions, engineering ideas, "
            "multi-step analysis, comparisons, proofs, logic problems.\n"
            "CHAT = simple questions, explanations, stories, fairy tales, poems, essays, advice, translation, summaries, small talk, "
            "even if the answer would be long creative text.\n"
            "If unsure, answer CHAT.")},
        {"role": "user", "content": text[:1500]},
    ]
    box = {}
    def go():
        try:
            msg, _u, _m = agent.call_cloud("deepseek/deepseek-flash", msgs, None, 0.0, 4)
            box["t"] = _last_text(msg.get("content"))
        except Exception as e:
            box["e"] = type(e).__name__
    th = _ar_threading.Thread(target=go, daemon=True)
    th.start()
    th.join(5.0)
    out = str(box.get("t") or "").strip().upper()
    if out.startswith("TASK"):
        return "task"
    if out.startswith("DEEP"):
        return "deep"
    if out.startswith("CHAT"):
        return "chat"
    return None


def _last_text(c) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
    return str(c or "")


def classify_intent(text: str) -> tuple[str, str]:
    t = (text or "").strip()
    if _DEEP_FORCE_RE.search(t):
        return "deep", "phrase"
    h = _heuristic_intent(t)
    if h == "task":
        return h, "heuristic"
    if h == "chat":
        if _DEEP_RE.search(t) and len(t) > 25:
            return "deep", "heuristic"
        return h, "heuristic"
    m = _model_intent(t)
    if m:
        return m, "model"
    if _DEEP_RE.search(t):
        return "deep", "heuristic"
    return "chat", "fallback"


def _active_run_for_chat(chat_id: str):
    _tb = _pro_turbo()
    try:
        with _tb.RUNS_LOCK:
            vals = list(_tb.RUNS.values())
    except Exception:
        return None
    seen = set()
    found = None
    for r in vals:
        if id(r) in seen:
            continue
        seen.add(id(r))
        if r.job.get("chat_id") == chat_id and r.phase in ("plan", "awaiting", "exec", "report"):
            found = r
    return found


def _finish_direct(job: dict, text: str, stats: str) -> None:
    job["status"] = "running"
    job["content"] = text
    job["stats"] = stats
    job["status"] = "done"
    job["progress"] = ""
    job["updated"] = _now()
    try:
        persist_job_to_chat(job, final=True)
    except Exception:
        pass
    job_notify(job)


def _voice_plan_decision(job: dict, run, text: str) -> bool:
    """Voice conversation while a TURBO plan waits: да/одобрявам/давай approves, не/откажи rejects."""
    if run.phase != "awaiting":
        return False
    t = (text or "").strip()
    if _YES_RE.match(t):
        run.decide(True)
        _finish_direct(job, "Добре, одобрявам плана и започвам изпълнението в TURBO.", "⚡ TURBO · одобрено с глас")
        return True
    if _NO_RE.match(t):
        run.decide(False)
        _finish_direct(job, "Добре, отказвам плана. Нищо не е изпълнено.", "⚡ TURBO · отказано с глас")
        return True
    # other remarks go to the plan as a revision request
    run.add_message(t)
    _finish_direct(job, "Предадох бележката ти към плана на TURBO.", "⚡ TURBO")
    return True


def _start_auto_turbo(job: dict, voice: bool) -> None:
    _tb = _pro_turbo()
    if _tb is None:
        return
    job["turbo_auto"] = True
    body = job.get("body") or {}
    body["turbo"] = True
    body["turbo_auto"] = True
    if True:  # run TURBO in the background so the chat worker stays free (typed and voice)
        body["voice_chat"] = bool(voice)
        ack = AUTO_ACK_BG
        job["status"] = "running"
        job["content"] = ack
        job["stats"] = "⚡ TURBO · автоматично"
        job["updated"] = _now()
        job_notify(job)
        bg = dict(job)
        bg["id"] = "j" + uuid.uuid4().hex[:16]
        bg["message_index"] = None
        bg["cond"] = threading.Condition()
        bg["status"] = "queued"
        bg["content"] = ""
        bg["cancel"] = False
        bg["body"] = dict(body)
        bg["turbo_auto"] = True
        bg["turbo_voice"] = bool(voice)
        with JOB_LOCK:
            JOBS[bg["id"]] = bg
        _finish_direct(job, ack, "⚡ TURBO · автоматично")
        threading.Thread(target=_tb.start_run, args=(bg, sys.modules[__name__]), daemon=True).start()
        return
    job["content"] = AUTO_ACK_BG
    job["stats"] = "⚡ TURBO · автоматично"
    job_notify(job)
    _tb.start_run(job, sys.modules[__name__])
    # keep the acknowledgement visible above the final report
    c = job.get("content") or ""
    if c and not c.startswith(AUTO_ACK_BG):
        job["content"] = AUTO_ACK_BG + "\n\n" + c
        try:
            persist_job_to_chat(job, final=True)
        except Exception:
            pass
        job_notify(job)


def auto_route(job: dict) -> bool:
    _tb = _pro_turbo()
    if _tb is None:
        return False
    body = job.get("body") or {}
    if body.get("turbo_auto") is False or str(body.get("turbo_auto")).lower() in ("0", "false", "off"):
        return False
    if is_incognito_id(job.get("chat_id")) or body.get("incognito"):
        return False
    text = _last_user_text(body)
    if not text:
        return False
    voice = _truthy(body.get("voice_chat"))
    if voice:
        run = _active_run_for_chat(job.get("chat_id") or "")
        if run is not None and _voice_plan_decision(job, run, text):
            return True
        if run is not None:
            return False
    if _truthy(body.get("turbo")) and not voice:
        return False  # manual TURBO button already handled
    try:
        if _tb.parse_revoke_phrase(text):
            return False
    except Exception:
        pass
    intent, how = classify_intent(text)
    try:
        agent.log_event("turbo_auto_route", intent=intent, how=how, voice=voice)
    except Exception:
        pass
    job["route"] = "task" if intent == "task" else ("chat-deep" if intent == "deep" else "chat-fast")
    if intent == "deep":
        body["route_deep"] = True
        m = str(body.get("model") or "")
        if m.startswith("deepseek/") and not m.endswith("-thinking"):
            body["model"] = m + "-thinking"
        elif not m.startswith("deepseek/"):
            body["model"] = "deepseek/deepseek-flash-thinking"
        job["progress"] = "🧠 мисля…"
        job_notify(job)
        return False
    if intent != "task":
        return False
    _start_auto_turbo(job, voice)
    return True


def _behavior_in_chat(job: dict) -> bool:
    _bh = _pro_behavior()
    if _bh is None:
        return False
    body = job.get("body") or {}
    if is_incognito_id(job.get("chat_id")) or body.get("incognito"):
        return False
    text = _last_user_text(body)
    if not text:
        return False
    try:
        reply = _bh.handle_management(text)
        if reply is not None:
            _finish_direct(job, reply, "🧭 Характер и поведение")
            return True
        if _bh._INSTR_RE.search(text):
            reply, question = _bh.handle_instruction(text)
            if reply is None:
                return False
            if question:
                msgs = body.get("messages") or []
                for m in reversed(msgs):
                    if isinstance(m, dict) and m.get("role") == "user":
                        m["content"] = question
                        break
                job["behavior_prefix"] = reply
                return False
            _finish_direct(job, reply, "🧭 Характер и поведение")
            return True
    except Exception as e:
        try:
            agent.log_event("behavior_error", error=type(e).__name__)
        except Exception:
            pass
    return False


def run_job(job: dict) -> None:
    _jbody = job.get("body") or {}
    _bh_mod = _pro_behavior()
    if _bh_mod is not None and _behavior_in_chat(job):
        return
    _tb_mod = _pro_turbo()
    if _tb_mod is not None:
        if _truthy(_jbody.get("turbo")) and not _truthy(_jbody.get("voice_chat")):
            return _tb_mod.start_run(job, sys.modules[__name__])
        if _turbo_revoke_in_chat(job):
            return
        try:
            if auto_route(job):
                return
        except Exception as _e:
            try:
                agent.log_event("turbo_auto_route_error", error=type(_e).__name__)
            except Exception:
                pass
    if is_incognito_id(job.get("chat_id")):
        return run_incognito_job(job)
    if agent.is_cloud((job.get("body") or {}).get("model") or ""):
        return run_agent_job(job)
    job["status"] = "running"
    job["started"] = _now()
    job["updated"] = _now()
    t0 = time.perf_counter()
    job_notify(job)
    persist_job_to_chat(job)
    headers = job.get("headers") or {}
    if agent.local_status().get("loaded"):
        agent.local_release()  # освобождава паметта, преди да тръгне друг локален модел
    body = prepare_upstream_body(dict(job.get("body") or {}), headers)
    _ll = str(body.get("lang") or "").lower()
    body = agent.inject_local_memory(body, _ll if _ll in ("bg", "en", "ru") else "bg")
    body, ctx_note = pack_for_local_ctx(body, job=job, force_summary=bool(job.get("ctx_retried")))
    if ctx_note:
        job["context_note"] = ctx_note
    body = strip_custom_fields(body)
    body.pop("chat_id", None)
    body = body_for_jan(body)
    body = apply_antirepeat_sampling(body)
    for cm in CFG.get("models") or []:
        if isinstance(cm, dict) and cm.get("id") == body.get("model") and isinstance(cm.get("extra"), dict):
            body.update(cm["extra"])
    body["stream"] = True
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    usage_tokens = 0
    ttft = None
    buf = b""
    last_save = 0.0
    resp = None
    retrying = False
    thought: list = []
    try:
        if job.get("cancel"):
            raise KeyboardInterrupt()
        job["progress"] = "⏳ Локалният модел се зарежда и чете въпроса…"
        job_notify(job)
        resp, err = forward("POST", "/chat/completions", headers, raw, True)
        if err:
            raise RuntimeError(err)
        job["upstream"] = resp
        code = int(getattr(resp, "status", None) or getattr(resp, "code", 500))
        if code >= 400:
            try:
                err_body = resp.read().decode("utf-8", "replace")
            except Exception:
                err_body = ""
            try:
                err_obj = json.loads(err_body) if err_body else {}
                msg = (err_obj.get("error") or {}).get("message") or err_obj.get("message") or err_body or f"грешка {code}"
            except Exception:
                msg = err_body or f"грешка {code}"
            if code == 429:
                msg = "Моделът още отговаря на предишен въпрос (429). Изчакайте и опитайте отново."
            raise RuntimeError(msg)
        while True:
            if job.get("cancel"):
                break
            try:
                chunk = resp.read1(65536)
            except Exception:
                if job.get("cancel"):
                    break
                raise
            if not chunk:
                if buf.strip():
                    buf, raw, usage_tokens, _ = _parse_sse_chunk(buf + b"\n", job.get("_emo_raw") or job.get("content") or "", usage_tokens)
                    apply_job_emotions(job, raw, finalize=True)
                break
            buf += chunk
            seen_thought = len(thought)
            buf, raw, usage_tokens, done = _parse_sse_chunk(buf, job.get("_emo_raw") or job.get("content") or "", usage_tokens, thought)
            if len(thought) != seen_thought:
                job["reasoning"] = "".join(thought)[-6000:]
                if not job.get("content"):
                    job["progress"] = "🧠 Мисли…"
                job_notify(job)
            prev_emo = len(job.get("emotions") or [])
            old_vis = job.get("content") or ""
            apply_job_emotions(job, raw, finalize=bool(done))
            content = job.get("content") or ""
            if content != old_vis or len(job.get("emotions") or []) != prev_emo:
                if ttft is None:
                    ttft = time.perf_counter() - t0
                    job["ttft_sec"] = round(ttft, 3)
                job["content"] = content
                if content:
                    job["progress"] = ""
                job["updated"] = _now()
                job_notify(job)
                now = time.time()
                if now - last_save >= 0.5:
                    persist_job_to_chat(job)
                    last_save = now
            if done:
                break
        if job.get("_emo_raw"):
            apply_job_emotions(job, job.get("_emo_raw") or "", finalize=True)
        elapsed = time.perf_counter() - t0
        if job.get("cancel"):
            job["status"] = "cancelled"
            job["stats"] = "Спряно от вас"
            if not (job.get("content") or "").strip():
                job["content"] = "(спряно)"
        else:
            n = usage_tokens or max(1, len((job.get("content") or "").split()) or 1)
            if not (job.get("content") or "").strip():
                n = 0
            job["tokens"] = usage_tokens or n
            job["status"] = "done"
            stats = _stats_line(job.get("content") or "", elapsed, ttft, usage_tokens)
            if job.get("context_note"):
                stats = job["context_note"] + "  ·  " + stats
            stats += "  ·  🔎 RAG"
            job["stats"] = stats
            try:
                _ut = next((m.get("content") for m in reversed((job.get("body") or {}).get("messages") or [])
                            if isinstance(m, dict) and m.get("role") == "user"), "")
                _noted = agent.auto_remember(str(_ut or ""), [])
                if _noted:
                    job["trace"] = [{"tool": "memory_add", "label": "🧠 Запомням", "arg": _noted, "result": "Запомнено (автоматично)"}]
            except Exception:
                pass
            if not (job.get("content") or "").strip():
                job["content"] = ("(Моделът изчерпа лимита за отговора, докато мислеше. Опитайте с по-кратък въпрос.)"
                                  if thought else "(празен отговор)")
    except KeyboardInterrupt:
        job["status"] = "cancelled"
        job["stats"] = "Спряно от вас"
        if not (job.get("content") or "").strip():
            job["content"] = "(спряно)"
    except Exception as e:
        if is_ctx_overflow(str(e)) and not job.get("ctx_retried") and not job.get("cancel"):
            job["ctx_retried"] = True
            job["progress"] = "📜 Контекстът не достига — опитвам с резюме…"
            job_notify(job)
            if resp is not None:
                try:
                    resp.close()
                except Exception:
                    pass
                resp = None
            retrying = True
            return run_job(job)
        job["status"] = "error"
        job["error"] = str(e)
        if not (job.get("content") or "").strip():
            # Never show the raw llama.cpp overflow string if we can say it plainly.
            if is_ctx_overflow(str(e)):
                job["content"] = "Контекстът на локалния модел не достигна, а съкращаването не успя. Опитайте нов разговор или по-кратък въпрос."
            else:
                job["content"] = str(e)
    finally:
        if not retrying:
            job["progress"] = ""
        job["updated"] = _now()
        job["upstream"] = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if not retrying:
            persist_job_to_chat(job, final=True)
            job_notify(job)


def _worker_loop() -> None:
    while True:
        with JOB_LOCK:
            while not JOB_QUEUE:
                JOB_LOCK.wait()
            job = JOB_QUEUE.popleft()
        try:
            run_job(job)
        except Exception as e:
            job["status"] = "error"
            job["error"] = str(e)
            try:
                persist_job_to_chat(job, final=True)
            except Exception:
                pass
            job_notify(job)


def _ensure_worker() -> None:
    global WORKER_STARTED
    with JOB_LOCK:
        if WORKER_STARTED:
            return
        t = threading.Thread(target=_worker_loop, name="kb-job-worker", daemon=True)
        t.start()
        WORKER_STARTED = True


# Protect PUT /chats from wiping an in-progress job answer.
_save_chat_unprotected = save_chat


def _keep_finished_replies(cid: str, data: dict) -> dict:
    """Стар (неопреснен) екземпляр от браузъра не бива да връща готов отговор
    обратно в „пише…“/„прекъснато“. Пазим готовия текст от диска, но приемаме
    отметките от браузъра (👍, корекция)."""
    try:
        existing = load_chat(cid)
    except Exception:
        return data
    ex = list(existing.get("messages") or [])
    inc = list(data.get("messages") or [])
    changed = False
    for i, m in enumerate(inc):
        if i >= len(ex) or not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        e = ex[i]
        if not isinstance(e, dict) or e.get("role") != "assistant" or e.get("pending") or e.get("interrupted"):
            continue
        if not (e.get("content") or "").strip():
            continue
        stale = m.get("pending") or m.get("interrupted") or (m.get("content") or "") in ("", "(прекъснато)")
        if stale and m.get("job_id") and m.get("job_id") == e.get("job_id"):
            keep = dict(e)
            for k in ("good", "corrected"):
                if k in m:
                    keep[k] = m[k]
            inc[i] = keep
            changed = True
    if changed:
        data = dict(data)
        data["messages"] = inc
    return data


def save_chat(data: dict, chat_id: str | None = None) -> dict:
    cid = chat_id or data.get("id")
    incoming = data.get("messages")
    if cid and incoming is not None:
        data = _keep_finished_replies(cid, data)
        incoming = data.get("messages")
        job = active_job_for_chat(cid)
        if job is not None:
            try:
                existing = load_chat(cid)
                msgs_in = list(incoming)
                msgs_ex = list(existing.get("messages") or [])
                idx = job.get("message_index")
                job_text = job.get("content") or ""
                if idx is not None and 0 <= idx < len(msgs_in):
                    cur = msgs_in[idx] if isinstance(msgs_in[idx], dict) else {}
                    if (cur.get("role") == "assistant") and len(job_text) > len(cur.get("content") or ""):
                        msgs_in[idx] = dict(cur)
                        msgs_in[idx]["content"] = job_text
                        msgs_in[idx]["pending"] = job.get("status") in ("queued", "running")
                        msgs_in[idx]["job_id"] = job.get("id")
                        data = dict(data)
                        data["messages"] = msgs_in
                elif idx is not None and 0 <= idx < len(msgs_ex):
                    # incoming dropped the in-progress message — keep existing assistant
                    data = dict(data)
                    data["messages"] = incoming
            except Exception:
                pass
    with CHAT_IO_LOCK:
        return _save_chat_unprotected(data, chat_id)



# ── Достъп от домашната мрежа (LAN) ─────────────────────────────────────────
# Пускаме само localhost и частни адреси (192.168.x.x, 10.x, 172.16–31.x).
_ALLOWED_NETS = [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128")]


def _ip_allowed(ip_text: str) -> bool:
    try:
        ip = ipaddress.ip_address((ip_text or "").split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in _ALLOWED_NETS)


def _local_names() -> set:
    names = {"localhost"}
    try:
        hn = socket.gethostname().lower()
        names |= {hn, hn + ".local", hn + ".lan", hn + ".home", hn + ".localdomain"}
    except Exception:
        pass
    for extra in CFG.get("allowed_hostnames") or []:
        names.add(str(extra).lower())
    return names


_LOCAL_NAMES = None


def _host_allowed(hostport: str) -> bool:
    """Защита от DNS rebinding: Host/Origin трябва да е IP от LAN, localhost или името на компютъра."""
    global _LOCAL_NAMES
    if not hostport:
        return True  # стари клиенти без Host (напр. скриптове по HTTP/1.0)
    h = hostport.strip().lower()
    if h.startswith("["):
        h = h[1:].split("]")[0]
    elif h.count(":") == 1:
        h = h.split(":")[0]
    if _ip_allowed(h):
        return True
    if _LOCAL_NAMES is None:
        _LOCAL_NAMES = _local_names()
    return h in _LOCAL_NAMES


def _origin_allowed(origin: str) -> bool:
    if not origin:
        return False
    try:
        u = urlparse(origin)
    except Exception:
        return False
    return u.scheme == "http" and _host_allowed(u.netloc) and (u.port or 80) == int(CFG.get("port", 8800))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _guard(self) -> bool:
        ip = self.client_address[0] if self.client_address else ""
        ok = _ip_allowed(ip) and _host_allowed(self.headers.get("Host", ""))
        origin = self.headers.get("Origin")
        if ok and origin and origin != "null" and not _origin_allowed(origin):
            ok = False
        if ok:
            return True
        self.close_connection = True
        data = json.dumps({"ok": False, "error": "достъпът е разрешен само от домашната мрежа"},
                          ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(403)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
        except Exception:
            pass
        sys.stderr.write("%s - отказан достъп (Host=%r, Origin=%r)\n" % (ip, self.headers.get("Host"), origin))
        return False

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _path(self) -> str:
        return unquote(urlparse(self.path).path)

    def _headers_map(self) -> dict:
        return {k: v for k, v in self.headers.items()}

    def _cors(self):
        origin = self.headers.get("Origin")
        if not origin or not _origin_allowed(origin):
            return  # същият произход не се нуждае от CORS; чужди сайтове не получават достъп
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Use-KB, X-Use-Knowledge, X-KB-Top-K, X-Chat-Id, X-Job-Id")

    def _send_json(self, code: int, obj: dict):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self._cors()
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _send_file(self, path: Path, content_type: str):
        if not path.exists() or not path.is_file():
            self._send_json(404, {"error": {"message": f"липсва {path.name}"}})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        if not self._guard():
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors()
        self.end_headers()

    def _this_pc(self) -> bool:
        ip = (self.client_address[0] if self.client_address else "").replace("::ffff:", "")
        host = (self.headers.get("Host") or "").lower()
        return ip in ("127.0.0.1", "::1") and host.split(":")[0] in ("127.0.0.1", "localhost", "[", "")

    def _agent_post_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin and not _origin_allowed(origin):
            return False
        return self.headers.get("X-Vision") == "1"

    def do_GET(self):
        if not self._guard():
            return
        path = self._path()
        if (path.startswith("/agent/keys") or path.startswith("/agent/telegram") or path.startswith("/agent/mcp")) and not self._this_pc():
            self._send_json(403, {"ok": False, "error": "ключовете се управляват само от този компютър"})
            return
        if path.startswith("/agent/turbo/"):
            _tb_g = _pro_turbo()
            if _tb_g is None:
                self._send_json(403, {"ok": False, "pro_required": True, "error": "VISION AIgent Pro"})
                return
            self._send_json(*_tb_g.handle("GET", path, None, parse_qs(urlparse(self.path).query)))
            return
        if path == "/agent/behavior":
            _bh_g = _pro_behavior()
            if _bh_g is None:
                self._send_json(403, {"ok": False, "pro_required": True, "error": "VISION AIgent Pro"})
                return
            d = _bh_g.load()
            self._send_json(200, {"ok": True, "rules": d.get("rules", []), "archive": d.get("archive", [])})
            return
        if path == "/pro/features":
            ui = pro_license.features_ui()
            if ui is None:
                self._send_json(404, {"ok": False, "pro_required": True})
                return
            data = ui.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/agent/"):
            res = agent.handle("GET", path, None, parse_qs(urlparse(self.path).query))
            self._send_json(*res)
            return
        if path in ("/", "/chat", "/chat.html"):
            self._send_file(CHAT_PAGE, "text/html; charset=utf-8")
            return
        if path.startswith("/voice/"):
            try:
                import voice
                f = voice.cache_file(path[len("/voice/"):])
            except Exception:
                f = None
            if not f:
                self._send_json(404, {"ok": False, "error": "няма такъв аудио файл"})
                return
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", {".wav": "audio/wav", ".ogg": "audio/ogg"}.get(f.suffix, "audio/mpeg"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "private, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if path in ("/favicon.ico",):
            favicon = STATIC_DIR / "vision-aigent.ico"
            if favicon.is_file():
                self._send_file(favicon, "image/x-icon")
                return
            self.send_response(204)
            self.end_headers()
            return
        if path.startswith("/turbo-preview/") or path == "/turbo-browser-shot.png":
            _tb_p = _pro_turbo()
            if _tb_p is None:
                self._send_json(403, {"ok": False, "pro_required": True, "error": "VISION AIgent Pro"})
                return
        if path.startswith("/turbo-preview/"):
            # Safe static route for the TURBO preview panel (TURBO work folder only).
            from urllib.parse import unquote
            rel = unquote(path[len("/turbo-preview/"):])
            target = _tb_p._safe_work_path(rel)
            if target is None or not target.is_file():
                self._send_json(404, {"error": {"message": "няма такъв файл"}})
                return
            mime = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                    ".css": "text/css; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png",
                    ".jpg": "image/jpeg", ".ico": "image/x-icon", ".webp": "image/webp", ".mp3": "audio/mpeg", ".wav": "audio/wav"}.get(target.suffix.lower(), "application/octet-stream")
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "sandbox allow-scripts allow-forms allow-modals allow-pointer-lock")
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/turbo-browser-shot.png":
            shot = _tb_p.BROWSER_DIR / "live.jpg"
            ctype = "image/jpeg"
            if not shot.is_file():
                shot = _tb_p.BROWSER_DIR / "last.png"
                ctype = "image/png"
            if not shot.is_file():
                self._send_json(404, {"error": {"message": "няма снимка"}})
                return
            data = shot.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return
        if path.startswith("/static/"):
            rel = path[len("/static/"):].lstrip("/")
            if not rel or ".." in Path(rel).parts:
                self._send_json(400, {"error": {"message": "невалиден път"}})
                return
            target = (STATIC_DIR / rel).resolve()
            try:
                target.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self._send_json(403, {"error": {"message": "забранен път"}})
                return
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".webp": "image/webp",
                ".gif": "image/gif",
                ".svg": "image/svg+xml",
                ".css": "text/css; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".ico": "image/x-icon",
            }.get(target.suffix.lower(), "application/octet-stream")
            self._send_file(target, mime)
            return
        if path in ("/health", "/v1/health", "/status", "/v1/status"):
            self._send_json(200, status_payload())
            return
        if path in ("/emotions/stats", "/v1/emotions/stats"):
            self._send_json(200, emotion_stats())
            return
        if path in ("/emotions", "/v1/emotions"):
            qs = parse_qs(urlparse(self.path).query)
            try:
                lim = int((qs.get("limit") or [40])[0])
            except Exception:
                lim = 40
            rows = read_emotion_log(limit=max(1, min(lim, 500)))
            self._send_json(200, {"ok": True, "entries": list(reversed(rows)), "count": len(read_emotion_log())})
            return
        if path == "/pro/status":
            self._send_json(200, pro_license.status())
            return
        if path == "/pro/vision-pro.js":
            bp = pro_license.bundle_path()
            if not bp:
                self._send_json(404, {"ok": False, "error": "Pro не е активен"})
                return
            self._send_file(bp, "text/javascript; charset=utf-8")
            return
        if path == "/update/check":
            qs = parse_qs(urlparse(self.path).query)
            self._send_json(200, updater.check(force=(qs.get("force") or [""])[0] == "1"))
            return
        if path in ("/settings", "/ui/settings"):
            self._send_json(200, {"ok": True, "settings": load_ui_settings(), "computer_name": agent.configured_computer_name(), "memory": agent.memory_status(),
                                  "context": agent.context_status(_tg_current_model())})
            return
        if path in ("/chats", "/kb/chats"):
            self._send_json(200, {"ok": True, "chats": list_chats()})
            return
        if path == "/incognito/chats":
            self._send_json(200, {"ok": True, "chats": list_incognito_chats()})
            return
        mi = re.fullmatch(r"/incognito/chats/([^/]+)", path)
        if mi:
            if not is_incognito_id(mi.group(1)):
                self._send_json(400, {"ok": False, "error": "невалиден инкогнито разговор"})
                return
            try:
                chat = reconcile_chat(load_chat(mi.group(1)))
            except FileNotFoundError as e:
                self._send_json(404, {"ok": False, "error": str(e)})
                return
            job = active_job_for_chat(chat.get("id") or mi.group(1))
            self._send_json(200, {"ok": True, "chat": chat, "job": job_public(job) if job else None})
            return
        if path == "/projects":
            self._send_json(200, {"ok": True, "projects": load_projects()})
            return
        m = re.fullmatch(r"/(?:chats|kb/chats)/([^/]+)", path)
        if m:
            try:
                chat = reconcile_chat(load_chat(m.group(1)))
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except FileNotFoundError as e:
                self._send_json(404, {"ok": False, "error": str(e)})
                return
            job = active_job_for_chat(chat.get("id") or m.group(1))
            self._send_json(200, {"ok": True, "chat": chat, "job": job_public(job) if job else None})
            return
        if path in ("/jobs", "/v1/jobs"):
            qs = parse_qs(urlparse(self.path).query)
            chat_id = (qs.get("chat_id") or [None])[0]
            with JOB_LOCK:
                items = list(JOBS.values())
            if chat_id:
                items = [j for j in items if j.get("chat_id") == chat_id]
            self._send_json(200, {"ok": True, "jobs": [job_public(j) for j in items]})
            return
        jm = re.fullmatch(r"/(?:jobs|v1/jobs)/([^/]+)", path)
        if jm:
            job = get_job(jm.group(1))
            if not job:
                self._send_json(404, {"ok": False, "error": "задачата не е намерена"})
                return
            self._send_json(200, {"ok": True, "job": job_public(job)})
            return
        if path in ("/kb/list", "/v1/kb/list"):
            try:
                INDEX.reload()
            except Exception:
                pass
            rows = [kb.summarize(r, i) for i, r in enumerate(kb.load_entries(), 1)]
            self._send_json(200, {"ok": True, "corrections": rows, "count": len(rows)})
            return
        if path.startswith("/v1/models"):
            models = [
                {"id": m["id"], "object": "model", "owned_by": "jan", "name": m["label"]}
                for m in configured_models()
            ]
            self._send_json(200, {"object": "list", "data": models})
            return
        if path.startswith("/v1/"):
            self._proxy("GET", b"")
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_POST(self):
        if not self._guard():
            return
        path = self._path()
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if path.startswith("/agent/"):
            if not self._agent_post_ok():
                self._send_json(403, {"ok": False, "error": "забранено (само от страницата на чата)"})
                return
            try:
                abody = _json_body(raw) if raw else {}
            except Exception:
                self._send_json(400, {"ok": False, "error": "невалиден JSON"})
                return
            if (path.startswith("/agent/keys") or path.startswith("/agent/telegram") or path.startswith("/agent/mcp")
                    or path.startswith("/agent/voice/key")) and not self._this_pc():
                self._send_json(403, {"ok": False, "error": "ключовете се управляват само от този компютър"})
                return
            if path.startswith("/agent/turbo/"):
                _tb_g = _pro_turbo()
                if _tb_g is None:
                    self._send_json(403, {"ok": False, "pro_required": True, "error": "VISION AIgent Pro"})
                    return
                self._send_json(*_tb_g.handle("POST", path, abody if isinstance(abody, dict) else {}))
                return
            if path.startswith("/agent/behavior/"):
                _bh_g = _pro_behavior()
                if _bh_g is None:
                    self._send_json(403, {"ok": False, "pro_required": True, "error": "VISION AIgent Pro"})
                    return
                b = abody if isinstance(abody, dict) else {}
                rid = str(b.get("id") or "")
                res = None
                if path == "/agent/behavior/edit":
                    txt = str(b.get("text") or "")
                    if _bh_g.is_unsafe(txt):
                        self._send_json(400, {"ok": False, "error": "Правилото би изключило предпазни мерки или разрешения."})
                        return
                    res = _bh_g.edit_rule(rid, txt)
                elif path == "/agent/behavior/archive":
                    res = _bh_g.archive_rule(rid)
                elif path == "/agent/behavior/restore":
                    res = _bh_g.restore_rule(rid)
                d = _bh_g.load()
                self._send_json(200 if res else 404, {"ok": bool(res), "rules": d.get("rules", []), "archive": d.get("archive", [])})
                return
            res = agent.handle("POST", path, abody if isinstance(abody, dict) else {})
            self._send_json(*res)
            return
        if path in ("/kb/add", "/v1/kb/add"):
            self._kb_add(raw)
            return
        if path in ("/kb/delete", "/v1/kb/delete"):
            self._kb_delete(raw)
            return
        if path in ("/emotions", "/v1/emotions"):
            try:
                ebody = _json_body(raw) if raw else {}
                if not isinstance(ebody, dict):
                    ebody = {}
                rec = log_emotion_press(
                    who_kind="user",
                    emotion=str(ebody.get("emotion") or ""),
                    reason=str(ebody.get("reason") or ""),
                    chat_id=str(ebody.get("chat_id") or ""),
                    model=ebody.get("model"),
                    context=str(ebody.get("context") or ""),
                )
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "entry": rec})
            return
        if path in ("/pro/activate", "/pro/deactivate", "/pro/validate", "/update/install"):
            if not self._agent_post_ok() or not self._this_pc():
                self._send_json(403, {"ok": False, "error": "само от страницата на чата на този компютър"})
                return
            try:
                pbody = _json_body(raw) if raw else {}
                if not isinstance(pbody, dict):
                    pbody = {}
            except Exception:
                pbody = {}
            if path == "/pro/activate":
                res = pro_license.activate(str(pbody.get("license_key") or ""))
                self._send_json(200 if res.get("ok") else 400, res)
            elif path == "/pro/deactivate":
                self._send_json(200, pro_license.deactivate())
            elif path == "/pro/validate":
                self._send_json(200, pro_license.validate(force=True))
            else:
                res = updater.install()
                self._send_json(200 if res.get("ok") else 400, res)
            return
        if path == "/feedback":
            try:
                fbody = _json_body(raw) if raw else {}
                res = feedback_submit(fbody if isinstance(fbody, dict) else {})
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, res)
            return
        if path in ("/settings", "/ui/settings"):
            try:
                body = _json_body(raw)
                saved = save_ui_settings(body if isinstance(body, dict) else {})
            except Exception as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "settings": saved, "memory": agent.memory_status(),
                                  "context": agent.context_status(_tg_current_model())})
            return
        mp = re.fullmatch(r"/projects(?:/([A-Za-z0-9_-]{1,40}))?", path)
        mc = re.fullmatch(r"/chats/([^/]+)/project", path)
        if mp or mc:
            try:
                body = _json_body(raw) if raw else {}
                if not isinstance(body, dict):
                    body = {}
                if mc:
                    res = {"ok": True, "chat": chat_set_project(mc.group(1), body.get("project") or None)}
                else:
                    res = {"ok": True, "project": project_upsert(body, mp.group(1))}
            except FileNotFoundError as e:
                self._send_json(404, {"ok": False, "error": str(e)})
                return
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, res)
            return
        mi = re.fullmatch(r"/incognito/chats(?:/([^/]+))?", path)
        if mi:
            try:
                body = _json_body(raw) if raw else {}
                if not isinstance(body, dict):
                    body = {}
                cid = mi.group(1) or body.get("id") or ("inc" + uuid.uuid4().hex[:16])
                if not is_incognito_id(cid):
                    raise ValueError("невалиден инкогнито разговор")
                body = dict(body)
                body.pop("project", None)
                body["incognito"] = True
                chat = save_chat(body, chat_id=cid)
                chat["incognito"] = True
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "chat": chat})
            return
        if path in ("/chats", "/kb/chats"):
            try:
                body = _json_body(raw) if raw else {}
                chat = save_chat(body if isinstance(body, dict) else {})
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "chat": chat})
            return
        m = re.fullmatch(r"/(?:chats|kb/chats)/([^/]+)", path)
        if m:
            try:
                body = _json_body(raw) if raw else {}
                if not isinstance(body, dict):
                    body = {}
                chat = save_chat(body, chat_id=m.group(1))
            except ValueError as e:
                self._send_json(400, {"ok": False, "error": str(e)})
                return
            except Exception as e:
                self._send_json(500, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "chat": chat})
            return
        cm = re.fullmatch(r"/(?:jobs|v1/jobs)/([^/]+)/cancel", path)
        if cm:
            job = cancel_job(cm.group(1))
            if not job:
                self._send_json(404, {"ok": False, "error": "задачата не е намерена"})
                return
            self._send_json(200, {"ok": True, "job": job_public(job)})
            return
        if path.startswith("/v1/chat/completions"):
            try:
                body = _json_body(raw)
            except Exception:
                self._send_json(400, {"error": {"message": "невалиден JSON"}})
                return
            headers = self._headers_map()
            chat_id = headers.get("X-Chat-Id") or headers.get("x-chat-id") or body.get("chat_id")
            if chat_id:
                try:
                    job = enqueue_job(str(chat_id), body, headers)
                except ValueError as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                    return
                except Exception as e:
                    self._send_json(500, {"ok": False, "error": str(e)})
                    return
                if body.get("stream"):
                    self._stream_job(job)
                else:
                    # wait until done, then return a chat-completion-like JSON
                    cond = job["cond"]
                    with cond:
                        while job.get("status") in ("queued", "running"):
                            cond.wait(timeout=1.0)
                    self._send_json(200, {
                        "id": job["id"],
                        "object": "chat.completion",
                        "choices": [{"message": {"role": "assistant", "content": job.get("content") or ""}, "finish_reason": "stop"}],
                        "usage": {"completion_tokens": job.get("tokens") or 0},
                        "job": job_public(job),
                    })
                return
            if agent.is_cloud(body.get("model") or ""):
                try:
                    prepared = prepare_upstream_body(body, headers)
                    r = agent.run_agent(body["model"], prepared.get("messages") or [], use_tools=False,
                                        origin="api", temperature=body.get("temperature"))
                except Exception as e:
                    self._send_json(502, {"error": {"message": str(e)}})
                    return
                self._send_json(200, {
                    "id": "vision-" + uuid.uuid4().hex[:10], "object": "chat.completion", "model": body["model"],
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": r["content"]}, "finish_reason": "stop"}],
                    "usage": {"total_tokens": r.get("tokens") or 0},
                })
                return
            body = prepare_upstream_body(body, headers)
            body, _ctx_note = pack_for_local_ctx(body)
            body = strip_custom_fields(body)
            body = body_for_jan(body)
            body = apply_antirepeat_sampling(body)
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self._proxy("POST", raw, stream=bool(body.get("stream")))
            return
        if path.startswith("/v1/"):
            self._proxy("POST", raw)
            return
        self._send_json(404, {"error": {"message": "not found"}})

    def do_PUT(self):
        self.do_POST()

    def do_DELETE(self):
        if not self._guard():
            return
        path = self._path()
        mp = re.fullmatch(r"/projects/([A-Za-z0-9_-]{1,40})", path)
        if mp:
            try:
                moved = project_delete(mp.group(1))
            except FileNotFoundError as e:
                self._send_json(404, {"ok": False, "error": str(e)})
                return
            self._send_json(200, {"ok": True, "removed": True, "chats_unassigned": moved})
            return
        mi = re.fullmatch(r"/incognito/chats/([^/]+)", path)
        if mi and not is_incognito_id(mi.group(1)):
            self._send_json(400, {"ok": False, "error": "невалиден инкогнито разговор"})
            return
        m = mi or re.fullmatch(r"/(?:chats|kb/chats)/([^/]+)", path)
        if not m:
            self._send_json(404, {"ok": False, "error": "not found"})
            return
        try:
            removed = delete_chat(m.group(1))
        except ValueError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
            return
        if not removed:
            self._send_json(404, {"ok": False, "error": "разговорът не е намерен"})
            return
        self._send_json(200, {"ok": True, "removed": True})

    def _kb_add(self, raw: bytes):
        try:
            body = _json_body(raw)
        except Exception:
            self._send_json(400, {"ok": False, "error": "невалиден JSON"})
            return
        q = body.get("question") or body.get("q") or ""
        a = body.get("answer") or body.get("a") or ""
        tag = body.get("tag") or body.get("t") or "chat"
        try:
            entry = kb.add_entry(q, a, tag=tag, source="chat")
            INDEX.reload()
        except ValueError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
            return
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})
            return
        self._send_json(
            200,
            {
                "ok": True,
                "saved": True,
                "corrections": len(INDEX.docs),
                "entry": kb.summarize(entry, len(INDEX.docs)),
            },
        )

    def _kb_delete(self, raw: bytes):
        try:
            body = _json_body(raw)
        except Exception:
            self._send_json(400, {"ok": False, "error": "невалиден JSON"})
            return
        tag = body.get("tag")
        index = body.get("index")
        try:
            removed = kb.delete_entries(
                tag=tag if tag else None,
                index=int(index) if index is not None and index != "" else None,
            )
            INDEX.reload()
        except ValueError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
            return
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})
            return
        self._send_json(200, {"ok": True, "removed": removed, "corrections": len(INDEX.docs)})

    def _stream_job(self, job: dict) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Job-Id", job["id"])
        self._cors()
        self.end_headers()
        sent, thought_sent, progress_sent, sent_emo = "", "", "", 0

        def snapshot():
            return (job.get("content") or "", job.get("reasoning") or "", job.get("progress") or "",
                    list(job.get("emotions") or []), job.get("status"))

        def emit(obj):
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

        try:
            while True:
                cond = job["cond"]
                with cond:
                    content, thought, progress, emos, status = snapshot()
                    if (content == sent and thought == thought_sent and progress == progress_sent
                            and len(emos) <= sent_emo and status in ("queued", "running")):
                        cond.wait(timeout=0.3)
                        content, thought, progress, emos, status = snapshot()
                done = status not in ("queued", "running")
                delta, extra = {}, {}
                if content != sent:
                    if content.startswith(sent):
                        delta["content"] = content[len(sent):]
                    else:
                        extra["replace"] = content
                if thought != thought_sent:
                    if thought.startswith(thought_sent):
                        delta["reasoning_content"] = thought[len(thought_sent):]
                    else:
                        extra["reasoning_replace"] = thought
                if progress != progress_sent:
                    extra["progress"] = progress
                if len(emos) > sent_emo:
                    extra["emotions"] = emos
                if delta or extra:
                    emit(dict({"id": job["id"], "object": "chat.completion.chunk", "job_id": job["id"],
                               "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}, **extra))
                    sent, thought_sent, progress_sent, sent_emo = content, thought, progress, len(emos)
                if done:
                    end = {"id": job["id"], "object": "chat.completion.chunk", "job_id": job["id"],
                           "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                           "usage": {"completion_tokens": job.get("tokens") or 0},
                           "stats": job.get("stats"), "status": status, "trace": job.get("trace") or [],
                           "skill_proposal": job.get("skill_proposal")}
                    if job.get("error"):
                        end["error"] = {"message": job["error"]}
                    emit(end)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                    break
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return
        finally:
            # Без Content-Length браузърът разбира края само при затваряне на връзката.
            self.close_connection = True

    def _proxy(self, method: str, raw: bytes, stream: bool = False):

        path = self._path()
        if not path.startswith("/v1"):
            path = "/v1" + path
        up_path = path[3:] if path.startswith("/v1") else path
        if not up_path.startswith("/"):
            up_path = "/" + up_path

        headers = self._headers_map()
        resp, err = forward(method, up_path, headers, raw, stream)
        if err:
            lower = err.lower()
            if "refused" in lower or "10061" in lower or "timed out" in lower or "noconnect" in lower:
                msg = (
                    "DeepSeek още не е готов или не е стартиран (порт 8000). "
                    "Изчакайте зареждането или отворете „Start DeepSeek“. "
                    f"({err})"
                )
            else:
                msg = f"няма връзка с модела: {err}"
            self._send_json(502, {"error": {"message": msg, "type": "proxy_error"}})
            return
        assert resp is not None
        code = getattr(resp, "status", None) or getattr(resp, "code", 500)
        self.send_response(int(code))
        ctype = resp.headers.get("Content-Type", "application/json")
        self.send_header("Content-Type", ctype)
        self._cors()
        cl = resp.headers.get("Content-Length")
        is_sse = ("text/event-stream" in ctype) or bool(stream)
        if is_sse:
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            try:
                while True:
                    chunk = resp.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            return
        if cl:
            self.send_header("Content-Length", cl)
        self.end_headers()
        try:
            data = resp.read()
            self.wfile.write(data)
            self.wfile.flush()
        finally:
            try:
                resp.close()
            except Exception:
                pass


# ── Telegram мост (24.12.2026): ботът в Telegram е самият Вижън ───────────────
TG_CHAT_TITLE = "Telegram"


def _tg_current_model() -> str:
    return str(load_ui_settings().get("model") or "").strip() or default_model_id()


def _tg_model_label() -> str:
    m = _tg_current_model()
    try:
        return agent.model_label(m) or m
    except Exception:
        return m


def _tg_model_vision(model: str) -> bool:
    if agent.is_cloud(model):
        for m in agent.cloud_models():
            if m.get("id") == model:
                return bool(m.get("vision", True))
        return True
    return model_sees_images(model)


def _tg_chat_id(new: bool = False) -> str:
    """Текущият разговор „Telegram“; при new=True започва нов (старият остава в списъка)."""
    import telegram_bridge
    with CHAT_IO_LOCK:
        cid = None if new else telegram_bridge._cfg().get("vision_chat_id")
        if cid and SAFE_ID.match(str(cid)) and _chat_path(str(cid)).exists():
            return str(cid)
        n = 1
        try:
            n = 1 + sum(1 for c in list_chats() if str(c.get("title") or "").startswith(TG_CHAT_TITLE))
        except Exception:
            pass
        title = TG_CHAT_TITLE if n <= 1 else f"{TG_CHAT_TITLE} {n}"
        chat = save_chat({"title": title, "messages": []})
        cid = chat["id"]
        telegram_bridge._edit(lambda tg: tg.__setitem__("vision_chat_id", cid))
        return cid


def _tg_new_chat() -> str:
    return _tg_chat_id(new=True)


def _tg_ask(text: str, image: str | None, on_approval, voice: bool = False) -> str:
    """Добавя съобщението от Telegram в разговора и пуска същата задача като уеб чата."""
    cid = _tg_chat_id()
    ui = load_ui_settings()
    model = _tg_current_model()
    with CHAT_IO_LOCK:
        chat = load_chat(cid)
        msgs = list(chat.get("messages") or [])
        um = {"role": "user", "content": text or "", "ts": _now(), "via": "telegram"}
        if image:
            um["images"] = [image]
        msgs.append(um)
        chat["messages"] = msgs
        save_chat(chat, cid)
    history = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("error") or m.get("interrupted"):
            continue
        if m.get("role") == "user" and ((m.get("content") or "").strip() or m.get("images")):
            history.append({"role": "user", "content": m.get("content") or "", "images": m["images"]}
                           if m.get("images") else {"role": "user", "content": m.get("content")})
        elif m.get("role") == "assistant" and not m.get("pending") and m.get("content"):
            history.append({"role": "assistant", "content": m.get("content")})
    sys_text = str(ui.get("system_prompt") or "").strip()
    if sys_text:
        history.insert(0, {"role": "system", "content": sys_text})
    lang = str(ui.get("ui_lang") or "bg").lower()
    body = {
        "model": model, "messages": history, "stream": False,
        "temperature": ui.get("temperature", 0.6), "top_p": ui.get("top_p", 0.95),
        "frequency_penalty": ui.get("frequency_penalty", 0), "max_tokens": ui.get("max_tokens", 2048),
        "use_kb": bool(ui.get("use_kb", True)), "kb_top_k": ui.get("kb_top_k", 3),
        "lang": lang if lang in ("bg", "en", "ru") else "bg",
        "agent_tools": ui.get("agent_tools", True) is not False,
        "chat_id": cid,
        "voice_chat": voice,
    }
    job = enqueue_job(cid, body, {})
    cond = job["cond"]
    told: set = set()
    deadline = time.time() + 3600
    while True:
        with cond:
            if job.get("status") in ("queued", "running"):
                cond.wait(timeout=1.0)
        if job.get("status") not in ("queued", "running"):
            break
        prog = str(job.get("progress") or "")
        if "одобрение" in prog and prog not in told:
            told.add(prog)
            try:
                on_approval(prog.split("одобрение:", 1)[-1].strip() or prog)
            except Exception:
                pass
        if time.time() > deadline:
            cancel_job(job["id"])
            return "Отговорът отне твърде дълго и беше спрян."
    content = str(job.get("content") or "").strip()
    if job.get("status") == "error":
        return "Грешка: " + str(job.get("error") or content or "неизвестна")
    return content or "(празен отговор)"


def _tg_start() -> None:
    try:
        import telegram_bridge
        telegram_bridge.start({"ask": _tg_ask, "ui": load_ui_settings, "new_chat": _tg_new_chat, "current_model": _tg_current_model,
                               "model_label": _tg_model_label, "model_vision": _tg_model_vision})
    except Exception as e:
        print(f"  telegram -> не стартира: {type(e).__name__}", flush=True)


def main() -> int:
    host = CFG.get("host", "0.0.0.0")
    port = int(CFG.get("port", 8800))
    if online_only() and host in ("0.0.0.0", "::"):
        # When online_only is enabled, default to localhost unless overridden.
        pass
    _ensure_chats_dir()
    agent.init(job_progress=_job_progress, job_stream=_job_stream, local_complete=local_complete,
               default_cloud_model=default_cloud_model, profile_text=profile_text)
    apply_shared_corrections()
    _ensure_worker()
    agent.start_scheduler()
    agent.CHAT_IO_LOCK = CHAT_IO_LOCK
    agent.start_chat_summaries()
    pro_license.start_background()
    _tg_start()
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"kb-proxy listening on http://{host}:{port}/  corrections={len(INDEX.docs)}", flush=True)
    print(f"  chat     -> http://{host}:{port}/", flush=True)
    print(f"  api      -> http://{host}:{port}/v1", flush=True)
    print(f"  chats    -> {CHATS_DIR}", flush=True)
    if online_only():
        print("  jan      -> изключен (само онлайн модели)", flush=True)
    else:
        print(f"  jan      -> {CFG['jan_base']}", flush=True)
    print(f"  models   -> {', '.join(m['id'] for m in configured_models()) or '(няма локални)'}", flush=True)
    try:
        sd = agent.resolve_shared_dir()
        print(f"  shared   -> {sd if sd else '(локална памет, Google Drive не е готов)'}", flush=True)
    except Exception:
        pass
    print(f"  cloud    -> {', '.join(m['id'] for m in agent.cloud_models() if m['available']) or '(няма ключове)'}", flush=True)
    if host in ("0.0.0.0", "::"):
        print("  LAN      -> достъп от домашната мрежа (само 127.x, 10.x, 172.16–31.x, 192.168.x)", flush=True)
    print("  VISION AIgent: агент, памет, задачи по график — включени", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("bye", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
