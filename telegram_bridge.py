#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telegram мост за VISION AIgent (24.12.2026).

Ботът в Telegram Е Вижън: същият модел (избраният в настройките), същата памет,
умения и инструменти. Работи само с изходящи заявки (long polling getUpdates) —
не се отварят портове и няма webhook.

Токенът се пази в agent-config.json ("telegram"), както и другите ключове, и
никога не се връща от сървъра, не се печата и не се записва в дневника.
Без токен мостът просто чака — без грешки.
Само стандартната библиотека.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import agent

TG_LIMIT = 4096
TOKEN_RE = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")
_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()


class TgError(Exception):
    def __init__(self, message: str, code: int = 0, retry_after: float = 0.0):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


# ── конфигурация (в agent-config.json, раздел "telegram") ────────────────────
def _cfg() -> dict:
    t = agent.load_config().get("telegram")
    return dict(t) if isinstance(t, dict) else {}


def _token() -> str:
    return str(_cfg().get("bot_token") or "").strip()


STATE_PATH = agent.HERE / "telegram-state.json"   # offset на getUpdates (без архиви)


def _offset():
    try:
        v = json.loads(STATE_PATH.read_text(encoding="utf-8")).get("offset")
        return v if isinstance(v, int) else None
    except Exception:
        return None


def _save_offset(v: int) -> None:
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps({"offset": int(v)}), encoding="utf-8")
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass


def _edit(change) -> None:
    """Запис в agent-config.json с архив (като при ключовете)."""
    def ch(saved):
        tg = saved.get("telegram")
        if not isinstance(tg, dict):
            tg = {}
            saved["telegram"] = tg
        change(tg)
    agent._edit_saved_config(ch)


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _ensure_code() -> str:
    code = str(_cfg().get("pairing_code") or "")
    if not re.fullmatch(r"\d{6}", code):
        code = _new_code()
        _edit(lambda tg: tg.__setitem__("pairing_code", code))
    return code


# ── Telegram Bot API (само urllib) ──────────────────────────────────────────
def _scrub(text: str, token: str) -> str:
    text = str(text)
    if token:
        text = text.replace(token, "***")
    return re.sub(r"bot\d{5,16}:[A-Za-z0-9_-]{20,}", "bot***", text)


def tg_call(token: str, method: str, params: dict | None = None, timeout: float = 30.0) -> dict:
    """Извикване на Bot API. Грешките никога не съдържат токена."""
    url = "https://api.telegram.org/bot" + token + "/" + method
    data = json.dumps(params or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            obj = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        desc, retry = "", 0.0
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
            desc = str(body.get("description") or "")
            retry = float((body.get("parameters") or {}).get("retry_after") or 0)
        except Exception:
            pass
        raise TgError(_scrub(f"HTTP {e.code} {desc}".strip(), token), code=int(e.code), retry_after=retry) from None
    except Exception as e:
        raise TgError(_scrub(f"{type(e).__name__}: {e}", token)) from None
    if not obj.get("ok"):
        raise TgError(_scrub(str(obj.get("description") or "грешка от Telegram"), token),
                      code=int(obj.get("error_code") or 0))
    return obj.get("result")


def tg_download(token: str, file_path: str, max_bytes: int = 6_000_000) -> bytes:
    url = "https://api.telegram.org/file/bot" + token + "/" + file_path.lstrip("/")
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read(max_bytes + 1)
    except Exception as e:
        raise TgError(_scrub(f"{type(e).__name__}: {e}", token)) from None
    if len(data) > max_bytes:
        raise TgError("файлът е твърде голям")
    return data


def split_message(text: str, limit: int = TG_LIMIT) -> list[str]:
    """Разделя дълъг текст на части до limit знака, по възможност на нов ред или интервал."""
    text = (text or "").strip()
    if not text:
        return []
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit + 1)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        parts.append(text)
    return [p for p in parts if p]


