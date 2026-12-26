"""Puts the parts together: builds the App, its shell.* functions and the
windows (pywebview). Works without windows too, for tests: --serve."""

import os
import subprocess
import threading

from .. import APP_NAME, __version__, theme
from ..core import App, UserError
from ..util import IS_WINDOWS, open_path, resource_path


class Windows:
    """The app's windows. `win` is the id a page gets in its address (?win=)."""

    def __init__(self, app):
        self.app = app
        self._windows = {}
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
        w.events.closed += lambda: self._windows.pop(win, None)
        return win

    def get(self, win):
        w = self._windows.get(win) or next(iter(self._windows.values()), None)
        if w is None:
            raise UserError("This needs the app's own window.", "no_window")
        return w

    def close(self, win):
        w = self._windows.get(win)
        if w:
            w.destroy()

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
    def fullscreen(win=None):
        _windows(app).get(win).toggle_fullscreen()


def build_app(settings=None):
    from .. import downloads, folder
    from ..player import part as multiplay
    app = App(settings)
    for part in (folder, downloads, multiplay):
        part.register(app)
    register(app)
    return app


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
