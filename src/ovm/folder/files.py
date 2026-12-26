"""Reads what a media file is (length, picture size, format) from its header.

mp4/mov and mkv/webm headers are parsed here, which takes well under a
millisecond; every other type is handed to ffprobe. Results are remembered in
memory only, keyed by the file itself, so they survive a rename but not a
restart. Nothing is written to disk.
"""

import json
import os
import struct
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass

from ..core.media import AUDIO_EXTS, VIDEO_EXTS, find_tool
from ..util import SUBPROC_FLAGS

MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
MP4_EXTS = {".mp4", ".m4v", ".mov", ".m4a", ".3gp"}
MKV_EXTS = {".mkv", ".webm", ".mka"}

SKIP_DIRS = {"_OVM_TRASH", "$RECYCLE.BIN", "System Volume Information"}
WORKERS = 8
MAX_HEADER = 256 * 1024 * 1024       # refuse to load a "header" beyond this


@dataclass(eq=False)
class MediaFile:
    path: str
    name: str
    ext: str
    size: int
    mtime: float
    key: tuple = ()                  # identifies the file's content this session
    duration: float | None = None    # seconds
    width: int = 0
    height: int = 0
    has_video: bool = False
    has_audio: bool = False
    codec: str | None = None         # of the picture, or of a sound file
    problem: str | None = None       # None, "unfinished" or "broken"


_CODECS = {"avc1": "h264", "avc3": "h264", "hev1": "hevc", "hvc1": "hevc", "vp09": "vp9",
           "vp08": "vp8", "av01": "av1", "mp4v": "mpeg4", "mp4a": "aac", "opus": "opus",
           ".mp3": "mp3", "V_MPEG4/ISO/AVC": "h264", "V_MPEGH/ISO/HEVC": "hevc",
           "V_VP9": "vp9", "V_VP8": "vp8", "V_AV1": "av1", "V_MPEG4/ISO/ASP": "mpeg4",
           "A_OPUS": "opus", "A_VORBIS": "vorbis", "A_AAC": "aac", "A_MPEG/L3": "mp3",
           "A_FLAC": "flac"}


def _codec(tag):
    tag = tag.decode("ascii", "replace").strip("\0 ")
    return _CODECS.get(tag) or _CODECS.get(tag.lower()) or tag.lower() or None


def _blank():
    return {"duration": None, "width": 0, "height": 0, "codec": None,
            "has_video": False, "has_audio": False}


# ------------------------------------------------------------------ mp4 / mov
class _Unfinished(Exception):
    """The file ends before its header says it should."""


class _Unknown(Exception):
    """Not a layout this module understands; ask ffprobe."""


