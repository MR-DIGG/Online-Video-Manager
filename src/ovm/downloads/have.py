"""Which videos of a playlist are already in the folder?

Nothing is recorded about past downloads, so the files themselves have to
answer. The cheapest clue comes first:

1. the site's id at the end of a file name, or the same title and length
2. no file of about that length: new
3. renamed files whose lengths follow the playlist's order, video after video:
   the lengths of ten songs in a row are as telling as a fingerprint
4. files of that length: ask the site for that video's exact length and file
   sizes, and compare

Each file can only stand for one video.
"""

import itertools
import os
import re
import unicodedata
from bisect import bisect_left
from urllib.parse import parse_qs, urlparse

from ..folder.files import scan_folder
from .options import AUDIO, VIDEO

NEW, HAVE, PROBABLY = "new", "have", "probably"

ROUNDED = 1.25      # seconds: sites round lengths up, down or to the nearest
EXACT = 0.2         # seconds: when the site gives an exact length
EXTRAS = 300_000    # bytes that subtitles or a small cover picture can add
ASK_LIMIT = 40      # videos worth asking the site about before anything starts
STEP = 5            # videos or files that may be missing between two in a row
TAG = re.compile(r"\[([^\[\]]+)\](?: \([^()]*\))*$")
PART = re.compile(r"\((?:\d+h)?\d+m\d\ds-(?:(?:\d+h)?\d+m\d\ds|end)\)")
FRAGMENT = re.compile(r"\.f\d+[\w-]*$|\.temp$")


def local_files(folder, job=None):
    """The media files in a folder and its subfolders."""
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


def _is_id(tag):
    """Looks like a YouTube id rather than a word such as "REMASTERED"."""
    return bool(re.fullmatch(r"[\w-]{11}", tag)) and sum(
        bool(re.search(p, tag)) for p in ("[a-z]", "[A-Z]", r"\d")) >= 2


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


# ------------------------------------------------- the order gives it away

# what yt-dlp puts in file names for characters that Windows doesn't allow
SWAPS = str.maketrans({":": "\uff1a", "?": "\uff1f", '"': "\uff02", "*": "\uff0a", "<": "\uff1c",
                       ">": "\uff1e", "|": "\uff5c", "/": "\u29f8", "\\": "\u29f9"})


def _natural(path):
    """"clip 2" before "clip 10", as the renaming tool numbers them."""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x)
            for x in re.split(r"(\d+)", os.path.normcase(path).lower()) if x]


def runs(lengths, durations, jumbled=False, window=(-ROUNDED, ROUNDED)):
    """Stretches where two lists go up together: [(position in lengths,
    position in durations)]. Only stretches too long to be chance count.
    With jumbled, files may be a few places out of order, as they are when
    several downloads ran at once."""
    steps = [(a, b) for a in range(1, STEP + 1)
             for b in range(-STEP if jumbled else 1, STEP + 1) if b]
    n, m = len(lengths), len(durations)
    order = sorted(range(m), key=durations.__getitem__)
    ranked = [durations[i] for i in order]
    pairs = []
    for i, d in enumerate(lengths):
        k = bisect_left(ranked, d + window[0])
        while k < m and ranked[k] <= d + window[1]:
            pairs.append((i, order[k]))
            k += 1
    if not pairs:
        return []
    # how often would a stretch of this many come up by itself?
    luck = len(pairs) / (n * m) * len(steps)
    if luck >= 0.7:
        return []           # nearly everything is equally long
    need, chance = 2, len(pairs) * luck
    while chance > 0.001:
        need, chance = need + 1, chance * luck
    pairs.sort()
    size, before = {}, {}
    for i, j in pairs:
        best, prev = 0, None
        for a, b in steps:
            got = size.get((i - a, j - b), 0)
            if got > best:
                best, prev = got, (i - a, j - b)
        size[i, j], before[i, j] = best + 1, prev
    out, used_i, used_j = [], set(), set()
    for end in sorted(size, key=size.get, reverse=True):
        if size[end] < need:
            break
        chain, mine, at = [], set(), end
        while at and at[0] not in used_i and at[1] not in used_j:
            if at[1] not in mine:       # jumbled steps can come back to a file
                chain.append(at)
                mine.add(at[1])
            at = before[at]
        if len(chain) >= need:
            out += chain
            used_i.update(i for i, _ in chain)
            used_j.update(j for _, j in chain)
    return out


