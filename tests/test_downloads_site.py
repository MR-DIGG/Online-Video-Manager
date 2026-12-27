"""The whole download path against a pretend video site on this computer, with
the real yt-dlp, gallery-dl and ffmpeg. Skipped where those are missing."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
if not all(map(shutil.which, ("yt-dlp", "gallery-dl", "ffmpeg", "ffprobe"))):
    pytest.skip("needs yt-dlp, gallery-dl and ffmpeg", allow_module_level=True)

from ovm.downloads import queue, tools  # noqa: E402
from ovm.downloads.sites import Sites  # noqa: E402
from ovm.ui.shell import build_app  # noqa: E402
from ovm.util import Settings  # noqa: E402

PLUGINS = os.path.abspath(os.path.dirname(__file__))      # holds fake_site/
VIDEOS = {"aaa1": ("First: song?", 6.4, 440), "bbb2": ("Second song", 6.4, 550),
          "ccc3": ("Third song", 9.2, 660), "ddd4": ("Fourth song", 12.0, 770)}


def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    """Picture and sound in separate files, the way big sites keep them."""
    d = tmp_path_factory.mktemp("media")
    for n, (vid, (_title, secs, tone)) in enumerate(VIDEOS.items()):
        for h in (180, 360):
            ff("-f", "lavfi", "-i", f"testsrc2=s={h * 16 // 9 // 2 * 2}x{h}:r=25:d={secs}",
               "-vf", f"hue=h={n * 80}", "-c:v", "libx264", "-preset", "ultrafast",
               "-crf", 30 - 3 * n, "-g", 25, "-movflags", "+faststart", d / f"{vid}-{h}.mp4")
        ff("-f", "lavfi", "-i", f"sine=f={tone}:d={secs}", "-c:a", "aac", d / f"{vid}-a.m4a")
    return d


class Site:
    def __init__(self, media):
        self.media = media
        self.lists = {"mix": ["aaa1", "bbb2", "ccc3"]}
        self.errors = {}
        self.reposts = {}           # id -> the video it really is
        self.no_sizes = False
        self.no_reading = None
        self.equal = False
        self.slow = 0
        self.hits = []
        self.live = None
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, body, ctype="application/json", code=200):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_HEAD(self):
                self.do_GET()

            def do_GET(self):
                path = self.path.split("?")[0]
                site.hits.append(path)
                p = path.strip("/").split("/")
                try:
                    if p[:2] == ["api", "video"]:
                        return self.reply(json.dumps(site.video(p[2])).encode())
                    if p[:2] == ["api", "list"]:
                        return self.reply(json.dumps({"title": "My: mix", "entries": [
                            {"id": v, "title": VIDEOS[v][0], "duration": round(VIDEOS[v][1])}
                            for v in site.lists[p[2]]]}).encode())
                    if p[0] == "live":
                        return self.file(os.path.join(site.live, p[1]))
                    if p[0] == "file" and site.no_reading and site.no_reading in p[1]:
                        return self.reply(b"no", "text/plain", 403)
                    if p[0] in ("file", "browser"):
                        if p[0] == "browser" and not self.headers.get("Sec-Ch-Ua"):
                            return self.reply(b"no robots", "text/plain", 403)
                        return self.file(os.path.join(site.media, p[1]))
                    if p[0] == "page":
                        return self.reply(b"<html><title>Just text</title></html>", "text/html")
                    self.reply(b"gone", "text/plain", 404)
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def file(self, path):
                try:
                    data = open(path, "rb").read()
                except OSError:
                    return self.reply(b"gone", "text/plain", 404)
                start, end = 0, len(data) - 1
                rng = self.headers.get("Range")
                if rng:
                    a, b = rng.split("=")[1].split("-")
                    start, end = int(a or 0), min(int(b or end), end)
                    if start > end:
                        return self.reply(b"", "text/plain", 416)
                self.send_response(206 if rng else 200)
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/vnd.apple.mpegurl"
                                 if path.endswith("m3u8") else "video/mp4")
                self.send_header("Content-Length", str(end + 1 - start))
                self.end_headers()
                if self.command == "HEAD":
                    return
                for i in range(start, end + 1, 4096):
                    self.wfile.write(data[i:min(i + 4096, end + 1)])
                    if site.slow:
                        time.sleep(site.slow)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def video(self, vid):
        if vid in self.errors:
            return {"error": self.errors[vid]}
        same, title = vid, VIDEOS[vid][0]
        vid = self.reposts.get(vid, vid)
        secs = VIDEOS[vid][1]
        formats = []
        for name, h in ((f"{vid}-a.m4a", None), (f"{vid}-180.mp4", 180), (f"{vid}-360.mp4", 360)):
            f = {"format_id": name.split("-")[1].split(".")[0], "url": f"{self.url}/file/{name}",
                 "ext": name[-3:], "acodec": "none" if h else "mp4a",
                 "vcodec": "avc1" if h else "none",
                 "tbr": os.path.getsize(self.media / name) * 8 / secs / 1000}
            if h:
                f.update(height=h, width=h * 16 // 9 // 2 * 2)
            if not self.no_sizes:
                f["filesize"] = os.path.getsize(self.media / name)
            formats.append(f)
        return {"id": same, "title": title, "duration": round(secs), "uploader": "Some: channel",
                "formats": formats, "subtitles": {"en": [{"ext": "srt", "data":
                "1\n00:00:01,000 --> 00:00:02,000\nhello\n"}]},
                "chapters": [{"start_time": 0, "end_time": 3, "title": "Intro"},
                             {"start_time": 3, "end_time": secs, "title": "Rest"}]}

    def fetched(self):
        return sorted({h.split("/")[-1].split("-")[0] for h in self.hits if h.startswith("/file/")})


@pytest.fixture
def site(media):
    s = Site(media)
    yield s
    s.httpd.shutdown()


@pytest.fixture
def app(tmp_path, monkeypatch):
    base = Sites.base
    monkeypatch.setattr(Sites, "base", lambda *a: base(*a) + ["--plugin-dirs", PLUGINS])
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    # nothing may be fetched from the internet
    monkeypatch.setattr(tools, "GETTERS", {})
    monkeypatch.setattr(tools, "install", lambda *a, **k: (_ for _ in ()).throw(
        tools.UserError("no internet in tests", "tool_failed")))
    work = tmp_path / "videos"
    work.mkdir()
    a = build_app(Settings(str(tmp_path / "settings.json")))
    a.settings.set("workdir", str(work))
    a.work = work
    yield a
    a.close()


def result(job, timeout=90):
    assert job.wait(timeout), job.text
    assert job.state == "done", job.error
    return job.result


def look(app, url):
    return result(app.call("downloads.look", {"url": url}))


def settle(app, timeout=120):
    """Wait until nothing is being checked or downloaded. Returns the items."""
    end = time.time() + timeout
    while time.time() < end:
        q = app.call("downloads.queue")
        if not q["checking"] and not q["downloading"]:
            return q["items"]
        time.sleep(0.05)
    raise AssertionError(q)


def check(app, timeout=120):
    app.call("downloads.check")
    return settle(app, timeout)


def finish(app, timeout=120):
    """Check everything, then download what is new. Returns the items."""
    check(app, timeout)
    app.call("downloads.download")
    return settle(app, timeout)


def start(app):
    """Both at once: what the check finds to be new is downloaded."""
    app.call("downloads.check")
    app.call("downloads.download")


def until(app, test, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        items = app.call("downloads.queue")["items"]
        if test(items):
            return items
        time.sleep(0.03)
    raise AssertionError(items)


def names(app):
    return sorted(os.path.relpath(os.path.join(d, f), app.work)
                  for d, _, fs in os.walk(app.work) for f in fs)


def states(found):
    return {e["id"]: e["state"] for e in found["entries"]}


def test_same_playlist_again_fetches_only_the_new_entry(app, site):
    url = site.url + "/list/mix"
    first = look(app, url)
    assert first["kind"] == "playlist" and first["counts"] == {"new": 3, "have": 0, "probably": 0, "check": 0}
    app.call("downloads.add", {"entries": first["entries"]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done"] * 3, items
    assert all(os.path.isfile(i["path"]) for i in items) and len(names(app)) == 3

    # rename one, relabel the other two so nothing in the name helps
    for i, f in enumerate(names(app)):
        os.rename(app.work / f, app.work / f"holiday {i + 1}.mp4")
    site.lists["mix"].append("ddd4")
    site.hits.clear()
    again = look(app, url)
    assert states(again) == {"aaa1": "have", "bbb2": "have", "ccc3": "have", "ddd4": "new"}

    # a plain link does the same by itself
    app.call("downloads.clear_done")
    app.call("downloads.add", {"entries": [url]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done", "done"], items
    assert items[0]["text"] == "0 new, 3 already here, 1 not checked"
    assert items[1]["group"] == items[0]["id"]
    assert len(names(app)) == 4 and "Fourth song [ddd4].mp4" in names(app)
    assert names(app) == ["Fourth song [ddd4].mp4", "holiday 1.mp4", "holiday 2.mp4", "holiday 3.mp4"]


def test_unclear_ones_are_left_for_the_person(app, site):
    site.no_reading = "ccc3"
    shutil.copy(site.media / "ccc3-360.mp4", app.work / "x.mp4")
    app.call("downloads.add", {"entries": [site.url + "/list/mix"]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done", "done", "done", "unsure"], items
    assert "Couldn't be checked" in items[3]["text"] and not any("ccc3" in n for n in names(app))
    assert app.call("downloads.queue")["check"]["unknown"] == 1
    site.no_reading = None
    app.call("downloads.download", {"unchecked": True})         # the person wants it anyway
    assert settle(app)[3]["text"] == "Done" and "Third song [ccc3].mp4" in names(app)


def test_one_video_is_not_fetched_twice(app, site):
    v = site.url + "/watch/aaa1"
    a = app.call("downloads.add", {"entries": [v, v, site.url + "/list/mix"]})
    assert len(a) == 2
    items = finish(app)
    assert all(i["state"] == "done" for i in items), items
    assert len([n for n in names(app) if "aaa1" in n]) == 1
    # asked for again on purpose: a second copy, and the first is left alone
    e = look(app, v)["entries"][0]
    assert e["state"] == "have"
    app.call("downloads.add", {"entries": [e]})
    finish(app)
    assert len([n for n in names(app) if "aaa1" in n]) == 2


def test_a_link_and_a_playlist_with_the_same_video(app, site):
    app.call("downloads.add", {"entries": [site.url + "/watch/ccc3", site.url + "/list/mix"]})
    items = finish(app)
    assert all(i["state"] == "done" for i in items), items
    assert len(names(app)) == 3, names(app)


def test_pause_resume_stop_and_order(app, site):
    app.settings.set("parallel", 1)
    ids = [i["id"] for i in app.call("downloads.add", {"entries": [
        site.url + "/watch/ddd4", site.url + "/watch/ccc3", site.url + "/watch/aaa1"]})]
    app.call("downloads.reorder", {"ids": [ids[0], ids[2], ids[1]]})
    check(app)
    site.slow = 0.05
    app.call("downloads.download")
    until(app, lambda x: x[0]["state"] == "running" and (x[0]["percent"] or 0) > 5)
    app.call("downloads.pause", {"ids": [ids[0]]})
    items = until(app, lambda x: x[0]["state"] == "paused" and x[1]["state"] == "running")
    assert [i["id"] for i in items] == [ids[0], ids[2], ids[1]]
    app.call("downloads.stop_download")
    until(app, lambda x: [i["state"] for i in x] == ["paused", "new", "new"])
    assert not app.call("downloads.queue")["downloading"]
    site.slow = 0
    app.call("downloads.resume", {"ids": [ids[0]]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done"] * 3, items
    assert len(names(app)) == 3         # no leftovers


def test_reasons(app, site):
    site.errors = {"aaa1": "This video is DRM protected",
                   "bbb2": "This video is only available for registered users. Use --cookies",
                   "ccc3": "This video is private"}
    links = [f"{site.url}/watch/{v}" for v in ("aaa1", "bbb2", "ccc3")] + [site.url + "/page/x"]
    app.call("downloads.add", {"entries": links})
    items = finish(app)
    assert [i["error"]["code"] for i in items] == ["copy_protected", "sign_in", "private", "unsupported"]
    assert [i["error"]["action"] for i in items] == [None, "sign_in", "sign_in", "open_page"]
    site.errors = {}
    app.call("downloads.retry", {"ids": [items[1]["id"]]})
    assert finish(app)[1]["state"] == "done"


def test_a_site_that_only_lets_browsers_in(app, site):
    if "curl_cffi" not in subprocess.run(["yt-dlp", "--list-impersonate-targets"],
                                         capture_output=True, text=True).stdout:
        pytest.skip("this yt-dlp can't look like a browser")
    app.call("downloads.add", {"entries": [site.url + "/browser/ccc3-360.mp4"]})
    item = finish(app)[0]
    assert item["state"] == "done" and item["method"] == "browser look", item


def test_second_downloader(app, site):
    from ovm.downloads import sites as s
    app.downloads.sites._works["127.0.0.1"] = s.SECOND
    app.call("downloads.add", {"entries": [site.url + "/file/ccc3-360.mp4"]})
    item = finish(app)[0]
    assert item["state"] == "done" and item["method"] == "second downloader", item
    assert os.path.getsize(item["path"]) == os.path.getsize(site.media / "ccc3-360.mp4")


def length(path):
    from ovm.core.media import duration
    return duration(path)


def test_parts_sound_folders_and_quality(app, site):
    v = site.url + "/watch/ddd4"
    q = result(app.call("downloads.formats", {"url": v}))
    assert [f["label"] for f in q["formats"]] == ["360p", "180p"]
    assert q["formats"][1]["size"] == sum(os.path.getsize(site.media / f"ddd4-{x}")
                                          for x in ("180.mp4", "a.m4a"))
    assert q["subtitles"] == [{"lang": "en", "name": "en"}]

    def get(**options):
        app.call("downloads.clear_done")
        app.call("downloads.add", {"entries": [v], "options": options})
        item = finish(app)[0]
        assert item["state"] == "done", item
        return item["path"]
    part = get(start=3, end=7.5)
    assert abs(length(part) - 4.5) < 0.3 and "(0m03s-0m07s)" in part
    assert look(app, v)["entries"][0]["state"] == "new"     # a part isn't the video
    small = get(format_id=q["formats"][1]["id"], own_folder=True, subtitles=["en"])
    assert os.path.basename(os.path.dirname(small)) == "Some_ channel"
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,height",
                              "-of", "csv=p=0", small], capture_output=True, text=True).stdout
    assert "180" in streams and "subtitle" in streams
    assert get(preset="mp3").endswith(".mp3")
    assert length(get(preset="m4a", split_chapters=True)) > 11
    assert any("Intro" in n for n in names(app))


def test_live_recording_can_be_finished(app, site, tmp_path):
    site.live = tmp_path / "live"
    site.live.mkdir()
    src = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25",
         "-f", "lavfi", "-i", "sine", "-c:v", "libx264", "-preset", "ultrafast", "-g", "25",
         "-c:a", "aac", "-f", "hls", "-hls_time", "1", "-hls_list_size", "5",
         str(site.live / "x.m3u8")])
    try:
        end = time.time() + 20
        while not (site.live / "x2.ts").exists() and time.time() < end:
            time.sleep(0.1)
        found = look(app, site.url + "/live/x.m3u8")
        assert found["kind"] == "live"
        app.call("downloads.add", {"entries": found["entries"]})
        start(app)
        until(app, lambda x: x[0]["can_finish"] and x[0]["text"] == "Recording")
        time.sleep(8)
        app.call("downloads.finish", {"ids": [app.call("downloads.queue")["items"][0]["id"]]})
        item = until(app, lambda x: x[0]["state"] in ("done", "failed"))[0]
    finally:
        src.kill()
    assert item["state"] == "done", item
    assert length(item["path"]) > 3
    assert names(app) == [os.path.basename(item["path"])]


def test_a_site_that_refuses_is_not_asked_again_and_again(app, site):
    for i, v in enumerate(VIDEOS):
        shutil.copy(site.media / f"{v}-360.mp4", app.work / f"x{i}.mp4")
        site.errors[v] = "Sign in to confirm you're not a bot"
    site.lists["mix"] = list(VIDEOS)
    found = look(app, site.url + "/list/mix")
    assert found["counts"] == {"new": 0, "have": 0, "probably": 0, "check": 4}


def test_a_site_that_wants_a_break_doesnt_fail_the_whole_queue(app, site, monkeypatch):
    monkeypatch.setitem(queue.WAIT, "too_many", 2)
    monkeypatch.setattr(queue, "PACE", 1)
    site.errors = {v: "This content isn't available, try again later." for v in VIDEOS}
    app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}" for v in VIDEOS]})
    start(app)
    end = time.time() + 30
    while not app.call("downloads.queue")["notice"] and time.time() < end:
        time.sleep(0.05)
    q = app.call("downloads.queue")
    assert "wants a break" in q["notice"] and q["checking"]
    assert not any(i["state"] == "failed" for i in q["items"])
    site.errors = {}
    items = finish(app)
    assert [i["state"] for i in items] == ["done"] * 4, items
    assert app.call("downloads.queue")["notice"] is None


def test_a_full_disk_stops_downloading(app, site, monkeypatch):
    monkeypatch.setattr(queue, "SPARE", 1 << 60)
    app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}" for v in VIDEOS]})
    items = finish(app)
    assert [i["state"] for i in items] == ["new"] * 4
    assert "disk is full" in app.call("downloads.queue")["notice"] and names(app) == []
    monkeypatch.setattr(queue, "SPARE", 0)
    assert [i["state"] for i in finish(app)] == ["done"] * 4


def test_a_video_caught_on_a_page(app, site):
    page = site.url + "/page/x"
    app.call("downloads.add", {"entries": [page]})
    assert finish(app)[0]["error"]["action"] == "open_page"
    app.downloads.caught(page, site.url + "/file/ccc3-360.mp4", "100% great: clip")
    item = finish(app)[0]
    assert item["state"] == "done", item
    assert names(app) == ["100% great_ clip.mp4"]


def test_nothing_is_written_about_the_downloads(app, site, tmp_path):
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    finish(app)
    temp = app.downloads.sites._temp
    app.close()
    assert not os.path.exists(temp)
    left = [f for d, _, fs in os.walk(tmp_path / "data") for f in fs]
    assert left == [] and names(app) == ["First： song？ [aaa1].mp4"]


def big_list(site, media, app, monkeypatch, here):
    """A long list with nameless entries. The files here belong to `here`."""
    monkeypatch.setattr(queue, "AT_ONCE", 0)        # so that the queue does the comparing
    site.lists["mix"] = list(VIDEOS)
    for i, v in enumerate(here):
        ff("-i", media / f"{v}-360.mp4", "-i", media / f"{v}-a.m4a", "-c", "copy", app.work / f"clip {i}.mp4")
    found = look(app, site.url + "/list/mix")
    assert found["counts"]["check"] == 4
    app.call("downloads.add", {"entries": found["entries"]})


def test_a_long_list_is_compared_in_the_queue(app, site, media, monkeypatch):
    saved = []
    app.downloads.on_saved(lambda path, entry: saved.append(entry["id"]))
    big_list(site, media, app, monkeypatch, ["ddd4", "bbb2"])
    items = finish(app)
    assert {i["title"]: i["text"] for i in items} == {
        "First: song?": "Done", "Second song": "Already here", "Third song": "Done",
        "Fourth song": "Already here"}
    assert sorted(saved) == ["aaa1", "ccc3"] and len(names(app)) == 4
    # the same list again in this session needs no questions at all
    site.hits.clear()
    assert look(app, site.url + "/list/mix")["counts"] == {"new": 0, "have": 4, "probably": 0, "check": 0}
    assert not [h for h in site.hits if "/api/video" in h or "/file/" in h]


def test_nothing_stops_when_nothing_matches(app, site, media, monkeypatch):
    monkeypatch.setattr(queue, "PROBE", 2)
    for i in range(2):
        ff("-i", media / "aaa1-180.mp4", "-vf", "negate", "-crf", 30 + i, app.work / f"clip {i}.mp4")
    big_list(site, media, app, monkeypatch, [])
    assert [i["state"] for i in finish(app)] == ["done"] * 4 and len(names(app)) == 6


def test_the_list_carries_on_after_the_app_was_shut(app, site, tmp_path):
    """Nothing is saved, so the folder alone has to tell what is left."""
    url = site.url + "/list/mix"
    app.settings.set("parallel", 1)
    app.call("downloads.add", {"entries": look(app, url)["entries"]})
    check(app)
    site.slow = 0.05
    app.call("downloads.download")
    until(app, lambda items: any((i["percent"] or 0) > 60 for i in items))
    app.close()
    # what a crash between two steps leaves: a whole picture without its sound
    shutil.copy(os.path.join(site.media, "bbb2-360.mp4"), app.work / "Second song [bbb2].f360.mp4")
    assert any(n.endswith((".part", ".f360.mp4", ".ytdl")) for n in names(app)), names(app)
    site.slow = 0
    again = build_app(Settings(str(tmp_path / "settings.json")))
    try:
        again.work = app.work
        again.settings.set("workdir", str(app.work))
        found = look(again, url)
        assert "have" not in states(found).values() and found["counts"]["probably"] == 0
        again.call("downloads.add", {"entries": found["entries"]})
        items = finish(again)
        assert [i["text"] for i in items] == ["Done"] * 3, items
        assert names(again) == ["First： song？ [aaa1].mp4", "Second song [bbb2].mp4",
                                "Third song [ccc3].mp4"]
        assert all(have_sound(again.work / n) for n in names(again))
    finally:
        again.close()


def have_sound(path):
    return "audio" in subprocess.run(["ffprobe", "-v", "error", "-show_streams", path],
                                     capture_output=True, text=True).stdout


def test_a_site_that_tells_nothing(app, site, media, monkeypatch):
    """Videos without details were never compared, so they can't count as new."""
    monkeypatch.setattr(queue, "PROBE", 2)
    ff("-i", media / "aaa1-180.mp4", "-vf", "negate", app.work / "clip.mp4")
    big_list(site, media, app, monkeypatch, [])
    site.errors = {v: "HTTP Error 403: Forbidden" for v in VIDEOS}
    items = finish(app)
    assert [i["state"] for i in items] == ["unsure"] * 4 and names(app) == ["clip.mp4"], items
    assert "refused" in items[0]["text"]


