"""Is a video on a site the same as one of the files here, or as another one
in the queue?

Names say nothing any more, and lengths don't either: thousands of videos can
be equally long. So this compares real bytes, with a few small requests:

- The site has the finished file: look for a local file of exactly the same
  size, then compare pieces from the start, middle and end.
- The site has pieces, or picture and sound apart: compare the sizes of the
  frames, all of them or two stretches, with the local files (see frames.py).

Two videos of the queue are compared by the same pieces or frames, of the
quality that would be downloaded.

A file saved in another quality, or converted later, can't be recognized."""

import collections
import filecmp
import hashlib
import http.client
import os
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import urljoin

from . import frames, have
from .failures import Failure, explain
from .options import VIDEO

NEW, HAVE, SAME, UNKNOWN = "new", "have", "same", "unknown"
PIECE = 64 << 10            # bytes compared at each place
STRETCH = 1 << 20           # bytes read from a stream to get some frames
QUALITIES = 6               # tried per video until it's clear which one fits
SURE = 10                   # matches after which only fitting qualities are tried


class Refused(Exception):
    """This address can't be read that way."""


def fetch(fmt, start=0, size=PIECE, url=None):
    """(bytes, full size or None) of a part of a remote file."""
    headers = dict(fmt.get("http_headers") or {})
    cookies = [p.strip() for p in (fmt.get("cookies") or "").split(";")]
    cookies = [c for c in cookies if "=" in c and not re.match(
        r"(?i)(domain|path|expires|max-age|samesite)=", c)]
    if cookies:
        headers["Cookie"] = "; ".join(cookies)
    headers["Range"] = f"bytes={start}-{start + size - 1}"
    headers["Accept-Encoding"] = "identity"
    try:
        with urllib.request.urlopen(urllib.request.Request(url or fmt["url"], headers=headers),
                                    timeout=20) as r:
            if r.status == 206:
                m = re.search(r"/(\d+)$", r.headers.get("Content-Range") or "")
                return r.read(size), int(m.group(1)) if m else None
            if start:
                raise Refused("no ranges")
            length = r.headers.get("Content-Length")
            return r.read(size), int(length) if length else None
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise explain("HTTP Error 429: Too Many Requests") from exc
        if exc.code >= 500:
            raise Failure("The site is busy.", "network", str(exc)) from exc
        raise Refused(str(exc)) from exc
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    except (OSError, http.client.HTTPException) as exc:     # that may well work later
        raise Failure("The connection failed.", "network", str(exc)) from exc


def is_file(fmt):
    """One complete file, rather than a list of pieces."""
    return str(fmt.get("protocol") or "http").startswith("http") and not fmt.get("fragments") \
        and str(fmt.get("url") or "").startswith("http")


