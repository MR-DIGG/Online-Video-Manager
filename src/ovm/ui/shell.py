"""Puts the parts together: builds the App, its shell.* functions and the
windows (pywebview). Works without windows too, for tests: --serve."""

import os
import subprocess
import threading
from urllib.parse import quote

from .. import APP_NAME, __version__, theme
from ..core import App, UserError
from ..folder.change import recycle
from ..util import IS_WINDOWS, data_dir, open_path, resource_path


class Windows:
    """The app's windows. `win` is the id a page gets in its address (?win=)."""

    def __init__(self, app):
        self.app = app
        self._windows = {}
        self._full = set()          # ids of the windows that fill their screen
        self._count = 0
        self._lock = threading.Lock()

    def open(self, page, title, width=1280, height=800, screen=None, fullscreen=False):
        import webview
        with self._lock:
            self._count += 1
            win = f"w{self._count}"
        url = self.app.server.url + page + ("&" if "?" in page else "?") + f"win={win}"
        screens = webview.screens if screen is not None else []
        extra = {"screen": screens[screen]} if screen is not None and 0 <= screen < len(screens) else {}
        w = webview.create_window(title, url, width=width, height=height,
                                  min_size=(640, 400), background_color=theme.BG,
                                  fullscreen=fullscreen, text_select=False, **extra)
        self._windows[win] = w
        if fullscreen:
            self._full.add(win)
        w.events.closed += lambda: self._windows.pop(win, None)
        return win

    def get(self, win):
        w = self._windows.get(win) or next(iter(self._windows.values()), None)
        if w is None:
            raise UserError("This needs the app's own window.", "no_window")
        return w

    def fullscreen(self, win, on=None):
        """Turn it on or off; without `on`, the other way round."""
        w = self.get(win)
        win = next(k for k, v in self._windows.items() if v is w)
        if on is None or on != (win in self._full):
            self._full ^= {win}
            w.toggle_fullscreen()

    def is_full(self, w):
        return any(self._windows.get(k) is w for k in self._full)

    def close(self, win):
        w = self._windows.get(win)
        if w:
            w.destroy()

    def close_all(self):
        for w in list(self._windows.values()):
            try:
                w.destroy()
            except Exception:
                pass

    def screens(self):
        import webview
        return [{"index": i, "width": s.width, "height": s.height}
                for i, s in enumerate(webview.screens)]


def _windows(app):
    if app.windows is None:
        raise UserError("This needs the app's own window.", "no_window")
    return app.windows


def register(app):
    app.server.static("ui", resource_path("ui", "web"))

    @app.api("shell.info")
    def info():
        return {"name": APP_NAME, "version": __version__, "workdir": app.workdir,
                "windows": app.windows is not None, "settings": app.get_settings()}

    @app.api("shell.set")
    def set_(values):
        if "workdir" in values and not os.path.isdir(values["workdir"] or ""):
            raise UserError("That folder doesn't exist.", "no_folder", str(values["workdir"]))
        app.set_settings(values)
        if "workdir" in values:
            app.emit("shell.workdir", app.workdir)
        return app.get_settings()

    @app.api("shell.pick_folder")
    def pick_folder(start=None, win=None):
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
        kind = webview.FOLDER_DIALOG if kind is None else kind
        res = _windows(app).get(win).create_file_dialog(kind, directory=start or app.workdir)
        return (res[0] if isinstance(res, (list, tuple)) else res) if res else None

    @app.api("shell.pick_files")
    def pick_files(start=None, types=None, win=None):
        """types like ["Music (*.mp3;*.m4a)"]. Returns a list of paths."""
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "OPEN", None)
        kind = webview.OPEN_DIALOG if kind is None else kind
        res = _windows(app).get(win).create_file_dialog(
            kind, directory=start or app.workdir, allow_multiple=True,
            file_types=tuple(types or ("All files (*.*)",)))
        return list(res or [])

    @app.api("shell.open_path")
    def open_(path):
        if not os.path.exists(path):
            raise UserError("That file is no longer there.", "missing", path)
        open_path(path)

    @app.api("shell.reveal")
    def reveal(path):
        if not os.path.exists(path):
            raise UserError("That file is no longer there.", "missing", path)
        if IS_WINDOWS:
            subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
        else:
            open_path(os.path.dirname(path))

    @app.api("shell.screens")
    def screens():
        return _windows(app).screens()

    @app.api("shell.open_window")
    def open_window(page, title=APP_NAME, screen=None, fullscreen=False):
        return _windows(app).open(page, title, screen=screen, fullscreen=fullscreen)

    @app.api("shell.close_window")
    def close_window(win):
        _windows(app).close(win)

    @app.api("shell.fullscreen")
    def fullscreen(win=None, on=None):
        _windows(app).fullscreen(win, on)


