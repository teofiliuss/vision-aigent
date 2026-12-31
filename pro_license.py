# -*- coding: utf-8 -*-
"""VISION AIgent — Pro лиценз (Lemon Squeezy License API), зареждане и обновяване на Pro модула.

© 2026 Сашо Ламбрев Николов — VISION AIgent
Основната програма е под GNU AGPL-3.0 (виж LICENSE). / The core program is under GNU AGPL-3.0 (see LICENSE).

- Активиране / проверка / деактивиране чрез публичния License API на Lemon Squeezy
  (https://api.lemonsqueezy.com/v1/licenses/...), без таен API ключ.
- Лицензът се пази локално в pro-license.json (никога не се качва в хранилището).
- Офлайн работа: до GRACE_DAYS дни след последната успешна проверка.
- Pro модулът стои в папка pro/ (извън публичното хранилище) и се обновява най-много веднъж дневно
  от сървъра за обновления (Cloudflare Worker), като предишната версия се пази като резервно копие.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LICENSE_PATH = HERE / "pro-license.json"      # локален, в .gitignore
CONFIG_PATH = HERE / "pro-config.json"        # локален, в .gitignore (по избор)
CONFIG_EXAMPLE = HERE / "pro-config.example.json"
PRO_DIR = HERE / "pro"
PRO_BUNDLE = PRO_DIR / "vision-pro.js"
PRO_META = PRO_DIR / "pro-version.json"
PRO_BACKUP = HERE / "backups" / "pro"

LS_BASE = "https://api.lemonsqueezy.com/v1/licenses/"
GRACE_DAYS = 14
REVALIDATE_EVERY = 24 * 3600
PRO_CHECK_EVERY = 24 * 3600
MAX_BUNDLE_BYTES = 5 * 1024 * 1024
USER_AGENT = "VisionAIChat-Pro/1.0"

DEFAULT_PRO_CONFIG = {
    # Попълнете след създаване на продукта в Lemon Squeezy (0 = не се проверява).
    "store_id": 0,
    "product_id": 0,
    "variant_id": 0,
    # Линк за покупка (бутонът „Купи VISION AIgent Pro“). Празно = бутонът е само текст.
    "buy_url": "",
    # Адрес на Cloudflare Worker за Pro обновления. Празно = без автоматични Pro обновления.
    "update_url": "",
    "grace_days": GRACE_DAYS,
}

_LOCK = threading.RLock()
_KEY_RE = re.compile(r"^[A-Za-z0-9\-]{8,128}$")


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except Exception:
        pass


def load_config() -> dict:
    cfg = dict(DEFAULT_PRO_CONFIG)
    for p in (CONFIG_EXAMPLE, CONFIG_PATH):
        if p.exists():
            cfg.update({k: v for k, v in _read_json(p).items() if not str(k).startswith("_")})
    try:
        cfg["grace_days"] = max(0, min(60, int(cfg.get("grace_days") or GRACE_DAYS)))
    except Exception:
        cfg["grace_days"] = GRACE_DAYS
    return cfg


def _load_license() -> dict:
    return _read_json(LICENSE_PATH) if LICENSE_PATH.exists() else {}


def _mask(key: str) -> str:
    key = str(key or "")
    if len(key) <= 8:
        return "****" if key else ""
    return key[:4] + "…" + key[-4:]


def _instance_name() -> str:
    try:
        host = socket.gethostname() or "pc"
    except Exception:
        host = "pc"
    return ("VISION AIgent @ " + host)[:100]


# ── Lemon Squeezy License API ──────────────────────────────────────────────
class NetworkError(Exception):
    pass


def ls_call(action: str, params: dict, base: str | None = None, timeout: float = 12.0) -> tuple[int, dict]:
    """POST form-urlencoded към License API. Връща (HTTP код, JSON). NetworkError при липса на връзка."""
    url = (base or os.environ.get("VISION_LS_API_BASE") or LS_BASE) + action
    data = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "User-Agent": USER_AGENT,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(1024 * 1024).decode("utf-8", "replace")
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
        try:
            body = e.read(1024 * 1024).decode("utf-8", "replace")
        except Exception:
            body = ""
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
        raise NetworkError(str(e)) from e
    try:
        obj = json.loads(body) if body else {}
    except Exception:
        obj = {}
    return code, obj if isinstance(obj, dict) else {}


def _product_ok(resp: dict, cfg: dict) -> bool:
    meta = resp.get("meta") or {}
    for field in ("store_id", "product_id", "variant_id"):
        try:
            want = int(cfg.get(field) or 0)
        except Exception:
            want = 0
        if want and int(meta.get(field) or 0) != want:
            return False
    return True


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(float(ts)).isoformat(timespec="seconds")
    except Exception:
        return None


def activate(key: str) -> dict:
    key = str(key or "").strip()
    if not _KEY_RE.match(key):
        return {"ok": False, "error": "Невалиден формат на Pro ключа. / Invalid Pro key format."}
    cfg = load_config()
    with _LOCK:
        lic = _load_license()
        if lic.get("license_key") == key and lic.get("instance_id") and lic.get("activated"):
            return validate(force=True)
        try:
            code, resp = ls_call("activate", {"license_key": key, "instance_name": _instance_name()})
        except NetworkError:
            return {"ok": False, "error": "Няма връзка с услугата за лицензи. Проверете интернета. / License service unreachable."}
        if not resp.get("activated"):
            err = resp.get("error") or f"HTTP {code}"
            return {"ok": False, "error": _translate_error(err)}
        if not _product_ok(resp, cfg):
            inst = (resp.get("instance") or {}).get("id")
            if inst:
                try:
                    ls_call("deactivate", {"license_key": key, "instance_id": inst})
                except NetworkError:
                    pass
            return {"ok": False, "error": "Този ключ не е за VISION AIgent Pro. / This key is not for VISION AIgent Pro."}
        inst = resp.get("instance") or {}
        lk = resp.get("license_key") or {}
        lic = {
            "license_key": key,
            "instance_id": inst.get("id") or "",
            "instance_name": inst.get("name") or "",
            "activated": True,
            "status": lk.get("status") or "active",
            "activated_at": _now(),
            "last_validated": _now(),
            "last_check": _now(),
            "last_error": "",
            "product_name": (resp.get("meta") or {}).get("product_name") or "",
        }
        _write_json(LICENSE_PATH, lic)
    _start_pro_update_async(force=True)
    return dict(status(), ok=True, message="activated")


def _translate_error(err: str) -> str:
    table = {
        "license_key not found.": "Ключът не е намерен. / License key not found.",
        "This license key is disabled.": "Ключът е деактивиран от продавача. / This license key is disabled.",
        "This license key is expired.": "Ключът е изтекъл. / This license key is expired.",
        "This license key has reached the activation limit.": "Ключът е активиран на максималния брой компютри. Деактивирайте го на друг компютър. / Activation limit reached.",
        "instance_id not found.": "Активацията на този компютър вече не съществува. / Instance not found.",
    }
    return table.get(str(err), str(err))


def validate(force: bool = False) -> dict:
    """Проверява лиценза онлайн (най-много веднъж дневно, освен force). При липса на мрежа пази grace периода."""
    cfg = load_config()
    with _LOCK:
        lic = _load_license()
        if not lic.get("license_key") or not lic.get("activated"):
            return dict(status(), ok=True)
        if not force and _now() - float(lic.get("last_check") or 0) < REVALIDATE_EVERY:
            return dict(status(), ok=True)
        lic["last_check"] = _now()
        try:
            code, resp = ls_call("validate", {"license_key": lic["license_key"], "instance_id": lic.get("instance_id") or ""})
        except NetworkError:
            lic["last_error"] = "offline"
            _write_json(LICENSE_PATH, lic)
            return dict(status(), ok=True)
        if resp.get("valid") and _product_ok(resp, cfg):
            lic["last_validated"] = _now()
            lic["last_error"] = ""
            lic["status"] = (resp.get("license_key") or {}).get("status") or "active"
        elif code >= 500 or code == 429:
            lic["last_error"] = f"server {code}"
        else:
            lic["activated"] = False
            lic["last_error"] = _translate_error(resp.get("error") or ("wrong product" if resp.get("valid") else f"HTTP {code}"))
        _write_json(LICENSE_PATH, lic)
    return dict(status(), ok=True)


def deactivate() -> dict:
    with _LOCK:
        lic = _load_license()
        if not lic.get("license_key"):
            return dict(status(), ok=True, message="no key")
        warning = ""
        if lic.get("instance_id"):
            try:
                code, resp = ls_call("deactivate", {"license_key": lic["license_key"], "instance_id": lic["instance_id"]})
                if not resp.get("deactivated") and resp.get("error") not in ("instance_id not found.", "license_key not found."):
                    warning = _translate_error(resp.get("error") or f"HTTP {code}")
            except NetworkError:
                warning = "Няма връзка — активацията ще остане заета в Lemon Squeezy. / Offline: the activation stays used."
        # Пазим записа като резервно копие, вместо да го трием.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        PRO_BACKUP.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(LICENSE_PATH, PRO_BACKUP / f"pro-license-deactivated-{stamp}.json")
        except Exception:
            pass
        lic.update({"activated": False, "deactivated_at": _now(), "instance_id": "", "last_error": warning})
        _write_json(LICENSE_PATH, lic)
    st = status()
    st.update({"ok": True, "message": "deactivated"})
    if warning:
        st["warning"] = warning
    return st



# ── 24-часов пробен период на анимираното лице ─────────────────────────────
# Първото пускане се записва на две места. Ако едното липсва, се възстановява от другото.
# Ако и двете съществуват, важи по-ранният момент. Нулирането е възможно, но не е тривиално.
TRIAL_SECONDS = 24 * 3600

def _trial_paths() -> list[Path]:
    paths = [HERE / "agent" / ".vf-session"]
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        paths.append(Path(base) / "VisionAIChat" / ".cache-meta")
    else:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        paths.append(Path(base) / "vision-ai-chat" / ".cache-meta")
    return paths

def _read_trial_ts(path: Path) -> float | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        ts = float(data.get("t") or 0)
        return ts if ts > 0 else None
    except Exception:
        return None

def _write_trial_ts(path: Path, ts: float) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps({"t": ts, "v": 1}), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:
        pass

def trial_state() -> dict:
    """Записва първото пускане и връща състоянието на 24-часовия пробен период."""
    with _LOCK:
        paths = _trial_paths()
        found = [(p, _read_trial_ts(p)) for p in paths]
        stamps = [ts for _, ts in found if ts]
        if not stamps:
            start = _now()
        else:
            start = min(stamps)
        for p, ts in found:
            if ts != start:
                _write_trial_ts(p, start)
        elapsed = max(0.0, _now() - start)
        left = max(0.0, TRIAL_SECONDS - elapsed)
        return {
            "trial_started": _iso(start),
            "trial_active": left > 0,
            "trial_expired": left <= 0,
            "trial_seconds_left": int(left),
            "trial_hours_left": round(left / 3600, 2),
        }

def pro_active() -> tuple[bool, dict]:
    cfg = load_config()
    lic = _load_license()
    info = {"offline": False, "grace_days_left": None}
    if not lic.get("license_key") or not lic.get("activated"):
        return False, info
    age = _now() - float(lic.get("last_validated") or 0)
    grace = cfg["grace_days"] * 86400
    if age <= grace:
        info["offline"] = lic.get("last_error") == "offline"
        info["grace_days_left"] = max(0, min(cfg["grace_days"], int(-(-(grace - age) // 86400))))
        return True, info
    return False, info


def bundle_info() -> dict:
    meta = _read_json(PRO_META) if PRO_META.exists() else {}
    ok = PRO_BUNDLE.is_file() and PRO_BUNDLE.stat().st_size > 0
    if ok and meta.get("sha256"):
        try:
            ok = hashlib.sha256(PRO_BUNDLE.read_bytes()).hexdigest() == meta["sha256"]
        except Exception:
            ok = False
    return {"available": bool(ok), "version": str(meta.get("version") or "") if ok else ""}


def core_version() -> str:
    try:
        return (HERE / "VERSION").read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def status() -> dict:
    cfg = load_config()
    lic = _load_license()
    active, info = pro_active()
    b = bundle_info()
    out = {
        "ok": True,
        "has_key": bool(lic.get("license_key")),
        "key_masked": _mask(lic.get("license_key") or ""),
        "pro_active": active,
        "offline": info["offline"],
        "grace_days_left": info["grace_days_left"] if active else None,
        "grace_days": cfg["grace_days"],
        "last_validated": _iso(lic.get("last_validated")),
        "last_error": lic.get("last_error") or "",
        "bundle_available": b["available"],
        "pro_version": b["version"],
        "buy_url": str(cfg.get("buy_url") or ""),
        "core_version": core_version(),
        "edition": "pro" if active and b["available"] else "free",
    }
    tr = trial_state()
    out.update(tr)
    out["animation_allowed"] = bool(active or tr["trial_active"])
    if not active and tr["trial_active"]:
        out["edition"] = "trial"
    if not active and lic.get("license_key") and lic.get("activated"):
        out["last_error"] = out["last_error"] or "grace period expired"
    return out


def animation_allowed() -> bool:
    active, _ = pro_active()
    if active:
        return True
    return bool(trial_state().get("trial_active"))


def bundle_path() -> Path | None:
    """Pro bundle is served for an active license, and during the 24-hour trial."""
    if animation_allowed() and bundle_info()["available"]:
        return PRO_BUNDLE
    return None


# ── Pro обновления ─────────────────────────────────────────────────────────
def _http_json(url: str, payload: dict, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(MAX_BUNDLE_BYTES + 65536).decode("utf-8"))


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:4]) or (0,)


def install_bundle(bundle: str, version: str, sha256: str) -> dict:
    data = bundle.encode("utf-8")
    if len(data) > MAX_BUNDLE_BYTES:
        return {"ok": False, "error": "bundle too large"}
    digest = hashlib.sha256(data).hexdigest()
    if sha256 and digest != str(sha256).lower():
        return {"ok": False, "error": "sha256 mismatch"}
    if "VisionFaceHost" not in bundle:
        return {"ok": False, "error": "not a VISION AIgent Pro bundle"}
    PRO_DIR.mkdir(parents=True, exist_ok=True)
    if PRO_BUNDLE.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = PRO_BACKUP / stamp
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PRO_BUNDLE, dest / "vision-pro.js")
        if PRO_META.exists():
            shutil.copy2(PRO_META, dest / "pro-version.json")
    tmp = PRO_DIR / "vision-pro.js.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, PRO_BUNDLE)
    _write_json(PRO_META, {"version": str(version), "sha256": digest, "installed_at": _iso(_now())})
    return {"ok": True, "version": str(version)}


def check_pro_update(force: bool = False) -> dict:
    cfg = load_config()
    url = str(cfg.get("update_url") or "").strip()
    active, _ = pro_active()
    if not active:
        return {"ok": False, "skipped": "no active license"}
    if not url or "YOUR-" in url:
        return {"ok": False, "skipped": "update_url not configured"}
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
        return {"ok": False, "skipped": "update_url must be https"}
    with _LOCK:
        lic = _load_license()
        if not force and _now() - float(lic.get("pro_last_check") or 0) < PRO_CHECK_EVERY:
            return {"ok": True, "skipped": "checked recently"}
        lic["pro_last_check"] = _now()
        _write_json(LICENSE_PATH, lic)
    current = bundle_info()["version"]
    try:
        resp = _http_json(url.rstrip("/") + "/v1/pro/latest", {
            "license_key": lic.get("license_key"), "instance_id": lic.get("instance_id") or "",
            "current_version": current})
    except Exception as e:
        return {"ok": False, "error": f"update server unreachable: {type(e).__name__}"}
    if not isinstance(resp, dict) or not resp.get("ok"):
        return {"ok": False, "error": str((resp or {}).get("error") or "bad response")}
    latest = str(resp.get("version") or "")
    if not latest or not resp.get("bundle"):
        return {"ok": True, "version": latest or current, "updated": False}
    if current and _version_tuple(latest) <= _version_tuple(current):
        return {"ok": True, "version": current, "updated": False}
    res = install_bundle(str(resp["bundle"]), latest, str(resp.get("sha256") or ""))
    res["updated"] = bool(res.get("ok"))
    return res


def _start_pro_update_async(force: bool = False) -> None:
    def run():
        try:
            validate(force=False)
        except Exception:
            pass
        try:
            r = check_pro_update(force=force)
            if r.get("updated"):
                print(f"  pro      -> обновен Pro модул {r.get('version')}", flush=True)
        except Exception:
            pass
    threading.Thread(target=run, name="vision-pro-update", daemon=True).start()


def start_background() -> None:
    """При стартиране: проверка на лиценза и Pro обновление (всяко най-много веднъж дневно)."""
    _start_pro_update_async(force=False)
