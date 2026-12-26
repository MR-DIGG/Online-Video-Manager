"""Last resort for a page no downloader knows: the person plays the video in a
small window, and the app notes which video file the page asks for.

The window is private, so it leaves no cookies or history behind. It only sees
addresses. Copy-protected streams stay protected and fail as usual."""

import re
import threading
import time
from urllib.parse import urlparse

from ..core import UserError

GIVE_UP = 300           # seconds to press play
SETTLE = 4              # seconds to see if something better follows
SMALLEST = 500_000      # bytes; less is a sound effect or a preview
ADS = re.compile(r"doubleclick|googlesyndication|google-analytics|adservice|/ads?/|\bvast\b", re.I)
LIST_TYPES = ("mpegurl", "dash+xml")


class Picker:
    """Chooses the video among everything a page loads."""

    def __init__(self):
        self.best, self.score, self.since = None, 0, None
        self._lock = threading.Lock()

    def see(self, url, status=200, headers=None):
        if not url.lower().startswith(("http://", "https://")) or ADS.search(url) \
                or status not in (200, 206):
            return
        headers = {k.lower(): str(v) for k, v in (headers or {}).items()}
        ctype = headers.get("content-type", "").lower()
        path = urlparse(url).path.lower()
        if any(t in ctype for t in LIST_TYPES) or path.endswith((".m3u8", ".mpd")):
            score = 1e15        # a list of all qualities; the first is the main one
        elif ctype.startswith("video/") and not re.search(r"\.(ts|m4s|cmf[va])$|mp2t|iso\.segment",
                                                           path + " " + ctype):
            m = re.search(r"/(\d+)\s*$", headers.get("content-range", ""))
            try:
                size = int(m.group(1) if m else headers.get("content-length") or 0)
            except ValueError:
                size = 0
            if 0 < size < SMALLEST:
                return
            score = size or 1
        else:
            return
        with self._lock:
            if score > self.score:
                self.best, self.score = url, score
                self.since = self.since or time.monotonic()

    def ready(self):
        return self.since is not None and time.monotonic() - self.since >= SETTLE


def watch(page, job, make_window):
    """Show the page and wait for its video. Returns (address, page title)."""
    picker, closed = Picker(), threading.Event()
    window = make_window(page)
    window.events.response_received += lambda r: picker.see(r.url, r.status_code, r.headers)
    window.events.closed += lambda: closed.set()
    job.on_cancel(window.destroy)
    title = ""
    try:
        end = time.monotonic() + GIVE_UP
        while time.monotonic() < end and not closed.is_set() and not picker.ready():
            job.progress(None, "Found it, checking for a better one" if picker.best
                         else "Press play on the video in the window that opened")
            closed.wait(0.5)
        job.check()
        if not closed.is_set():
            try:
                title = window.evaluate_js("document.title") or ""
            except Exception:       # the page may be busy; the name isn't vital
                pass
    finally:
        if not closed.is_set():
            window.destroy()
    if not picker.best:
        raise UserError("No video was found on that page.", "nothing_caught")
    return picker.best, title


def open_window(page):
    import webview
    return webview.create_window("Press play on the video", page, width=1000, height=700)
