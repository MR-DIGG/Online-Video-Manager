"""Which videos of a playlist are already in the folder?

Nothing is recorded about past downloads, so the files themselves have to
answer. The cheapest clue comes first:

1. the site's id at the end of a file name, or the same title and length
2. no file of about that length: new
3. files of that length: ask the site for that video's exact length and file
   sizes, and compare

Each file can only stand for one video.
"""

import os
import re
import unicodedata
from bisect import bisect_left
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

from ..core.media import duration as media_duration
from ..core.media import kind_of
from .options import AUDIO, VIDEO

NEW, HAVE, PROBABLY = "new", "have", "probably"

ROUNDED = 1.25      # seconds: sites round lengths up, down or to the nearest
EXACT = 0.2         # seconds: when the site gives an exact length
EXTRAS = 300_000    # bytes that subtitles or a small cover picture can add
TAG = re.compile(r"\[([^\[\]]+)\](?: \([^()]*\))*$")
PART = re.compile(r"\((?:\d+h)?\d+m\d\ds-(?:(?:\d+h)?\d+m\d\ds|end)\)")
FRAGMENT = re.compile(r"\.f\d+[\w-]*$|\.temp$")


@dataclass
class LocalFile:
    """Stand-in for the Folder tools' MediaFile, until that is there."""
    path: str
    size: int
    duration: float = None
    width: int = None
    height: int = None
    has_video: bool = True
    has_audio: bool = True
    problem: str = None


def _scan(folder):
    out = []
    for top, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(top, name)
            kind = kind_of(path)
            if kind == "other" or FRAGMENT.search(os.path.splitext(name)[0]):
                continue
            try:
                out.append(LocalFile(path, os.path.getsize(path), media_duration(path),
                                     has_video=kind == VIDEO))
            except OSError:
                pass
    return out


def local_files(folder, job=None):
    """The finished media files in a folder and its subfolders."""
    try:
        from ..folder.files import scan_folder
    except ImportError:
        return _scan(folder)
    return scan_folder(folder, cancelled=(lambda: job.cancelled) if job else None)


def stem(path):
    return os.path.splitext(os.path.basename(path))[0]


def name_id(path):
    """The site's id in a file name such as "Title [id].mp4", or None."""
    s = stem(path)
    if PART.search(s[s.rfind("]") + 1:]):       # only a part of the video
        return None
    m = TAG.search(s)
    return m.group(1) if m else None


def plain(text):
    """A title without punctuation, case and look-alike characters: yt-dlp
    swaps characters that file names can't hold for similar ones."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(c for c in text if c.isalnum())


def ids_in(folder, types):
    """{id: path} from the file names directly in a folder. Quick."""
    out = {}
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        base, ext = os.path.splitext(name)
        if ext.lower() in types and not FRAGMENT.search(base):
            vid = name_id(name)
            if vid:
                out[vid] = os.path.join(folder, name)
    return out


# ------------------------------------------------- what the site offers

def _number(value):
    return value if isinstance(value, (int, float)) and value > 0 else None


def exact_length(fmt):
    """YouTube puts each stream's exact length in its address."""
    query = parse_qs(urlparse(fmt.get("url") or "").query)
    try:
        return float(query["dur"][0]) or None
    except (KeyError, ValueError):
        return None


def _same_shape(fmt, file):
    """None when either side doesn't say."""
    a, b = (fmt.get("width"), fmt.get("height")), (file.width, file.height)
    if None in a or None in b or 0 in a or 0 in b:
        return None
    return all(abs(x - y) <= 2 for x, y in zip(sorted(a), sorted(b)))


def _streams(info, kind):
    """(video, sound) formats that could have been put in one file."""
    sound, picture, both = [], [], []
    for f in info.get("formats") or [info]:
        if f.get("format_note") == "storyboard" or f.get("ext") == "mhtml":
            continue
        v, a = f.get("vcodec") != "none", f.get("acodec") != "none"
        (both if v and a else picture if v else sound if a else []).append(f)
    if kind == AUDIO:
        return [(None, s) for s in sound] or [(None, b) for b in both]
    return ([(p, s) for p in picture for s in sound] + [(b, None) for b in both]
            + [(p, None) for p in picture])


