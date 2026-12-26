"""Downloads: the rules, without any site or helper program."""

import hashlib
import io
import os
import sys
import zipfile
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import UserError  # noqa: E402
from ovm.downloads import choices, have, tools  # noqa: E402
from ovm.downloads.failures import explain  # noqa: E402
from ovm.downloads.have import CHECK, HAVE, NEW, PROBABLY, match  # noqa: E402
from ovm.downloads.options import (AUDIO, Options, download_args,  # noqa: E402
                                   name_template, safe_name)
from ovm.downloads.sites import clean_url  # noqa: E402


def entry(vid, title):
    return {"id": vid, "title": title, "url": "http://x/" + vid}


def local(name, size=5, **kw):
    return SimpleNamespace(**dict({"path": "/v/" + name, "size": size, "has_video": True,
                                   "problem": None}, **kw))


def test_the_id_or_a_title_nobody_shares_settles_it():
    files = [local("New name [dQw4w9WgXcQ].mp4"), local("What： is this？.mkv"),
             local("Holiday clip.mp4"), local("03.mp4")]
    entries = [entry("dQw4w9WgXcQ", "Old name"), entry("b", "What: is this?"),
               entry("c", "Holiday clip"), entry("d", "Holiday clip"), entry("e", "Other")]
    got, left = match(entries, files)
    assert got == [(HAVE, files[0].path), (HAVE, files[1].path)] + [(CHECK, None)] * 3
    assert left == files[2:]
    assert match(entries[4:], files[:0])[0] == [(NEW, None)]


def test_sound_and_unfinished_files_dont_stand_for_videos():
    files = [local("S [abc].mp3", has_video=False), local("S [abc].mp4", problem="unfinished")]
    e = [entry("abc", "S")]
    assert match(e, files)[0][0][0] == NEW
    assert match(e, files, AUDIO)[0][0][0] == HAVE
    assert match(e, files, AUDIO, types={".m4a"})[0][0][0] == NEW
    broken = [local("S [abc].mp4", problem="broken", has_video=False)]
    assert match(e, broken, types={".mp4"})[0][0][0] == PROBABLY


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