def build_app(settings=None):
    from .. import downloads, folder
    from ..player import part as multiplay
    app = App(settings)
    for part in (folder, downloads, multiplay):
        part.register(app)
    register(app)
    return app


def _browser_fallback(app, page):
    """No web view on this PC: show the app in the web browser, and keep a
    small window open that stops it."""
    import tkinter as tk
    import webbrowser
    app.windows = None
    webbrowser.open(app.server.url + page)
    root = tk.Tk()
    root.title(APP_NAME)
    root.configure(bg=theme.BG, padx=18, pady=14)
    tk.Label(root, text=f"{APP_NAME} is open in your web browser.\nClose this window to stop it.",
             font=theme.FONT_MONO, bg=theme.BG, fg=theme.CREAM, justify="left").pack(anchor="w")
    root.mainloop()
    return 0


def run_wall(folder=None, smoke=False):
    """Multiplay alone, in a window of its own."""
    page = "multiplay/index.html"
    if folder and os.path.isdir(folder):
        page += "?folder=" + quote(os.path.abspath(folder))
    return run(page, smoke)


def _recycle_old_caches():
    """1.x kept a list of every file it had compared. 2.0 keeps none."""
    for path in (os.path.join(data_dir(), "scan_cache.json"),
                 os.path.join(os.path.expanduser("~"), ".ytdlp_deck_cache.json")):
        if os.path.isfile(path):
            recycle([path])


def run(page="ui/index.html", smoke=False, debug_port=None):
    """The real app. Returns the exit code."""
    app = build_app()
    if smoke:                       # a test run must not touch real settings
        app.settings.save = lambda: None
    else:
        threading.Thread(target=_recycle_old_caches, daemon=True).start()
    app.start()
    try:
        try:
            import webview
        except Exception:
            return 3 if smoke else _browser_fallback(app, page)
        webview.settings["REMOTE_DEBUGGING_PORT"] = debug_port
        app.windows = Windows(app)
        width, height = _saved_size(app)
        main = app.windows.get(app.windows.open(page, APP_NAME, width, height))
        result = {"code": 0}

        @app.api("shell.ready")
        def ready(problems=()):
            """The page finished loading."""
            if smoke:
                print("page ready", *problems, flush=True)
                result["code"] = 6 if problems else 0
                threading.Timer(0.5, main.destroy).start()

        def closing():
            if page.startswith("ui/") and not app.windows.is_full(main):
                app.set_settings({"geometry": f"{main.width}x{main.height}"})
            if any(j["state"] == "running" for j in app.jobs.list()) or app.busy():
                return main.create_confirmation_dialog(
                    APP_NAME, "Something is still running. Stop it and quit?")
            return True

        def closed():
            app.windows.close_all()
        main.events.closed += closed
        if smoke:
            result["code"] = 4
            timer = threading.Timer(60, main.destroy)
            timer.daemon = True
            timer.start()
        else:
            main.events.closing += closing
        try:
            webview.start(icon=resource_path("assets", "icon.ico"))
        except Exception as exc:
            print(f"web view failed: {exc}", flush=True)
            return 5 if smoke else _browser_fallback(app, page)
        return result["code"]
    finally:
        app.close()


def _saved_size(app):
    try:
        w, h = str(app.settings.get("geometry")).split("+")[0].split("x")
        return max(640, min(7680, int(w))), max(400, min(4320, int(h)))
    except ValueError:
        return 1280, 800


def serve(folder=None):
    """No window: print the address and wait. Used for development and tests."""
    from ..util import Settings
    settings = Settings(os.devnull)
    settings.save = lambda: None
    if folder:
        settings.set("workdir", os.path.abspath(folder))
    app = build_app(settings).start()
    print(app.server.url, flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
    return 0
