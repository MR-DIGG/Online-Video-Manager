"""The object every part gets: register functions, start jobs, send events."""

import os
import queue
import threading

from ..util import Settings
from .jobs import JobManager, UserError
from .server import Server

# Everything the app is allowed to write to disk about itself. Ian wants no
# history, lists or logs: don't add records of what was watched or downloaded.
SETTING_KEYS = {"workdir", "geometry", "preset", "parallel", "embed_thumb",
                "own_folder", "limit_rate", "show_list_first", "rename_template",
                "rename_start", "rename_pad", "rename_order"}

PRESETS_1X = {"best video+audio (mp4)": "best_mp4", "best video+audio (any container)": "best_any",
              "1080p max": "1080p", "720p max": "720p", "audio only (mp3)": "mp3",
              "audio only (m4a)": "m4a", "audio only (best/opus)": "audio"}


def carry_over(old):
    """Settings of version 1 under their names in version 2. Anything 2.0 has
    no use for is left out, so it goes from the file at the next save. The old
    start number too: without one, numbering goes on after the last file."""
    new = {k: v for k, v in old.items() if k in SETTING_KEYS}
    template, pad = old.get("relabel_template"), str(old.get("relabel_pad", ""))
    if template and "rename_template" not in new:
        new["rename_template"] = str(template)
        new["rename_pad"] = min(8, int(pad)) if pad.isdecimal() else 0
        new["rename_order"] = "date" if old.get("relabel_order") == "modified" else "name"
    preset = PRESETS_1X.get(str(old.get("format", "")).strip("▸ "))
    if preset and "preset" not in new:
        new["preset"] = preset
    return new


class App:
    def __init__(self, settings=None):
        self.settings = settings or Settings()
        self.settings.data = carry_over(self.settings.data)
        self._api = {}
        self._listeners = set()
        self._lock = threading.Lock()
        self._closers = []
        self._busy = []
        self.jobs = JobManager(self.emit)
        self.server = Server(self)
        self.windows = None         # set by the interface when windows exist
        self.api("jobs.list")(lambda: self.jobs.list())
        self.api("jobs.get")(lambda id: self.jobs.get(id).to_dict())
        self.api("jobs.cancel")(lambda id: self.jobs.get(id).cancel())

    # ------------------------------------------------------------ functions
    def api(self, name):
        """Decorator: make a function callable from the page as OVM.call(name).
        Keyword arguments in, plain JSON data out. A returned Job is sent as
        its id, so the page can follow it."""
        def add(fn):
            if name in self._api:
                raise ValueError(f"{name} is already registered")
            self._api[name] = fn
            return fn
        return add

    def call(self, name, args=None):
        fn = self._api.get(name)
        if fn is None:
            raise UserError("This part of the app isn't available.", "no_such_function", name)
        return fn(**(args or {}))

    def on_close(self, fn):
        """Run fn() when the app quits, e.g. to stop a download."""
        self._closers.append(fn)

    def on_busy(self, fn):
        """fn() returns True while quitting would lose work, e.g. a running
        download. The window asks before it closes. Jobs count by themselves."""
        self._busy.append(fn)

    def busy(self):
        return any(fn() for fn in self._busy)

    # --------------------------------------------------------------- events
    def emit(self, kind, data):
        """Send an event to every open page: OVM.on(kind, fn)."""
        with self._lock:
            listeners = list(self._listeners)
        for q in listeners:
            try:
                q.put_nowait((kind, data))
            except queue.Full:
                # A page that stopped reading must not hold up the app. It
                # reconnects and asks for the current state.
                q.overflow = True

    def subscribe(self):
        q = queue.Queue(maxsize=5000)
        q.overflow = False
        with self._lock:
            self._listeners.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._listeners.discard(q)

    # ------------------------------------------------------------- settings
    def get_settings(self):
        return {k: self.settings.get(k) for k in SETTING_KEYS
                if self.settings.get(k) is not None}

    def set_settings(self, values):
        unknown = set(values) - SETTING_KEYS
        if unknown:
            raise UserError("That setting doesn't exist.", "bad_setting", ", ".join(sorted(unknown)))
        for k, v in values.items():
            self.settings.set(k, v)
        self.settings.save()

    @property
    def workdir(self):
        """The folder the user is working in (always an existing folder)."""
        d = self.settings.get("workdir") or ""
        if os.path.isdir(d):
            return d
        d = os.path.join(os.path.expanduser("~"), "Downloads")
        return d if os.path.isdir(d) else os.path.expanduser("~")

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self.server.start()
        return self

    def close(self):
        self.jobs.cancel_all()
        for fn in self._closers:
            try:
                fn()
            except Exception:
                pass
        self.server.stop()
