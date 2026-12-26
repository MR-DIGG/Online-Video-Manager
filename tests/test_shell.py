import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import Cancelled, UserError  # noqa: E402
from ovm.core.media import header_duration, kill_tree  # noqa: E402
from ovm.ui import shell  # noqa: E402
from ovm.ui.shell import build_app  # noqa: E402
from ovm.util import Settings  # noqa: E402


@pytest.fixture
def app(tmp_path):
    a = build_app(Settings(str(tmp_path / "settings.json"))).start()
    yield a
    a.close()


def post(app, name, **args):
    r = urllib.request.Request(app.server.url + "api/" + name, json.dumps(args).encode())
    return json.load(urllib.request.urlopen(r, timeout=10))


def test_call_and_errors(app):
    assert post(app, "shell.info")["result"]["name"] == "Online Video Manager"
    assert post(app, "nope.nope")["error"]["code"] == "no_such_function"

    @app.api("t.fail")
    def fail():
        raise UserError("Needs sign-in.", "sign_in")
    assert post(app, "t.fail") == {"ok": False, "error": {
        "code": "sign_in", "message": "Needs sign-in.", "detail": ""}}


def test_job_progress_cancel_and_events(app):
    events = app.subscribe()
    started = threading.Event()

    def work(job):
        job.progress(50, "half")
        started.set()
        while True:
            job.check()
            threading.Event().wait(0.01)
    app.api("t.work")(lambda: app.jobs.start("t", "Work", work))
    jid = post(app, "t.work")["result"]["job"]
    assert started.wait(5)
    assert post(app, "jobs.get", id=jid)["result"]["percent"] == 50
    post(app, "jobs.cancel", id=jid)
    assert app.jobs.get(jid).wait(5)
    assert app.jobs.get(jid).state == "cancelled"
    states = [events.get(timeout=5)[1]["state"] for _ in range(3)]
    assert states == ["running", "running", "cancelled"]


def test_job_failure_is_reported(app):
    def bad(job):
        raise RuntimeError("boom")
    job = app.jobs.start("t", "Bad", bad)
    assert job.wait(5) and job.state == "failed"
    assert job.error["code"] == "internal" and "boom" in job.error["detail"]


def test_only_registered_files_are_served(app, tmp_path):
    f = tmp_path / "a b.mp4"
    f.write_bytes(bytes(range(100)))
    url = app.server.url + app.server.media_url(str(f))
    r = urllib.request.urlopen(urllib.request.Request(url, headers={"Range": "bytes=10-19"}))
    assert r.status == 206 and r.read() == bytes(range(10, 20))
    for bad in ("media/x/a.mp4", "ui/../shell.py", "ui/%2e%2e/shell.py"):
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(app.server.url + bad)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(f"http://127.0.0.1:{app.server.port}/wrong/ui/")
    assert e.value.code == 403


def test_settings_refuse_anything_new(app, tmp_path):
    assert post(app, "shell.set", values={"history": ["x"]})["error"]["code"] == "bad_setting"
    post(app, "shell.set", values={"workdir": str(tmp_path)})
    assert app.workdir == str(tmp_path)


def test_header_duration_rejects_junk(tmp_path):
    f = tmp_path / "x.mp4"
    f.write_bytes(b"\0\0\0\x18ftypisom" + b"\0" * 50)
    assert header_duration(str(f)) is None
    assert Cancelled


def test_kill_tree_ends_children():
    """Like yt-dlp.exe, or an ffmpeg behind a starter program: a parent whose
    child holds the output pipe."""
    child = "import time; print('up', flush=True); time.sleep(60)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    code = parent if sys.platform.startswith("win") else child
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert proc.stdout.readline().strip() == b"up"
    start = time.time()
    kill_tree(proc)
    proc.stdout.read()          # returns only once nothing holds the pipe
    proc.wait()
    assert time.time() - start < 20


def test_old_scan_caches_go_to_the_recycle_bin(tmp_path, monkeypatch):
    monkeypatch.setattr(shell, "data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(shell.os.path, "expanduser", lambda p: str(tmp_path / "home"))
    (tmp_path / "scan_cache.json").write_text("{}")
    (tmp_path / "settings.json").write_text("{}")
    gone = []
    monkeypatch.setattr(shell, "recycle", gone.extend)
    shell._recycle_old_caches()
    assert gone == [str(tmp_path / "scan_cache.json")]


class FakeWindow:
    def __init__(self):
        self.toggles = 0

    def toggle_fullscreen(self):
        self.toggles += 1


def test_fullscreen_only_changes_when_needed(app):
    app.windows = shell.Windows(app)
    w = app.windows._windows["w1"] = FakeWindow()
    for on in (True, True, False, False):
        app.call("shell.fullscreen", {"win": "w1", "on": on})
    assert w.toggles == 2 and not app.windows.is_full(w)
    app.windows = None


def test_settings_of_version_1_carry_over(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "workdir": str(tmp_path), "relabel_template": "Trip #[increment]", "relabel_start": "1",
        "relabel_pad": "3", "relabel_order": "modified", "format": "▸ 1080p max", "parallel": 3,
        "playlists": True}), encoding="utf-8")
    a = build_app(Settings(str(path)))
    assert a.get_settings() == {
        "workdir": str(tmp_path), "rename_template": "Trip #[increment]", "rename_pad": 3,
        "rename_order": "date", "preset": "1080p", "parallel": 3}
    a.set_settings({"rename_template": "New [number]"})
    a.close()
    again = build_app(Settings(str(path)))
    assert again.get_settings()["rename_template"] == "New [number]"
    assert "relabel_template" not in path.read_text(encoding="utf-8")
    again.close()
