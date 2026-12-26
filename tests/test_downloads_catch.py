"""Catching a page's video in a real window. Runs where the app does."""

import os
import subprocess
import sys

import pytest

SRC = os.path.join(os.path.dirname(__file__), "..", "src")
sys.path.insert(0, SRC)

from ovm.downloads.catch import Picker  # noqa: E402


def test_picker():
    p = Picker()
    p.see("https://x/click.mp4", 200, {"Content-Type": "video/mp4", "Content-Length": "9000"})
    p.see("https://x/a.js", 200, {"Content-Type": "text/javascript"})
    p.see("https://doubleclick.net/ad.mp4", 200, {"Content-Type": "video/mp4"})
    p.see("https://x/seg1.ts", 200, {"Content-Type": "video/mp2t", "Content-Length": "900000"})
    p.see("blob:https://x/1")
    assert p.best is None
    p.see("https://x/small.mp4", 206, {"content-type": "video/mp4", "content-range": "bytes 0-1/900000"})
    p.see("https://x/big", 206, {"Content-Type": "video/mp4", "Content-Range": "bytes 0-1/9000000"})
    p.see("https://x/small.mp4", 200, {"Content-Type": "video/mp4", "Content-Length": "900000"})
    assert p.best == "https://x/big"
    p.see("https://x/master.m3u8?t=1", 200, {})
    p.see("https://x/360.m3u8", 200, {})
    assert p.best == "https://x/master.m3u8?t=1"


SCRIPT = r'''
import http.server, sys, threading
sys.path.insert(0, sys.argv[1])
import webview
from ovm.downloads import catch
catch.SETTLE, catch.GIVE_UP = 1, 60

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        page = {"/": b"<title>My clip</title><iframe src='/inner'></iframe>",
                "/inner": b"<video autoplay muted src='/media/clip?x=1'></video>"}.get(self.path)
        body = page or b"\0" * 700000
        self.send_response(200)
        self.send_header("Content-Type", "text/html" if page else "video/mp4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

class Job:
    def progress(self, *a): pass
    def check(self): pass
    def on_cancel(self, fn): pass

keep = webview.create_window("main", html="<p>main</p>")
def work():
    try:
        print("CAUGHT", *catch.watch(f"http://127.0.0.1:{srv.server_port}/", Job(), catch.open_window), flush=True)
    except Exception as exc:
        print("FAILED", repr(exc), flush=True)
    keep.destroy()
webview.start(work)
'''


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="needs the Windows web view")
def test_real_window(tmp_path):
    pytest.importorskip("webview")
    script = tmp_path / "catch_check.py"
    script.write_text(SCRIPT)
    r = subprocess.run([sys.executable, str(script), SRC], capture_output=True, text=True, timeout=150)
    assert "CAUGHT" in r.stdout and "/media/clip?x=1 My clip" in r.stdout, r.stdout + r.stderr
