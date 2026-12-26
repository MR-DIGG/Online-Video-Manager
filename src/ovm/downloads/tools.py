"""The helper programs: finding, installing and updating them.

They live in tools_dir(). An installed copy elsewhere on the PC is used when
the app has none of its own, but only the app's own copies are ever changed.
"""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

from ..core import UserError
from ..core.media import find_tool, tools_dir
from ..util import FROZEN, IS_WINDOWS, SUBPROC_FLAGS

YTDLP = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
FFMPEG = "https://github.com/yt-dlp/FFmpeg-Builds/releases/latest/download/"
PYPI = "https://pypi.org/pypi/{}/json"
GALLERY = "https://codeberg.org/mikf/gallery-dl/releases/download/v{}/gallery-dl.exe"

WHY = {
    "yt-dlp": "Downloads videos from most sites",
    "ffmpeg": "Joins picture and sound, and converts files",
    "deno": "Needed for YouTube",
    "gallery-dl": "Second downloader, for sites the first one can't do",
}
VERSION_ARGS = {"ffmpeg": "-version"}
MAX_AGE_DAYS = 14           # sites change often, so an older yt-dlp is replaced

_versions = {}              # (path, mtime) -> version
_install_lock = threading.Lock()


def _open(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    return urllib.request.urlopen(req, timeout=60)


def _text(url):
    with _open(url) as r:
        return r.read().decode("utf-8")


def _fetch(url, dest, sha256=None, progress=None):
    """Download to dest, checking the publisher's checksum if there is one."""
    digest, done = hashlib.sha256(), 0
    with _open(url) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while True:
            buf = r.read(1 << 18)
            if not buf:
                break
            f.write(buf)
            digest.update(buf)
            done += len(buf)
            if progress:
                progress(done, total)
    if total and done != total:
        raise OSError(f"got {done} of {total} bytes from {url}")
    if sha256 and digest.hexdigest() != sha256.lower():
        raise OSError(f"wrong checksum for {url}")


def _sum_for(listing, name):
    m = re.search(rf"^([0-9a-fA-F]{{64}})\s+\*?{re.escape(name)}\s*$", listing, re.M)
    if not m:
        raise OSError(f"no checksum for {name}")
    return m.group(1)


def _unzip(archive, folder, names):
    """Take single programs out of a zip, by file name."""
    found = {}
    with zipfile.ZipFile(archive) as z:
        for info in z.infolist():
            base = info.filename.rsplit("/", 1)[-1]
            if base in names and not info.is_dir():
                out = os.path.join(folder, base)
                with z.open(info) as src, open(out, "wb") as dst:
                    while True:
                        buf = src.read(1 << 20)
                        if not buf:
                            break
                        dst.write(buf)
                found[base] = out
    if set(found) != set(names):
        raise OSError("the download is missing " + ", ".join(set(names) - set(found)))
    return found


def _pypi_wheel(package, tag):
    data = json.loads(_text(PYPI.format(package)))
    for u in data["urls"]:
        if u["filename"].endswith(tag + ".whl"):
            return u["url"], u["digests"]["sha256"]
    raise OSError(f"{package} has no {tag} build")


def _get_ytdlp(tmp, progress):
    name = "yt-dlp.exe" if IS_WINDOWS else "yt-dlp_linux"
    out = os.path.join(tmp, name)
    _fetch(YTDLP + name, out, _sum_for(_text(YTDLP + "SHA2-256SUMS"), name), progress)
    return {_exe("yt-dlp"): out}


def _get_ffmpeg(tmp, progress):
    if not IS_WINDOWS:
        raise OSError("ffmpeg is only installed automatically on Windows")
    name = "ffmpeg-master-latest-win64-gpl.zip"
    archive = os.path.join(tmp, name)
    _fetch(FFMPEG + name, archive, _sum_for(_text(FFMPEG + "checksums.sha256"), name), progress)
    return _unzip(archive, tmp, ["ffmpeg.exe", "ffprobe.exe"])


def _get_deno(tmp, progress):
    # the Deno project's own package, which comes with a checksum
    url, sha = _pypi_wheel("deno", "win_amd64" if IS_WINDOWS else "manylinux_2_27_x86_64")
    archive = os.path.join(tmp, "deno.zip")
    _fetch(url, archive, sha, progress)
    return _unzip(archive, tmp, [_exe("deno")])


def _get_gallery(tmp, progress):
    if not IS_WINDOWS:
        raise OSError("gallery-dl is only installed automatically on Windows")
    version = json.loads(_text(PYPI.format("gallery-dl")))["info"]["version"]
    out = os.path.join(tmp, "gallery-dl.exe")
    _fetch(GALLERY.format(version), out, None, progress)
    return {"gallery-dl.exe": out}


GETTERS = {"yt-dlp": _get_ytdlp, "ffmpeg": _get_ffmpeg, "deno": _get_deno,
           "gallery-dl": _get_gallery}


def _exe(name):
    return name + (".exe" if IS_WINDOWS else "")


def command(name):
    """Command that runs a tool, or None if it isn't there."""
    path = find_tool(name)
    if path:
        return [path]
    if not FROZEN and name in ("yt-dlp", "gallery-dl"):     # from source
        module = name.replace("-", "_")
        r = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True)
        if r.returncode == 0:
            return [sys.executable, "-m", module]
    return None