# ── състояние по време на работа ────────────────────────────────────────────
STATE = {
    "state": "no_token",      # no_token | connecting | waiting_pairing | connected | error
    "bot_username": "",
    "error": "",
    "last_ok": 0.0,
}
_THREAD: threading.Thread | None = None
_STOP = threading.Event()
_WAKE = threading.Event()
_HOOKS: dict = {}
_REJECT_NOTIFIED: set = set()
_CHAT_LOCK = threading.Lock()   # съобщенията от Telegram се обработват едно по едно


def _set_state(state: str, error: str = "") -> None:
    with _STATE_LOCK:
        STATE["state"] = state
        STATE["error"] = error


def _log(kind: str, **data) -> None:
    try:
        agent.log_event(kind, **data)
    except Exception:
        pass


def status() -> dict:
    """Само маскирано състояние — токенът никога не излиза оттук."""
    cfg = _cfg()
    tok = str(cfg.get("bot_token") or "").strip()
    paired = cfg.get("paired_user_id")
    with _STATE_LOCK:
        st = dict(STATE)
    if not tok:
        state = "no_token"
    elif paired:
        state = "connected" if st["state"] != "error" else "error"
    else:
        state = "waiting_pairing" if st["state"] != "error" else "error"
    if tok and st["state"] == "connecting" and not paired:
        state = "connecting"
    code = ""
    if tok and not paired:
        code = _ensure_code()
    return {
        "ok": True,
        "has_token": bool(tok),
        "token_hint": (f"…{tok[-4:]}" if len(tok) >= 12 else "") if tok else "",
        "state": state,
        "paired": bool(paired),
        "paired_name": str(cfg.get("paired_name") or "") if paired else "",
        "bot_username": str(cfg.get("bot_username") or st.get("bot_username") or ""),
        "pairing_code": code,
        "error": st.get("error") or "",
        "running": bool(_THREAD and _THREAD.is_alive()),
    }


def save_token(body: dict) -> tuple[int, dict]:
    clear = bool(body.get("clear"))
    tok = str(body.get("token") or "").strip()
    if not clear:
        if not TOKEN_RE.match(tok):
            return 400, {"ok": False, "error": "bad_token"}
    value = "" if clear else tok

    def ch(tg):
        tg["bot_token"] = value
        tg.pop("bot_username", None)
        if value and not tg.get("pairing_code"):
            tg["pairing_code"] = _new_code()
    _edit(ch)
    try:
        if STATE_PATH.exists():
            STATE_PATH.write_text("{}", encoding="utf-8")   # нов бот = нови номера на съобщенията
    except Exception:
        pass
    _log("telegram_token_cleared" if clear else "telegram_token_set")
    with _STATE_LOCK:
        STATE["bot_username"] = ""
        STATE["state"] = "connecting" if value else "no_token"
        STATE["error"] = ""
    _WAKE.set()
    return 200, status()


def unpair() -> dict:
    def ch(tg):
        for k in ("paired_user_id", "paired_chat_id", "paired_name"):
            tg.pop(k, None)
        tg["pairing_code"] = _new_code()
    _edit(ch)
    _REJECT_NOTIFIED.clear()
    _log("telegram_unpaired")
    _WAKE.set()
    return status()


def new_code() -> dict:
    _edit(lambda tg: tg.__setitem__("pairing_code", _new_code()))
    return status()


# ── текстове на бота (на български) ─────────────────────────────────────────
HELP = (
    "Здравей! Аз съм Вижън — същият асистент като VISION AIgent на компютъра, със същата памет, умения и инструменти.\n\n"
    "Просто ми пиши, както в чата. Можеш да пращаш снимки и гласови съобщения.\n\n"
    "Команди:\n"
    "/new — започва нов разговор\n"
    "/model — показва текущия модел\n"
    "/help — тази помощ\n\n"
    "Разговорите оттук се виждат и на компютъра, в списъка с разговори, с име „Telegram“."
)
NEED_PAIR = ("Този бот е личен и първо трябва да се свърже с VISION AIgent. "
             "Ако си собственикът: отвори на компютъра „🔑 API ключове“, виж 6-цифрения код за свързване "
             "в раздела Telegram и ми го изпрати тук.")
