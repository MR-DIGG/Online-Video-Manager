"""Bug review of the check that comes before downloading."""

import os
import shutil
import threading
import time

import pytest

from test_downloads_compare import form, web  # noqa: F401
from test_downloads_site import (VIDEOS, app, ff, finish, media, names, site,  # noqa: F401
                                 until)

from ovm.downloads import queue
from ovm.downloads import sites as sites_module
from ovm.downloads.compare import NEW, Comparer
from ovm.downloads.options import VIDEO
from ovm.folder.files import scan_folder


@pytest.fixture
def other(app, media):  # noqa: F811
    """A file in the folder that isn't any of the videos."""
    ff("-i", media / "aaa1-180.mp4", "-vf", "negate", app.work / "other.mp4")


@pytest.fixture
def opaque(site, media, tmp_path):  # noqa: F811
    """The site's pictures are in a kind of file whose frames can't be read."""
    d = tmp_path / "opaque"
    d.mkdir()
    for f in os.listdir(media):
        if f.endswith("a.m4a"):
            shutil.copy(media / f, d / f)
        else:
            ff("-i", media / f, "-c", "copy", "-f", "avi", d / f)
    site.media = d


def watch(site, *ids):  # noqa: F811
    return {"entries": [f"{site.url}/watch/{v}" for v in ids]}


def test_a_repost_of_an_unsure_video_doesnt_hang(app, site, other, opaque):  # noqa: F811
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    items = finish(app)
    assert "unsure" in [i["state"] for i in items], items
    assert "waiting" not in [i["state"] for i in items], items


def test_a_repost_of_an_unsure_video_isnt_downloaded_unasked(app, site, other, opaque):  # noqa: F811
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    items = finish(app)
    unsure = [i["id"] for i in items if i["state"] == "unsure"]
    assert unsure, items
    app.call("downloads.remove", {"ids": unsure[:1]})
    finish(app)
    assert names(app) == ["other.mp4"]


def test_a_media_host_that_wants_a_break_isnt_hammered(app, site, other, monkeypatch):  # noqa: F811
    asked = []

    def refuse(req, timeout=None):
        asked.append(time.time())
        raise queue.compare.urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(queue.compare.urllib.request, "urlopen", refuse)
    app.call("downloads.add", watch(site, "aaa1"))
    app.call("downloads.start")
    time.sleep(8)
    q = app.call("downloads.queue")
    app.call("downloads.stop")
    assert len(asked) <= 3, (len(asked), q["notice"])


def test_one_odd_video_doesnt_keep_the_others_from_downloading(app, site, other, monkeypatch):  # noqa: F811
    """One video always answers "try again later"; the site is fine otherwise."""
    monkeypatch.setitem(queue.WAIT, "too_many", 0.2)
    monkeypatch.setattr(queue, "LONGEST_WAIT", 0.5)
    monkeypatch.setattr(queue, "PACE", 0.1)
    site.errors = {"ccc3": "This content isn't available, try again later."}
    app.call("downloads.add", watch(site, *VIDEOS))
    for _ in range(2):
        items = finish(app)
    got = {i["url"][-4:]: (i["state"], i["text"]) for i in items}
    assert [got[v][0] for v in ("aaa1", "bbb2", "ddd4")] == ["done"] * 3, (
        got, app.call("downloads.queue")["notice"])


def test_stop_during_the_check_pauses_nothing(app, site, other):  # noqa: F811
    app.downloads.sites._works["127.0.0.1"] = sites_module.SECOND
    site.slow = 0.05
    app.call("downloads.add", {"entries": [f"{site.url}/file/{v}-360.mp4" for v in VIDEOS]})
    reading, check = threading.Event(), Comparer.check
    Comparer.check = lambda *a, **k: (reading.set(), check(*a, **k))[1]
    try:
        app.call("downloads.start")
        assert reading.wait(30)
        app.call("downloads.stop")
        end = time.time() + 30
        while app.downloads._checking and time.time() < end:
            time.sleep(0.05)
    finally:
        Comparer.check = check
    assert "paused" not in [i["state"] for i in app.call("downloads.queue")["items"]]


