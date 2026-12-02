"""Duplicate detection, recycle-bin delete and the scan cache.

Ported from Deck. Two files are only ever linked on hard evidence:
same video id, identical bytes, or same runtime + matching frames.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess

from .util import IS_WINDOWS, SUBPROC_FLAGS, data_dir

VIDEO_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{8,})\]")

MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".m4v", ".ts",
              ".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".aac"}


def probe_media(path):
    """Return {'dur': seconds, 'video': bool} via ffprobe, or None."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "format=duration:stream=codec_type", "-of", "json", path],
            capture_output=True, text=True, timeout=30,
            creationflags=SUBPROC_FLAGS)
        data = json.loads(r.stdout or "{}")
        dur = float(data.get("format", {}).get("duration", 0) or 0)
        has_video = any(s.get("codec_type") == "video"
                        for s in data.get("streams", []))
        return {"dur": dur, "video": has_video} if dur > 0 else None
    except Exception:
        return None


def frame_hashes(path, dur,
                 points=(0.11, 0.22, 0.33, 0.44, 0.56, 0.67, 0.78, 0.89)):
    """Perceptual hash of frames at fixed fractions of the runtime:
    each frame downscaled to 16x16 grayscale -> [256-bit average hash,
    std-dev]. The std-dev lets the matcher throw away black / flat /
    static frames, which otherwise 'match' everything and cause endless
    false dupe pairs. Resolution/bitrate/container independent."""
    hashes = []
    for frac in points:
        try:
            r = subprocess.run(
                ["ffmpeg", "-v", "error", "-ss", f"{dur * frac:.2f}",
                 "-i", path, "-frames:v", "1",
                 "-vf", "scale=16:16", "-pix_fmt", "gray",
                 "-f", "rawvideo", "-"],
                capture_output=True, timeout=60, creationflags=SUBPROC_FLAGS)
            buf = r.stdout[:256]
            if len(buf) < 256:
                hashes.append(None)
                continue
            avg = sum(buf) / 256
            std = (sum((x - avg) ** 2 for x in buf) / 256) ** 0.5
            bits = 0
            for b in buf:
                bits = (bits << 1) | (1 if b > avg else 0)
            hashes.append([bits, std])
        except Exception:
            hashes.append(None)
    return hashes


if hasattr(int, "bit_count"):           # Python 3.10+
    def _popcount(x):
        return x.bit_count()
else:
    def _popcount(x):
        return bin(x).count("1")


def phash_match(h1, h2, max_dist=40, min_std=10.0, min_informative=3):
    """True if the frame-hash sets look like the same footage.
    Strict on purpose (false dupes are worse than missed ones):
      - flat/black/static frames (low std-dev) carry no evidence and are
        skipped entirely — they match everything
      - ANY informative frame that differs vetoes the match
      - at least 3 informative matching frames (of 8) required to say yes
    """
    informative = 0
    for a, b in zip(h1 or [], h2 or []):
        if not a or not b:
            continue
        ba, sa = a
        bb, sb = b
        if sa < min_std or sb < min_std:
            continue
        if _popcount(ba ^ bb) > max_dist:
            return False
        informative += 1
    return informative >= min_informative


SCAN_WORKERS = min(12, max(4, (os.cpu_count() or 4)))
CACHE_FILE = os.path.join(data_dir(), "scan_cache.json")
LEGACY_CACHE_FILE = os.path.join(os.path.expanduser("~"), ".ytdlp_deck_cache.json")
CACHE_MAX_ENTRIES = 30000


def cache_key(path, size, mtime):
    return f"{path}|{size}|{int(mtime)}"


def send_to_trash(path):
    """Recoverable delete. Windows: real Recycle Bin (undoable via
    Explorer). Elsewhere: a _OVM_TRASH folder next to the file."""
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND),
                        ("wFunc", ctypes.c_uint),
                        ("pFrom", ctypes.c_wchar_p),
                        ("pTo", ctypes.c_wchar_p),
                        ("fFlags", ctypes.c_ushort),
                        ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", ctypes.c_wchar_p)]

        FO_DELETE = 3
        FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT = 0x40, 0x10, 0x4
        op = SHFILEOPSTRUCTW()
        op.wFunc = FO_DELETE
        op.pFrom = os.path.abspath(path) + "\0"   # double-null terminated
        op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
        res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        if res != 0:
            raise OSError(f"Recycle Bin refused the file (code {res})")
    else:
        trash = os.path.join(os.path.dirname(path), "_OVM_TRASH")
        os.makedirs(trash, exist_ok=True)
        dest = os.path.join(trash, os.path.basename(path))
        stem, ext = os.path.splitext(dest)
        i = 1
        while os.path.exists(dest):
            dest = f"{stem} ({i}){ext}"
            i += 1
        shutil.move(path, dest)


