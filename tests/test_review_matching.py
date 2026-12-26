"""Wrong skips and stuck queues found in the review of matching by content."""

import random
import shutil
import time
from array import array

import pytest
from test_downloads_compare import ff, form, saved, web  # noqa: F401
from test_downloads_site import VIDEOS, app, finish, look, media, names, site  # noqa: F401

from ovm.downloads import frames, queue
from ovm.downloads.compare import HAVE, NEW, Comparer
from ovm.downloads.options import VIDEO
from ovm.folder.files import scan_folder


@pytest.mark.parametrize("kind", ["whole", "apart"])
def test_a_shared_intro_doesnt_make_two_videos_one(web, tmp_path, kind):  # noqa: F811
    d, url, _ = web
    for n, look in ((0, "mandelbrot=s=160x90:r=25"), (1, "life=s=160x90:r=25:mold=10:seed=5")):
        ff("-f", "lavfi", "-i", "testsrc2=s=160x90:r=25:d=12", "-f", "lavfi", "-i", look,
           "-filter_complex", "[0]noise=alls=12:all_seed=3,format=yuv420p,setsar=1[a];"
           "[1]trim=duration=12,setpts=PTS-STARTPTS,format=yuv420p,setsar=1[b];[a][b]concat[v]",
           "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-movflags", "+faststart",
           d / f"intro{n}.mp4")
    ff("-i", d / "intro0.mp4", "-c", "copy", "-metadata", "comment=x", tmp_path / "clip 1.mp4")
    fmt = form(url, "intro1.mp4", **({"acodec": "none"} if kind == "apart" else {}))
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c.check(1, {"formats": [fmt]}) == (NEW, None)


def test_one_broken_video_doesnt_hold_up_the_rest(app, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(queue.WAIT, "network", 1)
    site.errors["aaa1"] = "HTTP Error 500: Internal Server Error"
    app.settings.set("parallel", 1)
    app.call("downloads.add", {"entries": [f"{site.url}/watch/{v}" for v in VIDEOS]})
    app.call("downloads.start")
    end = time.time() + 45
    while len(names(app)) < 3 and time.time() < end:
        time.sleep(0.2)
    q = app.call("downloads.queue")
    assert len(names(app)) >= 3, (q["notice"], [(i["state"], i["text"]) for i in q["items"]])


@pytest.mark.parametrize("kind", ["pieces", "one long piece", "fragments"])
def test_a_shared_middle_isnt_enough_for_streams(web, tmp_path, kind):  # noqa: F811
    """Only the middle of these two is the same."""
    d, url, _ = web
    for n in (0, 1):
        ff("-f", "lavfi", "-i", f"testsrc2=s=160x90:r=25:d=8,hue=h={n * 90},noise=alls=12:all_seed={n}",
           "-f", "lavfi", "-i", "mandelbrot=s=160x90:r=25",
           "-f", "lavfi", "-i", f"life=s=160x90:r=25:mold=10:seed={n}",
           "-filter_complex", "[0]setsar=1,format=yuv420p[a];"
           "[1]trim=duration=8,setpts=PTS-STARTPTS,format=yuv420p,setsar=1[b];"
           "[2]trim=duration=8,setpts=PTS-STARTPTS,format=yuv420p,setsar=1[c];[a][b][c]concat=n=3[v]",
           "-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-qp", 24, "-g", 50,
           "-keyint_min", 50, "-sc_threshold", 0, d / f"mid{n}.mp4")
        ff("-i", d / f"mid{n}.mp4", "-c", "copy", "-hls_time", 4, "-hls_list_size", 0,
           f"mid{n}.m3u8", cwd=d)
        ff("-i", d / f"mid{n}.mp4", "-c", "copy", "-hls_time", 99, "-hls_list_size", 0,
           f"long{n}.m3u8", cwd=d)
        ff("-i", d / f"mid{n}.mp4", "-c", "copy", "-movflags",
           "+frag_keyframe+empty_moov+default_base_moof", d / f"mid{n}-v.mp4")
    source = {"pieces": "mid0.m3u8", "one long piece": "long0.m3u8"}.get(kind, "mid0-v.mp4")
    ff("-i", d / source, "-c", "copy", tmp_path / "clip 1.mp4")

    def fmt(n):
        if kind == "fragments":
            return form(url, f"mid{n}-v.mp4", acodec="none")
        return form(url, f"{'mid' if kind == 'pieces' else 'long'}{n}.m3u8", protocol="m3u8_native")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c.check(1, {"formats": [fmt(1)]}) == (NEW, None)
    assert c.check(0, {"formats": [fmt(0)]}) == (HAVE, str(tmp_path / "clip 1.mp4"))


def test_a_broken_video_doesnt_hold_up_comparing(app, site, monkeypatch):  # noqa: F811
    monkeypatch.setitem(queue.WAIT, "network", 1)
    monkeypatch.setattr(queue, "AT_ONCE", 0)
    shutil.copy(site.media / "ddd4-360.mp4", app.work / "holiday.mp4")
    site.lists["mix"] = ["aaa1", "bbb2", "ccc3", "ddd4"]
    site.errors["bbb2"] = "HTTP Error 500: Internal Server Error"
    app.call("downloads.add", {"entries": look(app, site.url + "/list/mix")["entries"]})
    items = finish(app, 50)
    assert [i["state"] for i in items] == ["done", "failed", "done", "done"], items
    assert items[3]["text"] == "Already here"


def test_many_short_clips_with_the_same_opening(monkeypatch):
    """One keyframe each, and the same first 50 frames in all of them."""
    r = random.Random(1)
    opening = [9000] + [r.randrange(200, 2000) for _ in range(49)]
    clips = {f"{n}.mp4": (array("I", opening + [r.randrange(200, 2000) for _ in range(100)]), [0])
             for n in range(300)}
    monkeypatch.setattr(frames, "frame_sizes", lambda path, track: clips.get(path))
    index = frames.Index(list(clips))
    assert all(index.look(*got, whole=True) == [path] for path, got in clips.items())
    # a piece of a stream, where the keyframes aren't known
    missed = [path for path, got in clips.items() if index.look(got[0][60:]) != [path]]
    assert len(missed) < 5, missed
    new = opening + [r.randrange(200, 2000) for _ in range(100)]
    assert index.look(new, [0], whole=True) == []
