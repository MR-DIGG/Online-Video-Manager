"""Tells which files just landed, are new, or still need the folder's naming.

Everything comes from the files' own names and dates, plus a list in memory of
what was renamed or moved since the app was opened. Nothing is saved.
"""

import os
import re
import threading
import time
from collections import Counter

from ..core.media import kind_of
from .change import TOKEN_RE, template_pattern

NEW_SECONDS = 24 * 3600
_NUMBER_RE = re.compile(r"^(.*?)(?<!\d)(\d{1,6})(\D*)$", re.S)    # longer ones are site ids


def _born(st):
    """When the file appeared on this drive. Linux has no such date in stat,
    where the last change of the file or its name has to do."""
    return getattr(st, "st_birthtime", st.st_ctime)


def folder_pattern(names, saved=None):
    """{"template", "next", "pad"} of the naming a folder uses, or None.
    `names` are its videos and sound files. A saved template counts if some
    files already follow it; else the text most of them share around a number
    does; else the saved template, so that a new folder can be started."""
    stems = [os.path.splitext(n)[0] for n in names]

    def described(template):
        regex = template_pattern(template)
        found = [m.group(1) for m in map(regex.fullmatch, stems) if m and m.groups()]
        padded = [len(d) for d in found if d[0] == "0" and len(d) > 1]
        return {"template": template, "next": max(map(int, found), default=0) + 1,
                "pad": min(padded, default=0)}, len(found)

    saved = saved if saved and re.search(r"\[(number|increment)\]", saved, re.I) else None
    if saved:
        pattern, hits = described(saved)
        if hits >= 3:
            return pattern
    around = Counter((m.group(1), m.group(3)) for m in map(_NUMBER_RE.match, stems) if m)
    if around:
        (before, after), hits = around.most_common(1)[0]
        if (hits >= 10 or (hits >= 3 and hits * 2 >= len(stems))) \
                and not TOKEN_RE.search(before + after):
            return described(f"{before}[number]{after}")[0]
    return pattern if saved else None


class Statuses:
    def __init__(self):
        self._opened = time.time()
        self._landed = set()        # moved here in the app
        self._settled = set()       # renamed in the app
        self._lock = threading.Lock()

    def landed(self, paths):
        with self._lock:
            for p in map(os.path.normcase, paths):
                self._landed.add(p)
                self._settled.discard(p)

    def renamed(self, paths):
        with self._lock:
            for p in map(os.path.normcase, paths):
                self._settled.add(p)
                self._landed.discard(p)

    def mark(self, files, stats, saved=None):
        """Fills in "status" of File dicts. stats: {path: os.stat_result}.
        Returns (counts, {folder: pattern})."""
        folders = {}
        for f in files:
            if f["kind"] != "other":
                folders.setdefault(f["folder"], []).append(f["name"])
        patterns = {d: folder_pattern(names, saved) for d, names in folders.items()}
        fits = {d: template_pattern(p["template"]).fullmatch if p else None
                for d, p in patterns.items()}
        counts = dict.fromkeys(("landed", "new", "rename", "unfinished", "sorted"), 0)
        now = time.time()
        with self._lock:
            landed, settled = set(self._landed), set(self._settled)
        for f in files:
            f["status"] = status = []
            if f["kind"] == "other":
                continue
            where, born = os.path.normcase(f["path"]), _born(stats[f["path"]])
            if where in landed or (born >= self._opened and where not in settled):
                status.append("landed")
            if now - born < NEW_SECONDS:
                status.append("new")
            fit = fits[f["folder"]]
            if fit and not fit(os.path.splitext(f["name"])[0]):
                status.append("rename")
            if f["problem"]:
                status.append("unfinished")
            for s in status:
                counts[s] += 1
            if not status or status == ["new"]:
                counts["sorted"] += 1
        return counts, patterns