def test_comparing_goes_on_where_the_second_downloader_worked(app, site, media, monkeypatch):
    big_list(site, media, app, monkeypatch, ["bbb2"])
    app.downloads.sites._works["127.0.0.1"] = "second"
    items = finish(app)
    assert [i["text"] for i in items].count("Already here") == 1, items


def test_reposts_in_the_queue_are_downloaded_once(app, site):
    """The same video under other links and titles."""
    site.reposts = {"bbb2": "aaa1", "ddd4": "aaa1"}
    site.lists["mix"] = list(VIDEOS)
    app.call("downloads.add", {"entries": look(app, site.url + "/list/mix")["entries"]})
    items = finish(app)
    assert [i["state"] for i in items] == ["done"] * 4 and len(names(app)) == 2, (items, names(app))
    assert sum(i["text"].startswith("Same video as") for i in items) == 2
    assert len({i["path"] for i in items}) == 2
    # and the same later on, with another link to what has landed
    app.call("downloads.clear_done")
    site.reposts = {"bbb2": "ccc3"}
    app.call("downloads.add", {"entries": [site.url + "/watch/bbb2"]})
    assert finish(app)[0]["text"] == "Already here" and len(names(app)) == 2


def test_a_repost_of_a_renamed_file(app, site, media, monkeypatch):
    site.reposts = {"ccc3": "bbb2"}
    big_list(site, media, app, monkeypatch, ["bbb2"])
    items = finish(app)
    assert [i["text"] for i in items] == ["Done", "Already here", "Already here", "Done"], items