PAIRED_OK = "✔ Готово! Свързах се с теб. Вече можеш да ми пишеш. Напиши /help за командите."
WRONG_CODE = "Кодът не е верен. Провери 6-цифрения код в „🔑 API ключове“ на компютъра и опитай пак."


def _cmd(text: str) -> str:
    first = (text or "").strip().split()[0] if (text or "").strip() else ""
    if not first.startswith("/"):
        return ""
    return first[1:].split("@", 1)[0].lower()


# ── обработка на съобщения ──────────────────────────────────────────────────
def _send(token: str, chat_id, text: str) -> None:
    for part in split_message(text) or []:
        try:
            tg_call(token, "sendMessage", {"chat_id": chat_id, "text": part}, timeout=30)
        except TgError as e:
            _log("telegram_send_error", error=str(e)[:200])
            return


def _typing(token: str, chat_id) -> None:
    try:
        tg_call(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=10)
    except TgError:
        pass


def _photo_data_url(token: str, msg: dict) -> str | None:
    photos = msg.get("photo") or []
    file_id = None
    mime = "image/jpeg"
    if photos:
        best = max(photos, key=lambda p: int(p.get("file_size") or 0) if int(p.get("file_size") or 0) < 5_000_000 else 0)
        file_id = best.get("file_id")
    elif isinstance(msg.get("document"), dict) and str(msg["document"].get("mime_type") or "").startswith("image/"):
        file_id = msg["document"].get("file_id")
        mime = msg["document"].get("mime_type") or mime
    if not file_id:
        return None
    info = tg_call(token, "getFile", {"file_id": file_id}, timeout=30) or {}
    fp = str(info.get("file_path") or "")
    if not fp:
        return None
    data = tg_download(token, fp)
    ext = Path(fp).suffix.lower()
    if ext == ".png":
        mime = "image/png"
    elif ext == ".webp":
        mime = "image/webp"
    elif ext == ".gif":
        mime = "image/gif"
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _voice_file(msg: dict) -> dict | None:
    for k in ("voice", "audio", "video_note"):
        v = msg.get(k)
        if isinstance(v, dict) and v.get("file_id"):
            return v
    return None


def _transcribe_voice(token: str, v: dict, ui: dict) -> str:
    """Сваля гласовото съобщение и го разпознава локално (faster-whisper) — аудиото не напуска компютъра."""
    if int(v.get("duration") or 0) > 300 or int(v.get("file_size") or 0) > 15_000_000:
        raise ValueError("Гласовото съобщение е твърде дълго (най-много 5 минути).")
    info = tg_call(token, "getFile", {"file_id": v["file_id"]}, timeout=30) or {}
    fp = str(info.get("file_path") or "")
    if not fp:
        raise ValueError("Не успях да взема записа от Telegram.")
    import stt
    return stt.transcribe(tg_download(token, fp), str(ui.get("voice_stt_lang") or "bg"))["text"]


def _multipart(fields: dict, name: str, filename: str, data: bytes, mime: str) -> tuple[bytes, str]:
    boundary = "----vision" + uuid.uuid4().hex
    out = bytearray()
    for k, val in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{val}\r\n'.encode("utf-8")
    out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n").encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return bytes(out), "multipart/form-data; boundary=" + boundary


def _send_voice(token: str, chat_id, text: str, ui: dict) -> None:
    try:
        import voice
        ogg = voice.ogg_reply(text, ui)
        if not ogg:
            return
        body, ctype = _multipart({"chat_id": chat_id}, "voice", "vision.ogg", ogg, "audio/ogg")
        req = urllib.request.Request("https://api.telegram.org/bot" + token + "/sendVoice", data=body,
                                     headers={"Content-Type": ctype}, method="POST")
        urllib.request.urlopen(req, timeout=60).read()
    except Exception as e:
        _log("telegram_voice_error", error=_scrub(str(e), token)[:200])


