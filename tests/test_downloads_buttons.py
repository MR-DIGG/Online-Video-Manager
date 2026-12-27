"""Check only checks, Download only downloads, and nothing stops by itself."""

import collections
import threading
import time

import pytest

from test_downloads_site import (VIDEOS, app, check, ff, finish, media, names, settle, site,  # noqa: F401
                                 start, until)
from test_review_check import opaque, other, watch  # noqa: F401

from ovm.downloads import queue
from ovm.downloads import sites as sites_module


def shown(app):  # noqa: F811
    return [i["state"] for i in app.call("downloads.queue")["items"]]


def pages(site):  # noqa: F811
    return [h.rsplit("/", 1)[-1] for h in site.hits if h.startswith("/api/video")]


@pytest.fixture
def many(site, monkeypatch):  # noqa: F811
    """A list of 104 videos, 100 of them the first one posted again."""
    ids = [f"b{n:03}" for n in range(100)]
    monkeypatch.setattr("test_downloads_site.VIDEOS", dict(VIDEOS, **{v: ("t" + v, 6.4, 1) for v in ids}))
    site.reposts = dict.fromkeys(ids, "aaa1")
    return [*VIDEOS, *ids]


def test_each_button_does_only_what_it_says(app, site):  # noqa: F811
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    app.call("downloads.download")              # nothing was checked, so nothing is new
    assert settle(app) and shown(app) == ["unchecked"] * 2 and not site.hits
    check(app)
    assert shown(app) == ["new"] * 2 and names(app) == []
    added = app.call("downloads.add", watch(site, "ccc3", "ddd4"))
    site.hits.clear()
    app.call("downloads.download")
    settle(app)
    assert shown(app) == ["done", "done", "unchecked", "unchecked"] and len(names(app)) == 2
    assert not {"ccc3", "ddd4"} & set(pages(site))
    app.call("downloads.download", {"ids": [added[1]["id"]]})       # exactly that one
    settle(app)
    assert shown(app) == ["done", "done", "unchecked", "done"]
    app.call("downloads.download", {"unchecked": True})
    settle(app)
    assert shown(app) == ["done"] * 4 and len(names(app)) == 4


def test_half_a_check_is_kept(app, site, other, many):  # noqa: F811
    app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    until(app, lambda x: sum(i["state"] != "unchecked" for i in x) >= 30)
    app.call("downloads.stop_check")
    settle(app)
    before = collections.Counter(shown(app))
    c = app.call("downloads.queue")["check"]
    assert before["unchecked"] and not c["running"] and c["done"] + before["unchecked"] == c["total"] == 104
    app.call("downloads.download")
    items = settle(app)
    now = collections.Counter(i["state"] for i in items)
    assert now["unchecked"] == before["unchecked"] and now["done"] == 104 - before["unchecked"], (before, now)
    check(app)                                  # carries on with the rest
    app.call("downloads.download")
    settle(app)
    assert set(shown(app)) == {"done"} and len(names(app)) == 5


@pytest.mark.parametrize("answer", ["HTTP Error 403: Forbidden", "You need to log in", "Something odd"])
def test_a_site_that_stops_answering_halfway(app, site, other, many, monkeypatch, answer):  # noqa: F811
    """What was checked is kept, the rest isn't given up, and it goes on by itself."""
    monkeypatch.setitem(queue.WAIT, "too_many", 2)
    app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    until(app, lambda x: sum(i["state"] == "same" for i in x) >= 30)
    site.errors = dict.fromkeys(many, answer)
    end = time.time() + 40
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    q = app.call("downloads.queue")
    left = collections.Counter(i["state"] for i in q["items"])
    assert "stopped answering" in q["notice"] and q["checking"], q["notice"]
    assert left["unchecked"] > 20 and left["unsure"] + left["failed"] <= 2, left
    site.hits.clear()
    time.sleep(5)
    assert len(pages(site)) < 20                # it isn't asked all the time
    site.errors = {}
    left = collections.Counter(i["state"] for i in settle(app))
    assert left["unchecked"] == 0 and left["unsure"] + left["failed"] <= 2, left
    assert app.call("downloads.queue")["notice"] is None


def test_the_second_downloader_stops_answering(app, site, other, monkeypatch):  # noqa: F811
    """Each page is looked at by itself there."""
    app.downloads.sites._works["127.0.0.1"] = sites_module.SECOND
    monkeypatch.setitem(queue.WAIT, "too_many", 1)
    monkeypatch.setattr(queue, "HOPELESS", 2)
    look, dead, asked = app.downloads.sites.look, threading.Event(), []

    def gone(url, *a, **k):
        asked.append(url)
        if dead.is_set() or len(asked) == 2 and not dead.set():
            raise queue.Failure("The site refused the download.", "blocked")
        return look(url, *a, **k)
    monkeypatch.setattr(app.downloads.sites, "look", gone)
    app.call("downloads.add", {"entries": [f"{site.url}/file/{v}-360.mp4" for v in VIDEOS]})
    app.call("downloads.check")
    end = time.time() + 30
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    assert "unsure" not in shown(app) and "unchecked" in shown(app), app.call("downloads.queue")
    monkeypatch.setattr(app.downloads.sites, "look", look)
    assert [i["state"] for i in settle(app)] == ["new"] * 4


