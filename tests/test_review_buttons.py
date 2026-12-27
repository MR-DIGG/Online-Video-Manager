"""Bug review of Check and Download as two separate buttons."""

import time

from test_downloads_buttons import many, shown  # noqa: F401
from test_downloads_site import VIDEOS, app, check, ff, media, names, settle, site, until  # noqa: F401
from test_review_check import opaque, other, watch  # noqa: F401

from ovm.downloads import queue
from ovm.downloads.compare import Comparer


def test_a_stopped_download_doesnt_make_an_unsure_video_new(app, site, other, opaque):  # noqa: F811
    app.call("downloads.add", watch(site, "aaa1"))
    check(app)
    assert shown(app) == ["unsure"]
    site.slow = 0.05
    app.call("downloads.download", {"unchecked": True})
    until(app, lambda x: x[0]["state"] == "running")
    app.call("downloads.stop_download")
    settle(app)
    site.slow = 0
    assert shown(app)[0] in ("unsure", "unchecked")
    app.call("downloads.download")          # only what is known to be new
    settle(app)
    assert names(app) == ["other.mp4"]


def test_the_check_ends_when_the_site_answers_but_lets_nothing_be_read(app, site, other, monkeypatch):  # noqa: F811
    """Every page works and no video file can be read, as from the start. A few
    pages have an odd error. That isn't a site that stopped answering."""
    monkeypatch.setitem(queue.WAIT, "too_many", 1)
    site.no_reading = "-"
    ids = [f"b{n}" for n in range(3)]
    monkeypatch.setattr("test_downloads_site.VIDEOS", dict(VIDEOS, **{v: (v, 6.4, 1) for v in ids}))
    site.errors = dict.fromkeys(ids, "Something odd")
    app.call("downloads.add", watch(site, *VIDEOS, *ids))
    app.call("downloads.check")
    end = time.time() + 40
    while app.call("downloads.queue")["checking"] and time.time() < end:
        time.sleep(0.1)
    q = app.call("downloads.queue")
    app.call("downloads.stop_check")
    assert not q["checking"], (q["notice"], [i["state"] for i in q["items"]])


def test_the_check_ends_when_the_video_that_worked_is_gone(app, site, other, monkeypatch):  # noqa: F811
    """The site still answers, but the one good video was taken down."""
    monkeypatch.setitem(queue.WAIT, "too_many", 1)
    app.call("downloads.add", watch(site, "aaa1"))
    check(app)
    site.errors = dict.fromkeys(VIDEOS, "Video unavailable. It has been removed")
    app.call("downloads.add", watch(site, "bbb2", "ccc3", "ddd4"))
    app.call("downloads.check")
    end = time.time() + 40
    while app.call("downloads.queue")["checking"] and time.time() < end:
        time.sleep(0.1)
    q = app.call("downloads.queue")
    app.call("downloads.stop_check")
    assert not q["checking"], (q["notice"], [i["state"] for i in q["items"]])


def test_checking_one_right_after_a_stop_checks_only_that_one(app, site, other, many, monkeypatch):  # noqa: F811
    real = Comparer.check
    monkeypatch.setattr(Comparer, "check", lambda *a, **k: (time.sleep(0.5), real(*a, **k))[1])
    items = app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    until(app, lambda x: any(i["state"] in ("new", "same") for i in x))
    app.call("downloads.stop_check")
    assert app.call("downloads.queue")["checking"], "it stopped too quickly for this test"
    one = next(i for i in reversed(app.call("downloads.queue")["items"]) if i["state"] == "unchecked")
    app.call("downloads.check", {"ids": [one["id"]]})
    before = shown(app).count("unchecked")
    time.sleep(8)
    left = shown(app).count("unchecked")
    app.call("downloads.stop_check")
    assert before - left <= 5, (before, left, len(items))