def test_a_repost_takes_over_when_the_first_one_fails(app, site):
    site.reposts = {"bbb2": "aaa1"}
    app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}" for v in ("aaa1", "bbb2")]})
    download = app.downloads.sites.download

    def broken(entry, *args):
        if entry["id"] == first[0]:
            raise queue.Failure("The site refused the download.", "blocked")
        return download(entry, *args)
    first = []
    check = app.downloads._verdict

    def verdict(item, state, *args):
        if state == "new":
            first.append(item.entry["id"])
        return check(item, state, *args)
    app.downloads._verdict = verdict
    app.downloads.sites.download = broken
    items = finish(app)
    assert sorted(i["state"] for i in items) == ["done", "failed"] and len(names(app)) == 1, items


def test_nothing_is_downloaded_before_everything_was_checked(app, site, media, monkeypatch):
    big_list(site, media, app, monkeypatch, ["bbb2"])
    log = []
    download, verdict = app.downloads.sites.download, app.downloads._verdict
    monkeypatch.setattr(app.downloads.sites, "download", lambda *a: (log.append("get"), download(*a))[1])
    monkeypatch.setattr(app.downloads, "_verdict", lambda *a: (log.append("check"), verdict(*a))[1])
    finish(app)
    assert log == ["check"] * 4 + ["get"] * 3