def _boxes(buf, pos, end):
    """(type, content start, content end) of each box inside buf[pos:end]."""
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", buf, pos)
        head = 8
        if size == 1:
            if pos + 16 > end:
                return
            size, head = struct.unpack_from(">Q", buf, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            return
        yield kind, pos + head, pos + size
        pos += size


def _child(buf, start, end, *path):
    for want in path:
        for kind, a, b in _boxes(buf, start, end):
            if kind == want:
                start, end = a, b
                break
        else:
            return None
    return start, end


def _mp4_track(buf, start, end, info):
    hdlr = _child(buf, start, end, b"mdia", b"hdlr")
    if not hdlr:
        return
    kind = bytes(buf[hdlr[0] + 8:hdlr[0] + 12])
    stsd = _child(buf, start, end, b"mdia", b"minf", b"stbl", b"stsd")
    codec = _codec(bytes(buf[stsd[0] + 12:stsd[0] + 16])) if stsd else None
    if kind == b"soun":
        info["has_audio"] = True
        info["codec"] = info["codec"] or codec
    if kind != b"vide":
        return
    info["has_video"] = True
    info["codec"] = codec
    tkhd = _child(buf, start, end, b"tkhd")
    if not tkhd:
        return
    # the last 44 bytes are always a 3x3 matrix followed by width and height
    a, b = struct.unpack_from(">ii", buf, tkhd[1] - 44)
    w, h = struct.unpack_from(">II", buf, tkhd[1] - 8)
    w, h = w >> 16, h >> 16
    if a == 0 and b != 0:            # turned on its side, as phones do
        w, h = h, w
    if w * h > info["width"] * info["height"]:
        info["width"], info["height"] = w, h


def _parse_mp4(f, size):
    info = _blank()
    pos, moov, overrun, first = 0, None, False, True
    while pos + 8 <= size:
        f.seek(pos)
        head = f.read(16)
        n, kind = struct.unpack_from(">I4s", head)
        hl = 8
        if n == 1 and len(head) == 16:
            n, hl = struct.unpack_from(">Q", head, 8)[0], 16
        elif n == 0:
            n = size - pos
        if first and kind not in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
            raise _Unknown
        first = False
        if n < hl:
            break
        if kind == b"mdat" and pos + n > size:
            overrun = True
        if kind == b"moov":
            if pos + n > size:
                raise _Unfinished
            if n > MAX_HEADER:
                raise _Unknown
            f.seek(pos + hl)
            moov = f.read(n - hl)
        pos += n
        if moov is not None and kind == b"mdat":
            break
    if moov is None:
        raise _Unfinished
    end = len(moov)
    mvhd = _child(moov, 0, end, b"mvhd")
    if not mvhd:
        raise _Unknown
    a = mvhd[0]
    if moov[a] == 1:
        scale, dur = struct.unpack_from(">IQ", moov, a + 20)
        blank = 0xFFFFFFFFFFFFFFFF
    else:
        scale, dur = struct.unpack_from(">II", moov, a + 12)
        blank = 0xFFFFFFFF
    for kind, a, b in _boxes(moov, 0, end):
        if kind == b"trak":
            _mp4_track(moov, a, b, info)
    fragmented = _child(moov, 0, end, b"mvex")
    if fragmented:                   # length may be split over many pieces
        mehd = _child(moov, *fragmented, b"mehd")
        if not mehd:
            raise _Unknown
        a = mehd[0]
        dur = struct.unpack_from(">Q" if moov[a] == 1 else ">I", moov, a + 4)[0]
    if not scale or not dur or dur == blank:
        raise _Unknown
    if not (info["has_video"] or info["has_audio"]):
        raise _Unknown
    info["duration"] = dur / scale
    if overrun:
        info["problem"] = "unfinished"
    return info


# ----------------------------------------------------------------- mkv / webm
def _ebml_id(buf, pos):
    first = buf[pos]
    n = 9 - first.bit_length()
    if n > 4:
        raise _Unknown
    return int.from_bytes(buf[pos:pos + n], "big"), pos + n


def _ebml_size(buf, pos):
    first = buf[pos]
    n = 9 - first.bit_length()
    if n > 8:
        raise _Unknown
    value = int.from_bytes(buf[pos:pos + n], "big") & ((1 << (7 * n)) - 1)
    if value == (1 << (7 * n)) - 1:
        value = None                 # "unknown", as live recordings write
    return value, pos + n


def _elements(buf):
    pos = 0
    while pos < len(buf):
        kind, pos = _ebml_id(buf, pos)
        n, pos = _ebml_size(buf, pos)
        if n is None or pos + n > len(buf):
            return
        yield kind, buf[pos:pos + n]
        pos += n


def _uint(b):
    return int.from_bytes(b, "big")


def _parse_mkv(f, size):
    head = f.read(64)
    if head[:4] != b"\x1a\x45\xdf\xa3":
        raise _Unknown
    n, pos = _ebml_size(head, 4)
    if n is None:
        raise _Unknown
    f.seek(pos + n)
    head = f.read(12)
    kind, p = _ebml_id(head, 0)
    if kind != 0x18538067:           # Segment
        raise _Unknown
    seg, p = _ebml_size(head, p)
    pos += n + p
    unfinished = seg is not None and pos + seg > size
    end = size if seg is None else min(size, pos + seg)

    info = _blank()
    seen = set()
    while pos + 2 <= end and seen != {"info", "tracks"}:
        f.seek(pos)
        head = f.read(12)
        kind, p = _ebml_id(head, 0)
        n, p = _ebml_size(head, p)
        if kind == 0x1F43B675 and n is None:     # live recording, no sizes
            break
        if n is None:
            raise _Unknown
        if kind in (0x1549A966, 0x1654AE6B):
            if n > MAX_HEADER:
                raise _Unknown
            f.seek(pos + p)
            body = f.read(n)
            if kind == 0x1549A966:   # Info
                seen.add("info")
                parts = dict(_elements(body))
                scale = _uint(parts[0x2AD7B1]) if 0x2AD7B1 in parts else 1_000_000
                raw = parts.get(0x4489, b"")
                if len(raw) in (4, 8):
                    ticks = struct.unpack(">f" if len(raw) == 4 else ">d", raw)[0]
                    info["duration"] = ticks * scale / 1e9 or None
            else:                    # Tracks
                seen.add("tracks")
                for k, entry in _elements(body):
                    if k != 0xAE:
                        continue
                    parts = dict(_elements(entry))
                    what = _uint(parts.get(0x83, b""))
                    codec = _codec(parts.get(0x86, b""))
                    if what == 2:
                        info["has_audio"] = True
                        info["codec"] = info["codec"] or codec
                    elif what == 1:
                        info["has_video"] = True
                        info["codec"] = codec
                        v = dict(_elements(parts.get(0xE0, b"")))
                        info["width"] = _uint(v.get(0xB0, b""))
                        info["height"] = _uint(v.get(0xBA, b""))
        pos += p + n
    if unfinished:
        info["problem"] = "unfinished"
    elif "tracks" not in seen or not info["duration"]:
        raise _Unknown
    return info


# -------------------------------------------------------------------- ffprobe
def probe(path):
    """ffprobe's answer as a dict; None if ffprobe is missing, {} if it can't
    read the file."""
    exe = find_tool("ffprobe")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-show_format", "-show_streams",
                            "-show_data_hash", "md5", "-of", "json", path],
                           capture_output=True, timeout=60, creationflags=SUBPROC_FLAGS)
        return json.loads(r.stdout or b"{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def _ask_ffprobe(path):
    data = probe(path)
    if data is None:
        return {}                    # can't tell, so claim nothing
    info = _blank()
    for s in data.get("streams", []):
        if s.get("codec_type") == "audio":
            info["has_audio"] = True
            info["codec"] = info["codec"] or s.get("codec_name")
        elif (s.get("codec_type") == "video" and not info["has_video"]
              and not s.get("disposition", {}).get("attached_pic")):
            w, h = s.get("width") or 0, s.get("height") or 0
            turn = next((d["rotation"] for d in s.get("side_data_list", [])
                         if "rotation" in d), 0)
            if int(turn) % 180:
                w, h = h, w
            info.update(has_video=True, width=w, height=h, codec=s.get("codec_name"))
    try:
        info["duration"] = float(data["format"]["duration"]) or None
    except (KeyError, TypeError, ValueError):
        pass
    if not (info["has_video"] or info["has_audio"]):
        info["problem"] = "broken"
    return info


def _read_header(path, ext, size, quick):
    if size == 0:
        return {"problem": "broken"}
    parser = (_parse_mp4 if ext in MP4_EXTS else
              _parse_mkv if ext in MKV_EXTS else None)
    if parser:
        try:
            with open(path, "rb") as f:
                return parser(f, size)
        except _Unfinished:
            return {"problem": "unfinished"}
        except (_Unknown, struct.error, IndexError):
            pass
    return None if quick else _ask_ffprobe(path)


# --------------------------------------------------------------- files, folders
_memory = {}            # (extension, file key) -> what the header says
_by_path = {}           # path -> MediaFile, to list a folder without opening files
_lock = threading.Lock()
_FIELDS = ("duration", "width", "height", "has_video", "has_audio", "codec",
           "problem")


def file_key(path, st):
    """Changes when a file's content does, but not when it is renamed."""
    who = (st.st_dev, st.st_ino) if st.st_ino else (os.path.normcase(path),)
    return (*who, st.st_size, st.st_mtime_ns)


def key_text(key):
    return "-".join(map(str, key))


def read_info(path, quick=False, header=True):
    """MediaFile for one file. Raises OSError if it can't be opened. `quick`
    leaves out what only ffprobe (some 50 ms) could tell; without `header` the
    file isn't opened, so only its name, size and date are known."""
    path = os.path.abspath(path)
    st = os.stat(path)
    name = os.path.basename(path)
    ext = os.path.splitext(name)[1].lower()
    key = file_key(path, st)
    with _lock:
        known = _memory.get((ext, key))
    if known is None and header:
        known = _read_header(path, ext, st.st_size, quick) or {}
        # without ffprobe the answer may be missing only for now
        if known:
            with _lock:
                _memory[(ext, key)] = known
    info = MediaFile(path, name, ext, st.st_size, st.st_mtime, key,
                     **{k: known[k] for k in _FIELDS if k in (known or {})})
    if known:
        _by_path[path] = info
    return info


def remembered(path, st):
    """The MediaFile read earlier in this session if the file is unchanged."""
    info = _by_path.get(path)
    same = info and info.size == st.st_size and info.mtime == st.st_mtime
    return info if same else None


def is_piece(name):
    """yt-dlp's half-finished "Title.f137.mp4", waiting to be merged."""
    piece = os.path.splitext(os.path.splitext(name)[0])[1]
    return (piece[:2] == ".f" and piece[2:3].isdigit()) or piece == ".temp"


def media_paths(folder, recursive=True):
    """Finished media files in a folder. Links are not followed."""
    todo, out = [os.path.abspath(folder)], []
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if (recursive and e.name not in SKIP_DIRS
                                    and not e.name.startswith(".") and not e.is_junction()):
                                todo.append(e.path)
                        elif (e.is_file(follow_symlinks=False)
                              and os.path.splitext(e.name)[1].lower() in MEDIA_EXTS
                              and not is_piece(e.name)):
                            out.append(e.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def scan_folder(folder, recursive=True, progress=None, cancelled=None, headers=True):
    """MediaFile for every finished video and sound file in a folder.
    `progress(done, total)` is called from this thread; when `cancelled()`
    turns true the files read so far are returned. Without `headers` no file is
    opened."""
    paths = media_paths(folder, recursive)

    def read(path):
        if cancelled and cancelled():
            return None
        try:
            return read_info(path, header=headers)
        except OSError:
            return None

    out = []
    with ThreadPoolExecutor(WORKERS) as pool:
        for i, info in enumerate(pool.map(read, paths), 1):
            if info:
                out.append(info)
            if progress and (i % 25 == 0 or i == len(paths)):
                progress(i, len(paths))
    return out