def match_order(entries, wanted, files, free, window=(-ROUNDED, ROUNDED)):
    """{entry: file} for renamed files that still follow the playlist's order,
    going by when they were saved, or by a number in the name that was given
    in playlist or title order. Returns that and the window of differences
    between listed and real lengths."""
    found, narrow = {}, window != (-ROUNDED, ROUNDED)

    def title(n):
        return (entries[n].get("title") or "").translate(SWAPS).lower()
    def created(i):
        try:
            st = os.stat(files[i].path)
        except OSError:
            return 0
        return getattr(st, "st_birthtime", st.st_ctime)     # Windows: created

    created = {i: created(i) for i in free}.get
    changed = lambda i: getattr(files[i], "mtime", 0)           # noqa: E731
    number = lambda i: _natural(files[i].path)                  # noqa: E731
    for jumbled in (False, True):
        for list_key, file_key in itertools.product((None, title), (created, changed, number)):
            for backwards in (False, True):
                left = [n for n in wanted if n not in found]
                taken = set(found.values())
                rest = sorted((i for i in free if i not in taken), key=file_key)
                if len(left) < 5 or len(rest) < 5:
                    return found, window
                if list_key:
                    left.sort(key=list_key)
                if backwards:
                    left.reverse()
                for a, b in runs([entries[n]["duration"] for n in left],
                                 [files[i].duration for i in rest], jumbled, window):
                    found[left[a]] = rest[b]
                if not narrow and len(found) >= 50:
                    # A site always rounds the same way. Knowing how leaves
                    # far fewer files that fit by chance, so start over.
                    off = sorted(files[i].duration - entries[n]["duration"]
                                 for n, i in found.items())
                    cut = len(off) // 50
                    window = max(off[cut] - 0.08, -ROUNDED), min(off[-1 - cut] + 0.08, ROUNDED)
                    return match_order(entries, wanted, files, free, window)
    return found, window


# --------------------------------------------------------- the decision

def match(entries, files, kind=VIDEO, ask=None, converted=False, types=None,
          extra=EXTRAS, later=None):
    """[(state, path or None)] for entries [{id, title, duration, ...}].

    `ask(entries)` gets full details from the site: {index: info}. It is slow
    and sites refuse after some hundreds, so it is called at most once and for
    few entries. When there are more, they are NEW or PROBABLY, whichever is
    likelier, and `later` gets their look-alike files, {index: [file]}, to
    compare when their turn to download comes."""
    # what a broken file holds is unknown, so its ending has to do
    files = [f for f in files if f.problem != "unfinished"
             and (f.has_video == (kind == VIDEO) or f.problem == "broken")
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

    # a file that still names another video's id isn't this one
    nameless = [i for i in free if files[i].duration is not None
                and not _is_id(name_id(files[i].path) or "")]
    timed = [n for n in rest if _number(entries[n].get("duration"))]
    lined_up, window = match_order(entries, timed, files, nameless)
    for n, i in lined_up.items():
        take(n, i, HAVE)
    rest = [n for n in rest if n not in lined_up]
    # when most of the list lined up, what didn't is most likely new
    likely = NEW if len(lined_up) * 2 >= len(timed) > 0 else PROBABLY
    order = sorted((files[i].duration, i) for i in nameless if i in free)
    lengths = [d for d, _ in order]

    def close(seconds, low=-ROUNDED, high=ROUNDED):
        k = bisect_left(lengths, seconds + low)
        while k < len(order) and order[k][0] <= seconds + high:
            yield order[k][1]
            k += 1

    unclear = {}
    for n in rest:
        d = _number(entries[n].get("duration"))
        found = list(close(d, *window)) if d else []
        if found or not d and order:    # YouTube lists Shorts without lengths
            unclear[n] = found
    if not unclear:
        return result

    if later is not None and len(unclear) > ASK_LIMIT:
        for n, found in unclear.items():
            later[n] = [files[i] for i in (found or free)]
            result[n] = (likely, None)
        return result

    infos = (ask([(n, entries[n]) for n in unclear]) if ask else None) or {}
    pairs = []
    for n, found in unclear.items():
        info = infos.get(n)
        length = _number(entries[n].get("duration"))
        if not length:
            length = _number((info or {}).get("duration"))
            found = list(close(length)) if length else []
        for i in found:
            gap = abs(files[i].duration - length)
            state, gap = compare(info, files[i], kind, converted, extra) if info else (PROBABLY, gap)
            if state != NEW:
                pairs.append((state != HAVE, gap, n, i))
    done = set()
    for unsure, _gap, n, i in sorted(pairs):
        if n not in done and i in free:
            take(n, i, PROBABLY if unsure else HAVE)
            done.add(n)
    return result
