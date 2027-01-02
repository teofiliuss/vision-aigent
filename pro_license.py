# -*- coding: utf-8 -*-
"""VISION AIgent — Pro лиценз (Polar License Key API), зареждане и обновяване на Pro модула.

© 2026 Сашо Ламбрев Николов — VISION AIgent
Основната програма е под GNU AGPL-3.0 (виж LICENSE). / The core program is under GNU AGPL-3.0 (see LICENSE).

- Активиране / проверка / деактивиране чрез публичния License Key API на Polar
  (/v1/customer-portal/license-keys/...), без таен API ключ.
- Лицензът се пази локално в pro-license.json (никога не се качва в хранилището).
- Офлайн работа: до GRACE_DAYS дни след последната успешна проверка.
- Pro модулът стои в папка pro/ (извън публичното хранилище) и се обновява най-много веднъж дневно
  от сървъра за обновления (Cloudflare Worker), като предишната версия се пази като резервно копие.
"""
from __future__ import annotations

import hashlib
import http.client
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
import uuid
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

POLAR_BASE = "https://api.polar.sh"
POLAR_SANDBOX_BASE = "https://sandbox-api.polar.sh"
POLAR_API_VERSION = "2026-10"
GRACE_DAYS = 14
REVALIDATE_EVERY = 24 * 3600
PRO_CHECK_EVERY = 24 * 3600
MAX_BUNDLE_BYTES = 5 * 1024 * 1024
USER_AGENT = "VisionAIChat-Pro/1.0"

DEFAULT_PRO_CONFIG = {
    "polar_organization_id": "4493b113-0e99-4c33-9d4d-fe5dce2e1968",
    "polar_benefit_id": "04a42437-8258-4a03-a672-1673a246d90d",
    "polar_checkout_url": "https://buy.polar.sh/polar_cl_YAaMU7pdYhQojApQJ8LDRA8qdigfXgrHWsFeb00nGv1",
    "polar_api_base": POLAR_BASE,
    # Адрес на Cloudflare Worker за Pro обновления. Празно = без автоматични Pro обновления.
    "update_url": "https://vision-pro-updates.tomorrowdynamics.workers.dev",
    "grace_days": GRACE_DAYS,
}

_LOCK = threading.RLock()
_KEY_RE = re.compile(r"^[^\s\x00-\x1f\x7f]{8,256}$")

ERRORS = {
    "format": "Невалиден формат на Pro ключа. / Invalid Pro key format.",
    "invalid": "Ключът не е намерен или не е валиден. / License key not found or invalid.",
    "revoked": "Ключът е отнет или изключен от продавача. / This license key is revoked or disabled.",
    "expired": "Ключът е изтекъл. / This license key is expired.",
    "limit": "Ключът е активиран на максималния брой компютри. Деактивирайте го на друг компютър. / Activation limit reached. Deactivate the key on another computer.",
    "wrong_product": "Този ключ не е за VISION AIgent Pro. / This key is not for VISION AIgent Pro.",
    "activation": "Активацията на този компютър вече не съществува. / Activation not found.",
    "network": "Няма връзка с услугата за лицензи. Проверете интернета. / License service unreachable.",
    "config": "Лицензирането на VISION AIgent Pro все още не е настроено. / VISION AIgent Pro licensing is not configured correctly yet.",
    "legacy": "Старите лицензи вече не се използват. Въведете Pro ключ от Polar. / Previous licenses are no longer used. Enter a Pro key from Polar.",
    "deactivate_offline": "Няма връзка — активацията може да остане заета в Polar. / Offline: the activation may remain used in Polar.",
}


def _failure(code: str) -> dict:
    return {"ok": False, "error_code": code, "error": ERRORS[code]}


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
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
    """Read only current settings; ignore obsolete provider settings without rewriting local files."""
    cfg = dict(DEFAULT_PRO_CONFIG)
    for p in (CONFIG_EXAMPLE, CONFIG_PATH):
        if p.exists():
            data = {k: v for k, v in _read_json(p).items() if k in DEFAULT_PRO_CONFIG}
            # Ignore placeholders left in configs copied from version 1.3.0.
            for k in ("polar_organization_id", "polar_benefit_id", "polar_checkout_url"):
                v = data.get(k)
                if isinstance(v, str) and re.search(r"PASTE_POLAR_(ORGANIZATION_ID|BENEFIT_ID|CHECKOUT_LINK)_HERE", v):
                    del data[k]
            cfg.update(data)
    try:
        cfg["grace_days"] = max(0, min(60, int(cfg.get("grace_days") or GRACE_DAYS)))
    except Exception:
        cfg["grace_days"] = GRACE_DAYS
    return cfg


