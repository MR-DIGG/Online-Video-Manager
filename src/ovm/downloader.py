"""yt-dlp glue: format presets, progress parsing, URL cleanup, and finding,
installing or updating yt-dlp itself."""

import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from urllib.parse import parse_qs, urlparse

from .util import FROZEN, IS_WINDOWS, SUBPROC_FLAGS, data_dir

FORMAT_PRESETS = {
    "▸ best video+audio (mp4)": ["-f", "bv*+ba/b", "--merge-output-format", "mp4"],
    "▸ best video+audio (any container)": ["-f", "bv*+ba/b"],
    "▸ 1080p max": ["-f", "bv*[height<=1080]+ba/b[height<=1080]", "--merge-output-format", "mp4"],
    "▸ 720p max": ["-f", "bv*[height<=720]+ba/b[height<=720]", "--merge-output-format", "mp4"],
    "▸ audio only (mp3)": ["-x", "--audio-format", "mp3"],
    "▸ audio only (m4a)": ["-x", "--audio-format", "m4a"],
    "▸ audio only (best/opus)": ["-x"],
}


# matches yt-dlp progress lines like:
#   [download]  45.5% of ~ 10.00MiB at 5.00MiB/s ETA 00:01 (frag 3/120)
DL_RE = re.compile(
    r"\[download\]\s+([\d.]+)%"
    r"(?:\s+of\s+~?\s*([\d.]+\s*[KMGT]?i?B))?"
    r"(?:\s+at\s+([\d.]+\s*[KMGT]?i?B)/s)?"
    r"(?:\s+ETA\s+([\d:]+))?")

RATE_UNITS = {"B": 1, "KB": 1000, "KiB": 1024, "MB": 1000**2, "MiB": 1024**2,
              "GB": 1000**3, "GiB": 1024**3, "TB": 1000**4, "TiB": 1024**4}


def rate_to_bytes(txt):
    m = re.match(r"([\d.]+)\s*([KMGT]?i?B)", txt or "")
    if not m:
        return 0.0
    return float(m.group(1)) * RATE_UNITS.get(m.group(2), 1)


def canonical_url(url, allow_playlists):
    """Normalize YouTube URLs so the same content can't queue twice.
    Every video link copied from a playlist carries &list=..., and with
    playlists allowed each one expands to the ENTIRE playlist — queue two
    of them and you download every entry twice. Canonicalizing collapses
    them all to one playlist URL (or strips the list junk when playlists
    are off)."""
    try:
        p = urlparse(url)
    except Exception:
        return url
    host = p.netloc.lower()
    if not ("youtube.com" in host or "youtu.be" in host):
        return url
    qs = parse_qs(p.query)
    listid = qs.get("list", [None])[0]
    if "youtu.be" in host:
        vid = p.path.lstrip("/").split("/")[0] or None
    else:
        vid = qs.get("v", [None])[0]
        if not vid:
            m = re.match(r"^/(?:shorts|live|embed)/([A-Za-z0-9_-]{5,})", p.path)
            vid = m.group(1) if m else None
    if listid and (allow_playlists or "/playlist" in p.path):
        return f"https://www.youtube.com/playlist?list={listid}"
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return url


# ---------------------------------------------------- never download twice
# Finished downloads are named "Title [id].ext". Half-finished ones look like
# "Title [id].f137.mp4" or "Title [id].mp4.part", which this doesn't match.
SAVED_RE = re.compile(r"\[([^\[\]]+)\]\.([A-Za-z0-9]+)$")
VIDEO_OUT = {"mp4", "mkv", "webm", "mov", "m4v", "flv", "avi", "ts", "3gp"}
AUDIO_OUT = {"opus", "ogg", "m4a", "mp3", "aac", "flac", "wav", "mka"}


def preset_exts(preset):
    """File types that count as "already have it" for a format preset."""
    args = FORMAT_PRESETS[preset]
    if "-x" not in args:
        return VIDEO_OUT
    if "--audio-format" in args:
        return {args[args.index("--audio-format") + 1]}
    return AUDIO_OUT


def saved_ids(folder, exts):
    """Ids of the finished downloads sitting in a folder."""
    ids = set()
    try:
        for name in os.listdir(folder):
            m = SAVED_RE.search(name)
            if m and m.group(2).lower() in exts:
                ids.add(m.group(1))
    except OSError:
        pass
    return ids


def lookup_cmd(base, url, playlists):
    """Command that lists what a link contains without downloading it."""
    return list(base) + [
        "--encoding", "utf-8", "--no-warnings", "--ignore-errors",
        "--flat-playlist", "--yes-playlist" if playlists else "--no-playlist",
        "--print", "%(ie_key)s\t%(extractor_key)s\t%(_type)s\t%(id)s", url]


def parse_lookup(lines):
    """(site, id) for each listed video, or None where the site doesn't say
    up front (yt-dlp only finds out once it opens that entry)."""
    out = []
    for line in lines:
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) != 4:
            continue
        ie, extractor, kind, vid = parts
        if ie == "NA" and not kind.startswith("url"):
            ie = extractor
        out.append(None if "NA" in (ie, vid) else (ie.lower(), vid))
    return out


def known_entry(url):
    """(site, id) when a canonical link already names exactly one video."""
    m = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})", url)
    return ("youtube", m.group(1)) if m else None


