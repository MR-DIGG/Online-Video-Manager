"""Multiplay part: the functions behind player/web/index.html.

Nothing is remembered between runs. The only file ever written is a playable
copy of a video, when the user asks for one.
"""

import os
import time

from ..core import UserError
from ..core.media import VIDEO_EXTS, duration, header_duration
from ..util import resource_path
from .convert import playable_copy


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
