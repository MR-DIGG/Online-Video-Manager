import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import Cancelled, UserError  # noqa: E402
from ovm.core.media import header_duration  # noqa: E402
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