def test_the_check_goes_on_after_a_stopped_try(app, site, other, many):  # noqa: F811
    """One download tries a site after its break. Stopping it must not keep
    the check waiting for an answer that never comes."""
    app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    until(app, lambda x: sum(i["state"] == "same" for i in x) >= 30)
    site.errors = dict.fromkeys(many, "HTTP Error 403: Forbidden")
    end = time.time() + 40
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    site.errors, site.slow = {}, 0.2
    app.call("downloads.download")
    until(app, lambda x: any(i["state"] == "running" for i in x))
    app.call("downloads.stop_download")
    site.slow, began = 0, time.time()
    settle(app)
    assert "unchecked" not in shown(app) and time.time() - began < 40


def test_try_again_now(app, site, other, many):  # noqa: F811
    """The button on a break's message ends it, for what is going on already."""
    app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    until(app, lambda x: sum(i["state"] == "same" for i in x) >= 30)
    site.errors = dict.fromkeys(many, "HTTP Error 403: Forbidden")
    end = time.time() + 40
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    site.errors, began = {}, time.time()
    app.call("downloads.try_now")
    settle(app)
    assert "unchecked" not in shown(app) and time.time() - began < 40
    assert "done" not in shown(app) and names(app) == ["other.mp4"]


def test_stop_downloading_puts_things_back(app, site):  # noqa: F811
    app.settings.set("parallel", 1)
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    app.call("downloads.add", watch(site, "ccc3", "ddd4"))
    site.slow = 0.05
    app.call("downloads.download")
    app.call("downloads.download", {"unchecked": True})
    assert "unchecked" not in shown(app)
    until(app, lambda x: (x[0]["percent"] or 0) > 5)
    app.call("downloads.stop_download")
    settle(app)
    assert shown(app) == ["new", "new", "unchecked", "unchecked"]
    site.slow = 0
    app.call("downloads.download")
    settle(app)
    assert shown(app) == ["done", "done", "unchecked", "unchecked"] and len(names(app)) == 2


def test_a_later_check_downloads_nothing(app, site):  # noqa: F811
    """Finds follow only in the check that ran when Download was pressed."""
    app.call("downloads.add", watch(site, "aaa1"))
    start(app)
    settle(app)
    assert shown(app) == ["done"]
    app.call("downloads.add", watch(site, "bbb2"))
    check(app)
    assert shown(app) == ["done", "new"] and len(names(app)) == 1


def test_the_same_video_can_be_chosen(app, site):  # noqa: F811
    site.reposts = {"bbb2": "aaa1", "ccc3": "aaa1"}
    ids = [i["id"] for i in app.call("downloads.add", watch(site, "aaa1", "bbb2", "ccc3"))]
    check(app)
    assert sorted(shown(app)) == ["new", "same", "same"]
    pick = shown(app).index("same")
    app.call("downloads.download", {"ids": [ids[pick]]})
    settle(app)
    assert shown(app) == ["done"] * 3 and len(names(app)) == 1
    assert ("aaa1", "bbb2", "ccc3")[pick] in names(app)[0]


def test_checking_again(app, site, other, opaque):  # noqa: F811
    """What couldn't be checked is taken again, what was checked isn't."""
    app.call("downloads.add", watch(site, "aaa1"))
    check(app)
    assert shown(app) == ["unsure"]
    site.hits.clear()
    app.downloads.sites._infos.clear()
    check(app)
    assert shown(app) == ["unsure"] and "aaa1" in pages(site)
    site.hits.clear()
    app.call("downloads.download", {"unchecked": True})
    settle(app)
    check(app)
    assert shown(app) == ["done"]


def test_retry_repeats_what_failed(app, site, monkeypatch):  # noqa: F811
    site.errors = {"aaa1": "Video unavailable"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    assert shown(app) == ["failed", "new"]
    site.errors = {}
    app.call("downloads.retry")                 # the check failed, so it is checked
    settle(app)
    assert shown(app) == ["new", "new"] and names(app) == []
    download = app.downloads.sites.download

    def broken(*a):
        raise queue.Failure("The site refused the download.", "blocked")
    monkeypatch.setattr(app.downloads.sites, "download", broken)
    app.call("downloads.download")
    settle(app)
    assert shown(app) == ["failed"] * 2
    monkeypatch.setattr(app.downloads.sites, "download", download)
    app.call("downloads.retry")
    settle(app)
    assert shown(app) == ["done"] * 2


def test_pressing_twice_changes_nothing(app, site):  # noqa: F811
    app.call("downloads.add", watch(site, *VIDEOS))
    for _ in range(3):
        start(app)
    settle(app)
    assert shown(app) == ["done"] * 4 and len(names(app)) == 4


def test_stop_and_check_again_at_once(app, site, other, many):  # noqa: F811
    app.call("downloads.add", watch(site, *many))
    for _ in range(4):
        app.call("downloads.check")
        time.sleep(0.4)
        app.call("downloads.stop_check")
    app.call("downloads.check")
    items = settle(app)
    assert collections.Counter(i["state"] for i in items) == {"new": 4, "same": 100}