def compare(info, file, kind, converted=False, extra=EXTRAS):
    """Is this file that video? HAVE, PROBABLY or NEW (not it), and how far
    apart they are, to choose between several files."""
    if file.duration is None:
        return NEW, 1
    formats = info.get("formats") or [info]
    exact = {d for d in map(exact_length, formats) if d}
    length = _number(info.get("duration"))
    gap = 0
    if exact:
        # a file is as long as its longest stream
        gap = min(abs(file.duration - d) for d in exact)
        if gap > EXACT:
            return NEW, gap
    elif length:
        gap = abs(file.duration - length)
        if gap > (ROUNDED if float(length).is_integer() else EXACT):
            return NEW, gap
    else:
        return PROBABLY, 1
    if converted:
        return PROBABLY, gap    # re-encoded sound: the size says nothing

    compared = known_shape = shape_offered = near = False
    best = None
    for video, sound in _streams(info, kind):
        parts = [p for p in (video, sound) if p]
        if video:
            shape = _same_shape(video, file)
            known_shape |= shape is not None
            shape_offered |= bool(shape)
            if shape is False:
                continue
        sizes = [_number(p.get("filesize")) for p in parts]
        sure = all(sizes)
        if not sure:
            sizes = [_number(p.get("filesize")) or _number(p.get("filesize_approx")) for p in parts]
            if not all(sizes):
                continue
        compared = True
        want = sum(sizes)
        # Joining the streams adds an index: measured at 60 to 510 bytes per
        # second of video, whatever the quality.
        low = want * 0.998 - 20_000
        high = want * 1.002 + 20_000 + 600 * file.duration
        if sure and low <= file.size <= high:
            off = abs(file.size - want) / want
            best = off if best is None else min(best, off)
        # Without real sizes there is only a bit rate, often the highest one
        # the video reaches rather than its average.
        below, above = (0.015, 0.015) if sure else (0.6, 0.15)
        if low - want * below <= file.size <= high + want * above + extra:
            near = True
    if best is not None:
        return HAVE, gap + best
    if near:
        return PROBABLY, gap
    if known_shape and not shape_offered:
        # A size the site never offered: a converted copy, or another video.
        return (PROBABLY if exact else NEW), gap
    return (NEW if compared else PROBABLY), gap


# --------------------------------------------------------- the decision

def match(entries, files, kind=VIDEO, ask=None, converted=False, types=None,
          extra=EXTRAS):
    """[(state, path or None)] for entries [{id, title, duration, ...}].

    `ask(entries)` gets full details from the site: {index: info}. It is slow,
    so it is called at most once, with only the entries that need it."""
    files = [f for f in files if f.has_video == (kind == VIDEO) and f.problem != "unfinished"
             and (types is None or os.path.splitext(f.path)[1].lower() in types)]
    result = [(NEW, None)] * len(entries)
    free = dict(enumerate(files))
    left = []

    by_id, by_title = {}, {}
    for i, f in free.items():
        tag = name_id(f.path)
        if tag:
            by_id.setdefault(tag, []).append(i)
        s = stem(f.path)
        by_title.setdefault(plain(s[:s.rfind("[")] if tag else s), []).append(i)

    def fits(entry, file, slack=ROUNDED):
        d = _number(entry.get("duration"))
        return None if d is None or file.duration is None else abs(file.duration - d) <= slack

    def take(n, i, state):
        result[n] = (state, files[i].path)
        free.pop(i, None)

    for n, e in enumerate(entries):
        found = by_id.get(str(e.get("id"))) if e.get("id") else None
        if not found:
            left.append(n)
            continue
        # The id settles it. Every copy with this id belongs to this video.
        good = [i for i in found if not files[i].problem] or found
        result[n] = (PROBABLY if files[good[0]].problem else HAVE, files[good[0]].path)
        for i in found:
            free.pop(i, None)

    rest = []
    for n in left:
        e, title = entries[n], plain(entries[n].get("title"))
        same = [i for i in by_title.get(title, []) if i in free] if len(title) >= 3 else []
        yes = [i for i in same if fits(e, files[i])]
        maybe = [i for i in same if fits(e, files[i]) is None]
        if yes:
            take(n, yes[0], HAVE)
        elif maybe:
            take(n, maybe[0], PROBABLY)
        else:
            rest.append(n)

    order = sorted((files[i].duration, i) for i in free if files[i].duration is not None)
    lengths = [d for d, _ in order]

    def close(seconds, slack):
        k = bisect_left(lengths, seconds - slack)
        while k < len(order) and order[k][0] <= seconds + slack:
            yield order[k][1]
            k += 1

    unclear = {}
    for n in rest:
        d = _number(entries[n].get("duration"))
        found = list(close(d, ROUNDED)) if d else []
        if found:
            unclear[n] = found
    if not unclear:
        return result

    infos = (ask([(n, entries[n]) for n in unclear]) if ask else None) or {}
    pairs = []
    for n, found in unclear.items():
        info = infos.get(n)
        for i in found:
            gap = abs(files[i].duration - entries[n]["duration"])
            state, gap = compare(info, files[i], kind, converted, extra) if info else (PROBABLY, gap)
            if state != NEW:
                pairs.append((state != HAVE, gap, n, i))
    done = set()
    for unsure, _gap, n, i in sorted(pairs):
        if n not in done and i in free:
            take(n, i, PROBABLY if unsure else HAVE)
            done.add(n)
    return result
