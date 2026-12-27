"""Recognize a recording by the byte sizes of its frames.

Joining picture and sound, adding a cover or turning .ts pieces into an .mp4
changes the file, but every frame inside keeps its exact bytes. An mp4 lists
the size of each frame in its header, so a stretch of frame sizes is a
fingerprint that costs one small read and no decoding."""

import collections
import struct
from array import array

RUN = 6             # frames after a keyframe that make up one key
VARIED = 4          # different sizes a key needs, or it's a still picture
CONFIRM = 12        # frames in a row that have to agree
EDGE = 5            # frames that may be missing at either end of a whole video
FEW = 8             # keyframes that are too few to tell files apart by
TRIED = 20          # files compared in full per stretch
MAX_HEADER = 64 << 20


def boxes(data, start=0, end=None):
    """(kind, body start, end) of each mp4 box in data."""
    end = len(data) if end is None else end
    while start + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, start)
        head = 8
        if size == 1:
            if start + 16 > end:
                return
            size, head = struct.unpack_from(">Q", data, start + 8)[0], 16
        elif size == 0:
            size = end - start
        if size < head:
            return
        yield kind, start + head, start + size
        start += size


def _find(data, span, *path):
    for kind in path:
        span = next(((a, b) for k, a, b in boxes(data, *span) if k == kind), None)
        if span is None:
            return None
    return span


def _numbers(data, start, count):
    out = array("I", data[start:start + 4 * count])
    if out.itemsize != 4:
        return None
    if struct.pack("=I", 1) != struct.pack(">I", 1):
        out.byteswap()
    return out


def from_moov(moov, track):
    """(frame sizes, keyframe positions) of the first track of a kind."""
    for kind, a, b in boxes(moov):
        if kind != b"trak" or b > len(moov):
            continue
        hdlr = _find(moov, (a, b), b"mdia", b"hdlr")
        if not hdlr or moov[hdlr[0] + 8:hdlr[0] + 12] != track.encode():
            continue
        table = _find(moov, (a, b), b"mdia", b"minf", b"stbl")
        stsz = table and _find(moov, table, b"stsz")
        if not stsz:
            return None
        same, count = struct.unpack_from(">II", moov, stsz[0] + 4)
        if same or count < CONFIRM:
            return None
        sizes = _numbers(moov, stsz[0] + 12, count)
        stss = _find(moov, table, b"stss")
        keys = [k - 1 for k in _numbers(moov, stss[0] + 8, struct.unpack_from(
            ">I", moov, stss[0] + 4)[0])] if stss else []
        return sizes, keys
    return None


def frame_sizes(path, track="vide"):
    """The same for a file on disk, or None if it isn't a normal mp4."""
    try:
        with open(path, "rb") as f:
            pos = 0
            while True:
                f.seek(pos)
                head = f.read(16)
                if len(head) < 8:
                    return None
                size, kind = struct.unpack(">I4s", head[:8])
                skip = 8
                if size == 1:
                    size, skip = struct.unpack(">Q", head[8:16])[0], 16
                if kind == b"moov" and skip <= size <= MAX_HEADER:
                    f.seek(pos + skip)
                    return from_moov(f.read(size - skip), track)
                if size < skip:
                    return None
                pos += size
    except (OSError, struct.error, IndexError):
        return None


def from_fragment(data):
    """Frame sizes in the first movie fragment found anywhere in data. It is
    only used for files with a single track."""
    at = data.find(b"moof")
    while at >= 4:
        try:
            size = struct.unpack_from(">I", data, at - 4)[0]
            if at - 4 + size <= len(data):
                traf = _find(data, (at + 4, at - 4 + size), b"traf")
                trun = traf and _find(data, traf, b"trun")
                if trun:
                    return _trun(data, trun[0])
        except struct.error:
            pass
        at = data.find(b"moof", at + 4)
    return None


def from_webm(data):
    """Frame sizes in a piece of a .webm, starting at its first cluster."""
    at = data.find(b"\x1f\x43\xb6\x75")
    if at < 0:
        return None
    tracks, end = {}, len(data)
    at = _vint(data, at + 4)[1]             # a cluster holds blocks; step inside
    while at < end - 12:
        first = data[at]
        width = 1 if first & 0x80 else 2 if first & 0x40 else 3 if first & 0x20 else 4
        kind = data[at:at + width]
        size, body = _vint(data, at + width)
        if kind in (b"\x1f\x43\xb6\x75", b"\xa0"):    # next cluster, block group
            at = body
            continue
        if size is None or body + size > end:
            break
        if kind in (b"\xa3", b"\xa1"):
            track, inside = _vint(data, body)
            tracks.setdefault(track, []).append(body + size - inside - 3)
        at = body + size
    return max(tracks.values(), key=sum, default=None)


def _vint(data, at):
    """(number or None if unknown, where it ends)"""
    first = data[at]
    width = next((n for n in range(1, 9) if first & 0x80 >> n - 1), 8)
    value = int.from_bytes(data[at:at + width], "big") & (1 << 7 * width) - 1
    return (None if value == (1 << 7 * width) - 1 else value), at + width


def _trun(data, p):
    flags, count = struct.unpack_from(">II", data, p)
    flags &= 0xFFFFFF
    if not flags & 0x200:
        return None
    p += 8 + 4 * bool(flags & 1) + 4 * bool(flags & 4)
    before = 4 * bool(flags & 0x100)
    step = before + 4 + 4 * bool(flags & 0x400) + 4 * bool(flags & 0x800)
    return [struct.unpack_from(">I", data, p + before + i * step)[0] for i in range(count)]