def quick_hash(path, size):
    """Cheap content signature: first+last 64KB. Full-file hash not needed
    for a visual dupe marker — collisions here are astronomically unlikely."""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(65536))
        if size > 131072:
            f.seek(-65536, 2)
            h.update(f.read(65536))
    return h.hexdigest()


def find_dupe_groups(files, media=None, ignored=None):
    """files: list of (name, path, size).
    media (optional): {name: {'dur': s, 'video': bool, 'phash': [ints]}}
    Returns {name: (group_index, confident)} for every file in a dupe group.

    Evidence that links two files (confident):
      - same yt-dlp video id tag  [xxxxxxxxxxx]  in the filename — this is
        an extracted VIDEO ID, not a name comparison; two different videos
        can never share one
      - byte-identical content (same size + same head/tail hash)
      - CONTENT MATCH: same duration AND matching perceptual frame hashes —
        catches the same video at different resolutions under unrelated names
    Tentative evidence (marked ≈ instead of ⧉):
      - two audio-only files with near-identical duration (no frames to compare)
    NOTE: filename/title similarity is deliberately NOT evidence. Two files
    with identical titles but different footage must never be linked.
    """
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        parent[find(a)] = find(b)

    ignored = ignored or set()

    def blocked(a, b):
        """User pressed ✕ NOT DUPES on this pair — never link them again."""
        return frozenset((a, b)) in ignored

    confident_edges = []   # (a, b) pairs with strong evidence
    keymap = {}

    def add_key(key, name):
        if key in keymap:
            if blocked(keymap[key], name):
                return
            confident_edges.append((keymap[key], name))
            union(keymap[key], name)
        else:
            keymap[key] = name
            find(name)

    by_size = {}
    for name, path, size in files:
        stem = os.path.splitext(name)[0]
        m = VIDEO_ID_RE.search(stem)
        if m:
            add_key(("id", m.group(1)), name)
        by_size.setdefault(size, []).append((name, path))
    # byte-identical pass (only same-size files are candidates)
    for size, group in by_size.items():
        if len(group) < 2 or size == 0:
            continue
        for name, path in group:
            try:
                add_key(("hash", size, quick_hash(path, size)), name)
            except OSError:
                continue
    # content pass: duration clustering + perceptual frame comparison
    if media:
        items = sorted(((n, media[n]) for n, _, _ in files
                        if media.get(n) and media[n].get("dur")),
                       key=lambda x: x[1]["dur"])
        for i in range(len(items)):
            a, ma = items[i]
            tol = max(1.5, 0.01 * ma["dur"])
            for j in range(i + 1, len(items)):
                b, mb = items[j]
                if mb["dur"] - ma["dur"] > tol:
                    break
                if blocked(a, b):
                    continue
                if ma["video"] and mb["video"]:
                    if phash_match(ma.get("phash"), mb.get("phash")):
                        confident_edges.append((a, b))
                        union(a, b)
                elif not ma["video"] and not mb["video"]:
                    if abs(mb["dur"] - ma["dur"]) <= 0.3:
                        union(a, b)   # tentative — no confident edge recorded
    # keep only real groups (2+ members), number them in name order.
    # PAIRS ONLY: if 3+ files land in one group, mark just the two largest —
    # the leftovers get picked up by the next refresh once the pair is dealt
    # with. Keeps every dupe decision a simple A-vs-B call.
    sizes = {name: size for name, _, size in files}
    members = {}
    for name, _, _ in files:
        if name in parent:
            members.setdefault(find(name), []).append(name)
    confident_roots = {find(a) for a, b in confident_edges}
    result = {}
    gi = 0
    for root in sorted(members, key=lambda r: min(members[r]).lower()):
        names = members[root]
        if len(names) < 2:
            continue
        pair = sorted(names, key=lambda n: (-sizes.get(n, 0), n.lower()))[:2]
        conf = root in confident_roots
        for n in pair:
            result[n] = (gi, conf)
        gi += 1
    return result
