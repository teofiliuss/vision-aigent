# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""VISION AIgent — минимален MCP клиент (stdio, JSON-RPC 2.0) и управление на плъгините.

- Сървърите са описани в mcp-servers.json (enabled, command, args, env, ключови думи).
  Тайните в env се пишат като {"secret": "mcp.github_token"} и се четат от agent-config.json.
- Сървър се пуска чак при първо ползване, остава жив, при срив се пуска пак; всяко извикване има timeout.
- Инструментите се показват на модела с представка: youtube__get_transcript.
- Само стандартна библиотека.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "mcp-servers.json"
CREATE_NO_WINDOW = 0x08000000
PROTOCOL_VERSION = "2025-06-18"
SEP = "__"

DEFAULT_CONFIG = {
    "result_max_chars": 12000,
    "servers": {
        "youtube": {
            "title": "YouTube", "enabled": False, "pinned": False,
            "description": {"bg": "Чете субтитрите на YouTube видео (и автоматични, на руски/български) за резюме или превод.",
                            "en": "Reads a YouTube video's subtitles (including auto captions, Russian/Bulgarian) for summary or translation.",
                            "ru": "Читает субтитры видео YouTube (включая автоматические, на русском/болгарском) для резюме или перевода."},
            "command": "{python}", "args": ["{here}/mcp_youtube.py"], "env": {},
            "keywords": ["youtube", "youtu.be", "ютуб", "ютьюб", "видео", "клип", "субтитр", "subtitle", "transcript", "video"],
            "read_only_tools": ["*"], "tool_timeout_sec": 90, "start_timeout_sec": 30,
        },
        "browser": {
            "title": "Браузър", "enabled": True, "pinned": False,
            "description": {"bg": "Отваря сайтове в отделен браузър (Edge, свой профил — не пипа твоя Chrome), чете страници, кликва и попълва. Действията, които променят нещо, искат одобрение.",
                            "en": "Opens sites in a separate browser (Edge, own profile — does not touch your Chrome), reads pages, clicks and fills. Actions that change things need approval.",
                            "ru": "Открывает сайты в отдельном браузере (Edge, свой профиль — не трогает ваш Chrome), читает страницы, кликает и заполняет. Действия, меняющие что-либо, требуют одобрения."},
            "command": "{node}", "args": ["{here}/../tools/mcp/node_modules/@playwright/mcp/cli.js",
                                          "--browser", "msedge", "--user-data-dir", "{here}/../tools/mcp/browser-profile",
                                          "--output-dir", "{here}/../tools/mcp/browser-output"],
            "env": {},
            "keywords": ["браузър", "браузер", "browser", "сайт", "site", "website", "отвори", "открой", "кликни", "кликн",
                         "щракни", "попълни", "заполни", "форма", "form", "страниц", "page"],
            "read_only_tools": ["browser_navigate", "browser_navigate_back", "browser_snapshot", "browser_take_screenshot",
                                "browser_console_messages", "browser_network_requests", "browser_wait_for", "browser_tabs",
                                "browser_resize", "browser_find", "browser_hover"],
            "approval_tools": [],
            "tool_timeout_sec": 90, "start_timeout_sec": 60,
        },
        "github": {
            "title": "GitHub", "enabled": True, "pinned": False,
            "description": {"bg": "Хранилища, файлове, issues и pull requests в GitHub. Работи само с токен (панел „API ключове“). Записите искат одобрение.",
                            "en": "Repositories, files, issues and pull requests on GitHub. Works only with a token (API keys panel). Writes need approval.",
                            "ru": "Репозитории, файлы, issues и pull requests на GitHub. Работает только с токеном (панель «API ключи»). Запись требует одобрения."},
            "command": "{here}/../tools/mcp/github/github-mcp-server.exe",
            "args": ["stdio", "--toolsets=default,actions,gists"],
            "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": {"secret": "mcp.github_token"}},
            "requires_secret": "mcp.github_token", "secret_label": "GitHub token",
            "keywords": ["github", "гитхъб", "гитхаб", "repo", "repository", "хранилище", "репозитор", "commit", "комити",
                         "pull request", "issue"],
            "read_only_tools": [], "tool_timeout_sec": 90, "start_timeout_sec": 30,
        },
        "gdrive": {
            "title": "Google Drive", "enabled": False, "pinned": False, "later": True,
            "description": {"bg": "Файлове в Google Drive — по-късно (изключен).",
                            "en": "Google Drive files — later (disabled).",
                            "ru": "Файлы Google Drive — позже (выключен)."},
            "command": "", "args": [], "env": {},
            "keywords": ["google drive", "гугъл драйв", "диск"],
            "read_only_tools": [],
        },
    },
}

