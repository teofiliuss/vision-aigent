# -*- coding: utf-8 -*-
"""VISION AIgent — проверка за нова версия в GitHub Releases и предпазливо обновяване.

© 2026 Сашо Ламбрев Николов — VISION AIgent
Основната програма е под GNU AGPL-3.0 (виж LICENSE). / The core program is under GNU AGPL-3.0 (see LICENSE).

Правила:
- Само известява; обновява само когато потребителят натисне „Обнови сега“.
- Преди подмяна прави резервно копие на всички файлове, които ще бъдат подменени.
- Подменя само програмни файлове от списъка PROGRAM_FILES / PROGRAM_DIRS. Никога не пипа
  разговори, памет, настройки, ключове, лиценз, pro/ и резервни копия, и никога не трие файлове.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
REPO = "teofiliuss/vision-aigent"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
STATE_PATH = HERE / "update-state.json"
BACKUP_ROOT = HERE / "backups" / "updates"
CHECK_EVERY = 6 * 3600
MAX_ZIP = 60 * 1024 * 1024

PROGRAM_FILES = {
    "chat.html", "kb-proxy.py", "agent.py", "kb.py", "localllm.py", "mcp_client.py", "mcp_youtube.py",
    "start_chat.py", "stt.py", "telegram_bridge.py", "voice.py", "pro_license.py", "updater.py",
    "requirements.txt", "README.md", "CHANGELOG.md", "LICENSE", "NOTICE", "VERSION",
    "config.example.json", "agent-config.example.json", "mcp-servers.example.json", "pro-config.example.json",
    "LICENSE-EXCEPTION.md",
}
PROGRAM_DIRS = ("static/", "skills/")
ALLOWED_DOWNLOAD_HOSTS = ("github.com", "codeload.github.com", "objects.githubusercontent.com")

_lock = threading.Lock()
_cache: dict = {}


def current_version() -> str:
    try:
        return (HERE / "VERSION").read_text(encoding="utf-8").strip() or "0"
    except Exception:
        return "0"


def _vt(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:4]) or (0,)


def _read_state() -> dict:
    try:
        d = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_state(d: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _get(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "VisionAIChat-Updater"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read(limit + 1)


def check(force: bool = False) -> dict:
    cur = current_version()
    with _lock:
        st = _read_state()
        if not force and _cache and time.time() - float(_cache.get("checked_at") or 0) < CHECK_EVERY:
            return dict(_cache)
        if not force and st and time.time() - float(st.get("checked_at") or 0) < CHECK_EVERY:
            _cache.clear()
            _cache.update(st)
            return dict(st)
        info = {"ok": True, "current": cur, "latest": "", "update_available": False, "url": "", "zip_url": "",
                "checked_at": time.time(), "error": ""}
        try:
            rel = json.loads(_get(API_LATEST, 2 * 1024 * 1024).decode("utf-8"))
            if rel.get("draft") or rel.get("prerelease"):
                raise ValueError("no stable release")
            latest = str(rel.get("tag_name") or "").lstrip("vV")
            info["latest"] = latest
            info["url"] = str(rel.get("html_url") or f"https://github.com/{REPO}/releases")
            info["zip_url"] = str(rel.get("zipball_url") or "")
            info["update_available"] = bool(latest) and _vt(latest) > _vt(cur)
        except urllib.error.HTTPError as e:
            info["error"] = "no releases" if e.code == 404 else f"HTTP {e.code}"
        except Exception as e:
            info["error"] = type(e).__name__
        _write_state(info)
        _cache.clear()
        _cache.update(info)
        return dict(info)


def _safe_member(name: str) -> str | None:
    """Маха горната папка на архива и проверява дали файлът е програмен."""
    parts = PurePosixPath(name).parts
    if len(parts) < 2 or ".." in parts or name.startswith("/"):
        return None
    rel = "/".join(parts[1:])
    if rel in PROGRAM_FILES:
        return rel
    if rel.startswith(PROGRAM_DIRS) and not rel.endswith("/"):
        if Path(rel).suffix.lower() in (".jpg", ".jpeg", ".png", ".webp", ".svg", ".css", ".js", ".ico", ".md", ".txt"):
            return rel
    if rel in PRO_BUNDLE_FILES:
        return rel
    return None


PRO_BUNDLE_FILES = ("pro/vision-pro.js", "pro/pro-version.json", "pro/LICENSE-PRO.txt")


def _pro_bundle_version(meta: bytes | None) -> tuple:
    try:
        return _vt(str(json.loads((meta or b"{}").decode("utf-8", "replace")).get("version") or "0"))
    except Exception:
        return (0,)


def install() -> dict:
    info = check(force=True)
    if not info.get("update_available"):
        return {"ok": False, "error": "Няма нова версия. / No new version."}
    zip_url = info.get("zip_url") or ""
    host = urllib.parse.urlparse(zip_url).hostname or ""
    if not zip_url.startswith("https://") or host not in ALLOWED_DOWNLOAD_HOSTS:
        return {"ok": False, "error": "Невалиден адрес за изтегляне. / Invalid download URL."}
    try:
        data = _get(zip_url, MAX_ZIP)
    except Exception as e:
        return {"ok": False, "error": f"Изтеглянето не успя ({type(e).__name__})."}
    if len(data) > MAX_ZIP:
        return {"ok": False, "error": "Архивът е твърде голям."}
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return {"ok": False, "error": "Повреден архив."}
    files: dict[str, bytes] = {}
    for m in zf.infolist():
        if m.is_dir():
            continue
        rel = _safe_member(m.filename)
        if rel and m.file_size <= MAX_ZIP:
            files[rel] = zf.read(m)
    if "chat.html" not in files or "kb-proxy.py" not in files or "VERSION" not in files:
        return {"ok": False, "error": "Архивът не изглежда като VISION AIgent."}
    new_ver = files["VERSION"].decode("utf-8", "replace").strip()
    if _vt(new_ver) <= _vt(current_version()):
        return {"ok": False, "error": "Версията в изданието не е по-нова."}
    # Проверка на синтаксиса на Python файловете преди подмяна.
    for rel, content in files.items():
        if rel.endswith(".py"):
            try:
                compile(content.decode("utf-8"), rel, "exec")
            except Exception as e:
                return {"ok": False, "error": f"Грешка в {rel}: {e}"}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = BACKUP_ROOT / f"{stamp}-v{current_version()}"
    backup.mkdir(parents=True, exist_ok=True)
    changed = []
    with _lock:
        for rel in sorted(files):
            dst = HERE / rel
            if dst.exists():
                b = backup / rel
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, b)
        # Bundled Pro module: install only if missing or older than the copy in this release.
        # A newer Pro module received from the Pro update server is never replaced by an older bundled copy.
        bundled_pro = files.get("pro/vision-pro.js")
        if bundled_pro is not None:
            installed = HERE / "pro" / "vision-pro.js"
            installed_meta = HERE / "pro" / "pro-version.json"
            keep = installed.exists() and installed_meta.exists() and \
                _pro_bundle_version(installed_meta.read_bytes()) >= _pro_bundle_version(files.get("pro/pro-version.json"))
            if keep or b"VisionFaceHost" not in bundled_pro:
                for rel in PRO_BUNDLE_FILES:
                    files.pop(rel, None)
        for rel, content in sorted(files.items()):
            dst = HERE / rel
            if rel in PRO_BUNDLE_FILES and dst.exists():
                b = backup / rel
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, b)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".update-tmp")
            tmp.write_bytes(content)
            os.replace(tmp, dst)
            changed.append(rel)
    _cache.clear()
    return {"ok": True, "version": new_ver, "backup": str(backup), "files": changed,
            "restart_required": True}