def _uuid(value) -> str:
    try:
        u = uuid.UUID(str(value or "").strip())
        return str(u) if u.version == 4 else ""
    except (ValueError, TypeError, AttributeError):
        return ""


def _api_base(cfg: dict) -> str:
    base = str(cfg.get("polar_api_base") or POLAR_BASE).strip().rstrip("/")
    return base if base in (POLAR_BASE, POLAR_SANDBOX_BASE) else ""


def _configured(cfg: dict) -> bool:
    return bool(_uuid(cfg.get("polar_organization_id")) and _uuid(cfg.get("polar_benefit_id")) and _api_base(cfg))


def _checkout_url(cfg: dict) -> str:
    url = str(cfg.get("polar_checkout_url") or "").strip()
    if not url or re.search(r"PASTE_|YOUR[-_]|<", url, re.I):
        return ""
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme == "https" and p.hostname and not p.username and not p.password:
            return url
    except ValueError:
        pass
    return ""


def _load_license() -> dict:
    return _read_json(LICENSE_PATH) if LICENSE_PATH.exists() else {}


def _is_polar(lic: dict) -> bool:
    return lic.get("provider") == "polar"


def _activation_id(lic: dict) -> str:
    return str(lic.get("activation_id") or lic.get("instance_id") or "") if _is_polar(lic) else ""


def _matches_config(lic: dict, cfg: dict) -> bool:
    return bool(
        _is_polar(lic) and _configured(cfg)
        and lic.get("polar_organization_id") == _uuid(cfg.get("polar_organization_id"))
        and lic.get("polar_benefit_id") == _uuid(cfg.get("polar_benefit_id"))
        and lic.get("polar_api_base") == _api_base(cfg)
    )


def _backup_license() -> None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    PRO_BACKUP.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(LICENSE_PATH, PRO_BACKUP / f"pro-license-deactivated-{stamp}.json")
    except Exception:
        pass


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
    # Do not send a hostname that may contain personal information.
    return "VISION AIgent @ " + hashlib.sha256(("VISION AIgent:" + host).encode("utf-8")).hexdigest()[:12]


# ── Polar License Key API ──────────────────────────────────────────────────
class NetworkError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def polar_call(action: str, params: dict, base: str | None = None, timeout: float = 12.0) -> tuple[int, dict]:
    """POST JSON към Polar. Връща (HTTP код, JSON). NetworkError при липса на връзка."""
    if action not in ("activate", "validate", "deactivate"):
        raise ValueError("unknown license action")
    base = (base or _api_base(load_config())).rstrip("/")
    if base not in (POLAR_BASE, POLAR_SANDBOX_BASE):
        raise ValueError("unsupported Polar API base")
    url = base + "/v1/customer-portal/license-keys/" + action
    data = json.dumps({k: v for k, v in params.items() if v not in (None, "")}).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Polar-Version": POLAR_API_VERSION,
        "User-Agent": USER_AGENT,
    }

    def send(request_headers: dict) -> tuple[int, dict]:
        req = urllib.request.Request(url, data=data, method="POST", headers=request_headers)
        try:
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as r:
                body = r.read(1024 * 1024).decode("utf-8", "replace")
                code = r.status
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                body = e.read(1024 * 1024).decode("utf-8", "replace")
            except Exception:
                body = ""
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, http.client.HTTPException) as e:
            raise NetworkError(str(e)) from e
        try:
            obj = json.loads(body) if body else {}
        except Exception:
            obj = {}
        return code, obj if isinstance(obj, dict) else {}

    code, obj = send(headers)
    # If Polar has retired the pinned API version, retry once with its current version.
    if code == 404 and obj.get("detail") == "Not Found" and not obj.get("error"):
        current = dict(headers)
        current.pop("Polar-Version", None)
        return send(current)
    return code, obj