_LOCK = threading.RLock()
_SERVERS: dict[str, "Server"] = {}
_HOOKS: dict = {}
_CFG_CACHE: dict = {"mtime": None, "data": None}


def init(**hooks) -> None:
    _HOOKS.update(hooks)
    example = HERE / "mcp-servers.example.json"
    if not CONFIG_FILE.exists() and example.exists():
        CONFIG_FILE.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    elif not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _log(kind: str, **data) -> None:
    fn = _HOOKS.get("log")
    if fn:
        try:
            fn(kind, **data)
        except Exception:
            pass


def _agent_config() -> dict:
    fn = _HOOKS.get("config")
    if fn:
        try:
            return fn() or {}
        except Exception:
            return {}
    try:
        return json.loads((HERE / "agent-config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def load_mcp_config() -> dict:
    try:
        m = CONFIG_FILE.stat().st_mtime
    except OSError:
        m = None
    with _LOCK:
        if _CFG_CACHE["data"] is not None and _CFG_CACHE["mtime"] == m:
            return json.loads(json.dumps(_CFG_CACHE["data"]))
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    if m is not None:
        try:
            saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            for k, v in saved.items():
                if k != "servers":
                    data[k] = v
            for sid, s in (saved.get("servers") or {}).items():
                if isinstance(s, dict):
                    data["servers"].setdefault(sid, {}).update(s)
        except Exception as e:
            _log("mcp_config_error", error=str(e)[:200])
    with _LOCK:
        _CFG_CACHE.update(mtime=m, data=json.loads(json.dumps(data)))
    return data


def save_mcp_config(data: dict) -> None:
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def update_server(sid: str, patch: dict) -> dict | None:
    with _LOCK:
        data = load_mcp_config()
        if sid not in data["servers"]:
            return None
        s = data["servers"][sid]
        for k in ("enabled", "pinned"):
            if k in patch:
                s[k] = bool(patch[k])
        save_mcp_config(data)
    if not s.get("enabled"):
        stop_server(sid)
    _log("mcp_setting", server=sid, enabled=s.get("enabled"), pinned=s.get("pinned"))
    return s


def _python_exe() -> str:
    import sys
    return sys.executable


def _node_exe() -> str:
    cands = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "nodejs" / "node.exe",
             Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "nodejs" / "node.exe"]
    for c in cands:
        if c.is_file():
            return str(c)
    import shutil
    return shutil.which("node") or "node"


def _expand(text: str) -> str:
    return (str(text).replace("{here}", str(HERE).replace("\\", "/"))
            .replace("{python}", _python_exe()).replace("{node}", _node_exe()))


def get_secret(ref: str) -> str:
    cur = _agent_config()
    for part in str(ref).split("."):
        if not isinstance(cur, dict):
            return ""
        cur = cur.get(part)
    return str(cur or "").strip()


def secret_values() -> list[str]:
    out = []
    for s in load_mcp_config()["servers"].values():
        ref = s.get("requires_secret")
        if ref:
            v = get_secret(ref)
            if len(v) >= 8:
                out.append(v)
        for v in (s.get("env") or {}).values():
            if isinstance(v, dict) and v.get("secret"):
                sv = get_secret(v["secret"])
                if len(sv) >= 8 and sv not in out:
                    out.append(sv)
    return out


class MCPError(RuntimeError):
    pass


class Server:
    def __init__(self, sid: str):
        self.sid = sid
        self.proc: subprocess.Popen | None = None
        self.lock = threading.RLock()
        self.next_id = 0
        self.pending: dict[int, dict] = {}
        self.tools: list[dict] = []
        self.info: dict = {}
        self.last_error = ""
        self.started_at: str | None = None
        self.restarts = 0
        self.stderr_tail: list[str] = []

    # ------------------------------------------------------------- process
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _reader(self, proc):
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                mid = msg.get("id")
                if mid is None:
                    continue
                if "method" in msg:  # заявка от сървъра към нас
                    if msg["method"] == "ping":
                        self._write(proc, {"jsonrpc": "2.0", "id": mid, "result": {}})
                    else:
                        self._write(proc, {"jsonrpc": "2.0", "id": mid,
                                           "error": {"code": -32601, "message": "not supported"}})
                    continue
                slot = self.pending.get(mid)
                if slot is not None:
                    slot["msg"] = msg
                    slot["event"].set()
        except Exception:
            pass
        finally:
            for slot in list(self.pending.values()):
                slot["event"].set()

    def _err_reader(self, proc):
        try:
            for raw in proc.stderr:
                t = raw.decode("utf-8", "replace").rstrip()
                if t:
                    self.stderr_tail.append(t[:300])
                    del self.stderr_tail[:-20]
        except Exception:
            pass

    def _write(self, proc, obj: dict) -> None:
        proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def request(self, method: str, params: dict | None, timeout: float) -> dict:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            raise MCPError("сървърът не работи")
        self.next_id += 1
        mid = self.next_id
        slot = {"event": threading.Event(), "msg": None}
        self.pending[mid] = slot
        try:
            self._write(proc, {"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
            if not slot["event"].wait(timeout):
                raise MCPError(f"няма отговор за {int(timeout)} сек ({method})")
            msg = slot["msg"]
            if msg is None:
                raise MCPError("сървърът спря (" + "; ".join(self.stderr_tail[-3:])[:300] + ")")
            if "error" in msg:
                raise MCPError(str((msg.get("error") or {}).get("message") or msg.get("error"))[:400])
            return msg.get("result") or {}
        finally:
            self.pending.pop(mid, None)

    def start(self, cfg: dict) -> None:
        if self.alive():
            return
        self.stop()
        cmd = _expand(cfg.get("command") or "")
        if not cmd:
            raise MCPError("няма зададена команда")
        args = [_expand(a) for a in cfg.get("args") or []]
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        node_dir = str(Path(_node_exe()).parent)
        env["PATH"] = node_dir + os.pathsep + env.get("PATH", "")
        for k, v in (cfg.get("env") or {}).items():
            if isinstance(v, dict) and v.get("secret"):
                env[k] = get_secret(v["secret"])
            else:
                env[k] = _expand(v)
        if self.sid == "browser":
            for a in args:
                if a.endswith("browser-profile") or a.endswith("browser-output"):
                    Path(a).mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            self.proc = subprocess.Popen([cmd] + args, cwd=str(HERE), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=env,
                                         creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
        except OSError as e:
            self.last_error = f"не може да се стартира: {e}"
            raise MCPError(self.last_error)
        proc = self.proc
        threading.Thread(target=self._reader, args=(proc,), daemon=True, name=f"mcp-{self.sid}-out").start()
        threading.Thread(target=self._err_reader, args=(proc,), daemon=True, name=f"mcp-{self.sid}-err").start()
        st = float(cfg.get("start_timeout_sec") or 30)
        try:
            res = self.request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                              "clientInfo": {"name": "vision-ai-chat", "version": "1.0"}}, st)
            self.info = res.get("serverInfo") or {}
            self._write(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            tl = self.request("tools/list", {}, st)
            self.tools = [t for t in tl.get("tools") or [] if isinstance(t, dict) and t.get("name")]
        except Exception as e:
            self.last_error = str(e)[:300]
            self.stop()
            raise
        self.last_error = ""
        self.started_at = datetime.now().isoformat(timespec="seconds")
        _log("mcp_start", server=self.sid, tools=len(self.tools), sec=round(time.time() - t0, 2),
             name=self.info.get("name"), version=self.info.get("version"))

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                if os.name == "nt":  # само дървото на този MCP сървър (напр. отделният Edge на плъгина)
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                                   creationflags=CREATE_NO_WINDOW, timeout=10)
                else:
                    proc.kill()
            except Exception:
                pass


def _server(sid: str) -> Server:
    with _LOCK:
        if sid not in _SERVERS:
            _SERVERS[sid] = Server(sid)
        return _SERVERS[sid]


def stop_server(sid: str) -> None:
    with _LOCK:
        s = _SERVERS.get(sid)
    if s:
        with s.lock:
            s.stop()


def stop_all() -> None:
    for sid in list(_SERVERS):
        stop_server(sid)


def _needs_token(cfg: dict) -> bool:
    ref = cfg.get("requires_secret")
    return bool(ref) and not get_secret(ref)


def ensure_started(sid: str) -> Server:
    cfg = load_mcp_config()["servers"].get(sid)
    if not cfg:
        raise MCPError(f"няма плъгин {sid}")
    if not cfg.get("enabled"):
        raise MCPError(f"плъгинът {cfg.get('title') or sid} е изключен")
    if _needs_token(cfg):
        raise MCPError(f"плъгинът {cfg.get('title') or sid} чака токен")
    s = _server(sid)
    with s.lock:
        if not s.alive():
            if s.started_at:
                s.restarts += 1
                _log("mcp_restart", server=sid, n=s.restarts)
            s.start(cfg)
        return s


# --------------------------------------------------------------- tool names
def split_name(name: str) -> tuple[str, str] | None:
    if SEP not in (name or ""):
        return None
    sid, tool = name.split(SEP, 1)
    if sid in load_mcp_config()["servers"]:
        return sid, tool
    return None


def is_read_only(sid: str, tool: dict) -> bool:
    cfg = load_mcp_config()["servers"].get(sid) or {}
    name = tool.get("name") or ""
    if name in (cfg.get("approval_tools") or []):
        return False
    ro = cfg.get("read_only_tools") or []
    if "*" in ro or name in ro:
        return True
    ann = tool.get("annotations") or {}
    if ann.get("readOnlyHint") is True:
        return True
    if ann.get("readOnlyHint") is False:
        return False
    if sid == "browser":
        return False
    return bool(re.match(r"^(get|list|search|read|describe|download)_", name)) or name in (
        "search_code", "search_repositories", "search_issues", "search_pull_requests", "search_users")


def _spec(sid: str, tool: dict) -> dict:
    schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    if not isinstance(schema, dict) or schema.get("type") != "object":
        schema = {"type": "object", "properties": {}}
    desc = str(tool.get("description") or tool.get("name"))
    if len(desc) > 400:
        desc = desc[:400] + "…"
    ro = is_read_only(sid, tool)
    desc += " [само четене]" if ro else " [иска одобрение от потребителя]"
    return {"type": "function", "function": {"name": f"{sid}{SEP}{tool['name']}", "description": desc, "parameters": schema}}


_YT_RX = re.compile(r"youtube\.com|youtu\.be", re.I)
_URL_RX = re.compile(r"https?://|www\.", re.I)


def relevant_servers(user_text: str, history_text: str = "") -> list[str]:
    """Плъгини, чиито инструменти да се подадат за този въпрос (по ключови думи или закачени)."""
    text = (user_text or "").lower()
    hist = (history_text or "").lower()
    out = []
    for sid, cfg in load_mcp_config()["servers"].items():
        if not cfg.get("enabled") or cfg.get("later") or not cfg.get("command"):
            continue
        if _needs_token(cfg):
            continue
        if cfg.get("pinned"):
            out.append(sid)
            continue
        kws = [str(k).lower() for k in cfg.get("keywords") or []]
        hit = any(k in text for k in kws)
        if not hit and sid == "browser" and _URL_RX.search(text) and not _YT_RX.search(text):
            hit = True
        if not hit and hist and any(k in hist for k in kws):
            # продължение на разговор, в който вече е ползван плъгинът (напр. „а сега кликни…“)
            hit = True
        if hit:
            out.append(sid)
    return out


def tools_for(user_text: str, history_text: str = "") -> list[dict]:
    specs = []
    for sid in relevant_servers(user_text, history_text):
        try:
            s = ensure_started(sid)
        except Exception as e:
            _log("mcp_start_error", server=sid, error=str(e)[:200])
            continue
        for t in s.tools:
            specs.append(_spec(sid, t))
    return specs


def _result_text(res: dict) -> str:
    parts = []
    for c in res.get("content") or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "text":
            parts.append(str(c.get("text") or ""))
        elif c.get("type") == "image":
            parts.append("[изображение от плъгина — не се показва на текстовия модел]")
        elif c.get("type") == "resource":
            r = c.get("resource") or {}
            parts.append(str(r.get("text") or f"[ресурс {r.get('uri') or ''}]"))
    if not parts and res.get("structuredContent") is not None:
        parts.append(json.dumps(res["structuredContent"], ensure_ascii=False))
    text = "\n".join(parts).strip()
    if res.get("isError"):
        text = "Грешка от плъгина: " + text
    return text or "(празен резултат)"


def call_tool(name: str, args: dict, ctx: dict, approve) -> str:
    sp = split_name(name)
    if not sp:
        return f"Непознат инструмент: {name}"
    sid, tool = sp
    cfg = load_mcp_config()["servers"].get(sid) or {}
    try:
        s = ensure_started(sid)
    except Exception as e:
        return f"Плъгинът {cfg.get('title') or sid} не е достъпен: {e}"
    tdef = next((t for t in s.tools if t.get("name") == tool), None)
    if tdef is None:
        return f"Плъгинът {cfg.get('title') or sid} няма инструмент {tool}."
    if not is_read_only(sid, tdef):
        shown = json.dumps(args or {}, ensure_ascii=False)
        ok = approve(name, args or {}, f"{cfg.get('title') or sid}: {tool} {shown[:300]}",
                     ctx["origin"], ctx["timeout"], ctx.get("job"))
        if not ok:
            return "Потребителят не разреши действието (или изтече времето за одобрение)."
    timeout = float(cfg.get("tool_timeout_sec") or 90)
    with s.lock:
        try:
            if not s.alive():
                s.start(cfg)
            res = s.request("tools/call", {"name": tool, "arguments": args or {}}, timeout)
        except MCPError as e:
            if not s.alive():  # срив — още един опит след рестарт
                try:
                    s.restarts += 1
                    s.start(cfg)
                    res = s.request("tools/call", {"name": tool, "arguments": args or {}}, timeout)
                except Exception as e2:
                    s.last_error = str(e2)[:300]
                    return f"Грешка от плъгина {cfg.get('title') or sid}: {e2}"
            else:
                return f"Грешка от плъгина {cfg.get('title') or sid}: {e}"
    text = _result_text(res)
    limit = int(load_mcp_config().get("result_max_chars") or 12000)
    if len(text) > limit:
        text = text[:limit] + f"\n… (резултатът е съкратен до {limit} знака от {len(text)})"
    return text


def label_for(name: str) -> str:
    sp = split_name(name)
    if not sp:
        return name
    sid, tool = sp
    icon = {"youtube": "▶️", "browser": "🧭", "github": "🐙", "gdrive": "📁"}.get(sid, "🔌")
    title = (load_mcp_config()["servers"].get(sid) or {}).get("title") or sid
    return f"{icon} {title}: {tool}"


def status() -> dict:
    data = load_mcp_config()
    rows = []
    for sid, cfg in data["servers"].items():
        s = _SERVERS.get(sid)
        running = bool(s and s.alive())
        if cfg.get("later"):
            state = "later"
        elif not cfg.get("enabled"):
            state = "disabled"
        elif _needs_token(cfg):
            state = "needs_token"
        elif s and s.last_error and not running:
            state = "error"
        elif running:
            state = "running"
        else:
            state = "stopped"
        rows.append({"id": sid, "title": cfg.get("title") or sid, "description": cfg.get("description") or {},
                     "enabled": bool(cfg.get("enabled")), "pinned": bool(cfg.get("pinned")), "state": state,
                     "later": bool(cfg.get("later")), "needs_token": bool(cfg.get("requires_secret")),
                     "has_token": bool(cfg.get("requires_secret")) and not _needs_token(cfg),
                     "tools": len(s.tools) if s and running else 0,
                     "server": (s.info if s else {}) or {}, "error": (s.last_error if s else ""),
                     "started_at": s.started_at if s else None, "restarts": s.restarts if s else 0})
    return {"ok": True, "plugins": rows}


def secrets_status() -> dict:
    tok = get_secret("mcp.github_token")
    return {"github_has_token": bool(tok), "github_hint": ("…" + tok[-4:]) if len(tok) >= 12 else ""}
