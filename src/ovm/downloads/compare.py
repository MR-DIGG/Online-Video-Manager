"""Is a video on a site the same as one of the renamed files here?

Names say nothing any more, and lengths don't either: thousands of videos can
be equally long. So this compares real bytes, with a few small requests:

- The site has the finished file: look for a local file of exactly the same
  size, then compare pieces from the start, middle and end.
- The site has pieces, or picture and sound apart: compare the sizes of the
  frames, all of them or two stretches, with the local files (see frames.py).

A file saved in another quality, or converted later, can't be recognized."""

import collections
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import urljoin

from . import frames
from .failures import explain
from .options import VIDEO

NEW, HAVE, UNKNOWN = "new", "have", "unknown"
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
        raise Refused(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise Refused(str(exc)) from exc


def is_file(fmt):
    """One complete file, rather than a list of pieces."""
    return str(fmt.get("protocol") or "http").startswith("http") and not fmt.get("fragments") \
        and str(fmt.get("url") or "").startswith("http")


def _spread(count):
    """Places in a list of pieces, the most telling first: many videos of one
    maker start and end alike."""
    return list(dict.fromkeys((count // 2, count * 3 // 4, count // 4, 0, count - 1)))


def remote_frames(fmt, track):
    """Yields (frame sizes, keyframes, whole) for stretches of a remote video:
    one that is the whole video, or two from different places."""
    if fmt.get("fragments"):
        urls = [part.get("url") or urljoin(fmt.get("fragment_base_url") or fmt["url"], part["path"])
                for part in fmt["fragments"]]
        reads = [(lambda u=urls[n]: frames.from_fragment(fetch(fmt, 0, STRETCH, u)[0]))
                 for n in _spread(len(urls))]
    elif "m3u8" in str(fmt.get("protocol")):
        reads = _playlist(fmt)
    else:
        head, total = fetch(fmt)
        got = _header(fmt, head, total, track)
        if got:
            yield (*got, True)
            return
        if not total:
            raise Refused("no frames")
        reads = [(lambda at=at: frames.from_fragment(fetch(fmt, at, STRETCH)[0]))
                 for at in dict.fromkeys((total // 2, total * 3 // 4, total // 4, 0))]
    seen = []
    for read in reads:
        got = read()
        if got and len(got) >= frames.CONFIRM and got not in seen:
            seen.append(got)
            yield got, (), False
            if len(seen) == 2:
                return
    if not seen:
        raise Refused("no frames")
    yield seen[0], (), True         # there is no more of it than this


def _header(fmt, head, total, track):
    """What an ordinary mp4 lists about all its frames."""
    for kind, a, b in frames.boxes(head):
        if kind == b"moov":
            moov = head[a:b] if b <= len(head) else head[a:] + fetch(fmt, len(head), b - len(head))[0]
            return frames.from_moov(moov, track)
        if b > len(head) and kind == b"mdat" and total and b < total:   # header at the end
            tail = fetch(fmt, b, min(total - b, frames.MAX_HEADER))[0]
            return next((frames.from_moov(tail[x:y], track) for k, x, y in frames.boxes(tail)
                         if k == b"moov"), None)
    return None


def _playlist(fmt):
    listing = fetch(fmt, 0, STRETCH)[0].decode("utf-8", "replace")
    if re.search(r"#EXT-X-KEY:(?!METHOD=NONE)|#EXT-X-BYTERANGE", listing):
        raise Refused("encrypted or packed pieces")
    parts = [x.strip() for x in listing.splitlines() if x.strip() and not x.startswith("#")]
    if not parts:
        raise Refused("empty list")

    def read(n, at=0):
        data = fetch(fmt, at, STRETCH, urljoin(fmt["url"], parts[n]))[0]
        return frames.from_fragment(data) if "#EXT-X-MAP" in listing \
            or data[4:8] in (b"styp", b"moof") else frames.from_ts(data)
    reads = [(lambda n=n: read(n)) for n in _spread(len(parts))]
    if len(parts) == 1:             # one long piece: also look further in
        def later():
            size = fetch(fmt, 0, 1, urljoin(fmt["url"], parts[0]))[1] or 0
            return read(0, size - STRETCH) if size > STRETCH else None
        reads.append(later)
    return reads


class Comparer:
    """The renamed files of one folder, and what is known about the site."""

    def __init__(self, files, kind, say=None):
        self.kind = kind
        self.paths = [f.path for f in files]
        self.by_size = collections.defaultdict(list)
        for f in files:
            self.by_size[f.size].append(f.path)
        self.say = say or (lambda text: None)
        self.fits = collections.Counter()       # quality -> matches
        self.checked = self.matched = self.unknown = 0
        self.by_bytes = 0
        self.claimed = {}                       # path -> video
        self.known = {}                         # video -> path, for this session
        self.settled = False                    # downloads may start
        self.why = None                         # Failure, where the site told nothing
        self.off = False                        # comparing is no use here
        self._index = None
        self._lock = threading.Lock()
        self._reading = threading.Lock()

    def index(self):
        with self._reading:
            if self._index is None:
                self._index = frames.Index(
                    self.paths, "vide" if self.kind == VIDEO else "soun",
                    lambda n, total: n % 100 or self.say(f"Reading your files, {n} of {total}"))
            return self._index

    def how(self):
        """What this site allows, in one sentence, or None while unclear."""
        if self.by_bytes:
            return "This site has the same files, so size and content are compared."
        if self.matched:
            return "The files here differ from the ones on the site, so the frames inside are compared."
        if self.off:
            return "This site gives nothing to compare renamed files with."
        return None

    def _qualities(self, info):
        """Formats to try: those that fitted before, the one that would be
        downloaded, then the best."""
        wanted = {f.get("format_id") for f in info.get("requested_formats") or [info]}
        out = []
        for f in info.get("formats") or [info]:
            v, a = f.get("vcodec") != "none", f.get("acodec") != "none"
            if f.get("ext") == "mhtml" or not f.get("url") or f.get("has_drm") \
                    or not (v if self.kind == VIDEO else a and not v):
                continue
            fits = self.fits[f.get("format_id")]
            out.append(((-fits, f.get("format_id") not in wanted, -(f.get("height") or 0),
                         -(f.get("tbr") or 0)), len(out), f))
        out = [x[2] for x in sorted(out)]
        if self.matched >= SURE:
            return [f for f in out if self.fits[f.get("format_id")]
                    or f.get("format_id") in wanted][:QUALITIES]
        return out[:QUALITIES]

    def check(self, key, info):
        """(HAVE, path), (NEW, None) or (UNKNOWN, None)."""
        if key in self.known:
            return HAVE, self.known[key]
        if info.get("_type") == "playlist":     # its videos are compared one by one later
            return NEW, None
        verdict, path = UNKNOWN, None
        for fmt in self._qualities(info):
            try:
                path = self._same_file(fmt) if is_file(fmt) else None
                by_bytes = path is not None
                # a tag or a cover changes the size of a file, but not its frames
                if not path and len(self.claimed) < len(self.paths):
                    path = self._same_frames(fmt)
                verdict = NEW
            except Refused:
                # with a size and no such file, it can't be a plain copy
                if is_file(fmt) and fmt.get("filesize") and self.by_bytes:
                    verdict = NEW
                continue
            if path:
                with self._lock:
                    if self.claimed.setdefault(path, key) != key:
                        path = None
                        continue
                    self.known[key] = path
                    self.fits[fmt.get("format_id")] += 1
                    self.by_bytes += by_bytes
                break
        with self._lock:
            self.checked += 1
            self.matched += bool(path)
            self.unknown += verdict == UNKNOWN
        return (HAVE, path) if path else (verdict, None)

    def missed(self, count, why):
        """The site told nothing about these, so they weren't compared."""
        with self._lock:
            self.checked += count
            self.unknown += count
            self.why = why or self.why

    def _same_frames(self, fmt):
        left = None
        for sizes, starts, whole in remote_frames(fmt, "vide" if self.kind == VIDEO else "soun"):
            found = self.index().look(sizes, starts, whole)
            left = [p for p in found if p not in self.claimed and (left is None or p in left)]
            if not left:
                return None
        return left[0]

    def _same_file(self, fmt):
        size, head = fmt.get("filesize"), None
        if not size:
            head, size = fetch(fmt)
        paths = [p for p in self.by_size.get(size, ()) if p not in self.claimed]
        if not paths:
            return None
        places = sorted({0, max(0, size // 2), max(0, size - PIECE)})
        for at in places:
            if head is None or at:
                try:
                    head, total = fetch(fmt, at)
                except Refused:
                    if at:
                        break           # no jumping around on this site: the start has to do
                    raise
                if total != size:
                    return None
            paths = [p for p in paths if _read(p, at, len(head)) == head]
            if not paths:
                return None
        return paths[0]


def _read(path, at, size):
    try:
        with open(path, "rb") as f:
            f.seek(at)
            return f.read(size)
    except OSError:
        return None


