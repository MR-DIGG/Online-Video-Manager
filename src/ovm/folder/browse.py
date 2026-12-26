"""Lists folders and makes thumbnails. Pictures stay in memory only."""

import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from ..core import UserError
from ..core.media import kind_of
from .ff import Runner, reporter
from .files import MEDIA_EXTS, SKIP_DIRS, is_piece, key_text, read_info, remembered

QUICK_SECONDS = 0.25        # how long a listing may spend on reading headers


def natural(name):
    """Sort key that puts "clip 2" before "clip 10"."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p)
            for p in re.split(r"(\d+)", name.casefold()) if p]


def as_file(info, media_url=None):
    """A MediaFile as the File shape of docs/parts.md."""
    return {"path": info.path, "name": info.name, "folder": os.path.dirname(info.path),
            "size": info.size, "mtime": info.mtime, "kind": kind_of(info.path),
            "duration": info.duration, "width": info.width or None,
            "height": info.height or None, "codec": info.codec,
            "has_audio": info.has_audio, "problem": info.problem, "key": key_text(info.key),
            "media": media_url(info.path) if media_url else None}


def _plain_file(path, st, media_url):
    kind = kind_of(path)
    return {"path": path, "name": os.path.basename(path), "folder": os.path.dirname(path),
            "size": st.st_size, "mtime": st.st_mtime, "kind": kind, "duration": None,
            "width": None, "height": None, "codec": None, "has_audio": None,
            "problem": None, "key": None, "media": media_url(path) if kind != "other" else None}


def listing(path, recursive, media_url, statuses, template=None):
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        raise UserError("That folder doesn't exist.", "no_folder", path)
    dirs, files, todo = [], [], [path]
    while todo:
        here = todo.pop()
        try:
            with os.scandir(here) as it:
                entries = list(it)
        except OSError as exc:
            if here == path:
                raise UserError("That folder can't be opened.", "no_access", str(exc)) from exc
            continue
        for e in entries:
            try:
                if e.is_dir():
                    if e.name in SKIP_DIRS or e.name.startswith("."):
                        continue
                    if here == path:
                        dirs.append({"name": e.name, "path": e.path})
                    if recursive and not (e.is_symlink() or e.is_junction()):
                        todo.append(e.path)
                elif e.is_file():
                    files.append((e.path, e.stat()))
            except OSError:
                continue
    files.sort(key=lambda f: natural(os.path.basename(f[0])))
    dirs.sort(key=lambda d: natural(d["name"]))

    stop = time.monotonic() + QUICK_SECONDS

    def describe(item):
        p, st = item
        if time.monotonic() < stop:
            try:
                return read_info(p, quick=True)
            except OSError:
                pass
        return None

    known = {p: remembered(p, st) for p, st in files}
    unread = [(p, st) for p, st in files if known[p] is None
              and os.path.splitext(p)[1].lower() in MEDIA_EXTS]
    if unread:
        with ThreadPoolExecutor(8) as pool:
            known.update(zip((p for p, _ in unread), pool.map(describe, unread)))
    out = [as_file(info, media_url) if (info := known[p]) and (info.duration or info.problem)
           else _plain_file(p, st, media_url) for p, st in files]
    parent = os.path.dirname(path)
    counts, patterns = statuses.mark(out, dict(files), template)
    return {"path": path, "parent": parent if parent != path else None, "dirs": dirs,
            "files": out, "counts": counts, "pattern": patterns.get(path)}


def details(job, paths, send):
    """Reads what a quick listing left out; sends it in small lots."""
    say, lot, sent = reporter(job), [], time.monotonic()

    def read(p):
        if job.cancelled:
            return None
        try:
            return read_info(p)
        except OSError:
            return None

    with ThreadPoolExecutor(8) as pool:
        for i, info in enumerate(pool.map(read, paths), 1):
            if info:
                lot.append({k: v for k, v in as_file(info).items()
                            if k in ("path", "duration", "width", "height", "codec",
                                     "has_audio", "problem")})
            if lot and (len(lot) >= 50 or time.monotonic() - sent > 0.2 or i == len(paths)):
                send(lot)
                lot, sent = [], time.monotonic()
            say(100 * i / len(paths), f"Reading {i} of {len(paths)} files")
    if lot:
        send(lot)
    return {"count": len(paths)}


# --------------------------------------------------------------- broken files
LEFTOVER_RE = re.compile(r"\.(part|ytdl|part-Frag\d+)$")
LEFTOVER_AGE = 3600         # younger than this it may still be downloading


def leftovers(folders, recursive):
    """Paths of half-finished downloads nothing has written to for an hour."""
    out, now = set(), time.time()
    for folder in folders:
        for here, dirs, names in os.walk(folder):
            dirs[:] = [d for d in dirs if recursive and d not in SKIP_DIRS
                       and not d.startswith(".")]
            for n in names:
                p = os.path.join(os.path.abspath(here), n)
                if LEFTOVER_RE.search(n) or (
                        os.path.splitext(n)[1].lower() in MEDIA_EXTS and is_piece(n)):
                    try:
                        if now - os.path.getmtime(p) > LEFTOVER_AGE:
                            out.add(p)
                    except OSError:
                        continue
    return sorted(out)


# ----------------------------------------------------------------- thumbnails
class Thumbs:
    """Small jpegs, kept in memory up to a limit, oldest dropped first."""

    LIMIT = 48 * 1024 * 1024

    def __init__(self):
        self._kept = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(4)     # ffmpeg runs at a time
        self._run = None

    def close(self):
        if self._run:
            self._run.stop()

    def get(self, path, at=None):
        """Jpeg of the picture at a fraction (0-1) of the video."""
        try:
            info = read_info(path)
        except OSError as exc:
            raise UserError("That file isn't there any more.", "no_file", path) from exc
        if info.ext not in MEDIA_EXTS:
            raise UserError("There is no picture of this file.", "no_picture", path)
        at = 0.15 if at is None else max(0.0, min(0.97, round(at, 2)))
        key = (info.key, at)
        pic = self._find(key)
        if pic is None:
            with self._slots:
                pic = self._find(key)
                if pic is None:
                    pic = self._make(info, at)
                    self._keep(key, pic)
        if not pic:
            raise UserError("There is no picture of this file.", "no_picture", path)
        return pic

    def _find(self, key):
        with self._lock:
            if key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
        return None

    def _keep(self, key, pic):
        with self._lock:
            self._kept[key] = pic
            self._bytes += len(pic)
            while self._bytes > self.LIMIT:
                self._bytes -= len(self._kept.popitem(last=False)[1])

    def _make(self, info, at):
        with self._lock:
            if self._run is None:
                self._run = Runner()
        # sound files show their cover, which has no position to seek to
        starts = [info.duration * at, 0] if info.has_video and info.duration else [None]
        for t in starts:
            seek = [] if t is None else ["-ss", f"{t:.2f}"]
            pic = self._run.output([
                *seek, "-i", info.path, "-map", "0:v:0", "-frames:v", "1",
                "-vf", "scale=w='min(360,iw)':h='min(360,ih)'"
                       ":force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-q:v", "5", "-pix_fmt", "yuvj420p", "-f", "mjpeg", "-"], timeout=20)
            if pic:
                return pic
        return b""
