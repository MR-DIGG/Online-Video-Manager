"""The Multiplay video wall window.

Runs in its own process (the main window launches `OnlineVideoManager.exe
--multiplay <folder>`), because the web view needs the main thread just like
Tk does. Uses the Edge WebView2 engine that ships with Windows 10/11; if that
isn't available it falls back to the default web browser.
"""

import sys
import threading
import time
import tkinter as tk
import webbrowser

from .. import APP_NAME
from .. import theme as T
from ..util import resource_path
from .server import MediaServer


class PlayerApi:
    """Functions the player page can call through window.pywebview.api."""

    def __init__(self, smoke=False):
        self._window = None
        self._smoke = smoke
        self._ready = threading.Event()
        self._count = 0

    def pick_folder(self):
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        if kind is None:
            kind = webview.FOLDER_DIALOG
        res = self._window.create_file_dialog(kind)
        if not res:
            return None
        return res[0] if isinstance(res, (list, tuple)) else res

    def toggle_fullscreen(self):
        self._window.toggle_fullscreen()

    def ready(self, count=0):
        self._count = count
        self._ready.set()


def _browser_fallback(srv, smoke):
    """No web view available: open the wall in the browser and keep a small
    deck-styled window alive so the local server keeps running."""
    if smoke:
        return 3
    webbrowser.open(srv.url)
    root = tk.Tk()
    root.title(f"Multiplay — {APP_NAME}")
    root.configure(bg=T.BG, padx=18, pady=14)
    try:
        root.iconbitmap(resource_path("assets", "icon.ico"))
    except Exception:
        pass
    tk.Label(root, text="▚▚ MULTIPLAY is playing in your web browser",
             font=T.FONT_MONO_B, bg=T.BG, fg=T.AMBER).pack(anchor="w")
    tk.Label(root, text="Close this window to stop the video wall.",
             font=T.FONT_MONO_S, bg=T.BG, fg=T.DIM).pack(anchor="w", pady=(4, 10))
    tk.Button(root, text="REOPEN IN BROWSER", command=lambda: webbrowser.open(srv.url),
              font=T.FONT_MONO_S, bg=T.BG_PANEL, fg=T.AMBER, relief="flat",
              highlightthickness=1, highlightbackground=T.AMBER, padx=10, pady=4
              ).pack(anchor="w")
    root.mainloop()
    return 0


def run_player(folder=None, smoke=False):
    srv = MediaServer(folder).start()
    try:
        try:
            import webview
        except Exception:
            return _browser_fallback(srv, smoke)

        api = PlayerApi(smoke)
        window = webview.create_window(
            f"Multiplay — {APP_NAME}", srv.url, js_api=api,
            width=1280, height=760, min_size=(640, 400),
            background_color=T.BG)
        api._window = window
        result = {"code": 0}

        if smoke:
            def watchdog():
                ok = api._ready.wait(60)
                result["code"] = 0 if ok else 4
                print(f"player smoke: ready={ok} files={api._count}", flush=True)
                time.sleep(0.5)
                window.destroy()
            threading.Thread(target=watchdog, daemon=True).start()

        try:
            icon = resource_path("assets", "icon.ico")
            try:
                webview.start(icon=icon)
            except TypeError:           # older pywebview without icon=
                webview.start()
        except Exception as exc:
            print(f"web view failed: {exc}", file=sys.stderr)
            return _browser_fallback(srv, smoke)
        return result["code"]
    finally:
        srv.stop()
