"""Media helpers that more than one part needs."""

import json
import os
import shutil
import struct
import subprocess

from ..util import IS_WINDOWS, SUBPROC_FLAGS, data_dir

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".m4v", ".ts",
              ".wmv", ".mpg", ".mpeg", ".m2ts", ".ogv", ".3gp"}
AUDIO_EXTS = {".mp3", ".m4a", ".opus", ".ogg", ".wav", ".flac", ".aac", ".mka"}


def kind_of(path):
    ext = os.path.splitext(path)[1].lower()
    return "video" if ext in VIDEO_EXTS else "audio" if ext in AUDIO_EXTS else "other"


def tools_dir():
    """Where the app keeps the helper programs it downloads."""
    d = os.path.join(data_dir(), "bin")
    os.makedirs(d, exist_ok=True)
    return d


def find_tool(name):
    """Full path of ffmpeg, ffprobe, yt-dlp, deno..., or None. The app's own
    copy wins, so an old copy elsewhere on the PC can't get in the way."""
    own = os.path.join(tools_dir(), name + (".exe" if IS_WINDOWS else ""))
    return own if os.path.isfile(own) else shutil.which(name)


def _mp4_duration(f, end):
    pos = 0
    while pos + 8 <= end:
        f.seek(pos)
        head = f.read(16)
        if len(head) < 8:
            return None
        size, kind = struct.unpack(">I4s", head[:8])
        skip = 8
        if size == 1 and len(head) == 16:
            size, skip = struct.unpack(">Q", head[8:])[0], 16
        elif size == 0:
            size = end - pos
        if size < skip:
            return None
        if kind == b"moov":
            f.seek(pos + skip)
            box = f.read(256)
            i = box.find(b"mvhd")
            if i < 0:
                return None
            i += 4
            if box[i] == 0:
                scale, length = struct.unpack(">II", box[i + 12:i + 20])
            else:
                scale, length = struct.unpack(">IQ", box[i + 20:i + 32])
            return length / scale if scale else None
        pos += size
    return None


def _mkv_duration(f):
    data = f.read(65536)
    i = data.find(b"\x15\x49\xa9\x66")              # the Info section
    if i < 0:
        return None
    info = data[i:i + 1024]
    scale = 1000000
    j = info.find(b"\x2a\xd7\xb1")
    if j >= 0:
        n = info[j + 3] & 0x7F
        scale = int.from_bytes(info[j + 4:j + 4 + n], "big")
    for n, fmt in ((8, ">d"), (4, ">f")):
        j = info.find(b"\x44\x89" + bytes([0x80 | n]))
        if j >= 0:
            return struct.unpack(fmt, info[j + 3:j + 3 + n])[0] * scale / 1e9
    return None


def header_duration(path):
    """Length in seconds read from an mp4/mov/m4a/mkv/webm header, or None.
    Takes well under a millisecond on a local disk."""
    try:
        with open(path, "rb") as f:
            magic = f.read(8)
            f.seek(0)
            if magic[:4] == b"\x1aE\xdf\xa3":
                d = _mkv_duration(f)
            elif magic[4:8] in (b"ftyp", b"moov", b"free", b"mdat", b"wide", b"skip"):
                d = _mp4_duration(f, os.path.getsize(path))
            else:
                return None
        return d if d and 0 < d < 1e7 else None
    except (OSError, struct.error, IndexError, ZeroDivisionError):
        return None


def probe(path, timeout=30):
    """ffprobe's full answer as a dict, or None. Slow (~50 ms): use
    header_duration first."""
    exe = find_tool("ffprobe")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-show_format", "-show_streams",
                            "-of", "json", path], capture_output=True,
                           timeout=timeout, creationflags=SUBPROC_FLAGS)
        return json.loads(r.stdout or b"{}") or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def duration(path):
    """Length in seconds, the quick way if possible, or None."""
    d = header_duration(path)
    if d is None:
        try:
            d = float((probe(path) or {})["format"]["duration"])
        except (KeyError, TypeError, ValueError):
            return None
    return d if d > 0 else None


def kill_tree(proc):
    """Stop a program and everything it started. On Windows, some installers
    (Chocolatey, Scoop) put a small starter program on PATH: ending only that
    one would leave the real ffmpeg running and holding its files."""
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15, creationflags=SUBPROC_FLAGS)
        except (OSError, subprocess.SubprocessError):
            pass
    if proc.poll() is None:
        proc.kill()