def test_an_exact_copy_stays_and_is_marked(app, site, media, monkeypatch):
    """The check can miss one, so finished files are compared as a whole. The
    person decides in Clean up what becomes of a copy."""
    marked = []
    monkeypatch.setitem(app._api, "folder.landed", lambda path, same_as: marked.append((path, same_as)))
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    first = finish(app)[0]
    assert marked == [(first["path"], None)] and first["text"] == "Done"
    os.rename(first["path"], app.work / "mine.mp4")
    app.call("downloads.clear_done")
    app.downloads._comparers.clear()
    monkeypatch.setattr(queue.compare.Comparer, "check", lambda *a: ("new", None))
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    item = finish(app)[0]
    assert item["state"] == "done" and item["text"].startswith("Exact copy of “mine.mp4”"), item
    assert item["text"].endswith("You can check it in Clean up.")
    assert len(names(app)) == 2 and marked[1:] == [(item["path"], str(app.work / "mine.mp4"))]


def test_clean_up_knows_a_downloaded_copy(app, site, media, monkeypatch):
    """The queue and Clean up together, nothing pretended between them."""
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    mine = str(app.work / "mine.mp4")
    os.rename(finish(app)[0]["path"], mine)
    assert app.call("folder.marked") == []
    app.call("downloads.clear_done")
    app.downloads._comparers.clear()
    monkeypatch.setattr(queue.compare.Comparer, "check", lambda *a: ("new", None))
    app.call("downloads.add", {"entries": [site.url + "/watch/aaa1"]})
    item = finish(app)[0]
    copy = item["path"]
    assert item["text"] == "Exact copy of “mine.mp4”. You can check it in Clean up."
    group, = app.call("folder.marked")
    assert group["keep"] == mine and [x["path"] for x in group["files"]] == [mine, copy]
    assert os.path.exists(copy)


def test_two_refused_videos_dont_hold_up_the_rest(app, site):
    """A video that worked before tells whether it's the site or the video."""
    (app.work / "other.mp4").write_bytes(b"x")
    site.errors = {v: "This content isn't available, try again later." for v in ("bbb2", "ccc3")}
    app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}" for v in VIDEOS]})
    states = {i["url"][-4:]: i["state"] for i in finish(app)}
    assert states == {"aaa1": "done", "bbb2": "failed", "ccc3": "failed", "ddd4": "done"}
