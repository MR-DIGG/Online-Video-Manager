"""yt-dlp glue: format presets, progress parsing, URL cleanup, and finding,
installing or updating yt-dlp itself."""

import os
import re
import shutil
import subprocess
import sys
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


def build_cmd(base, preset, workdir, playlists, embed_thumb, url):
    cmd = list(base)
    cmd += FORMAT_PRESETS[preset]
    cmd += ["--newline", "--no-colors",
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
