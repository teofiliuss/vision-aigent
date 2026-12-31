# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Локални модели през LM Studio (без прозорец): сървър, зареждане и освобождаване на паметта."""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
NOWIN = 0x08000000
LOCK = threading.RLock()          # държи се, докато локалният модел зарежда или отговаря
STATE = {"msg": "", "loaded": False}
_STARTED_SERVER = False
_SEQ = 0


class LocalError(RuntimeError):
    pass


def _lms(p: dict) -> str:
    return os.path.expandvars(str(p.get("lms_path") or r"%USERPROFILE%\.lmstudio\bin\lms.exe"))


def _run(p: dict, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
    exe = _lms(p)
    if not Path(exe).exists():
        raise LocalError("LM Studio не е намерен (липсва lms.exe).")
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, creationflags=NOWIN, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise LocalError("LM Studio не отговори навреме (" + " ".join(args[:2]) + ").")


def _server_up(p: dict) -> bool:
    try:
        with urllib.request.urlopen(str(p["base"]).rstrip("/") + "/models", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _loaded(p: dict) -> list:
    r = _run(p, "ps", "--json", timeout=30)
    try:
        rows = json.loads(r.stdout or "[]")
    except ValueError:
        return []
    return rows if isinstance(rows, list) else []


def _is_ours(row: dict, key: str) -> bool:
    k = key.lower()
    if str(row.get("identifier") or "") == "vision-local":
        return True
    return any(k in str(row.get(f) or "").lower() for f in ("modelKey", "identifier", "path"))


def _free_router() -> None:
    """Сваля моделите, заредени в локалния llama.cpp рутер (1338), за да не стоят два модела в RAM."""
    try:
        cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
        base = str(cfg.get("jan_base") or "")
        if ":1338" not in base:
            return
        root = base.rstrip("/")
        root = root[:-3] if root.endswith("/v1") else root
        hdr = {"Authorization": "Bearer " + str(cfg.get("jan_api_key") or "local"), "Content-Type": "application/json"}
        with urllib.request.urlopen(urllib.request.Request(root + "/models", headers=hdr), timeout=3) as r:
            rows = json.loads(r.read().decode("utf-8", "replace")).get("data") or []
        for m in rows:
            if (m.get("status") or {}).get("value") in ("loaded", "loading", "sleeping"):
                req = urllib.request.Request(root + "/models/unload", headers=hdr, method="POST",
                                             data=json.dumps({"model": m.get("id")}).encode("utf-8"))
                urllib.request.urlopen(req, timeout=20).read()
    except Exception:
        pass


def _ensure(p: dict, label: str, on_wait=None) -> str:
    """Пуска сървъра и зарежда модела, ако трябва. Връща идентификатора за заявките. Вика се под LOCK."""
    global _STARTED_SERVER

    def say(text: str):
        STATE["msg"] = text
        if on_wait:
            try:
                on_wait(text)
            except Exception:
                pass

    key = str(p.get("lms_model") or "")
    try:
        if not _server_up(p):
            say("⏳ Пускам локалния сървър на LM Studio (без прозорец)…")
            _run(p, "server", "start", "--port", str(urlparse(p["base"]).port or 1234), timeout=90)
            for _ in range(30):
                if _server_up(p):
                    break
                time.sleep(1)
            else:
                raise LocalError("Сървърът на LM Studio не тръгна. Отворете LM Studio веднъж и опитайте пак.")
            _STARTED_SERVER = True
        rows = _loaded(p)
        for row in rows:
            if _is_ours(row, key):       # вече зареден (и от прозореца на LM Studio) - не зареждаме втори път
                STATE.update(msg="", loaded=True)
                return str(row.get("identifier") or key)
        say(f"⏳ Зареждам {label} в паметта — това отнема 1–2 минути…")
        _free_router()
        if rows:
            _run(p, "unload", "--all", timeout=60)
        r = _run(p, "load", key, "-y", "--context-length", str(int(p.get("context_length") or 8192)),
                 "--identifier", "vision-local", "--ttl", str(int(p.get("ttl_sec") or 3600)), timeout=600)
        if r.returncode != 0:
            tail = (r.stderr or r.stdout or "").strip()[-300:]
            raise LocalError(f"{label} не се зареди (вероятно няма достатъчно свободна памет). {tail}")
        STATE.update(msg="", loaded=True)
        return "vision-local"
    except LocalError:
        STATE.update(msg="", loaded=False)
        raise


@contextlib.contextmanager
def session(p: dict, label: str, on_wait=None):
    with LOCK:
        ident = _ensure(p, label, on_wait)
        if on_wait:
            on_wait(f"🤔 {label} мисли… (на този компютър отнема повече време)")
        yield ident


def release(providers: list) -> None:
    """Освобождава паметта: сваля нашия модел; спира сървъра само ако Вижън чат го е пуснал."""
    global _STARTED_SERVER
    with LOCK:
        STATE.update(msg="", loaded=False)
        for p in providers:
            try:
                if not _server_up(p):
                    continue
                for row in _loaded(p):
                    if _is_ours(row, str(p.get("lms_model") or "")):
                        _run(p, "unload", str(row.get("identifier")), timeout=60)
                if _STARTED_SERVER and not _loaded(p):
                    _run(p, "server", "stop", timeout=60)
                    _STARTED_SERVER = False
            except Exception:
                pass


def select(provider: dict | None, label: str, providers: list) -> None:
    """Извиква се при смяна на модела в менюто: зарежда или освобождава на заден план."""
    global _SEQ
    _SEQ += 1
    seq = _SEQ

    def work():
        with LOCK:
            if seq != _SEQ:
                return
            if provider is None:
                release(providers)
                return
            try:
                _ensure(provider, label)
            except Exception as e:
                STATE.update(msg="⚠ " + str(e)[:300], loaded=False)

    threading.Thread(target=work, name="local-llm-select", daemon=True).start()