def _detail(resp: dict) -> str:
    return str(resp.get("detail") or "").lower() if isinstance(resp.get("detail"), str) else ""


def _transient(code: int, resp: dict) -> bool:
    if code >= 500 or code in (401, 408, 429) or 300 <= code < 400:
        return True
    # A removed API version or a proxy error must not revoke a valid license.
    if code == 404 and resp.get("error") != "ResourceNotFound":
        return True
    return False


def _error_code(code: int, resp: dict) -> str:
    if _transient(code, resp):
        return "network"
    detail = _detail(resp)
    if "limit" in detail and ("activation" in detail or "reached" in detail):
        return "limit"
    if "expired" in detail:
        return "expired"
    if "no longer active" in detail or "revoked" in detail or "disabled" in detail:
        return "revoked"
    if "benefit" in detail:
        return "wrong_product"
    if "activation not found" in detail or "license key activation" in detail:
        return "activation"
    if "does not support activations" in detail:
        return "config"
    return "invalid"


def _license_error(license_data: dict, cfg: dict) -> str:
    status_value = license_data.get("status")
    if status_value in ("revoked", "disabled"):
        return "revoked"
    if status_value != "granted" or not license_data.get("id"):
        return "invalid"
    if str(license_data.get("organization_id") or "").lower() != _uuid(cfg.get("polar_organization_id")):
        return "wrong_product"
    if str(license_data.get("benefit_id") or "").lower() != _uuid(cfg.get("polar_benefit_id")):
        return "wrong_product"
    return ""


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
        return _failure("format")
    cfg = load_config()
    if not _configured(cfg):
        return _failure("config")
    org = _uuid(cfg["polar_organization_id"])
    base = _api_base(cfg)
    with _LOCK:
        lic = _load_license()
        if lic.get("license_key") == key and _activation_id(lic) and lic.get("activated") and _matches_config(lic, cfg):
            result = validate(force=True)
            if not result.get("pro_active") or (_load_license().get("last_error")):
                return _failure(str(_load_license().get("error_code") or "invalid") if str(_load_license().get("error_code") or "invalid") in ERRORS else "invalid")
            return result
        try:
            code, resp = polar_call("activate", {"key": key, "organization_id": org, "label": _instance_name()}, base=base)
        except NetworkError:
            return _failure("network")
        if code != 200:
            return _failure(_error_code(code, resp))
        activation_id = resp.get("id")
        lk = resp.get("license_key")
        if not isinstance(lk, dict):
            lk = {}
        error = _license_error(lk, cfg)
        if not activation_id:
            error = "invalid"
        if error:
            if activation_id:
                try:
                    polar_call("deactivate", {"key": key, "organization_id": org, "activation_id": str(activation_id)}, base=base)
                except NetworkError:
                    pass
            return _failure(error)
        if LICENSE_PATH.exists():
            _backup_license()
        lic = {
            "provider": "polar",
            "license_key": key,
            "activation_id": str(activation_id),
            "instance_id": str(activation_id),
            "instance_name": str(resp.get("label") or ""),
            "polar_organization_id": org,
            "polar_benefit_id": _uuid(cfg["polar_benefit_id"]),
            "polar_api_base": base,
            "activated": True,
            "status": "granted",
            "activated_at": _now(),
            "last_validated": _now(),
            "last_check": _now(),
            "last_error": "",
            "error_code": "",
            "product_name": "VISION AIgent Pro",
        }
        _write_json(LICENSE_PATH, lic)
    _start_pro_update_async(force=True)
    return dict(status(), ok=True, message="activated")


def _validation_params(lic: dict, cfg: dict) -> dict:
    return {
        "key": lic["license_key"],
        "organization_id": _uuid(cfg["polar_organization_id"]),
        "benefit_id": _uuid(cfg["polar_benefit_id"]),
        "activation_id": _activation_id(lic),
    }


