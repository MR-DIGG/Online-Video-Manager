"""Tiny local web server that feeds a folder of videos to the player page.

Only listens on 127.0.0.1, only serves files it found in the chosen folder,
and every request must carry a random per-session token. Supports HTTP
Range requests so the player can seek inside large videos.
"""

import json
import mimetypes
import os
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

from ..util import resource_path

VIDEO_EXT = re.compile(r"\.(mp4|m4v|webm|mov|mkv|ogv|ogg|avi|wmv|mpg|mpeg|ts|m2ts)$", re.I)
CHUNK = 1024 * 256

mimetypes.add_type("video/mp4", ".m4v")
mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("video/mp2t", ".ts")
mimetypes.add_type("video/webm", ".webm")


def scan_folder(root):
    """All video files under root (recursive), as (relative path, full path)."""
    out = []
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "_OVM_TRASH")))
        for name in sorted(filenames):
            if VIDEO_EXT.search(name):
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                out.append((rel, full))
    return out


class MediaServer:
    def __init__(self, root=None):
        self.token = secrets.token_urlsafe(16)
        self.lock = threading.Lock()
        self.root = None
        self.files = []
        if root:
            self.set_root(root)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    # ------------------------------------------------------------------ api
    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/{self.token}/"

    def set_root(self, root):
        files = scan_folder(root) if root and os.path.isdir(root) else []
        with self.lock:
            self.root = os.path.abspath(root) if root else None
            self.files = files

    def listing(self):
        with self.lock:
            return {
                "root": self.root or "",
                "name": os.path.basename(self.root or "") or (self.root or ""),
                "files": [{"i": i, "rel": rel, "name": rel.rsplit("/", 1)[-1],
                           "url": f"media/{i}/{quote(rel.rsplit('/', 1)[-1])}"}
                          for i, (rel, _) in enumerate(self.files)],
            }

    # -------------------------------------------------------------- handler
    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):   # keep the console quiet
                pass

            def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_HEAD(self):
                self.do_GET()

            def do_POST(self):
                parts, qs = self._route()
                if parts is None:
                    return
                if parts == ["api", "root"]:
                    path = (qs.get("path") or [""])[0]
                    if not os.path.isdir(path):
                        return self._send(400, b"not a folder")
                    server.set_root(path)
                    return self._json(server.listing())
                self._send(404, b"not found")

            def _route(self):
                u = urlparse(self.path)
                parts = [p for p in u.path.split("/") if p]
                if not parts or parts[0] != server.token:
                    self._send(403, b"forbidden")
                    return None, None
                return parts[1:], parse_qs(u.query)

            def _json(self, obj):
                self._send(200, json.dumps(obj).encode("utf-8"),
                           "application/json; charset=utf-8")

            def do_GET(self):
                parts, _ = self._route()
                if parts is None:
                    return
                if not parts or parts == ["index.html"]:
                    with open(resource_path("player", "web", "multiplay.html"), "rb") as f:
                        return self._send(200, f.read(), "text/html; charset=utf-8")
                if parts == ["api", "files"]:
                    return self._json(server.listing())
                if len(parts) >= 2 and parts[0] == "media" and parts[1].isdigit():
                    i = int(parts[1])
                    with server.lock:
                        entry = server.files[i] if i < len(server.files) else None
                    if entry is None:
                        return self._send(404, b"no such file")
                    return self._file(entry[1])
                self._send(404, b"not found")

            def _file(self, path):
                try:
                    size = os.path.getsize(path)
                    f = open(path, "rb")
                except OSError:
                    return self._send(404, b"missing")
                with f:
                    start, end = 0, size - 1
                    rng = self.headers.get("Range")
                    m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
                    if m and (m.group(1) or m.group(2)):
                        if m.group(1):
                            start = int(m.group(1))
                            if m.group(2):
                                end = min(int(m.group(2)), size - 1)
                        else:                     # suffix range: last N bytes
                            start = max(0, size - int(m.group(2)))
                        if start > end or start >= size:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    else:
                        self.send_response(200)
                    length = end - start + 1
                    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
                    self.send_header("Content-Type", ctype)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(length))
                    self.end_headers()
                    if self.command == "HEAD":
                        return
                    f.seek(start)
                    left = length
                    try:
                        while left > 0:
                            buf = f.read(min(CHUNK, left))
                            if not buf:
                                break
                            self.wfile.write(buf)
                            left -= len(buf)
                    except (ConnectionError, OSError):
                        pass   # player seeked / closed — normal

        return Handler
