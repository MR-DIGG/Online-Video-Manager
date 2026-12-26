"""Things that went wrong in the review of 2.0, on sites that aren't YouTube."""

import json
import os

import pytest
from test_downloads_site import PLUGINS, app, finish, look, media, names, site  # noqa: F401

from ovm.downloads.options import Options
from ovm.downloads.sites import Sites


def test_a_list_of_plain_links_keeps_every_video(app, site):  # noqa: F811
    found = look(app, site.url + "/bare/mix")
    assert len(found["entries"]) == 3, found["entries"]
    app.call("downloads.add", {"entries": found["entries"]})
    finish(app)
    assert len(names(app)) == 3


def test_a_list_that_stops_halfway_says_so(app, site):  # noqa: F811
    job = app.call("downloads.look", {"url": site.url + "/cut/mix"})
    assert job.wait(60)
    assert "first 2 videos" in job.result["incomplete"] and len(job.result["entries"]) == 2


def test_a_broken_list_in_the_queue_keeps_what_it_found(app, site):  # noqa: F811
    app.call("downloads.add", {"entries": [site.url + "/cut/mix"]})
    items = finish(app)
    assert [i["state"] for i in items] == ["failed", "done", "done"], items
    assert "stopped early" in items[0]["error"]["message"]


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
    app.call("downloads.add", {"entries": [e for e in found["entries"] if e["state"] in ("new", "check")]})
    finish(app)
    assert [n for n in names(app) if not n.startswith("holiday")] == ["Third song [ccc3].mp4"]


def test_a_page_with_several_videos_gets_each_once(app, site):  # noqa: F811
    found = look(app, site.url + "/post/mix")
    assert [e["number"] for e in found["entries"]] == [1, 2, 3]
    app.call("downloads.add", {"entries": found["entries"]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done"] * 3 and len(names(app)) == 3, (items, names(app))
    app.call("downloads.clear_done")
    app.downloads.sites._infos.clear()          # as if the details had run out
    os.remove(app.work / "Second song [bbb2].mp4")
    app.call("downloads.add", {"entries": found["entries"]})
    finish(app)
    assert len(names(app)) == 3


def test_a_name_in_use_is_not_taken_for_the_video(app, site):  # noqa: F811
    """Both are "index [index].mp4", the way plain links are often named."""
    for v in ("aaa1", "bbb2", "aaa1"):
        app.call("downloads.add", {"entries": [f"{site.url}/index/{v}"]})
        items = finish(app)
    assert names(app) == ["index [index] (2).mp4", "index [index].mp4"], items
    assert items[-1]["text"] == "Already here", items


@pytest.mark.parametrize("post", ["numbered", "plain"])
def test_every_video_of_a_second_downloader_post_is_kept(app, site, monkeypatch, post):  # noqa: F811
    """gallery-dl gives all videos of a post one id and title."""
    real = Sites._gallery
    monkeypatch.setattr(Sites, "_gallery", lambda self: real(self) + [
        "-o", "extractor.module-sources=" + json.dumps([os.path.join(PLUGINS, "fake_gallery"), None])])
    landed = []
    app.downloads.on_saved(lambda path, entry: landed.append(path))
    for _ in range(2):          # the second time, all three are here
        app.call("downloads.add", {"entries": [f"{site.url}/page/{post}/77"]})
        items = finish(app)
        assert items[-1]["state"] == "done" and len(names(app)) == 3, (items, names(app))
        assert len(landed) == 3
    assert items[-1]["text"] == "Already here"


def test_a_list_that_looked_like_a_video_takes_nothing_yet(app, site, monkeypatch):  # noqa: F811
    """Stopping yt-dlp takes a moment on Windows, so it mustn't have begun."""
    from ovm.downloads import sites
    kill = sites.kill_tree
    monkeypatch.setattr(sites, "kill_tree", lambda p: (p.poll() is None and p.communicate(), kill(p)))
    s = app.downloads.sites
    with pytest.raises(sites.Several):
        s.download({"url": site.url + "/list/mix"}, Options.make({}, None, str(app.work)),
                   str(app.work), sites.Control(), lambda **k: None)
    assert names(app) == [] and site.fetched() == []