def validate(force: bool = False) -> dict:
    """Проверява лиценза онлайн (най-много веднъж дневно, освен force). При липса на мрежа пази grace периода."""
    cfg = load_config()
    with _LOCK:
        lic = _load_license()
        if not lic.get("license_key") or not lic.get("activated") or not _is_polar(lic):
            return dict(status(), ok=True)
        if not _matches_config(lic, cfg):
            return dict(status(), ok=True)
        if not force and _now() - float(lic.get("last_check") or 0) < REVALIDATE_EVERY:
            return dict(status(), ok=True)
        lic["last_check"] = _now()
        activation_id = _activation_id(lic)
        if not activation_id:
            lic.update(activated=False, error_code="activation", last_error=ERRORS["activation"])
            _write_json(LICENSE_PATH, lic)
            return dict(status(), ok=True)
        try:
            code, resp = polar_call("validate", _validation_params(lic, cfg), base=_api_base(cfg))
        except NetworkError:
            lic.update(last_error="offline", error_code="network")
            _write_json(LICENSE_PATH, lic)
            return dict(status(), ok=True)
        malformed = code == 200 and not (resp.get("id") and resp.get("status"))
        if malformed or (code != 200 and _transient(code, resp)):
            lic["last_error"] = f"server {code}"
            lic["error_code"] = "network"
        else:
            error = _license_error(resp, cfg) if code == 200 else _error_code(code, resp)
            activation = resp.get("activation")
            if not error and isinstance(activation, dict) and str(activation.get("id") or "") != activation_id:
                error = "activation"
            if not error:
                lic["last_validated"] = _now()
                lic["last_error"] = ""
                lic["error_code"] = ""
                lic["status"] = "granted"
            else:
                lic["activated"] = False
                lic["error_code"] = error
                lic["last_error"] = ERRORS[error]
                if error in ("revoked", "expired"):
                    lic["status"] = error
        _write_json(LICENSE_PATH, lic)
    return dict(status(), ok=True)


def deactivate() -> dict:
    cfg = load_config()
    with _LOCK:
        lic = _load_license()
        if not lic.get("license_key"):
            return dict(status(), ok=True, message="no key")
        warning_code = ""
        warning = ""
        activation_id = _activation_id(lic)
        if activation_id:
            base = str(lic.get("polar_api_base") or _api_base(cfg))
            org = str(lic.get("polar_organization_id") or _uuid(cfg.get("polar_organization_id")))
            try:
                code, resp = polar_call("deactivate", {
                    "key": lic["license_key"], "organization_id": org, "activation_id": activation_id,
                }, base=base)
                already_gone = code == 404 and resp.get("error") == "ResourceNotFound"
                if code not in (200, 204) and not already_gone:
                    warning_code = _error_code(code, resp)
                    warning = ERRORS[warning_code]
            except (NetworkError, ValueError):
                warning_code = "deactivate_offline"
                warning = ERRORS[warning_code]
        # Пазим записа като резервно копие, вместо да го трием.
        _backup_license()
        lic.update({"activated": False, "deactivated_at": _now(), "instance_id": "", "last_error": warning,
                    "error_code": warning_code})
        if _is_polar(lic):
            lic["activation_id"] = ""
        _write_json(LICENSE_PATH, lic)
    st = status()
    st.update({"ok": True, "message": "deactivated"})
    if warning:
        st["warning"] = warning
    return st


# ── 72-часов (3 дни) пробен период на анимираното лице ─────────────────────────────
# Първото пускане се записва на две места. Ако едното липсва, се възстановява от другото.
# Ако и двете съществуват, важи по-ранният момент. Нулирането е възможно, но не е тривиално.
TRIAL_SECONDS = 72 * 3600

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
    """Записва първото пускане и връща състоянието на 72-часовия пробен период."""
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
    if not lic.get("license_key") or not lic.get("activated") or not _matches_config(lic, cfg):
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
        "buy_url": _checkout_url(cfg),
        "polar_checkout_url": _checkout_url(cfg),
        "core_version": core_version(),
        "edition": "pro" if active and b["available"] else "free",
    }
    tr = trial_state()
    out.update(tr)
    out["animation_allowed"] = bool(active or tr["trial_active"])
    if not active and tr["trial_active"]:
        out["edition"] = "trial"
    out["error_code"] = str(lic.get("error_code") or "")
    if lic.get("license_key") and lic.get("activated") and not _is_polar(lic):
        out["error_code"] = "legacy"
        out["last_error"] = ERRORS["legacy"]
    elif active and lic.get("error_code") == "network":
        out["last_error"] = ERRORS["network"]
    elif not active and lic.get("license_key") and lic.get("activated") and not _matches_config(lic, cfg):
        out["error_code"] = "config"
        out["last_error"] = ERRORS["config"]
    elif not active and lic.get("license_key") and lic.get("activated"):
        out["last_error"] = out["last_error"] or "grace period expired"
    return out