def from_ts(data):
    """Frame sizes, as an mp4 would list them, of the picture in a .ts piece.
    The last frame is left out: it may be cut off."""
    start = next((i for i in range(min(188, len(data))) if data[i:i + 1] == b"G"
                  and data[i + 188:i + 189] in (b"G", b"")), None)
    if start is None:
        return None
    pmt = video = None
    frames, now = [], None
    for p in range(start, len(data) - 187, 188):
        if data[p] != 0x47:
            return None
        pid = (data[p + 1] & 0x1F) << 8 | data[p + 2]
        first, control = data[p + 1] & 0x40, data[p + 3] >> 4 & 3
        if data[p + 3] & 0xC0:
            return None                             # encrypted
        q = p + 4 + (1 + data[p + 4] if control & 2 else 0)
        body = data[q:p + 188] if control & 1 else b""
        if first and pid == 0 and body:
            t = body[1 + body[0]:]
            pmt = (t[10] & 0x1F) << 8 | t[11]
        elif first and pid == pmt and video is None:
            t = body[1 + body[0]:]
            end = ((t[1] & 0xF) << 8 | t[2]) - 1
            i = 12 + ((t[10] & 0xF) << 8 | t[11])
            while i + 5 <= min(end, len(t)):
                if t[i] in (0x1B, 0x24):
                    video = (t[i + 1] & 0x1F) << 8 | t[i + 2]
                    break
                i += 5 + ((t[i + 3] & 0xF) << 8 | t[i + 4])
        elif pid == video and body:
            if first:
                now = [body[9 + body[8]:]]
                frames.append(now)
            elif now:
                now.append(body)
    return [_as_mp4(b"".join(f)) for f in frames[:-1]] or None


def _as_mp4(data):
    """Size of a frame once its start codes are replaced by 4-byte lengths."""
    total, at = 0, data.find(b"\0\0\1")
    while at >= 0:
        nxt = data.find(b"\0\0\1", at + 3)
        unit = data[at + 3:nxt if nxt >= 0 else len(data)].rstrip(b"\0")
        total += 4 + len(unit)
        at = nxt
    return total


def dull(sizes):
    """Hardly anything moves, as in a song with a still picture. Other songs
    can have the very same frames."""
    middle = sorted(sizes)[len(sizes) // 2]
    return middle < 200 or middle * 200 < max(sizes)


def alike(path, track, sizes):
    """Does a file hold all these frames of a track, and no others?"""
    have = (frame_sizes(path, track) or [None])[0]
    if have is None or abs(len(have) - len(sizes)) > EDGE:
        return False
    for shift in range(-EDGE, EDGE + 1):
        a, b = max(0, -shift), min(len(sizes), len(have) - shift)
        if b - a >= max(CONFIRM, len(sizes) - EDGE) and have[a + shift:b + shift] == sizes[a:b]:
            return True
    return False


def keys(sizes, starts=()):
    """Places to look a stretch of frames up by."""
    if not starts:          # sound: every frame is alike, so let the sizes pick
        starts = [i for i, s in enumerate(sizes) if s % 64 == 7]
    elif len(starts) < FEW:     # short clips can share their only keyframe
        starts = sorted({*starts, *(i for i, s in enumerate(sizes) if s % 16 == 7)})
    for i in starts:
        part = tuple(sizes[i + 1:i + 1 + RUN])
        if len(part) == RUN and len(set(part)) >= VARIED:
            yield i, hash(part)


class Index:
    """Which of these files holds a stretch of frames?"""

    def __init__(self, paths, track="vide", step=None):
        self.track, self.paths, self.found = track, [], {}
        self.unreadable = 0
        for n, path in enumerate(paths):
            if step:
                step(n, len(paths))
            self.add(path)

    def add(self, path):
        n = len(self.paths)
        self.paths.append(path)
        got = frame_sizes(path, self.track)
        if not got:
            self.unreadable += 1
            return
        for _, key in keys(*got):
            files = self.found.setdefault(key, [])
            if not files or files[-1] != n:
                files.append(n)

    def look(self, sizes, starts=(), whole=False):
        """Paths of the files that contain this stretch, all of it. With
        whole=True the stretch is a complete video, and the file has to hold
        that and nothing else: many videos share an intro."""
        sizes = array("I", sizes)
        anywhere = range(len(sizes)) if self.track == "vide" else ()
        first, hits = {}, collections.Counter()
        for i, key in keys(sizes, starts or anywhere):
            for n in self.found.get(key, ()):
                first.setdefault(n, i)
                hits[n] += 1
        # the right file has nearly every key, one with the same intro only some
        return [self.paths[n] for n, _ in hits.most_common(TRIED)
                if self._holds(self.paths[n], sizes, first[n], whole)]

    def _holds(self, path, sizes, i, whole):
        got = frame_sizes(path, self.track)
        if not got:
            return False
        have, starts = got
        part = sizes[i + 1:i + 1 + RUN]
        loose = set(starts)     # keyframes may gain or lose a copy of the settings
        for k in starts if len(starts) >= FEW else range(len(have)):
            if have[k + 1:k + 1 + RUN] != part:
                continue
            a, b = max(0, i - k), min(len(sizes), i - k + len(have))    # what overlaps
            if b - a < CONFIRM or max(a, len(sizes) - b) > (EDGE if whole else 0):
                continue
            if whole and max(k - i, len(have) - (b + k - i)) > EDGE:
                continue
            at = a + k - i
            if have[at:at + b - a] == sizes[a:b] or all(
                    have[at + n] == sizes[a + n] or at + n in loose for n in range(b - a)):
                return True
        return False
