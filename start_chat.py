#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# © 2026 Сашо Ламбрев Николов — VISION AIgent
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Start VISION AIgent (kb-proxy.py) and open the web interface in a standalone app window."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_port() -> tuple[str, int]:
    cfg_path = HERE / "config.json"
    host, port = "127.0.0.1", 8800
    if cfg_path.exists():
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            host = str(cfg.get("host") or host)
            port = int(cfg.get("port") or port)
        except Exception:
            pass
    return host, port


def port_open(host: str, port: int) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    try:
        with socket.create_connection((check_host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _app_browser_candidates() -> list[str]:
    """Installed browsers that can open the chat as a standalone app window."""
    import shutil

    candidates: list[str] = []

    def add(path):
        if not path:
            return
        value = os.path.expandvars(os.path.expanduser(str(path).strip().strip('"')))
        if value and os.path.isfile(value):
            key = os.path.normcase(os.path.abspath(value))
            if all(os.path.normcase(os.path.abspath(c)) != key for c in candidates):
                candidates.append(value)

    if os.name == "nt":
        import winreg
        for exe in ("chrome.exe", "msedge.exe"):
            for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    try:
                        with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe,
                                            0, winreg.KEY_READ | view) as k:
                            add(winreg.QueryValueEx(k, "")[0])
                    except OSError:
                        pass
            rel = (r"Google\Chrome\Application\chrome.exe" if exe == "chrome.exe"
                   else r"Microsoft\Edge\Application\msedge.exe")
            for env in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432"):
                base = os.environ.get(env)
                if base:
                    add(os.path.join(base, rel))
            add(shutil.which(exe))
    elif sys.platform == "darwin":
        for app, exe in (
            ("Google Chrome.app", "Google Chrome"),
            ("Chromium.app", "Chromium"),
            ("Microsoft Edge.app", "Microsoft Edge"),
        ):
            for base in ("/Applications", os.path.expanduser("~/Applications")):
                add(os.path.join(base, app, "Contents", "MacOS", exe))
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            add(shutil.which(name))
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
                     "microsoft-edge", "microsoft-edge-stable"):
            add(shutil.which(name))
        for path in ("/opt/google/chrome/chrome", "/usr/bin/chromium", "/snap/bin/chromium",
                     "/opt/microsoft/msedge/msedge"):
            add(path)
    return candidates


def _app_window_geometry() -> tuple[int, int, int, int]:
    left, top, width, height = 0, 0, 1600, 960
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            # SPI_GETWORKAREA excludes the taskbar.
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                if rect.right > rect.left and rect.bottom > rect.top:
                    left, top = rect.left, rect.top
                    width, height = rect.right - rect.left, rect.bottom - rect.top
        except Exception:
            pass
    w = min(1500, max(640, width - 100))
    h = min(950, max(480, height - 60))
    w, h = min(w, width), min(h, height)
    return left + (width - w) // 2, top + (height - h) // 2, w, h


def open_app_window(url: str) -> bool:
    """Open a separate browser app window using the normal profile; return False on failure."""
    try:
        candidates = _app_browser_candidates()
    except Exception:
        candidates = []
    x, y, w, h = _app_window_geometry()
    for browser in candidates:
        args = [browser, "--app=" + url, f"--window-size={w},{h}", f"--window-position={x},{y}"]
        kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        try:
            if os.name == "nt":
                # The desktop shortcut may hide the launcher console; still show the app normally.
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = 1  # SW_SHOWNORMAL
                kwargs["startupinfo"] = startup
                kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen(args, **kwargs)
            return True
        except OSError:
            continue
    return False


def main() -> int:
    host, port = load_port()
    url = f"http://127.0.0.1:{port}/"
    if not port_open(host, port):
        proxy = HERE / "kb-proxy.py"
        if not proxy.exists():
            print(f"Error: {proxy} not found.", file=sys.stderr)
            return 1
        kwargs = {"cwd": str(HERE)}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000
        subprocess.Popen([sys.executable, str(proxy)], **kwargs)
        for _ in range(30):
            if port_open(host, port):
                break
            time.sleep(0.3)
    print(f"VISION AIgent running at {url}")
    if "--no-browser" not in sys.argv:
        if not open_app_window(url):
            webbrowser.open(url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
