"""Finds duplicate videos, cheapest check first.

1. Same size: compare every byte, stopping at the first difference.
2. Otherwise the lengths, read from the headers, must agree to 0.25 s.
3. Only those are looked at: 3 tiny pictures each, 5 more if they agree.
4. Pairs whose pictures agree get a 10-second sound check, which tells apart
   videos that show the same still picture over different music.

Names are never evidence, except a site's own video id at the end of a name,
and then only when the lengths agree too. What was read is kept in memory
until the app closes.
"""

import array
import itertools
import math
import os
import re

from ..core.media import find_tool
from .ff import Runner, reporter, spread
from .files import read_info, scan_folder

LENGTH_TOLERANCE = 0.25
ID_TOLERANCE = 1.5
WORKERS = min(6, max(2, (os.cpu_count() or 4) // 2))

_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{8,})\]$")
_DATE_RE = re.compile(r"(19|20)\d\d(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(\d{4}|\d{6})?$")
_WORD_RE = re.compile(r"\d+(?:[Ff][Pp][Ss]|[Hh][Zz]|bit|[PpKkx])?|[A-Z]+(?![a-z])|[A-Z]?[a-z]+",
                      re.ASCII)
_COPY_RE = re.compile(r"( \(\d+\)| - copy( \(\d+\))?|^copy of .*)$", re.I)


def video_id(name):
    """The video id a file name ends with, or None. Tags people write
    ([OFFICIAL], [1080p60fps], [20240115]) are not ids: they split into a few
    long words or numbers, while a real id is a jumble."""
    m = _ID_RE.search(os.path.splitext(name)[0])
    if not m:
        return None
    tag = m.group(1)
    if tag.isdigit():
        return None if _DATE_RE.match(tag) else tag
    words = _WORD_RE.findall(tag)
    # YouTube ids are 11 characters, so be less quick to reject those
    wordy = 3.0 if len(tag) == 11 else 2.2
    if not words or sum(map(len, words)) / len(words) >= wordy:
        return None
    return tag


# ---------------------------------------------------------------------- bytes
FIRST_CHUNK = 64 * 1024
BIG_CHUNK = 8 * 1024 * 1024


