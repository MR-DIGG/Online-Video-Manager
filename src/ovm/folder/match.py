"""Finds duplicate videos. Neither names nor lengths are evidence: a folder can
hold thousands of videos of exactly the same length.

The quick scan finds exact copies: files of one size are compared on every
byte, stopping at the first difference. Nothing else is opened.

The deep scan also finds the same video in another quality or file type:
1. One tiny picture per video, 20 seconds in, compared with all others, and a
   second one of those that look like another video.
2. Up to 10 pictures of those that still do. What changes between the pictures
   must match as well, or every video from one fixed camera would count as
   the same.
3. Pictures further on, and 10 seconds of sound, for the pairs that are left.

It uses the processor only. What was read is kept in memory until the app
closes, so a scan that was stopped carries on where it was.
"""

import itertools
import os
import re
import time

from .ff import Runner, reporter, spread
from .files import read_info, scan_folder
from .looks import (FIRST, GLANCE_FAR, LATE, MORE, SECOND, SONG_SECONDS, Song, Summary,
                    compare_frames, first_times, glance_alike, read_frames, read_loudness, same_sound)

# leaves half of the processor for everything else
WORKERS = min(6, max(2, (os.cpu_count() or 4) // 2))

_COPY_RE = re.compile(r"( \(\d+\)| - copy( \(\d+\))?|^copy of .*)$", re.I)


# ---------------------------------------------------------------------- bytes
FIRST_CHUNK = 16 * 1024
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


# ------------------------------------------------------------------ the finder
class Finder:
    """Keeps what it read about each file until the app closes."""

    def __init__(self):
        self._frames = {}       # file key -> {time: Frame or None}
        self._sound = {}        # (file key, start) -> loudness list
        self._songs = {}        # file key -> Song
        self._identical = {}    # tuple of file keys -> lists of identical ones
        self._not_same = set()  # pairs of file keys the user separated

    def not_duplicates(self, paths):
        """The user says these are different: don't match them again."""
        files = [read_info(p, header=False) for p in paths if os.path.isfile(p)]
        self._not_same |= {frozenset((a.key, b.key))
                           for a, b in itertools.combinations(files, 2)}

    def scan(self, folders, recursive=True, job=None, deep=False, landed=None, only=None):
        """{"groups": [...], "broken": [...], "looked": n} with MediaFile
        objects in it. Each group has kind, why, files, keep. Without `deep`
        only exact copies are found and no file is opened unless another has
        its size. landed(file): it is new here, so an equal older one is kept.
        only(file): look just for copies of these, among all files."""
        say = reporter(job)
        files = self._collect(folders, recursive, job, say, deep)
        # These come first, so a comparison of everyone with everyone can stop
        # where the others begin.
        wanted = {f.key for f in files if only is None or only(f)}
        files.sort(key=lambda f: f.key not in wanted)
        links = Links(self._not_same, wanted, landed)
        if not wanted:
            return {"groups": [], "broken": [], "looked": 0}
        self._byte_stage([f for f in files if f.size], links, say)
        if deep:
            good = [f for f in files if not f.problem]
            run = Runner(job)
            self._picture_stage([f for f in good if f.has_video], links, run, job, say)
            self._song_stage([f for f in good if f.has_audio and not f.has_video],
                             links, run, job, say)
        return {"groups": links.groups(files), "looked": len(wanted),
                "broken": [f for f in files if f.problem and f.key in wanted]}

    # .................................................................. steps
    def _collect(self, folders, recursive, job, say, headers):
        found, seen = [], set()
        for folder in folders:
            for f in scan_folder(folder, recursive,
                                 lambda d, t: say(5 * d / t, f"Reading {d:,} of {t:,} files"),
                                 lambda: job is not None and job.cancelled, headers):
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
        groups = [g for g in sizes.values() if len(g) > 1 and any(map(links.wanted, g))]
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
                    say(5 + 10 * (before + read) / total,
                        "Comparing files of the same size byte by byte")
                by_path = {f.path: f.key for f in g}
                split = [[by_path[p] for p in s] for s in same_bytes(list(by_path), on_read)]
                self._identical[keys] = split
            by_key = {f.key: f for f in g}
            for same in split:
                if not any(links.wanted(by_key[k]) for k in same):
                    continue
                for k in same[1:]:
                    links.add(by_key[same[0]], by_key[k], "identical")
            before += g[0].size * len(g)

    def _picture_stage(self, files, links, run, job, say):
        files = links.one_of_each(files)
        self._look(run, {f: first_times(f.duration) for f in files}, job, say, 15, 45)

        # everyone against everyone, one small number each: 5,000 videos make
        # 12.5 million comparisons, which take a few seconds
        say(60, "Comparing the pictures")
        close = self._neighbours(files, (FIRST, 4.0), job, links)
        self._look(run, dict.fromkeys(close, (SECOND,)), job, say, 60, 20)
        say(80, "Comparing the pictures")
        close = self._neighbours(close, (FIRST, 4.0, SECOND), job, links)
        self._look(run, dict.fromkeys(close, MORE), job, say, 80, 12)
        summaries = [(f, Summary(self._frames[f.key])) for f in close]
        pairs = []
        for i, (a, sa) in enumerate(summaries):
            if not links.wanted(a):
                break
            if job and i % 50 == 0:
                job.check()
            for b, sb in summaries[i + 1:]:
                if sa.close(sb) and not links.joined(a, b) and not links.separated(a, b):
                    if self._pictures(a, b) != "different":
                        pairs.append((a, b))
        self._look(run, {f: MORE + LATE for p in pairs for f in p}, job, say, 92, 3)
        pairs = [(a, b, v) for a, b in pairs if (v := self._pictures(a, b)) != "different"]
        self._listen(run, pairs, job, say)
        for a, b, picture in pairs:
            self._judge(a, b, picture, links)

    def _neighbours(self, files, times, job, links):
        """Files that look like at least one other at all of these times they
        share, and those that were too dark or plain there to tell."""
        frames = [{t: have[t] for t in times if t in have}
                  for have in (self._frames[f.key] for f in files)]
        out = {i for i, have in enumerate(frames) if not any(have.values())}
        for n, t in enumerate(times):
            some = [(have[t].bits, i) for i, have in enumerate(frames) if have.get(t)]
            bits = [b for b, _ in some]
            for k, (x, i) in enumerate(some):
                if not links.wanted(files[i]):
                    break
                if job and k % 100 == 0:
                    job.check()
                mine = frames[i]
                for j in [some[k + 1 + d][1] for d, y in enumerate(bits[k + 1:])
                          if (x ^ y).bit_count() <= GLANCE_FAR]:
                    if i in out and j in out:
                        continue
                    other = frames[j]
                    if any(mine.get(u) and other.get(u) for u in times[:n]):
                        continue            # this pair was judged at an earlier time
                    if all(glance_alike(mine[u], other[u]) for u in times
                           if u in mine and u in other):
                        out |= {i, j}
        return [files[i] for i in sorted(out)]

    def _look(self, run, wanted, job, say, base, share):
        """Reads the frames that are still missing. wanted: {file: times}."""
        todo = {}
        for f, times in wanted.items():
            have = self._frames.setdefault(f.key, {})
            missing = [t for t in times if t not in have
                       and (f.duration is None or t < f.duration - 0.3)]
            if missing:
                todo[f.key] = (f, missing)
        start = time.monotonic()

        def read(key):
            f, times = todo[key]
            # kept at once, so that a stopped scan carries on where it was
            self._frames[key].update(zip(times, read_frames(run, f.path, times)))

        def step(done, total):
            text = f"Looking at {done:,} of {total:,} videos"
            spent = time.monotonic() - start
            if spent > 10 and total - done > 20:
                text += f", {_about(spent / done * (total - done))} left"
            say(base + share * done / total, text)
        spread(job, read, todo, WORKERS, step)

    def _pictures(self, a, b):
        return compare_frames(self._frames[a.key], self._frames[b.key])

    @staticmethod
    def _listen_at(a, b):
        return 20.0 if min(a.duration or 0, b.duration or 0) > 32 else 1.0

    def _listen(self, run, pairs, job, say):
        need = {}
        for a, b, _ in pairs:
            if a.has_audio and b.has_audio:
                at = self._listen_at(a, b)
                need.update({(f.key, at): f for f in (a, b) if (f.key, at) not in self._sound})
        self._sound.update(spread(
            job, lambda k: read_loudness(run, need[k].path, k[1]), need, WORKERS,
            lambda d, t: say(95 + 2 * d / t, f"Listening to {d:,} of {t:,} videos")))

    def _judge(self, a, b, picture, links):
        sound = None
        if a.has_audio and b.has_audio:
            at = self._listen_at(a, b)
            sound = same_sound(self._sound[a.key, at], self._sound[b.key, at])
        if picture == "moving":
            if sound is False:
                links.add(a, b, "maybe", "Same pictures, but the sound differs.")
            else:
                _add_same(links, a, b, "Same pictures.")
        elif sound:
            _add_same(links, a, b, "Same picture and sound." if picture == "still" else "Same sound.")
        elif picture == "still" and sound is None:
            links.add(a, b, "maybe", "The same still picture.")
        elif picture == "unknown" and sound is None:
            links.add(a, b, "maybe", "Too dark or plain to be sure.")

    def _song_stage(self, files, links, run, job, say):
        files = links.one_of_each(files)
        if len(files) < 2 or not links.wanted(files[0]):
            return

        def read(f):
            self._songs[f.key] = Song(read_loudness(run, f.path, 0.5, SONG_SECONDS))

        spread(job, lambda k: read(todo[k]),
               todo := {f.key: f for f in files if f.key not in self._songs}, WORKERS,
               lambda d, t: say(97 + 3 * d / t, f"Listening to {d:,} of {t:,} sound files"))
        songs = [(f, self._songs[f.key]) for f in files]
        for i, (a, x) in enumerate(songs):
            if not links.wanted(a):
                break
            if job and i % 50 == 0:
                job.check()
            for b, y in songs[i + 1:]:
                if x.close(y) and not links.joined(a, b) and same_sound(x.loud, y.loud):
                    _add_same(links, a, b, "Same sound.")


def _add_same(links, a, b, why):
    """Equal lengths prove nothing, but very different ones are worth a look
    before anyone throws the shorter one away."""
    x, y = sorted((a.duration or 0, b.duration or 0))
    if x and y - x > max(2.0, 0.02 * y):
        links.add(a, b, "maybe", f"The start is the same, but one is longer "
                                 f"({_clock(x)} and {_clock(y)}).")
    else:
        links.add(a, b, "same_video", why)


def _clock(seconds):
    m, s = divmod(round(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def _about(seconds):
    if seconds < 90:
        return "about a minute"
    return f"about {round(seconds / 60)} minutes"


# ---------------------------------------------------------------------- groups
class Links:
    """Collects matching pairs and turns them into groups."""

    def __init__(self, not_same, wanted, landed=None):
        self._not_same = not_same
        self._wanted = wanted   # keys of the files whose copies are looked for
        self._landed = landed or (lambda f: False)
        self._parent = {}
        self._pairs = []        # (a, b, kind, why)

    def root(self, f):
        return self._root(f.key)

    def wanted(self, f):
        return f.key in self._wanted

    def one_of_each(self, files):
        """One of each set of identical copies is enough. Takes the first, so
        the wanted ones stay in front."""
        out = {}
        for f in files:
            out.setdefault(self.root(f), f)
        return list(out.values())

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
                out.append(_group(kind, why, group, self._landed))
        shown = set()
        for a, b, kind, why in self._pairs:
            if kind == "maybe" and not self.joined(a, b):
                a, b = (best(members[self._root(f.key)], self._landed) for f in (a, b))
                if frozenset((a.key, b.key)) not in shown:
                    shown.add(frozenset((a.key, b.key)))
                    out.append(_group("maybe", why, [a, b], self._landed))
        rank = {"identical": 0, "same_video": 1, "maybe": 2}
        return sorted(out, key=lambda g: (rank[g["kind"]], g["files"][0].name.lower()))


def best(files, landed):
    """The copy to keep: complete, then most picture, with sound, then most
    data. Between equals the one that was here first, that isn't named like a copy,
    then the oldest."""
    return min(files, key=lambda f: (
        f.problem is not None, -f.width * f.height, not f.has_audio, -f.size,
        landed(f), bool(_COPY_RE.search(os.path.splitext(f.name)[0])), f.mtime, f.path))


def _group(kind, why, files, landed):
    keep = best(files, landed)
    rest = sorted((f for f in files if f is not keep), key=lambda f: f.name.lower())
    return {"kind": kind, "why": why, "files": [keep, *rest], "keep": keep}
