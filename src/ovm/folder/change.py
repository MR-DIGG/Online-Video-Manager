"""Renames, moves and recycles files. Never overwrites and never deletes."""

import os
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from ..core import UserError
from ..core.media import kind_of
from .browse import natural
from .ff import reporter
from .files import file_key, key_text, read_info
from .match import same_bytes
from .trash import send_to_trash

SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".lrc"}
LANGUAGE_RE = re.compile(r"\.[A-Za-z][A-Za-z-]{1,15}$")
TOKEN_RE = re.compile(r"\[(number|increment|name|resolution|length|date)\]", re.I)
RESERVED = {"con", "prn", "aux", "nul", *(f"{d}{i}" for d in ("com", "lpt") for i in range(1, 10))}
MAX_NAME = 200


def free_path(path):
    """The path itself, or with " (2)", " (3)"... if something is there."""
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.lexists(path):
        path = f"{stem} ({n}){ext}"
        n += 1
    return path


class Subtitles:
    """Finds the subtitle files that belong to a video, reading each folder
    only once."""

    def __init__(self):
        self._folders = {}

    def of(self, path):
        """[(path, ending)], such as ("...\\Clip.en.srt", ".en.srt")."""
        folder, name = os.path.split(path)
        if folder not in self._folders:
            self._folders[folder] = self._read(folder)
        return self._folders[folder].get(os.path.splitext(name)[0], [])

    @staticmethod
    def _read(folder):
        found = {}
        try:
            names = os.listdir(folder)
        except OSError:
            return found
        for name in names:
            stem, ext = os.path.splitext(name)
            if ext.lower() not in SUBTITLE_EXTS:
                continue
            # "Clip.en.srt" can belong to "Clip" or to "Clip.en"
            for owner in {stem, LANGUAGE_RE.sub("", stem)}:
                found.setdefault(owner, []).append((os.path.join(folder, name), name[len(owner):]))
        return found