def same_bytes(paths, on_read=None):
    """Splits files of one size into lists of identical ones (2 or more each).
    All files are read side by side and dropped at their first difference.
    A file that can't be read is left out."""
    done, todo = [], [(list(paths), 0)]
    while todo:
        group, pos = todo.pop()
        while len(group) > 1:
            chunk = FIRST_CHUNK if pos == 0 else max(FIRST_CHUNK, min(BIG_CHUNK, 2**27 // len(group)))
            parts = {}
            for path in group:
                try:
                    with open(path, "rb", buffering=0) as f:
                        f.seek(pos)
                        data = f.read(chunk)
                        while 0 < len(data) < chunk:      # a short read is allowed
                            more = f.read(chunk - len(data))
                            if not more:
                                break
                            data += more
                except OSError:
                    continue
                parts.setdefault(data, []).append(path)
                if on_read:
                    on_read(len(data))
            if len(parts) == 1:
                data, group = next(iter(parts.items()))
                if not data:                              # everything was read
                    done.append(group)
                    break
                pos += len(data)
                continue
            todo += [(g, pos + len(d)) for d, g in parts.items() if len(g) > 1 and d]
            break
    return done


# -------------------------------------------------------------------- pictures
SIDE = 32
# Measured on real footage: other videos score below 0.5 on ALIKE. A fixed
# camera scores up to 1.0 against itself at another moment, so what changes
# between the frames must match too: copies score above 0.85 on SAME_CHANGE,
# another moment of the same scene below 0.3.
ALIKE = 0.8
SAME_CHANGE = 0.6
STILL = 0.004           # less change than this between frames: a still picture
MIN_CONTRAST = 6.0      # flatter frames (black, plain color) say nothing
FIRST_LOOK = (0.2, 0.5, 0.85)
SECOND_LOOK = (0.08, 0.31, 0.42, 0.63, 0.75)


def _ruler(seconds):
    """Lengths are grouped into steps so that both files of a pair are looked
    at in the same places, and each file only once for all its pairs."""
    return round(1.25 ** math.floor(math.log(max(seconds, 0.5), 1.25) + 1e-9), 3)


def _normalized(raw):
    """Frame with brightness and contrast taken out, or None if it's flat."""
    mean = sum(raw) / len(raw)
    vals = array.array("f", (v - mean for v in raw))
    power = math.sqrt(sum(v * v for v in vals))
    if power / math.sqrt(len(raw)) < MIN_CONTRAST:
        return None
    return array.array("f", (v / power for v in vals))


def compare_frames(a, b):
    """Two lists of frames taken at the same times. "different", "moving"
    (same footage), "still" (same picture throughout) or "unknown"."""
    pairs = [(x, y) for x, y in zip(a, b) if x and y]
    if len(pairs) < 3:
        return "unknown"
    if sum(math.sumprod(x, y) for x, y in pairs) / len(pairs) < ALIKE:
        return "different"

    def changes(frames):
        mean = [sum(px) / len(frames) for px in zip(*frames)]
        return [v - m for f in frames for v, m in zip(f, mean)]

    da, db = changes([x for x, _ in pairs]), changes([y for _, y in pairs])
    ea, eb = math.sumprod(da, da), math.sumprod(db, db)
    if max(ea, eb) / len(pairs) < STILL:
        return "still"
    same = math.sumprod(da, db) >= SAME_CHANGE * math.sqrt(ea * eb)
    return "moving" if same else "different"


def read_frames(run, path, times):
    """One tiny gray frame per time, from a single ffmpeg run where possible."""
    size = SIDE * SIDE

    def grab(ts):
        args, graph = [], ""
        for i, t in enumerate(ts):
            args += ["-ss", f"{t:.3f}", "-i", path]
            graph += (f"[{i}:v:0]trim=end_frame=1,scale={SIDE}:{SIDE}:flags=area,"
                      f"format=gray,setpts=0,setsar=1[f{i}];")
        graph += "".join(f"[f{i}]" for i in range(len(ts)))
        graph += f"vstack={len(ts)}" if len(ts) > 1 else "null"
        out = run.output([*args, "-filter_complex", graph, "-fps_mode", "passthrough",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"])
        if len(out) != size * len(ts):
            return None
        return [_normalized(out[i * size:(i + 1) * size]) for i in range(len(ts))]

    frames = grab(times)
    if frames is None and len(times) > 1:       # one bad spot spoils the stack
        frames = [(grab([t]) or [None])[0] for t in times]
    return frames or [None] * len(times)


# ----------------------------------------------------------------------- sound
SOUND_SECONDS = 10
SOUND_RATE = 4000
SOUND_STEP = 40                 # 10 ms at that rate
SOUND_BLUR = 5                  # steps averaged, so exact timing matters less
SOUND_SLACK = 30                # steps two copies may be out of line
SAME_SOUND = 0.9


def read_loudness(run, path, start):
    """How loud 10 seconds of sound are, every 10 ms."""
    raw = run.output(["-ss", f"{start:.3f}", "-t", str(SOUND_SECONDS), "-i", path,
                      "-map", "0:a:0", "-ac", "1", "-ar", str(SOUND_RATE),
                      "-f", "s16le", "-"])
    pcm = array.array("h", raw[:len(raw) // 2 * 2])
    loud = [math.sqrt(math.sumprod(w, w) / SOUND_STEP)
            for w in (pcm[i:i + SOUND_STEP] for i in range(0, len(pcm) - SOUND_STEP + 1, SOUND_STEP))]
    return [sum(loud[i:i + SOUND_BLUR]) / SOUND_BLUR for i in range(len(loud) - SOUND_BLUR + 1)]


def same_sound(a, b):
    """True, False, or None when the sound says nothing (silence, a hum)."""
    slack = SOUND_SLACK
    n = min(len(a), len(b)) - 2 * slack
    if n < 100:
        return None

    def shape(x):
        m = sum(x) / len(x)
        d = [v - m for v in x]
        p = math.sqrt(math.sumprod(d, d))
        steady = p / math.sqrt(len(x)) < max(20.0, 0.05 * m)
        return None if steady else [v / p for v in d]

    mid = shape(a[slack:slack + n])
    if mid is None or shape(b[slack:slack + n]) is None:
        return None
    best = 0.0
    for shift in range(2 * slack + 1):
        other = shape(b[shift:shift + n])
        if other:
            best = max(best, math.sumprod(mid, other))
    return best >= SAME_SOUND


# ------------------------------------------------------------------ the finder
class Finder:
    """Keeps what it read about each file until the app closes."""

    def __init__(self):
        self._frames = {}       # (file key, ruler) -> {fraction: frame or None}
        self._sound = {}        # (file key, ruler) -> loudness list
        self._identical = {}    # tuple of file keys -> lists of identical ones
        self._not_same = set()  # pairs of file keys the user separated

    def not_duplicates(self, paths):
        """The user says these are different: don't match them again."""
        files = [read_info(p) for p in paths if os.path.isfile(p)]
        self._not_same |= {frozenset((a.key, b.key))
                           for a, b in itertools.combinations(files, 2)}

    def scan(self, folders, recursive=True, job=None):
        """{"groups": [...], "broken": [...], "note": text or None} with
        MediaFile objects in it. Each group has kind, why, files, keep."""
        say = reporter(job)
        files = self._collect(folders, recursive, job, say)
        good = [f for f in files if not f.problem]
        links = Links(self._not_same)
        self._byte_stage([f for f in files if f.size], links, say)
        self._id_stage(good, links)
        note = self._look_stage(good, links, job, say)
        return {"groups": links.groups(files), "note": note,
                "broken": [f for f in files if f.problem]}

    # .................................................................. steps
    def _collect(self, folders, recursive, job, say):
        found, seen = [], set()
        for folder in folders:
            for f in scan_folder(folder, recursive,
                                 lambda d, t: say(10 * d / t, f"Reading {d} of {t} files"),
                                 lambda: job is not None and job.cancelled):
                # the same file reached twice (nested folders, hard links)
                # is not a duplicate of itself
                if f.key not in seen:
                    seen.add(f.key)
                    found.append(f)
        if job:
            job.check()
        return found

    def _byte_stage(self, files, links, say):
        sizes = {}
        for f in files:
            sizes.setdefault(f.size, []).append(f)
        groups = [g for g in sizes.values() if len(g) > 1]
        total = sum(g[0].size * len(g) for g in groups) or 1
        before = 0
        for g in groups:
            g.sort(key=lambda f: f.key)
            keys = tuple(f.key for f in g)
            split = self._identical.get(keys)
            if split is None:
                read = 0

                def on_read(n):
                    nonlocal read
                    read += n
                    say(10 + 40 * (before + read) / total,
                        "Comparing files of the same size byte by byte")
                by_path = {f.path: f.key for f in g}
                split = [[by_path[p] for p in s] for s in same_bytes(list(by_path), on_read)]
                self._identical[keys] = split
            by_key = {f.key: f for f in g}
            for same in split:
                for k in same[1:]:
                    links.add(by_key[same[0]], by_key[k], "identical")
            before += g[0].size * len(g)

    def _id_stage(self, files, links):
        ids = {}
        for f in files:
            vid = video_id(f.name)
            if vid and f.duration:
                ids.setdefault((vid, f.has_video), []).append(f)
        for group in ids.values():
            for a, b in itertools.combinations(group, 2):
                if abs(a.duration - b.duration) <= ID_TOLERANCE:
                    links.add(a, b, "same_video", "Same video id and length.")

    def _look_stage(self, files, links, job, say):
        pairs = []
        for kind in (True, False):
            some = sorted((f for f in files if f.duration and f.has_video == kind
                           and (kind or f.has_audio)), key=lambda f: f.duration)
            for i, a in enumerate(some):
                for b in some[i + 1:]:
                    if b.duration - a.duration > LENGTH_TOLERANCE:
                        break
                    if not links.joined(a, b) and not links.separated(a, b):
                        pairs.append((a, b, _ruler(a.duration)))
        if not pairs:
            return None
        if not find_tool("ffmpeg"):
            return ("Only identical copies could be found, because the ffmpeg helper "
                    "program isn't installed.")
        run = Runner(job)
        watch = [p for p in pairs if p[0].has_video]
        listen = [(p, "unknown") for p in pairs if not p[0].has_video]
        for n, look in enumerate((FIRST_LOOK, SECOND_LOOK)):
            self._read_all_frames(run, watch, look, job, say, 50 + 25 * n)
            verdicts = [(p, self._pictures(p)) for p in watch]
            if look is FIRST_LOOK:      # 3 frames rule out most, but prove nothing
                watch = [p for p, v in verdicts if v != "different"]
            else:
                listen += [(p, v) for p, v in verdicts if v != "different"]
        self._read_all_sound(run, [p for p, _ in listen], job, say)
        for (a, b, ruler), picture in listen:
            sound = None
            if a.has_audio and b.has_audio:
                sound = same_sound(self._sound[a.key, ruler], self._sound[b.key, ruler])
            if picture == "moving" and sound is False:
                links.add(a, b, "maybe", "Same pictures and length, but the sound differs.")
            elif picture == "moving":
                links.add(a, b, "same_video", "Same pictures and length.")
            elif picture == "still" and sound:
                links.add(a, b, "same_video", "Same picture, sound and length.")
            elif picture == "still" and sound is None:
                links.add(a, b, "maybe", "Same length and the same still picture.")
            elif picture == "unknown" and sound:
                links.add(a, b, "same_video", "Same sound and length.")
        return None

    def _read_all_frames(self, run, pairs, look, job, say, base):
        need = {}
        for a, b, ruler in pairs:
            for f in (a, b):
                have = self._frames.setdefault((f.key, ruler), {})
                if look[0] not in have:
                    need[f.key, ruler] = f

        def read(k):
            return read_frames(run, need[k].path, [x * k[1] for x in look])

        got = spread(job, read, need, WORKERS, lambda d, t: say(
            base + 22 * d / t, f"Looking at {d} of {t} videos"))
        for k, frames in got.items():
            self._frames[k].update(zip(look, frames))

    def _read_all_sound(self, run, pairs, job, say):
        need = {}
        for a, b, ruler in pairs:
            if a.has_audio and b.has_audio:
                need.update({(f.key, ruler): f for f in (a, b)
                             if (f.key, ruler) not in self._sound})
        self._sound.update(spread(
            job, lambda k: read_loudness(run, need[k].path, 0.25 * k[1]), need, WORKERS,
            lambda d, t: say(95 + 5 * d / t, f"Listening to {d} of {t} files")))

    def _pictures(self, pair):
        a, b, ruler = pair
        fa, fb = self._frames[a.key, ruler], self._frames[b.key, ruler]
        times = sorted(fa.keys() & fb.keys())
        return compare_frames([fa[t] for t in times], [fb[t] for t in times])


# ---------------------------------------------------------------------- groups
class Links:
    """Collects matching pairs and turns them into groups."""

    def __init__(self, not_same):
        self._not_same = not_same
        self._parent = {}
        self._pairs = []        # (a, b, kind, why)

    def separated(self, a, b):
        return frozenset((a.key, b.key)) in self._not_same

    def _root(self, key):
        while self._parent.get(key, key) != key:
            key = self._parent[key]
        return key

    def joined(self, a, b):
        return self._root(a.key) == self._root(b.key)

    def add(self, a, b, kind, why="Every byte is the same."):
        if self.separated(a, b):
            return
        if kind != "maybe":
            self._parent[self._root(a.key)] = self._root(b.key)
        self._pairs.append((a, b, kind, why))

    def groups(self, files):
        members = {}
        for f in files:
            members.setdefault(self._root(f.key), []).append(f)
        out = []
        for root, group in members.items():
            if len(group) > 1:
                hows = {(kind, why) for a, b, kind, why in self._pairs
                        if kind != "maybe" and self._root(a.key) == root}
                kinds = {k for k, _ in hows}
                kind = "identical" if kinds == {"identical"} else "same_video"
                why = " ".join(sorted(w for k, w in hows if k == kind))
                out.append(_group(kind, why, group))
        shown = set()
        for a, b, kind, why in self._pairs:
            if kind == "maybe" and not self.joined(a, b):
                a, b = (best(members[self._root(f.key)]) for f in (a, b))
                if frozenset((a.key, b.key)) not in shown:
                    shown.add(frozenset((a.key, b.key)))
                    out.append(_group("maybe", why, [a, b]))
        rank = {"identical": 0, "same_video": 1, "maybe": 2}
        return sorted(out, key=lambda g: (rank[g["kind"]], g["files"][0].name.lower()))


def best(files):
    """The copy to keep: complete, then most picture, with sound, then most
    data. Between equals the one that isn't named like a copy, then the oldest."""
    return min(files, key=lambda f: (
        f.problem is not None, -f.width * f.height, not f.has_audio, -f.size,
        bool(_COPY_RE.search(os.path.splitext(f.name)[0])), f.mtime, f.path))


def _group(kind, why, files):
    keep = best(files)
    rest = sorted((f for f in files if f is not keep), key=lambda f: f.name.lower())
    return {"kind": kind, "why": why, "files": [keep, *rest], "keep": keep}