def animation_allowed() -> bool:
    active, _ = pro_active()
    if active:
        return True
    return bool(trial_state().get("trial_active"))


def bundle_path() -> Path | None:
    """Pro bundle is served for an active license, and during the 72-hour trial."""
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
            "license_key": lic.get("license_key"), "instance_id": _activation_id(lic),
            "activation_id": _activation_id(lic),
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


# ── Pro функции 1.4.0 (TURBO, автоматичен избор, дълбоко мислене, правила за поведение) ──
# Доставят се вътре в pro/vision-pro.js като base64 ZIP между маркерите по-долу.
# Разархивират се в pro/modules/ и се зареждат само при активен Pro лиценз ИЛИ активен 72-часов пробен период.
PRO_MODULES = PRO_DIR / "modules"
PAYLOAD_BEGIN = "/*VISION_PRO_PAYLOAD_V1"
PAYLOAD_END = "VISION_PRO_PAYLOAD_END*/"
_FEATURES: dict = {"loaded": False, "version": "", "error": ""}
_FEATURES_LOCK = threading.RLock()


def features_allowed() -> bool:
    """True for a valid Pro license and, exactly the same, during the 72-hour trial."""
    return bool(animation_allowed())


def _extract_payload() -> bool:
    import base64
    import io
    import zipfile
    if not bundle_info()["available"]:
        return False
    text = PRO_BUNDLE.read_text(encoding="utf-8", errors="replace")
    a = text.find(PAYLOAD_BEGIN)
    if a < 0:
        return False
    b = text.find(PAYLOAD_END, a)
    if b < 0:
        return False
    blob = "".join(text[a + len(PAYLOAD_BEGIN):b].split())
    data = base64.b64decode(blob)
    version = bundle_info()["version"]
    stamp = PRO_MODULES / ".bundle-sha256"
    digest = hashlib.sha256(data).hexdigest()
    if stamp.exists() and stamp.read_text(encoding="utf-8").strip() == digest and (PRO_MODULES / "turbo.py").exists():
        return True
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            parts = Path(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or ":" in name:
                raise ValueError("unsafe path in Pro payload")
        PRO_MODULES.mkdir(parents=True, exist_ok=True)
        for info in z.infolist():
            if info.filename.endswith("/"):
                continue
            dest = PRO_MODULES / info.filename
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(z.read(info))
    stamp.write_text(digest + "\n", encoding="utf-8")
    (PRO_MODULES / ".bundle-version").write_text(version + "\n", encoding="utf-8")
    return True


def _import_module(name: str):
    import importlib.util
    import sys
    path = PRO_MODULES / (name + ".py")
    modname = "vision_pro_" + name
    spec = importlib.util.spec_from_file_location(modname, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[modname] = mod
    spec.loader.exec_module(mod)
    sys.modules[name] = mod  # so "import turbo" / "import behavior_rules" inside the modules resolve here
    return mod


def load_features(force: bool = False) -> dict:
    """Extract and import the Pro feature modules. Files are kept on disk regardless of license state."""
    with _FEATURES_LOCK:
        if _FEATURES["loaded"] and not force:
            return dict(_FEATURES)
        try:
            if not _extract_payload():
                _FEATURES.update(loaded=False, error="pro module not installed")
                return dict(_FEATURES)
            import sys
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            _import_module("behavior_rules")
            _import_module("turbo")
            _FEATURES.update(loaded=True, version=bundle_info()["version"], error="")
        except Exception as e:
            _FEATURES.update(loaded=False, error=type(e).__name__ + ": " + str(e)[:200])
        return dict(_FEATURES)


def feature_module(name: str):
    """Return a loaded Pro feature module only when Pro (or the trial) is active."""
    if not features_allowed():
        return None
    if not load_features()["loaded"]:
        return None
    import sys
    return sys.modules.get("vision_pro_" + name)


def features_ui() -> str | None:
    if not features_allowed():
        return None
    if not load_features()["loaded"]:
        return None
    p = PRO_MODULES / "features.html"
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return None