# ------------------------------------------------------------------- renaming
def _length(seconds):
    if not seconds:
        return "unknown length"
    m, s = divmod(round(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}h{m:02}m{s:02}s" if h else f"{m}m{s:02}s"


def fill_template(template, path, number, pad):
    """The new name (with the old extension) a template gives a file."""
    stem, ext = os.path.splitext(os.path.basename(path))
    info = None

    def value(m):
        nonlocal info
        what = m.group(1).lower()
        if what in ("number", "increment"):
            return str(number).zfill(pad)
        if what == "name":
            return stem
        if what == "date":
            return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
        info = info or read_info(path)
        if what == "length":
            return _length(info.duration)
        return f"{min(info.width, info.height)}p" if info.height else "unknown size"

    # a function, so that a "\1" in a file name is taken literally
    new = TOKEN_RE.sub(value, template)
    new = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", new).strip().rstrip(" .")
    return new + ext if new else ""


def template_pattern(template):
    """Regular expression for the names a template gives, without extension.
    Its group 1 is the number, if the template has one."""
    pattern, pos, found = "", 0, False
    for m in TOKEN_RE.finditer(template):
        pattern += re.escape(template[pos:m.start()])
        numbered = m.group(1).lower() in ("number", "increment")
        pattern += r"(\d+)" if numbered and not found else ".*"
        found = found or numbered
        pos = m.end()
    return re.compile(pattern + re.escape(template[pos:]), re.I | re.S)


def next_number(folder, template):
    """One more than the highest number the template already has in a folder."""
    pattern, best = template_pattern(template), 0
    try:
        for name in os.listdir(folder):
            m = pattern.fullmatch(os.path.splitext(name)[0])
            if m and m.groups() and kind_of(name) != "other":
                best = max(best, int(m.group(1)))
    except OSError:
        pass
    return best + 1


def preview(paths, template, start=1, pad=0, order="name"):
    """[{path, old, new, problem}] for the videos and sound files among paths.
    `start` None carries on from the highest number in the folder. `order` is
    name, date, size, length or given (as listed)."""
    if not TOKEN_RE.search(template or ""):
        raise UserError("The name needs at least one changing part, such as [number].",
                        "bad_template")
    paths = [os.path.abspath(p) for p in paths if kind_of(p) != "other" and os.path.isfile(p)]
    keys = {"name": lambda p: natural(os.path.basename(p)), "date": os.path.getmtime,
            "size": os.path.getsize, "length": lambda p: read_info(p).duration or 0}
    if order == "modified":     # what 1.1 saved in its settings
        order = "date"
    if order in keys:
        paths.sort(key=keys[order])
    if not paths:
        return []
    if start is None:
        start = next_number(os.path.dirname(paths[0]), template)
    items = []
    for n, p in enumerate(paths, int(start)):
        items.append({"path": p, "old": os.path.basename(p),
                      "new": fill_template(template, p, n, int(pad or 0)), "problem": None})
    _find_problems(items)
    return items


def _find_problems(items):
    leaving = {os.path.normcase(i["path"]) for i in items}
    taken = {}
    for i in items:
        new, folder = i["new"], os.path.dirname(i["path"])
        target = os.path.normcase(os.path.join(folder, new)).casefold()
        if not new or new != os.path.basename(new) or re.search(r'[<>:"/\\|?*\x00-\x1f]', new):
            i["problem"] = "That name can't be used."
        elif len(new) > MAX_NAME:
            i["problem"] = "The new name is too long."
        elif new.split(".")[0].strip().lower() in RESERVED:
            i["problem"] = "Windows doesn't allow this name."
        elif target in taken:
            i["problem"] = "Another file here would get the same name."
        elif (os.path.lexists(os.path.join(folder, new))
              and os.path.normcase(os.path.join(folder, new)) not in leaving):
            i["problem"] = "A file with this name is already there."
        taken[target] = i


class Renamer:
    def __init__(self):
        self._last = []         # [(old path, new path)] of the last rename
        self._lock = threading.Lock()

    @property
    def can_undo(self):
        return bool(self._last)

    def rename(self, items):
        """items: [{path, new}]. All or nothing: a problem changes nothing.
        "moves" of the answer are pairs of old and new paths."""
        items = [{"path": os.path.abspath(i["path"]), "new": i["new"], "problem": None}
                 for i in items]
        with self._lock:
            _find_problems(items)
            for i in items:
                if not os.path.isfile(i["path"]):
                    i["problem"] = "That file isn't there any more."
            bad = [i for i in items if i["problem"]]
            if bad:
                return {"done": 0, "moves": [], "failed": [{"path": i["path"], "message": i["problem"]}
                                              for i in bad]}
            moves = [(i["path"], os.path.join(os.path.dirname(i["path"]), i["new"]))
                     for i in items if i["new"] != os.path.basename(i["path"])]
            moves += self._with_subtitles(moves)
            try:
                _swap(moves)
            except OSError as exc:
                raise UserError("The files couldn't be renamed, so nothing was changed. "
                                "One of them may be open in another program.",
                                "rename_failed", str(exc)) from exc
            if moves:
                self._last = moves
            return {"done": sum(kind_of(m[0]) != "other" for m in moves), "failed": [],
                    "moves": moves}

    def undo(self):
        with self._lock:
            if not self._last:
                raise UserError("There is no rename to undo.", "nothing_to_undo")
            back, failed = [], []
            leaving = {os.path.normcase(new) for _, new in self._last}
            for old, new in self._last:
                if not os.path.isfile(new):
                    failed.append({"path": new, "message": "That file isn't there any more."})
                elif os.path.lexists(old) and os.path.normcase(old) not in leaving:
                    failed.append({"path": new, "message": "Its old name is in use again."})
                else:
                    back.append((new, old))
            try:
                _swap(back)
            except OSError as exc:
                raise UserError("The old names couldn't be put back. One of the files may be "
                                "open in another program.", "undo_failed", str(exc)) from exc
            self._last = []
            return {"done": sum(kind_of(m[0]) != "other" for m in back), "failed": failed, "moves": back,
                    "folders": sorted({os.path.dirname(m[0]) for m in back})}

    def _with_subtitles(self, moves):
        extra, subtitles, used = [], Subtitles(), {os.path.normcase(new) for _, new in moves}
        for old, new in moves:
            stem = os.path.splitext(new)[0]
            for sub, ending in subtitles.of(old):
                target = stem + ending
                if not os.path.lexists(target) and os.path.normcase(target) not in used:
                    used.add(os.path.normcase(target))
                    extra.append((sub, target))
        return extra


def _swap(moves):
    """Renames all of moves, or puts everything back and raises. Names that
    are still in use by another file of the set wait under a passing name."""
    done = []

    def step(a, b):
        if os.path.lexists(b):
            raise FileExistsError(f"{b} already exists")
        os.rename(a, b)
        done.append((a, b))

    try:
        waiting = []
        for old, new in moves:
            if os.path.lexists(new):
                hold = os.path.join(os.path.dirname(old), f"~rename-{uuid.uuid4().hex[:12]}")
                step(old, hold)
                waiting.append((hold, new))
            else:
                step(old, new)
        for hold, new in waiting:
            step(hold, new)
    except OSError:
        for a, b in reversed(done):
            os.rename(b, a)
        raise


# ------------------------------------------------------------ moving, deleting
def _move_one(src, dst):
    try:
        os.rename(src, dst)             # same drive: instant
        return
    except OSError:
        if not os.path.isfile(src):
            raise
    part = dst + ".part"
    try:
        shutil.copy2(src, part)
        if os.path.getsize(part) != os.path.getsize(src):
            raise OSError("The copy is incomplete.")
        os.rename(part, dst)
    except OSError:
        if os.path.exists(part):
            os.remove(part)             # our own unfinished copy
        raise
    os.remove(src)                      # the finished copy is in place


def move(job, paths, to):
    if not os.path.isdir(to):
        raise UserError("That folder doesn't exist.", "no_folder", to)
    done, failed, say, subtitles = [], [], reporter(job), Subtitles()
    for i, p in enumerate(paths):
        say(100 * i / len(paths), f"Moving {i + 1} of {len(paths)}")
        p = os.path.abspath(p)
        try:
            if os.path.normcase(os.path.dirname(p)) == os.path.normcase(os.path.abspath(to)):
                continue
            if not os.path.isfile(p):
                raise FileNotFoundError(p)
            subs = subtitles.of(p) if kind_of(p) != "other" else []
            target = free_path(os.path.join(to, os.path.basename(p)))
            _move_one(p, target)
            done.append(target)
            for sub, ending in subs:
                dest = os.path.splitext(target)[0] + ending
                if not os.path.lexists(dest) and os.path.isfile(sub):
                    _move_one(sub, dest)
        except OSError as exc:
            failed.append({"path": p, "message": _reason(exc)})
    return {"done": done, "failed": failed}


def recycle(paths):
    done, failed = [], []
    for p in paths:
        p = os.path.abspath(p)
        try:
            if not os.path.isfile(p):
                raise FileNotFoundError(p)
            send_to_trash(p)
            done.append(p)
        except OSError as exc:
            failed.append({"path": p, "message": _reason(exc)})
    return {"done": done, "failed": failed}


def _unchanged(f):
    """Is this still the file it was at the scan? f: {path, size, mtime, key}."""
    try:
        st = os.stat(f["path"])
    except OSError:
        return False
    if f.get("key"):
        return key_text(file_key(f["path"], st)) == f["key"]
    return st.st_size == f["size"] and abs(st.st_mtime - f["mtime"]) < 0.001


def changed_files(files):
    with ThreadPoolExecutor(8) as pool:
        same = list(pool.map(_unchanged, files))
    return [f["path"] for f, ok in zip(files, same) if not ok]


def recycle_copies(job, groups):
    """groups: [{kind, keep: file, extras: [file]}]. Checks everything again
    right before recycling, since files may have been renamed, moved or
    replaced after the scan. A video never goes without its kept copy."""
    done, failed, say = [], [], reporter(job)
    total = sum(len(g["extras"]) for g in groups) or 1

    def refuse(f, message):
        failed.append({"path": f["path"], "message": message})

    for g in groups:
        keep = g["keep"]
        for f in g["extras"]:
            say(100 * (len(done) + len(failed)) / total,
                f"Checking {len(done) + len(failed) + 1:,} of {total:,}")
            if not _unchanged(keep):
                refuse(f, "The copy to keep has changed or is gone, so this one stays. Scan again.")
            elif not _unchanged(f):
                refuse(f, "This file has changed since the scan. Scan again.")
            elif _same_file(keep["path"], f["path"]):
                refuse(f, "This is the file to keep.")
            elif g.get("kind") == "identical" and not same_bytes(
                    [keep["path"], f["path"]], lambda _: job and job.check()):
                refuse(f, "This file is no longer an exact copy. Scan again.")
            else:
                out = recycle([f["path"]])
                done += out["done"]
                failed += out["failed"]
    return {"done": done, "failed": failed}


def _same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return True         # can't tell, so nothing is recycled


def _reason(exc):
    if isinstance(exc, FileNotFoundError):
        return "That file isn't there any more."
    if isinstance(exc, PermissionError):
        return "The file is open in another program or protected."
    return f"It didn't work: {exc}"
