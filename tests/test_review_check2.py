"""Second round of the review of the check before downloading."""

import time

from test_downloads_site import app, media, names, result, site, until, VIDEOS, finish  # noqa: F401
from test_review_check import other, watch  # noqa: F401

from ovm.downloads import queue
from ovm.downloads import sites as sites_module


def busy(url, code=503):
    return queue.compare.urllib.error.HTTPError(url, code, "Busy", {}, None)


def test_a_link_can_be_looked_at_while_its_file_server_is_busy(app, site, other, monkeypatch):  # noqa: F811
    def refuse(req, timeout=None):
        raise busy(req.full_url)
    monkeypatch.setattr(queue.compare.urllib.request, "urlopen", refuse)
    found = result(app.call("downloads.look", {"url": site.url + "/watch/aaa1"}))
    assert found["entries"][0]["state"] in ("new", "check")


def test_second_downloader_and_a_file_server_that_wants_a_break(app, site, other, monkeypatch):  # noqa: F811
    app.downloads.sites._works["127.0.0.1"] = sites_module.SECOND
    asked = []

    def refuse(req, timeout=None):
        asked.append(1)
        raise busy(req.full_url, 429)
    monkeypatch.setattr(queue.compare.urllib.request, "urlopen", refuse)
    app.call("downloads.add", {"entries": [f"{site.url}/file/{v}-360.mp4" for v in VIDEOS]})
    app.call("downloads.start")
    until(app, lambda items: app.call("downloads.queue")["notice"])
    time.sleep(4)                       # nothing more is asked during the break
    q = app.call("downloads.queue")
    app.call("downloads.stop")
    assert len(asked) == 1 and q["notice"] and [i["state"] for i in q["items"]] == ["waiting"] * 4, (len(asked), q)


def test_many_broken_videos_dont_take_long(app, site, other, monkeypatch):  # noqa: F811
    ids = [f"b{n:03}" for n in range(30)]
    monkeypatch.setattr("test_downloads_site.VIDEOS", dict(VIDEOS, **{v: (v, 6.4, 1) for v in ids}))
    monkeypatch.setitem(queue.WAIT, "network", 1)
    site.errors = {v: "HTTP Error 500: Internal Server Error" for v in ids}
    # Starting the downloader is what takes long (some 2 s each on Windows,
    # where a slow build machine makes any limit in seconds a gamble).
    runs, real = [], sites_module.Sites._json_lines
    monkeypatch.setattr(sites_module.Sites, "_json_lines",
                        lambda self, *a, **k: runs.append(1) or real(self, *a, **k))
    app.call("downloads.add", watch(site, *VIDEOS, *ids))
    items = finish(app, 200)
    assert 0 < len(runs) <= 45, len(runs)
    assert sorted({i["state"] for i in items}) == ["done", "failed"]
    assert sum(i["state"] == "done" for i in items) == 4


def test_a_download_isnt_failed_by_clean_up(app, site):  # noqa: F811
    def broken(path, same_as=None):
        raise RuntimeError("no")
    app._api["folder.landed"] = broken
    app.call("downloads.add", watch(site, "aaa1"))
    assert finish(app)[0]["state"] == "done"


def test_a_busy_file_server_is_asked_again_later(app, site, other, monkeypatch):  # noqa: F811
    real, asked = queue.compare.urllib.request.urlopen, []

    def hiccup(req, timeout=None):
        asked.append(1)
        if len(asked) <= 2:
            raise busy(req.full_url)
        return real(req, timeout=timeout)
    monkeypatch.setattr(queue.compare.urllib.request, "urlopen", hiccup)
    monkeypatch.setitem(queue.WAIT, "network", 0.5)
    app.call("downloads.add", watch(site, "aaa1"))
    items = finish(app)
    assert items[0]["state"] == "done", items
