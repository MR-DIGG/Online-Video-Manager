"""Things that went wrong in the review of 2.0, on sites that aren't YouTube."""

import os

from test_downloads_site import app, finish, look, media, names, site  # noqa: F401


def test_a_list_of_plain_links_keeps_every_video(app, site):  # noqa: F811
    found = look(app, site.url + "/bare/mix")
    assert len(found["entries"]) == 3, found["entries"]
    app.call("downloads.add", {"entries": found["entries"]})
    finish(app)
    assert len(names(app)) == 3


def test_a_list_that_stops_halfway_says_so(app, site):  # noqa: F811
    job = app.call("downloads.look", {"url": site.url + "/cut/mix"})
    assert job.wait(60)
    assert job.state == "failed" or job.result.get("incomplete") or job.result.get("note")


def test_the_same_id_on_two_sites_is_two_videos(app, site):  # noqa: F811
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    finish(app)
    found = look(app, site.url + "/other/aaa1")
    assert found["entries"][0]["state"] != "have", found["entries"]


def test_the_same_id_on_two_sites_downloads_both(app, site):  # noqa: F811
    app.settings.set("parallel", 1)
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1", site.url + "/other/aaa1"]})
    items = finish(app)
    assert len(names(app)) == 2, (names(app), [(i["state"], i["text"], i["path"]) for i in items])


def test_a_list_of_lists_does_not_fetch_what_is_here(app, site):  # noqa: F811
    for v in ("aaa1", "bbb2"):
        app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}"]})
    finish(app)
    for n, f in enumerate(names(app)):
        os.rename(app.work / f, app.work / f"holiday {n}.mp4")
    app.call("downloads.clear_done")
    site.hits.clear()
    found = look(app, site.url + "/shelf/mix")
    app.call("downloads.add", {"entries": [e for e in found["entries"] if e["state"] == "new"]})
    finish(app)
    assert site.fetched() == ["ccc3"], names(app)