def handle_update(upd: dict, token: str) -> None:
    msg = upd.get("message") or upd.get("edited_message")
    if not isinstance(msg, dict):
        return
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    if chat.get("type") not in (None, "private"):
        return  # само лични съобщения
    uid = sender.get("id")
    cid = chat.get("id")
    if uid is None or cid is None or sender.get("is_bot"):
        return
    text = str(msg.get("text") or msg.get("caption") or "").strip()
    cfg = _cfg()
    paired = cfg.get("paired_user_id")
    if not paired:
        digits = re.sub(r"\D", "", text)
        code = str(cfg.get("pairing_code") or "")
        if code and digits == code and len(digits) == 6:
            name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or ""
            if sender.get("username"):
                name = (name + " @" + sender["username"]).strip()

            def ch(tg):
                tg["paired_user_id"] = int(uid)
                tg["paired_chat_id"] = int(cid)
                tg["paired_name"] = name[:80]
                tg["pairing_code"] = _new_code()
            _edit(ch)
            _log("telegram_paired")
            _send(token, cid, PAIRED_OK)
        elif _cmd(text) in ("start", "help") or not digits:
            _send(token, cid, NEED_PAIR)
        else:
            _send(token, cid, WRONG_CODE)
        return
    if int(uid) != int(paired):
        if int(uid) not in _REJECT_NOTIFIED:
            _REJECT_NOTIFIED.add(int(uid))
            _send(token, cid, "Този бот е личен. Извинявай!")
        return
    with _CHAT_LOCK:
        _handle_paired(token, cid, msg, text)


def _handle_paired(token: str, cid, msg: dict, text: str) -> None:
    cmd = _cmd(text)
    if cmd in ("start", "help"):
        _send(token, cid, HELP)
        return
    if cmd == "new":
        _HOOKS["new_chat"]()
        _send(token, cid, "✔ Започнах нов разговор. Старият остава в списъка на компютъра.")
        return
    if cmd == "model":
        _send(token, cid, "Текущ модел: " + _HOOKS["model_label"]())
        return
    if cmd:
        _send(token, cid, "Не познавам тази команда.\n\n" + HELP)
        return
    image = None
    if msg.get("photo") or (isinstance(msg.get("document"), dict)
                            and str(msg["document"].get("mime_type") or "").startswith("image/")):
        model = _HOOKS["current_model"]()
        if not _HOOKS["model_vision"](model):
            _send(token, cid, f"Сегашният модел ({_HOOKS['model_label']()}) не вижда изображения. "
                              "Избери на компютъра модел, който вижда снимки, или ми опиши снимката с думи.")
            if not text:
                return
        else:
            try:
                image = _photo_data_url(token, msg)
            except TgError as e:
                _log("telegram_photo_error", error=str(e)[:200])
            if not image:
                _send(token, cid, "Не успях да взема снимката от Telegram. Опитай пак.")
                return
    ui = (_HOOKS.get("ui") or dict)()
    voice_msg = _voice_file(msg)
    if voice_msg and not image:
        _typing(token, cid)
        try:
            heard = _transcribe_voice(token, voice_msg, ui)
        except Exception as e:
            _log("telegram_voice_error", error=_scrub(str(e), token)[:200])
            _send(token, cid, "Не успях да разпозная гласовото съобщение: " + _scrub(str(e), token)[:150])
            return
        if not heard:
            _send(token, cid, "Не чух говор в записа. Опитай пак.")
            return
        _send(token, cid, "🎤 Чух: " + heard)
        text = heard
    if not text and not image:
        _send(token, cid, "Разбирам текст, снимки и гласови съобщения. Други файлове засега не поддържам тук.")
        return
    spoken_reply = bool(voice_msg) and bool(ui.get("voice_tg_reply"))
    stop = threading.Event()

    def typer():
        while not stop.is_set():
            _typing(token, cid)
            stop.wait(4.5)
    th = threading.Thread(target=typer, daemon=True, name="tg-typing")
    th.start()

    def on_approval(summary: str) -> None:
        _send(token, cid, "⚠ Това действие иска одобрение на компютъра: " + summary +
              "\nОтвори VISION AIgent на компютъра и натисни „Разреши“ или „Откажи“.")
    try:
        answer = (_HOOKS["ask"](text, image, on_approval, voice=True) if spoken_reply
                  else _HOOKS["ask"](text, image, on_approval))
    except Exception as e:
        answer = "Грешка: " + str(e)[:300]
    finally:
        stop.set()
    _send(token, cid, answer or "(празен отговор)")
    if spoken_reply and answer and not answer.startswith("Грешка:"):
        _send_voice(token, cid, answer, ui)


