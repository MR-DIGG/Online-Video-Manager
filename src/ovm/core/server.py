"""Local web server for the interface.

Listens on 127.0.0.1 only. Every address starts with a random token made for
this run, and only media files a part has asked for can be read.
"""

import json
import mimetypes
import os
import queue
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

from .jobs import Job, UserError, error_dict

CHUNK = 1024 * 256
MAX_BODY = 16 * 1024 * 1024
# A browser opens at most 6 connections to one server, and a playing video holds
# its connection until the whole answer has arrived. Short answers hand it back
# quickly; the player asks for the rest when it needs it.
MAX_PIECE = 1024 * 1024
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
         ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime",
         ".webm": "video/webm", ".mkv": "video/x-matroska", ".ts": "video/mp2t",
         ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".opus": "audio/ogg",
         ".ogg": "audio/ogg", ".wav": "audio/wav", ".flac": "audio/flac"}


def content_type(path):
    ext = os.path.splitext(path)[1].lower()
    return TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


class _Httpd(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        """A page that stops reading halfway, like a closed video, is normal."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class Server:
    def __init__(self, app):
        self.app = app
        self.token = secrets.token_urlsafe(16)
        self._static = {}           # name -> folder of web files
        self._routes = {}           # name -> fn(rest, query) -> (type, bytes)
        self._media = {}            # id -> path
        self._media_ids = {}        # path -> id
        self._lock = threading.Lock()
        self.httpd = _Httpd(("127.0.0.1", 0), self._handler())
        self.port = self.httpd.server_address[1]
        self._thread = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/{self.token}/"

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self):
        if self._thread:
            self.httpd.shutdown()
        self.httpd.server_close()

    # --------------------------------------------------------- what to serve
    def static(self, name, folder):
        """Serve a folder of web files at <url><name>/..."""
        self._static[name] = os.path.realpath(folder)

    def route(self, name, fn):
        """Serve fn(rest_of_path, query_dict) -> (content type, bytes) at
        <url><name>/<rest>. Raise UserError for "not found"."""
        self._routes[name] = fn

    def media_url(self, path):
        """Address (relative to <url>) that plays a file, with seeking."""
        path = os.path.abspath(path)
        with self._lock:
            mid = self._media_ids.get(path)
            if mid is None:
                mid = secrets.token_urlsafe(8)
                self._media_ids[path] = mid
                self._media[mid] = path
        return f"media/{mid}/{quote(os.path.basename(path))}"

    def media_path(self, mid):
        with self._lock:
            return self._media.get(mid)

    # -------------------------------------------------------------- handler
    def _handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def send_body(self, code, body, ctype="text/plain; charset=utf-8"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def send_json(self, obj, code=200):
                self.send_body(code, json.dumps(obj).encode("utf-8"), TYPES[".json"])

            def parts(self):
                u = urlparse(self.path)
                parts = [unquote(p) for p in u.path.split("/") if p]
                if not parts or not secrets.compare_digest(
                        parts[0].encode(), server.token.encode()):
                    self.close_connection = True
                    self.send_body(403, b"forbidden")
                    return None, None
                return parts[1:], {k: v[0] for k, v in parse_qs(u.query).items()}

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                try:
                    self.get()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    self.close_connection = True

            def get(self):
                parts, query = self.parts()
                if parts is None:
                    return
                if not parts:               # relative addresses need the folder
                    self.send_response(302)
                    self.send_header("Location", f"/{server.token}/ui/index.html")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                name = parts[0]
                rest = parts[1:]
                if name == "events":
                    return self.events()
                if name == "media" and rest:
                    path = server.media_path(rest[0])
                    return self.file(path) if path else self.send_body(404, b"not found")
                if name in server._routes:
                    try:
                        ctype, body = server._routes[name]("/".join(rest), query)
                    except UserError as exc:
                        return self.send_body(404, exc.message.encode("utf-8"))
                    except Exception:
                        return self.send_body(500, b"failed")
                    return self.send_body(200, body, ctype)
                if name in server._static:
                    root = server._static[name]
                    path = os.path.realpath(os.path.join(root, *(rest or ["index.html"])))
                    inside = path.startswith(root + os.sep)
                    if inside and os.path.isfile(path):
                        with open(path, "rb") as f:
                            return self.send_body(200, f.read(), content_type(path))
                self.send_body(404, b"not found")

            def do_POST(self):
                parts, _ = self.parts()
                if parts is None:
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = -1
                if not 0 <= length <= MAX_BODY:
                    self.close_connection = True
                    return self.send_body(413, b"too large")
                body = self.rfile.read(length)
                if len(parts) != 2 or parts[0] != "api":
                    return self.send_body(404, b"not found")
                try:
                    args = json.loads(body or b"{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be an object")
                    result = server.app.call(parts[1], args)
                    if isinstance(result, Job):
                        result = {"job": result.id}
                    reply = json.dumps({"ok": True, "result": result})
                except Exception as exc:
                    reply = json.dumps({"ok": False, "error": error_dict(exc)})
                self.send_body(200, reply.encode("utf-8"), TYPES[".json"])

            def events(self):
                self.close_connection = True
                q = server.app.subscribe()
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b": hello\n\n")
                    self.wfile.flush()
                    while not q.overflow:
                        try:
                            kind, data = q.get(timeout=15)
                            msg = json.dumps({"kind": kind, "data": data})
                            self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                        except queue.Empty:
                            self.wfile.write(b": still here\n\n")
                        self.wfile.flush()
                finally:
                    server.app.unsubscribe(q)

            def file(self, path):
                try:
                    size = os.path.getsize(path)
                    f = open(path, "rb")
                except OSError:
                    return self.send_body(404, b"missing")
                with f:
                    start, end, code = 0, size - 1, 200
                    m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
                    if m and (m.group(1) or m.group(2)):
                        code = 206
                        if m.group(1):
                            start = int(m.group(1))
                            if m.group(2):
                                end = min(int(m.group(2)), size - 1)
                        else:                       # the last N bytes
                            start = max(0, size - int(m.group(2)))
                        if start > end or start >= size:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return
                    if code == 206:
                        end = min(end, start + MAX_PIECE - 1)
                    self.send_response(code)
                    if code == 206:
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                    self.send_header("Content-Type", content_type(path))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(end - start + 1))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    if self.command == "HEAD":
                        return
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        buf = f.read(min(CHUNK, left))
                        if not buf:
                            self.close_connection = True
                            break
                        self.wfile.write(buf)
                        left -= len(buf)

        return Handler