class ActiveDownloads:
    """Which videos the running jobs are fetching, so that two jobs (say, a
    playlist and a single link from it) never fetch the same one."""

    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}      # job -> set of (folder, site, id)

    def claim(self, job, folder, exts, entries):
        """Reserve entries for a job. Returns (on_disk, elsewhere): the ones to
        skip because the folder has them or another job is fetching them."""
        folder = os.path.normcase(os.path.abspath(folder))
        with self._lock:
            have = saved_ids(folder, exts)
            busy = set().union(*(v for k, v in self._jobs.items() if k != job))
            on_disk, elsewhere, mine = [], [], set()
            for e in dict.fromkeys(e for e in entries if e):
                if e[1] in have:
                    on_disk.append(e)
                elif (folder, *e) in busy:
                    elsewhere.append(e)
                else:
                    mine.add((folder, *e))
            self._jobs[job] = mine
            return on_disk, elsewhere

    def release(self, job):
        with self._lock:
            self._jobs.pop(job, None)


def kill_tree(proc):
    """Stop yt-dlp and everything it started. yt-dlp.exe runs its real work
    in a child process; ending only the parent leaves that one downloading."""
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15,
                           creationflags=SUBPROC_FLAGS)
        if proc.poll() is None:
            proc.terminate()
    except Exception:
        pass


YTDLP_EXE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"


def tools_dir():
    d = os.path.join(data_dir(), "bin")
    os.makedirs(d, exist_ok=True)
    return d


def _bundled_ytdlp():
    name = "yt-dlp.exe" if IS_WINDOWS else "yt-dlp"
    p = os.path.join(tools_dir(), name)
    return p if os.path.isfile(p) else None


def _system_python():
    """A real Python interpreter (never this app's own exe)."""
    if not FROZEN:
        return sys.executable
    for name in ("python", "py", "python3"):
        p = shutil.which(name)
        if p:
            return p
    return None


def ytdlp_cmd():
    """Command prefix that runs yt-dlp, or None if it isn't available.
    Order: yt-dlp on PATH, our own downloaded copy, then `python -m yt_dlp`."""
    exe = shutil.which("yt-dlp") or _bundled_ytdlp()
    if exe:
        return [exe]
    py = _system_python()
    if py:
        try:
            r = subprocess.run([py, "-m", "yt_dlp", "--version"],
                               capture_output=True, timeout=30,
                               creationflags=SUBPROC_FLAGS)
            if r.returncode == 0:
                return [py, "-m", "yt_dlp"]
        except Exception:
            pass
    return None


def ytdlp_version(cmd):
    r = subprocess.run(cmd + ["--version"], capture_output=True, text=True,
                       timeout=60, creationflags=SUBPROC_FLAGS)
    return r.stdout.strip()


def skip_options(ids):
    """yt-dlp options (for its stdin) that leave out the given video ids.
    Handed over this way so there is no list to save, and no limit on length."""
    safe = [re.escape(i) for i in ids if re.fullmatch(r"[!-~]+", i) and not set(i) & set("'\"")]
    if not safe:
        return ""
    return f"""--match-filters "id !~= '^(?:{'|'.join(safe)})$'"\n""".replace("\\", "\\\\")


def build_cmd(base, preset, workdir, playlists, embed_thumb, url,
              skip=False):
    cmd = list(base)
    cmd += FORMAT_PRESETS[preset]
    cmd += ["--newline", "--no-colors", "--encoding", "utf-8",
            "-N", "4",            # concurrent fragment downloads — big speed win
            "--no-overwrites",    # never re-download to an existing filename
            "-o", "%(title)s [%(id)s].%(ext)s",
            "-P", workdir]
    ffmpeg_dir = tools_dir()
    if not shutil.which("ffmpeg") and os.path.isfile(
            os.path.join(ffmpeg_dir, "ffmpeg.exe" if IS_WINDOWS else "ffmpeg")):
        cmd += ["--ffmpeg-location", ffmpeg_dir]
    if not playlists:
        cmd.append("--no-playlist")
    if embed_thumb:
        cmd.append("--embed-thumbnail")
    if skip:
        cmd += ["--config-locations", "-"]      # read skip_options from stdin
    cmd.append(url)
    return cmd


def download_ytdlp(log):
    """Fetch the official standalone yt-dlp into our tools folder."""
    if not IS_WINDOWS:
        log("✗ automatic install is Windows-only — pip install yt-dlp", "err")
        return False
    dest = os.path.join(tools_dir(), "yt-dlp.exe")
    tmp = dest + ".part"
    log("⇣ downloading yt-dlp.exe from github.com/yt-dlp …", "hot")
    try:
        with urllib.request.urlopen(YTDLP_EXE_URL, timeout=60) as r, \
                open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
        os.replace(tmp, dest)
        log(f"✓ yt-dlp installed to {dest}", "ok")
        return True
    except Exception as exc:
        log(f"✗ download failed: {exc}", "err")
        return False


def update_ytdlp(log):
    """Self-update yt-dlp; install it if missing. `log(text, tag)`."""
    cmd = ytdlp_cmd()
    if cmd is None:
        return download_ytdlp(log)
    ok = False
    if len(cmd) == 1:
        try:
            r = subprocess.run(cmd + ["-U"], capture_output=True, text=True,
                               creationflags=SUBPROC_FLAGS, timeout=300)
            out = (r.stdout + r.stderr).strip()
            for line in out.splitlines():
                log(line, "sys")
            ok = r.returncode == 0 and "pip" not in out.lower()
        except Exception as exc:
            log(f"✗ self-update failed: {exc}", "err")
    if not ok:
        py = _system_python()
        if py:
            try:
                r = subprocess.run([py, "-m", "pip", "install", "--upgrade", "yt-dlp"],
                                   capture_output=True, text=True,
                                   creationflags=SUBPROC_FLAGS, timeout=600)
                for line in (r.stdout + r.stderr).strip().splitlines()[-3:]:
                    log(line, "sys")
                ok = r.returncode == 0
            except Exception as exc:
                log(f"✗ pip update failed: {exc}", "err")
        elif len(cmd) > 1:
            log("✗ no Python found to update yt-dlp with", "err")
    return ok