def test_a_new_check_right_after_a_stop_downloads_nothing(app, site, other, many, monkeypatch):  # noqa: F811
    real = Comparer.check
    monkeypatch.setattr(Comparer, "check", lambda *a, **k: (time.sleep(0.5), real(*a, **k))[1])
    app.call("downloads.add", watch(site, *many))
    app.call("downloads.check")
    app.call("downloads.download")          # nothing yet: what is found follows
    time.sleep(0.2)
    app.call("downloads.stop_check")
    app.call("downloads.check")             # a new one; Download wasn't pressed for it
    settle(app)
    assert names(app) == ["other.mp4"], names(app)


def test_the_notice_goes_when_the_person_stops(app, site, other, monkeypatch):  # noqa: F811
    site.errors = dict.fromkeys(VIDEOS, "This content isn't available, try again later.")
    app.call("downloads.add", watch(site, *VIDEOS))
    app.call("downloads.check")
    end = time.time() + 30
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    assert "tries again by itself" in app.call("downloads.queue")["notice"]
    app.call("downloads.stop_check")
    settle(app)
    assert not app.call("downloads.queue")["notice"]


def test_two_that_are_the_same_dont_both_become_new(app, site):  # noqa: F811
    """The second one was chosen and stopped, then the first is checked again."""
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    items = app.call("downloads.queue")["items"]
    first, second = (next(i["id"] for i in items if i["state"] == s) for s in ("new", "same"))
    site.slow = 0.05
    app.call("downloads.download", {"ids": [second]})
    until(app, lambda x: any(i["state"] == "running" for i in x))
    app.call("downloads.stop_download")
    settle(app)
    site.slow = 0
    app.call("downloads.check", {"ids": [first]})
    settle(app)
    assert sorted(shown(app)) == ["new", "same"]
    app.call("downloads.download")
    settle(app)
    assert len(names(app)) == 1


def test_a_chosen_list_also_takes_what_is_in_the_queue(app, site):  # noqa: F811
    app.call("downloads.add", watch(site, "aaa1"))
    ids = [i["id"] for i in app.call("downloads.add", {"entries": [site.url + "/list/mix"]})]
    app.call("downloads.download", {"ids": ids})
    settle(app)
    assert len(names(app)) == 3, (shown(app), names(app))


def test_links_pasted_together_can_be_the_same_video(app, site):  # noqa: F811
    """Each is looked at and added by itself, the way the page does it."""
    from test_downloads_site import look
    site.reposts = {"bbb2": "aaa1"}
    for v in ("aaa1", "bbb2"):
        app.call("downloads.add", {"entries": look(app, f"{site.url}/watch/{v}")["entries"]})
    check(app)
    app.call("downloads.download")
    settle(app)
    assert len(names(app)) == 1, (shown(app), names(app))


def test_a_repost_follows_when_the_first_turns_out_to_be_here(app, site, media):  # noqa: F811
    """The first one is checked again after its file was put in the folder."""
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    app.call("downloads.download")
    settle(app)
    saved = app.work / names(app)[0]
    kept = saved.read_bytes()
    saved.unlink()
    app.call("downloads.remove", {"ids": [i["id"] for i in app.call("downloads.queue")["items"]]})
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    assert sorted(shown(app)) == ["new", "same"]
    first = next(i for i in app.call("downloads.queue")["items"] if i["state"] == "new")
    (app.work / "renamed.mp4").write_bytes(kept)
    app.call("downloads.check", {"ids": [first["id"]]})
    settle(app)
    assert shown(app) == ["done", "done"]
    assert names(app) == ["renamed.mp4"]


def test_a_chosen_repost_isnt_new_after_a_stop(app, site):  # noqa: F811
    """Both were downloading because the person chose the repost as well."""
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", watch(site, "aaa1", "bbb2"))
    check(app)
    second = next(i["id"] for i in app.call("downloads.queue")["items"] if i["state"] == "same")
    site.slow = 0.05
    app.call("downloads.download")
    app.call("downloads.download", {"ids": [second]})
    until(app, lambda x: any(i["state"] == "running" for i in x))
    app.call("downloads.stop_download")
    settle(app)
    site.slow = 0
    assert shown(app) != ["new", "new"]
