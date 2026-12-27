"""Which videos of a playlist are already in the folder, going by name.

Nothing is recorded about past downloads, so the files have to answer. A file
that still has the site's id at the end of its name, or a title that only one
video and one file have, is settled here. compare.py looks into the rest."""

import os
import re
import unicodedata

from ..folder.files import scan_folder
from .options import VIDEO

NEW, HAVE, PROBABLY, CHECK = "new", "have", "probably", "check"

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


def key(e):
    """What tells one video from another. Ids of pages the downloader has no
    special support for are only file names, so there the address counts."""
    if e.get("id") and e.get("site") not in (None, "generic"):
        return e["site"], str(e["id"])
    return e["url"], e.get("number")


def distinctive(vid):
    """An id long enough that another site won't use the same one. Many sites
    just count their videos, so 1234567 says little."""
    vid = str(vid)
    return len(vid) >= 15 if vid.isdigit() else \
        len(vid) >= 8 and bool(re.search(r"\d", vid) and re.search(r"[^\W\d]", vid))


def agrees(path, e):
    """Is a file with this video's id in its name really this video?"""
    if distinctive(e["id"]):
        return True
    s = stem(path)
    mine, title = plain(s[:s.rfind("[")]), plain(e.get("title"))
    # long titles are cut short in file names
    return bool(mine) and mine != plain(str(e["id"])) \
        and (mine == title or len(mine) >= 40 and title.startswith(mine))


def plain(text):
    """A title without punctuation, case and look-alike characters: yt-dlp
    swaps characters that file names can't hold for similar ones."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(c for c in text if c.isalnum())


def find(folder, e, types):
    """The files directly in a folder that are this video by name. Quick."""
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        base, ext = os.path.splitext(name)
        if ext.lower() in types and not FRAGMENT.search(base):
            if name_id(name) == str(e["id"]) and agrees(name, e):
                out.append(os.path.join(folder, name))
    return sorted(out) if len(out) >= (e.get("files") or 1) else []


def usable(files, kind=VIDEO, types=None):
    """The files whose contents can be compared."""
    return [f for f in files if not f.problem and f.has_video == (kind == VIDEO)
            and (types is None or os.path.splitext(f.path)[1].lower() in types)]


def match(entries, files, kind=VIDEO, types=None):
    """([(state, path or None)] for entries [{id, title, ...}], files left over).

    CHECK means that the name settles nothing and there are files it could be."""
    # what a broken file holds is unknown, so its ending has to do
    files = [f for f in files if f.problem != "unfinished"
             and (f.has_video == (kind == VIDEO) or f.problem == "broken")
             and (types is None or os.path.splitext(f.path)[1].lower() in types)]
    by_id, by_title, titles = {}, {}, {}
    for f in files:
        tag, s = name_id(f.path), stem(f.path)
        if tag:
            by_id.setdefault(tag, []).append(f)
        # a file with another id is another video, whatever its title
        by_title.setdefault(plain(s[:s.rfind("[")] if tag else s), []).append((f, tag))
    for e in entries:
        t = plain(e.get("title"))
        titles[t] = titles.get(t, 0) + 1

    result, used = [], set()
    for e in entries:
        t = plain(e.get("title"))
        found = [f for f in by_id.get(str(e["id"]), ()) if agrees(f.path, e)] \
            if e.get("id") else []
        if len(found) < (e.get("files") or 1):
            found = []
        if not found and len(t) >= 8 and titles[t] == 1 and len(by_title.get(t, ())) == 1:
            f, tag = by_title[t][0]
            found = [] if tag and e.get("id") else [f]
        if not found:
            result.append((CHECK, None))
            continue
        # every copy with this id belongs to this video
        good = [f for f in found if not f.problem] or found
        result.append((PROBABLY if good[0].problem else HAVE, good[0].path))
        used.update(f.path for f in found)
    left = [f for f in files if f.path not in used and not f.problem]
    if not left:
        result = [(NEW, None) if state == CHECK else (state, path) for state, path in result]
    return result, left
