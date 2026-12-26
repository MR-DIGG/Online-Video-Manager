"""Downloads: the rules, without any site or helper program."""

import hashlib
import io
import os
import random
import sys
import zipfile
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import UserError  # noqa: E402
from ovm.downloads import choices, have, tools  # noqa: E402
from ovm.downloads.failures import explain  # noqa: E402
from ovm.downloads.have import HAVE, NEW, PROBABLY, match  # noqa: E402
from ovm.downloads.options import (AUDIO, Options, download_args,  # noqa: E402
                                   name_template, safe_name)
from ovm.downloads.sites import clean_url  # noqa: E402


def entry(vid, title, duration):
    return {"id": vid, "title": title, "duration": duration, "url": "http://x/" + vid}


def details(seconds, sizes, sound=1_000_000, exact=True):
    """Like YouTube's: whole seconds, plus the exact length in the address."""
    q = f"?dur={seconds:.3f}" if exact else ""
    out = [{"vcodec": "none", "acodec": "a", "filesize": sound, "url": "http://v/a" + q}]
    for h, size in sizes.items():
        out.append({"vcodec": "v", "acodec": "none", "width": h * 16 // 9, "height": h,
                    "filesize": size, "url": "http://v/v" + q})
    return {"duration": round(seconds), "formats": out}


