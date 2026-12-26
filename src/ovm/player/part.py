"""Multiplay part: the functions behind player/web/index.html.

Nothing is remembered between runs. The only files ever written are a
recording (Record was pressed) and a playable copy (asked for by the user).
"""

import base64
import os
import secrets
import threading
import time

from ..core import UserError
from ..core.media import VIDEO_EXTS, duration, header_duration
from ..util import resource_path
from .convert import playable_copy
from .record import Recording


def _videos_in(folder):
    for here, dirs, names in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_OVM_TRASH")))
        for name in sorted(names):
            if os.path.splitext(name)[1].lower() in VIDEO_EXTS:
                yield os.path.join(here, name)


def _label(folder):
    return os.path.basename(folder.rstrip("\\/")) or folder


def find_videos(folders, paths):
    """[(path, rel)] for folders (with subfolders) and single files. `rel` is
    what the page shows and groups by; each file appears once."""
    out, seen = [], set()

    def add(path, rel):
        key = os.path.normcase(path)
        if key not in seen:
            seen.add(key)
            out.append((path, rel.replace(os.sep, "/")))

    labels = [_label(f) for f in folders]
    alone = len(folders) == 1 and not paths
    for folder, label in zip(folders, labels):
        if labels.count(label) > 1:
            label = folder                  # two folders with the same name
        for path in _videos_in(folder):
            rel = os.path.relpath(path, folder)
            add(path, rel if alone else f"{label}/{rel}")
    for path in paths:
        if os.path.splitext(path)[1].lower() in VIDEO_EXTS and os.path.isfile(path):
            add(path, f"{_label(os.path.dirname(path))}/{os.path.basename(path)}")
    return out


def register(app):
    app.server.static("multiplay", resource_path("player", "web"))
    lock = threading.Lock()
    recordings = {}                         # id -> Recording
    handed = {}                             # key -> state for a wall that is opening

    @app.api("multiplay.open")
    def open_(folders=None, paths=None):
        """The videos to play. Without arguments: the folder being worked in."""
        folders = [os.path.abspath(f) for f in folders or []]
        paths = [os.path.abspath(p) for p in paths or []]
        if not folders and not paths:
            folders = [app.workdir]
        folders = [f for f in dict.fromkeys(folders) if os.path.isdir(f)]
        if not folders and not paths:
            raise UserError("That folder doesn't exist.", "no_folder")
        files = []
        for path, rel in find_videos(folders, paths):
            try:
                st = os.stat(path)
            except OSError:
                continue
            files.append({"path": path, "rel": rel, "name": os.path.basename(path),
                          "size": st.st_size, "mtime": st.st_mtime,
                          "url": app.server.media_url(path)})
        return {"folders": folders, "paths": paths, "files": files}

    @app.api("multiplay.lengths")
    def lengths(paths, tag=None):
        """Job. Sends event multiplay.lengths {tag, lengths: {path: seconds|null}}
        as it goes: files whose header says it first, the slow ones last."""
        def work(job):
            slow, batch, sent = [], {}, time.monotonic()

            def flush(force=False):
                nonlocal batch, sent
                if batch and (force or time.monotonic() - sent > 0.25):
                    app.emit("multiplay.lengths", {"tag": tag, "lengths": batch})
                    batch, sent = {}, time.monotonic()

            for path in paths:
                job.check()
                d = header_duration(path)
                if d is None:
                    slow.append(path)
                else:
                    batch[path] = d
                flush()
            for path in slow:
                job.check()
                batch[path] = duration(path)
                flush()
            flush(True)
            return {"count": len(paths)}
        return app.jobs.start("multiplay.lengths", "Reading video lengths", work)

    @app.api("multiplay.convert")
    def convert(path):
        """Job → {path}: a copy that plays, beside the original."""
        if not os.path.isfile(path):
            raise UserError("That file is no longer there.", "missing", path)
        return app.jobs.start("multiplay.convert", f"Converting {os.path.basename(path)}",
                              lambda job: {"path": playable_copy(path, job)})

    # ---------------------------------------------------------- more walls
    @app.api("multiplay.hand_over")
    def hand_over(state):
        """Keep a wall's settings for the window that is about to open."""
        key = secrets.token_urlsafe(6)
        with lock:
            handed[key] = state
        return key

    @app.api("multiplay.take")
    def take(key):
        with lock:
            return handed.get(key)          # kept, so reloading that window works

    # ----------------------------------------------------------- recording
    def ask_where(win, name):
        """The path chosen, None if cancelled. Without a window: Videos."""
        folder = os.path.join(os.path.expanduser("~"), "Videos")
        if not os.path.isdir(folder):
            folder = os.path.expanduser("~")
        if app.windows is None:
            return os.path.join(folder, name)
        import webview
        kind = getattr(getattr(webview, "FileDialog", None), "SAVE", None)
        kind = webview.SAVE_DIALOG if kind is None else kind
        res = app.windows.get(win).create_file_dialog(kind, directory=folder, save_filename=name)
        return (res[0] if isinstance(res, (list, tuple)) else res) if res else None

    @app.api("multiplay.record_start")
    def record_start(ext="webm", win=None):
        """Asks where to save. → {id, path}, or null if cancelled."""
        ext = "mp4" if ext == "mp4" else "webm"
        path = ask_where(win, time.strftime("Multiplay %Y-%m-%d %H.%M.%S.") + ext)
        if not path:
            return None
        rec = Recording(path, ext)
        key = secrets.token_urlsafe(6)
        with lock:
            recordings[key] = rec
        return {"id": key, "path": rec.target}

    @app.api("multiplay.record_add")
    def record_add(id, data):
        with lock:
            rec = recordings.get(id)
        if rec is None:
            raise UserError("The recording has already ended.", "no_recording")
        rec.write(base64.b64decode(data))

    @app.api("multiplay.record_stop")
    def record_stop(id):
        """Job → {path}, or null when nothing was recorded."""
        with lock:
            rec = recordings.pop(id, None)
        if rec is None:
            raise UserError("The recording has already ended.", "no_recording")

        def work(job):
            path = rec.finish()
            return {"path": path} if path else None
        return app.jobs.start("multiplay.record", "Saving the recording", work)

    @app.on_close
    def finish_recordings():                # quitting mid-recording keeps what there is
        with lock:
            left = list(recordings.values())
            recordings.clear()
        for rec in left:
            rec.finish()