def test_a_hiccup_while_reading_isnt_final(app, site, other, monkeypatch):  # noqa: F811
    real, asked = queue.compare.urllib.request.urlopen, []

    def hiccup(req, timeout=None):
        asked.append(1)
        if len(asked) <= 2:
            raise TimeoutError("timed out")
        return real(req, timeout=timeout)
    monkeypatch.setattr(queue.compare.urllib.request, "urlopen", hiccup)
    monkeypatch.setitem(queue.WAIT, "network", 0.5)
    app.call("downloads.add", watch(site, "aaa1"))
    assert finish(app)[0]["state"] == "done", app.call("downloads.queue")["items"]


def test_allowed_stays_allowed_after_a_failed_try(app, site, other, opaque):  # noqa: F811
    app.call("downloads.add", watch(site, "aaa1"))
    assert finish(app)[0]["state"] == "unsure"
    download = app.downloads.sites.download

    def broken(*a):
        raise queue.Failure("The site refused the download.", "blocked")
    app.downloads.sites.download = broken
    app.call("downloads.allow")
    items = finish(app)
    assert items[0]["state"] == "failed"
    app.downloads.sites.download = download
    app.call("downloads.retry", {"ids": [items[0]["id"]]})
    assert finish(app)[0]["state"] == "done"


def test_a_paused_repost_isnt_shown_as_landed(app, site):  # noqa: F811
    site.reposts = {"bbb2": "aaa1"}
    site.slow = 0.03
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    app.call("downloads.start")
    until(app, lambda x: any(i["text"].startswith("Same") for i in x) and any(i["state"] == "running" for i in x))
    twin = next(i for i in app.call("downloads.queue")["items"] if i["text"].startswith("Same"))
    app.call("downloads.pause", {"ids": [twin["id"]]})
    site.slow = 0
    finish(app)
    item = next(i for i in app.call("downloads.queue")["items"] if i["id"] == twin["id"])
    assert item["state"] == "done" and item["text"].startswith(("Already", "Same")), item


def test_an_older_file_never_goes_to_the_bin(app, site, media, monkeypatch):  # noqa: F811
    """A post with two videos: one is in the folder under its own name, and a
    second copy of that one lies next to it."""
    binned = []
    monkeypatch.setattr(queue, "recycle", lambda paths: (
        [(binned.append(p), os.remove(p)) for p in paths], {"done": paths, "failed": []})[1])
    old, copy = app.work / "Post [77] (1).mp4", app.work / "mine.mp4"
    shutil.copy(media / "aaa1-360.mp4", old)
    shutil.copy(old, copy)
    new = app.work / "Post [77] (2).mp4"

    def download(*a):       # gallery-dl names files that were there too
        shutil.copy(media / "bbb2-360.mp4", new)
        return [str(old), str(new)], "second"
    app.downloads.sites.download = download
    app.call("downloads.add", watch(site, "ddd4"))
    finish(app)
    assert binned == [] and old.exists() and copy.exists()


@pytest.mark.parametrize("apart", [False, True])
def test_another_song_with_the_same_picture(web, tmp_path, apart):  # noqa: F811
    """The folder has song 1. Song 2 has the same still picture, is as long,
    and only song 2 is in the list."""
    d, url, _ = web
    for n in (1, 2):
        ff("-f", "lavfi", "-i", "color=navy:s=160x90:r=25:d=12", "-i", d / f"{n}-a.m4a", "-c:v", "libx264",
           "-g", 50, "-c:a", "copy", "-movflags", "+faststart", d / f"song{n}.mp4")
        ff("-i", d / f"song{n}.mp4", "-map", "0:v", "-c", "copy", "-movflags", "+faststart", d / f"song{n}-v.mp4")
    ff("-i", d / "song1.mp4", "-c", "copy", tmp_path / "x.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    formats = [form(url, "song2-v.mp4", acodec="none"), form(url, "2-a.m4a", vcodec="none")] \
        if apart else [form(url, "song2.mp4")]
    assert c.check(2, {"formats": formats}) == (NEW, None)
