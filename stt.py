# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Локално разпознаване на говор (faster-whisper, CPU int8). Аудиото не напуска компютъра.
Моделът се зарежда при първа нужда, стои в паметта и се освобождава след бездействие."""
from __future__ import annotations

import gc
import io
import os
import threading
import time
from pathlib import Path

import agent

MODEL_NAME = os.environ.get("VISION_WHISPER_MODEL", "small")
MODEL_DIR = agent.HERE.parent / "models" / "whisper"
IDLE_UNLOAD_SEC = 20 * 60
LANGS = ("bg", "en", "ru")
_PROMPT = {"bg": "Вижън. Разговор на български.", "en": "Vision.", "ru": "Вижн."}

_LOCK = threading.Lock()
_MODEL = None
_LAST = 0.0
_WATCH = False


def _load():
    global _MODEL, _LAST, _WATCH
    if _MODEL is None:
        from faster_whisper import WhisperModel
        t0 = time.time()
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        kw = dict(device="cpu", compute_type="int8", cpu_threads=min(8, os.cpu_count() or 4),
                  download_root=str(MODEL_DIR))
        try:
            _MODEL = WhisperModel(MODEL_NAME, local_files_only=True, **kw)
        except Exception:
            _MODEL = WhisperModel(MODEL_NAME, **kw)
        agent.log_event("stt_loaded", model=MODEL_NAME, sec=round(time.time() - t0, 1))
    _LAST = time.time()
    if not _WATCH:
        _WATCH = True
        threading.Thread(target=_unloader, daemon=True, name="vision-stt-unload").start()
    return _MODEL


def _unloader() -> None:
    global _MODEL
    while True:
        time.sleep(60)
        with _LOCK:
            if _MODEL is not None and time.time() - _LAST > IDLE_UNLOAD_SEC:
                _MODEL = None
                gc.collect()
                agent.log_event("stt_unloaded")


def warm() -> None:
    """Зарежда модела на заден план (при старт на гласов разговор)."""
    def go():
        try:
            with _LOCK:
                _load()
        except Exception as e:
            agent.log_event("stt_error", error=str(e)[:200])
    threading.Thread(target=go, daemon=True, name="vision-stt-warm").start()


def _decode(data: bytes):
    """Байтове → mono float32 16 kHz. Собствено декодиране: faster_whisper.decode_audio не върви с новия PyAV."""
    import av
    import numpy as np
    rs = av.AudioResampler(format="s16", layout="mono", rate=16000)
    out = []
    with av.open(io.BytesIO(data)) as src:
        for frame in src.decode(audio=0):
            out.extend(f.to_ndarray().reshape(-1) for f in rs.resample(frame))
    out.extend(f.to_ndarray().reshape(-1) for f in rs.resample(None))
    if not out:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(out).astype(np.float32) / 32768.0


def transcribe(data: bytes, lang: str = "auto") -> dict:
    """data: webm/ogg/wav/mp3 байтове. lang: bg|en|ru|auto (auto избира само между BG/EN/RU)."""
    global _LAST
    try:
        t0 = time.time()
        audio = _decode(data)
        dur = len(audio) / 16000.0
        if dur < 0.2:
            return {"ok": True, "text": "", "lang": lang, "audio_sec": round(dur, 2), "sec": 0}
        with _LOCK:
            model = _load()
            if lang not in LANGS:
                probs = dict(model.detect_language(audio)[2])
                probs["bg"] = probs.get("bg", 0) + probs.get("mk", 0) + probs.get("sr", 0)
                lang = max(LANGS, key=lambda k: probs.get(k, 0))
            segments, _ = model.transcribe(audio, language=lang, beam_size=2, vad_filter=True,
                                           condition_on_previous_text=False, initial_prompt=_PROMPT[lang])
            text = " ".join(s.text.strip() for s in segments if s.no_speech_prob < 0.8).strip()
            _LAST = time.time()
        sec = round(time.time() - t0, 2)
        agent.log_event("stt", lang=lang, audio_sec=round(dur, 1), sec=sec, chars=len(text))
        return {"ok": True, "text": text, "lang": lang, "audio_sec": round(dur, 2), "sec": sec}
    except ImportError:
        return {"ok": False, "text": "", "error": "faster-whisper не е инсталиран"}
    except Exception as e:
        agent.log_event("stt_error", error=str(e)[:200])
        return {"ok": False, "text": "", "error": "разпознаването не успя: " + str(e)[:150]}