def _spread(count):
    """Places in a list of pieces, the most telling first: many videos of one
    maker start and end alike."""
    return list(dict.fromkeys((count // 2, count * 3 // 4, count // 4, 0, count - 1)))


class Remote:
    """A video on a site, read bit by bit and never twice."""

    def __init__(self, fmt, track):
        self.fmt, self.track = fmt, track
        self._read = hashlib.sha256()       # everything that was looked at
        self._seen, self._more = [], None
        self.sound = None                   # frames of the sound, if the header has both
        self._piece = {}                    # place -> bytes
        self.total = fmt.get("filesize") if is_file(fmt) else None

    def piece(self, at):
        if at not in self._piece:
            self._piece[at], total = fetch(self.fmt, at)
            self.total = total or self.total
        return self._piece[at]

    def places(self):
        """Where a finished file is compared: start, middle and end."""
        if not self.total:
            self.piece(0)
        size = self.total or 0
        return sorted({0, max(0, size // 2), max(0, size - PIECE)})

    def stretches(self):
        """(frame sizes, keyframes, whole) for stretches of the video: one
        that is the whole video, or two from different places."""
        yield from list(self._seen)
        if self._more is None:
            self._more = self._stretches()
        for got in self._more:
            self._seen.append(got)
            yield got

    def stretch(self):
        """The frames that were read first."""
        return self._seen[0][0]

    def mark(self):
        """The same for two videos only if what was read of them is the same."""
        try:
            for _ in self.stretches():
                pass
            return self._read.hexdigest()
        except Refused:
            if not is_file(self.fmt):
                raise
        got = hashlib.sha256()
        for at in self.places():
            got.update(self.piece(at))
        if not self.total:
            raise Refused("no size")
        return f"{self.total} {got.hexdigest()}"

    def _stretches(self):
        fmt = self.fmt
        if fmt.get("fragments"):
            urls = [part.get("url") or urljoin(fmt.get("fragment_base_url") or fmt["url"], part["path"])
                    for part in fmt["fragments"]]
            reads = [(lambda u=urls[n]: fetch(fmt, 0, STRETCH, u)[0]) for n in _spread(len(urls))]
        elif "m3u8" in str(fmt.get("protocol")):
            reads = _playlist(fmt)
        else:
            head = self.piece(0)
            total = self.total
            got = self._header(head, total)
            if got:
                yield (*got, True)
                return
            if not total:
                raise Refused("no frames")
            reads = [(lambda at=at: fetch(fmt, at, STRETCH)[0])
                     for at in dict.fromkeys((total // 2, total * 3 // 4, total // 4, 0))]
        seen = []
        for read in reads:
            data = read()
            got = data and (frames.from_fragment(data) or frames.from_ts(data) or frames.from_webm(data))
            if got and len(got) >= frames.CONFIRM and got not in seen:
                seen.append(got)
                self._read.update(data)
                yield got, (), False
                if len(seen) == 2:
                    return
        if not seen:
            raise Refused("no frames")
        yield seen[0], (), True         # there is no more of it than this

    def _header(self, head, total):
        """What an ordinary mp4 lists about all its frames."""
        moov = None
        for kind, a, b in frames.boxes(head):
            if kind == b"moov":
                moov = head[a:b] if b <= len(head) else \
                    head[a:] + fetch(self.fmt, len(head), b - len(head))[0]
                break
            if b > len(head) and kind == b"mdat" and total and b < total:   # header at the end
                tail = fetch(self.fmt, b, min(total - b, frames.MAX_HEADER))[0]
                moov = next((tail[x:y] for k, x, y in frames.boxes(tail) if k == b"moov"), None)
                break
        if not moov:
            return None
        both = [frames.from_moov(moov, t) for t in ("vide", "soun")]
        got = both[self.track == "soun"]
        self.sound = both[1] and both[1][0]
        if got:
            for t in both:
                self._read.update(b"|" + (t[0].tobytes() if t else b""))
        return got


def _playlist(fmt):
    listing = fetch(fmt, 0, STRETCH)[0].decode("utf-8", "replace")
    if re.search(r"#EXT-X-KEY:(?!METHOD=NONE)|#EXT-X-BYTERANGE", listing):
        raise Refused("encrypted or packed pieces")
    parts = [x.strip() for x in listing.splitlines() if x.strip() and not x.startswith("#")]
    if not parts:
        raise Refused("empty list")

    def read(n, at=0):
        return fetch(fmt, at, STRETCH, urljoin(fmt["url"], parts[n]))[0]
    reads = [(lambda n=n: read(n)) for n in _spread(len(parts))]
    if len(parts) == 1:             # one long piece: also look further in
        def later():
            size = fetch(fmt, 0, 1, urljoin(fmt["url"], parts[0]))[1] or 0
            return read(0, size - STRETCH) if size > STRETCH else None
        reads.append(later)
    return reads


class Comparer:
    """The files of one folder, and what is known about the videos that are
    meant for it."""

    def __init__(self, files, kind, say=None):
        self.kind, self.track = kind, "vide" if kind == VIDEO else "soun"
        self.paths, self.by_size, self.by_id = [], collections.defaultdict(list), {}
        self.say = say or (lambda text: None)
        self.fits = collections.Counter()       # quality -> matches
        self.checked = self.matched = self.unknown = self.by_bytes = 0
        self.claimed = {}                       # path -> video
        self.known = {}                         # video -> path, for this session
        self.marks = {}                         # what was read of a video -> video
        self._index = None
        self._lock = threading.Lock()
        self._reading = threading.Lock()
        self.landing = threading.Lock()         # one finished download at a time
        self.update(files)

    def update(self, files):
        """The folder as it is now. What was read of its files is kept."""
        now = {f.path: f.size for f in files}
        with self._reading:
            if self._index:
                for path in now.keys() - set(self._index.paths):
                    self._index.add(path)
        with self._lock:
            self.paths = list(now)
            self.by_size.clear()
            self.by_id.clear()
            for path, size in now.items():
                self._enter(path, size)
            self.known = {k: p for k, p in self.known.items() if p in now}
            self.claimed = {p: k for p, k in self.claimed.items() if p in now}

    def _enter(self, path, size):
        self.by_size[size].append(path)
        vid = have.name_id(path)
        if vid:
            self.by_id.setdefault(vid, []).append(path)

    def landed(self, path, key):
        """A download was finished."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return
        with self._reading:
            if self._index:
                self._index.add(path)
        with self._lock:
            self.paths.append(path)
            self._enter(path, size)
            self.known[key] = path
            self.claimed[path] = key

    def copy_of(self, path):
        """A file that has exactly the bytes of this one, or None."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return None
        for other in list(self.by_size.get(size, ())):
            try:
                if not os.path.samefile(path, other) and filecmp.cmp(path, other, shallow=False):
                    return other
            except OSError:
                continue
        return None

    def named(self, e):
        """A file that is this video by its name."""
        if not e.get("id"):
            return None
        got = [p for p in self.by_id.get(str(e["id"]), ()) if have.agrees(p, e)]
        return got[0] if len(got) >= (e.get("files") or 1) else None

    def index(self):
        with self._reading:
            if self._index is None:
                self._index = frames.Index(
                    self.paths, self.track,
                    lambda n, total: n % 100 or self.say(f"Reading your files, {n} of {total}"))
            return self._index

    def how(self):
        """What could be compared so far, in plain sentences, or None."""
        out = []
        if self.by_bytes:
            out.append("This site has the same files, so size and content are compared.")
        elif self.matched:
            out.append("The files here differ from the ones on the site, so the frames inside are compared.")
        elif self.checked - self.unknown >= 20 and self.paths:
            out.append(f"None of the {self.checked - self.unknown:,} videos compared so far match a file here.")
        if self._index and self._index.unreadable:
            out.append(f"{self._index.unreadable:,} of your files are of a type that can only be "
                       "compared if they are unchanged.")
        return " ".join(out) or None

    # ------------------------------------------------------------- one video
    def _formats(self, info):
        """(formats to try, the picture and the sound that would be
        downloaded). First those that fitted before, then the wanted one, then
        the best."""
        ids = {f.get("format_id") for f in info.get("requested_formats") or [info]}
        out, sounds = [], []
        for f in info.get("formats") or [info]:
            v, a = f.get("vcodec") != "none", f.get("acodec") != "none"
            if f.get("ext") == "mhtml" or not f.get("url") or f.get("has_drm"):
                continue
            wanted = f.get("format_id") in ids
            if a and not v:
                sounds.append((not wanted, f))
            if (v if self.kind == VIDEO else a and (wanted or not v)):
                out.append(((-self.fits[f.get("format_id")], not wanted, -(f.get("height") or 0),
                             -(f.get("tbr") or 0)), len(out), f))
        out = [x[2] for x in sorted(out, key=lambda x: x[:2])]
        wanted = next((f for f in out if f.get("format_id") in ids), None)
        if ids == {None}:           # it doesn't say which one it would take
            wanted = next(iter(out), None)
        if self.matched >= SURE:
            out = [f for f in out if self.fits[f.get("format_id")] or f is wanted]
        else:
            out = out[:QUALITIES]
        sound = None
        if self.kind == VIDEO and wanted and wanted.get("acodec") == "none":
            sound = next((f for other, f in sounds if not other), None)
            if ids == {None} and sounds:
                sound = sounds[-1][1]       # the best comes last
        return out, wanted, sound

    def check(self, key, info, queue=False):
        """(HAVE, path), (NEW, None), (UNKNOWN, None), and with queue=True also
        (SAME, the other video) if one checked earlier is the same."""
        if key in self.known:
            return HAVE, self.known[key]
        tries, wanted, sound = self._formats(info)
        reads, path = {}, None
        # without files to compare with there is nothing to find out
        sure = not self.paths
        for fmt in tries if self.paths else ():
            r = reads[id(fmt)] = Remote(fmt, self.track)
            try:
                found = self._same_file(r)
                path = self._claim(key, found, r, sound, True) or \
                    self._claim(key, self._same_frames(r), r, sound, False)
                sure |= fmt is wanted
            except Refused:
                # a finished file of another size can't be an untouched copy
                sure |= fmt is wanted and bool(r.total) and fmt.get("acodec") != "none"
            if path:
                break
        other = None
        if not path and queue:
            other, clear = self._twin(key, wanted, sound, reads)
            sure &= clear
        verdict = HAVE if path else SAME if other else NEW if sure else UNKNOWN
        with self._lock:
            self.checked += 1
            self.matched += bool(path)
            self.unknown += verdict == UNKNOWN
        return verdict, path or other

    def readable(self, info):
        """Can this video be read right now?"""
        wanted = self._formats(info)[1]
        try:
            return bool(wanted and fetch(wanted, size=1024)[0])
        except (Refused, Failure):
            return False

    def _claim(self, key, found, r, sound, by_bytes):
        """The file this video is, out of those that look the same. The sound
        has to be the same too where it is known anyway, where the picture says
        little, and where another video has that picture already. Otherwise it
        isn't compared: the file may have been saved with another kind of sound."""
        if not found:
            return None
        listen = not by_bytes and (r.sound or frames.dull(r.stretch()))
        for path in sorted(found, key=lambda p: self.claimed.get(p, key) != key):
            with self._lock:
                first = self.claimed.setdefault(path, key) == key
            # another video has the same picture. It may be a repost, or
            # another song with the same still picture
            if by_bytes or first and not listen or self._same_sound(path, r, sound or r.fmt):
                with self._lock:
                    self.known[key] = path
                    self.fits[r.fmt.get("format_id")] += 1
                    self.by_bytes += by_bytes
                return path
            with self._lock:
                if first:
                    self.claimed.pop(path, None)
        return None

    def _same_sound(self, path, r, fmt):
        if r.sound:
            return frames.alike(path, "soun", r.sound)
        if fmt.get("vcodec") != "none" and (
                fmt.get("acodec") == "none" or not frames.frame_sizes(path, "soun")):
            return True             # there is no sound to tell them apart by
        index, left = frames.Index([path], "soun"), False
        try:
            for sizes, starts, whole in Remote(fmt, "soun").stretches():
                left = bool(index.look(sizes, starts, whole))
                if not left:
                    return False
        except Refused:
            return False
        return left

    def _twin(self, key, wanted, sound, reads):
        """(the video in the queue that is the same or None, was it clear)"""
        if not wanted:
            return None, False
        try:
            mark = (reads.get(id(wanted)) or Remote(wanted, self.track)).mark()
            if sound:
                mark += " " + Remote(sound, "soun").mark()
        except Refused:
            return None, False
        with self._lock:
            other = self.marks.setdefault(mark, key)
        return (other if other != key else None), True

    def replace(self, key, other):
        """`other` is gone, so `key` stands for that video from now on."""
        with self._lock:
            for mark, k in self.marks.items():
                if k == other:
                    self.marks[mark] = key

    def _same_frames(self, r):
        left = None
        for sizes, starts, whole in r.stretches():
            found = self.index().look(sizes, starts, whole)
            left = [p for p in found if left is None or p in left]
            if not left:
                break
        return left or []

    def _same_file(self, r):
        if not is_file(r.fmt):
            return []
        if not r.total:
            r.piece(0)
        size = r.total
        paths = list(self.by_size.get(size, ()))
        for at in r.places() if paths else ():
            try:
                piece = r.piece(at)
            except Refused:
                if at:
                    break           # no jumping around on this site: the start has to do
                raise
            if r.total != size:
                return []
            paths = [p for p in paths if _read(p, at, len(piece)) == piece]
            if not paths:
                break
        return paths


def _read(path, at, size):
    try:
        with open(path, "rb") as f:
            f.seek(at)
            return f.read(size)
    except OSError:
        return None