def version(name):
    """Installed version, or None if it's missing or doesn't run."""
    cmd = command(name)
    if not cmd:
        return None
    try:
        key = (cmd[-1], os.path.getmtime(cmd[0]))
    except OSError:
        return None
    if key not in _versions:
        try:
            r = subprocess.run(cmd + [VERSION_ARGS.get(name, "--version")],
                               capture_output=True, text=True, timeout=90,
                               encoding="utf-8", errors="replace",
                               stdin=subprocess.DEVNULL, creationflags=SUBPROC_FLAGS)
        except (OSError, subprocess.SubprocessError):
            return None
        m = re.search(r"\d+(?:\.\d+)+|N-\d+|\d{4}-\d\d-\d\d", r.stdout)
        if r.returncode or not m:
            return None
        _versions[key] = m.group(0)
    return _versions[key]


def age_days(ver):
    """yt-dlp's version is its release date."""
    try:
        return (time.time() - time.mktime(time.strptime(ver[:10], "%Y.%m.%d"))) / 86400
    except (TypeError, ValueError):
        return None


def install(name, progress=None):
    """Put the newest version of a tool in tools_dir()."""
    folder = tools_dir()
    with _install_lock, tempfile.TemporaryDirectory(dir=folder, prefix="new-") as tmp:
        try:
            files = GETTERS[name](tmp, progress)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
            raise UserError(f"Couldn't download {name}.", "tool_failed", str(exc)) from exc
        for target, path in files.items():
            os.chmod(path, 0o755)
            dest = os.path.join(folder, target)
            old = dest + ".old"
            try:
                if os.path.exists(old):
                    os.remove(old)
            except OSError:
                pass                    # still running from before
            try:
                try:
                    os.replace(path, dest)
                except PermissionError:
                    # Windows won't overwrite a program that is running, but
                    # it can be renamed. The .old copy goes at the next update.
                    os.replace(dest, old)
                    os.replace(path, dest)
            except OSError as exc:
                raise UserError(f"Couldn't replace {name}. Stop the downloads and try again.",
                                "tool_in_use", str(exc)) from exc
    if version(name) is None:
        raise UserError(f"{name} was installed but doesn't start.", "tool_broken",
                        os.path.join(folder, _exe(name)))


def missing(names):
    return [n for n in names if not command(n)
            or (n == "ffmpeg" and not find_tool("ffprobe"))]


def status():
    with ThreadPoolExecutor(len(WHY)) as pool:      # each one takes a second or so to start
        found = list(pool.map(version, WHY))
    return [{"id": n, "name": n, "version": v, "why": WHY[n]} for n, v in zip(WHY, found)]


def main(folder):
    """Install everything into a folder: python -m ovm.downloads.tools FOLDER.
    The build uses it to check that the real downloads still work."""
    global tools_dir
    os.makedirs(folder, exist_ok=True)
    tools_dir = lambda: folder                      # noqa: E731
    os.environ["PATH"] = folder + os.pathsep + os.environ["PATH"]
    failed = 0
    for name in GETTERS:
        started = time.time()
        try:
            install(name)
            print(f"{name} {version(name)} in {time.time() - started:.0f} s", flush=True)
        except UserError as exc:
            failed += 1
            print(f"{name}: {exc.message} {exc.detail}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(os.path.abspath(sys.argv[1])))