# ── long polling ────────────────────────────────────────────────────────────
def _poll_loop() -> None:
    backoff = 3.0
    cur_token = None
    me_ok = False
    last_err_logged = ""
    while not _STOP.is_set():
        token = _token()
        if token != cur_token:
            cur_token = token
            me_ok = False
            backoff = 3.0
        if not token:
            _set_state("no_token")
            _WAKE.wait(5.0)
            _WAKE.clear()
            continue
        try:
            if not me_ok:
                _set_state("connecting")
                me = tg_call(token, "getMe", {}, timeout=20) or {}
                uname = str(me.get("username") or "")
                with _STATE_LOCK:
                    STATE["bot_username"] = uname
                if uname and _cfg().get("bot_username") != uname:
                    _edit(lambda tg: tg.__setitem__("bot_username", uname))
                try:  # старият webhook (ако има) би пречил на getUpdates
                    tg_call(token, "deleteWebhook", {"drop_pending_updates": False}, timeout=20)
                except TgError:
                    pass
                me_ok = True
                _log("telegram_connected", bot=uname)
            paired = bool(_cfg().get("paired_user_id"))
            _set_state("connected" if paired else "waiting_pairing")
            params = {"timeout": 25, "allowed_updates": ["message"]}
            off = _offset()
            if isinstance(off, int):
                params["offset"] = off
            ups = tg_call(token, "getUpdates", params, timeout=40) or []
            backoff = 3.0
            with _STATE_LOCK:
                STATE["last_ok"] = time.time()
            for upd in ups:
                if _token() != token:
                    break
                try:
                    handle_update(upd, token)
                except Exception as e:
                    _log("telegram_update_error", error=_scrub(str(e), token)[:300])
                uid = upd.get("update_id")
                if isinstance(uid, int):
                    _save_offset(uid + 1)
        except TgError as e:
            me_ok = me_ok and e.code not in (401, 404)
            msg = str(e)[:200]
            if e.code in (401, 404):
                msg = "Telegram не приема токена (провери го в @BotFather)."
            _set_state("error", msg)
            if msg != last_err_logged:
                _log("telegram_error", error=msg)
                last_err_logged = msg
            wait = e.retry_after if e.retry_after else backoff
            backoff = min(backoff * 2, 120.0)
            _WAKE.wait(min(wait, 120.0))
            _WAKE.clear()
        except Exception as e:
            _set_state("error", _scrub(str(e), token)[:200])
            _WAKE.wait(backoff)
            _WAKE.clear()
            backoff = min(backoff * 2, 120.0)


def start(hooks: dict) -> None:
    """Пуска фоновата нишка. hooks: ask, new_chat, current_model, model_label, model_vision."""
    global _THREAD
    _HOOKS.update(hooks)
    if _THREAD and _THREAD.is_alive():
        return
    _THREAD = threading.Thread(target=_poll_loop, daemon=True, name="vision-telegram")
    _THREAD.start()