def local(name, size, duration, h=1080, **kw):
    return SimpleNamespace(**dict({"path": "/v/" + name, "size": size, "duration": duration, "height": h,
                                   "width": h * 16 // 9, "has_video": True, "problem": None, "mtime": 0}, **kw))


def test_the_id_or_the_title_settles_it_without_asking():
    files = [local("New name [dQw4w9WgXcQ].mp4", 5, 200), local("03 x.mp4", 5, 90.4),
             local("What： is this？.mkv", 5, 61.2), local("Same title.mp4", 5, 400)]
    entries = [entry("dQw4w9WgXcQ", "Old name", 212), entry("b", "What: is this?", 61),
               entry("c", "Same title", 300)]
    asked = []
    got = match(entries, files, ask=lambda items: asked.append(items) or {})
    assert got == [(HAVE, files[0].path), (HAVE, files[2].path), (NEW, None)]
    assert asked == []


def test_renamed_files_are_recognized_by_size():
    info = details(212.09, {720: 20_000_000, 1080: 50_000_000})
    ask = lambda items: {n: info for n, _ in items}         # noqa: E731
    e = [entry("a", "A song", 212)]
    joined = 51_000_000 + 212 * 400
    assert match(e, [local("001.mp4", joined, 212.1)], ask=ask)[0][0] == HAVE
    assert match(e, [local("001.mp4", 21_050_000, 212.1, 720)], ask=ask)[0][0] == HAVE
    # another video that happens to be as long
    assert match(e, [local("001.mp4", 80_000_000, 212.1)], ask=ask)[0][0] == NEW
    assert match(e, [local("001.mp4", joined, 212.6)], ask=ask)[0][0] == NEW
    # the site's 720p size means nothing for a 1080p file
    assert match(e, [local("001.mp4", 21_050_000, 212.1)], ask=ask)[0][0] == NEW
    # a converted copy: right length, a shape the site never had
    assert match(e, [local("001.mp4", 9_000_000, 212.1, 500)], ask=ask)[0][0] == PROBABLY
    # the site doesn't answer
    assert match(e, [local("001.mp4", joined, 212.1)], ask=lambda i: {})[0][0] == PROBABLY


def test_a_list_without_lengths_like_youtube_shorts():
    info = details(31.4, {1080: 9_000_000})
    ask = lambda items: {n: info for n, _ in items}         # noqa: E731
    e = [entry("a", "Short", None)]
    assert match(e, [local("001.mp4", 10_010_000, 31.4)], ask=ask)[0][0] == HAVE
    assert match(e, [local("001.mp4", 10_010_000, 45)], ask=ask)[0][0] == NEW
    # every file still has its own id, so there is nothing to ask
    assert match(e, [local("T [dQw4w9WgXcQ].mp4", 10_010_000, 31.4)], ask=None)[0][0] == NEW


def test_renamed_files_that_follow_the_playlist_need_no_questions():
    rnd = random.Random(7)
    seconds = [rnd.uniform(30, 900) for _ in range(900)]
    entries = [entry(str(i), f"t{i}", int(s)) for i, s in enumerate(seconds)]
    here = [i for i in range(900) if i % 6]                 # 750 of the 900
    order = here[300:] + here[:300]                         # got in two goes
    files = []
    for i in order:
        files.append(local("x.mp4", 5, seconds[i]))
        if rnd.random() < 0.3:                              # something else entirely
            files.append(local("x.mp4", 5, rnd.uniform(30, 900)))
    for k, f in enumerate(files):
        f.path = f"/v/clip {k + 1}.mp4"
    true = {i: next(f.path for f in files if f.duration == seconds[i]) for i in here}
    later = {}
    got = match(entries, files, ask=lambda items: pytest.fail("asked"), later=later)
    assert sum(got[i] == (HAVE, true[i]) for i in here) >= 740
    assert sum(got[i][0] == HAVE for i in range(0, 900, 6)) <= 3
    # the rest look like the extra files: likely new, and compared on their turn
    assert later and all(got[n] == (NEW, None) for n in later)
    # no order at all: nothing is assumed
    rnd.shuffle(files)
    for k, f in enumerate(files):
        f.path = f"/v/clip {k + 1}.mp4"
    got = match(entries, files, ask=lambda items: pytest.fail("asked"), later=later)
    assert sum(s == HAVE for s, _ in got) == 0 and sum(s == PROBABLY for s, _ in got) > 700


def test_each_file_stands_for_one_video():
    info = details(60.0, {1080: 10_000_000})
    ask = lambda items: {n: info for n, _ in items}         # noqa: E731
    es = [entry("a", "One", 60), entry("b", "Two", 60)]
    got = match(es, [local("1.mp4", 11_020_000, 60.0)], ask=ask)
    assert sorted(s for s, _ in got) == [HAVE, NEW]


def test_sound_and_unfinished_files_dont_stand_for_videos():
    files = [local("S [abc].mp3", 5, 60, has_video=False),
             local("S [abc].mp4", 5, 60, problem="unfinished")]
    assert match([entry("abc", "S", 60)], files)[0][0] == NEW
    assert match([entry("abc", "S", 60)], files, AUDIO)[0][0] == HAVE
    assert match([entry("abc", "S", 60)], files, AUDIO, types={".m4a"})[0][0] == NEW
    broken = [local("S [abc].mp4", 5, None, problem="broken", has_video=False)]
    assert match([entry("abc", "S", 60)], broken, types={".mp4"})[0][0] == PROBABLY


def test_big_folder_of_renamed_videos():
    """1,500 renamed videos; a playlist with 150 of them and 150 new ones."""
    rnd = random.Random(4)

    def video():
        s = min(3000, max(20, rnd.lognormvariate(5.6, 0.6)))
        q = rnd.lognormvariate(0, 0.5)
        return s, details(s, {h: int(s * q * r * 125) for h, r in
                              ((360, 500), (720, 1500), (1080, 3000))}, int(s * 16_000))
    library = [video() for _ in range(1500)]
    files = [local(f"{i:04}.mp4", int(v["formats"][3]["filesize"] + v["formats"][0]["filesize"]
                                      + s * rnd.uniform(60, 510)), s + rnd.uniform(0, 0.05))
             for i, (s, v) in enumerate(library)]
    videos = library[:150] + [video() for _ in range(150)]
    entries = [entry(str(i), f"t{i}", int(s)) for i, (s, _) in enumerate(videos)]
    got = match(entries, files, ask=lambda items: {n: videos[n][1] for n, _ in items})
    states = [s for s, _ in got]
    assert states[:150].count(HAVE) == 150
    assert states[150:].count(HAVE) <= 3 and states[150:].count(NEW) >= 138


def test_names():
    assert have.name_id("T [abc].mp4") == "abc" and have.name_id("T [abc] (2).mp4") == "abc"
    assert have.name_id("T [abc] (0m03s-0m07s).mp4") is None
    assert have.name_id("T [abc].f137.mp4") is None
    assert safe_name('a/b:c?. ') == "a_b_c_" and safe_name("con") == "Other" == safe_name("..")


def test_links():
    v = "https://www.youtube.com/watch?v=abcdefghijk"
    assert clean_url("https://youtu.be/abcdefghijk?si=1") == v
    assert clean_url(v + "&list=PL1&index=3") == "https://www.youtube.com/playlist?list=PL1"
    assert clean_url(v + "&list=RDabcdefghijk") == v
    assert clean_url("https://notyoutube.com/watch?v=abcdefghijk") == "https://notyoutube.com/watch?v=abcdefghijk"


@pytest.mark.parametrize("text, code, action", [
    ("ERROR: [x] 1: This video is DRM protected", "copy_protected", None),
    ("ERROR: [youtube] a: Sign in to confirm you’re not a bot. Use --cookies", "robot_check", "sign_in"),
    ("ERROR: [youtube] a: Sign in to confirm your age", "age", "sign_in"),
    ("ERROR: [youtube] a: Private video. Sign in if you've been granted access", "private", "sign_in"),
    ("ERROR: [youtube] a: Video unavailable. This video has been removed by the uploader", "removed", None),
    ("ERROR: [youtube] a: The uploader has not made this video available in your country", "country", None),
    ("WARNING: nsig extraction failed\nERROR: [youtube] a: Video unavailable", "removed", None),
    ("ERROR: [youtube] a: Requested format is not available", "tools", "update_tools"),
    ("ERROR: unable to download video data: HTTP Error 403: Forbidden", "blocked", "open_page"),
    ("ERROR: [youtube] a: Video unavailable. This content isn't available, try again later.", "too_many", "retry"),
    ("ERROR: Unsupported URL: http://x", "unsupported", "open_page"),
    ("ERROR: [youtube] a: Premieres in 3 hours", "not_yet", "retry"),
    ("ERROR: Unable to download webpage: <urlopen error timed out>", "network", "retry"),
    ("ERROR: something odd", "unknown", "retry"),    ("ERROR: [generic] x: Unable to download webpage: [WinError 10061] No connection could be "
     "made because the target machine actively refused it", "network", "retry"),
    ("ERROR: [generic] x: Failed to perform, curl: (7) Failed to connect to a.b port 443: "
     "Could not connect to server", "network", "retry"),
])
def test_plain_reasons(text, code, action):
    f = explain(text)
    assert (f.code, f.action) == (code, action) and f.message.endswith(".")


def test_options(tmp_path):
    o = Options.make({"folder": str(tmp_path), "start": 90, "end": 130},
                     {"preset": "▸ 720p max", "limit_rate": 1000})
    assert o.preset == "best_mp4" and o.limit_rate == 1000
    assert "(1m30s-2m10s)" in name_template(o)
    args = download_args(o, "/v")
    assert "*90-130" in args and "--force-keyframes-at-cuts" in args
    for bad in ({"start": 5, "end": 5}, {"folder": "/nope"}, {"color": 1},
                {"format_id": "137 --exec x"}, {"subtitles": ["en,--exec"]}):
        with pytest.raises(UserError):
            Options.make(dict({"folder": str(tmp_path)}, **bad))


def test_quality_choices():
    c = choices({"formats": [
        {"format_id": "140", "vcodec": "none", "acodec": "a", "abr": 128, "filesize": 10},
        {"format_id": "18", "vcodec": "v", "acodec": "a", "height": 360, "tbr": 400, "filesize": 50},
        {"format_id": "137", "vcodec": "v", "acodec": "none", "height": 1080, "tbr": 4000, "filesize": 90},
        {"format_id": "299", "vcodec": "v", "acodec": "none", "height": 1080, "fps": 60, "tbr": 6000},
        {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none"}]})
    assert [(f["id"], f["label"], f["size"]) for f in c["formats"]] == [
        ("299+140", "1080p 60 fps", None), ("137+140", "1080p", 100), ("18", "360p", 50)]


def test_install_checks_what_it_downloads(tmp_path, monkeypatch):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("deno-1.data/scripts/" + tools._exe("deno"), "#!/bin/sh\necho deno 2.9.1\n")
    good = hashlib.sha256(buf.getvalue()).hexdigest()
    src = tmp_path / "wheel"
    src.write_bytes(buf.getvalue())
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setattr(tools, "tools_dir", lambda: str(folder))
    monkeypatch.setattr(tools, "version", lambda name: "2.9.1")
    for digest, ok in (("0" * 64, False), (good, True)):
        monkeypatch.setattr(tools, "_pypi_wheel", lambda *a, d=digest: (src.as_uri(), d))
        if ok:
            tools.install("deno")
        else:
            with pytest.raises(UserError):
                tools.install("deno")
        assert os.listdir(folder) == ([tools._exe("deno")] if ok else [])
