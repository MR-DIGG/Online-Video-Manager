import os
import re
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.downloader import (DL_RE, ActiveDownloads, canonical_url,  # noqa: E402
                            kill_tree, known_entry, parse_lookup, preset_exts,
                            rate_to_bytes, saved_ids, skip_options)
from ovm.dupes import find_dupe_groups, phash_match, video_id  # noqa: E402
from ovm.player.server import MediaServer  # noqa: E402


def test_canonical_url():
    u = "https://www.youtube.com/watch?v=abcdefghijk&list=PL123&index=4"
    assert canonical_url(u, False) == "https://www.youtube.com/watch?v=abcdefghijk"
    assert canonical_url(u, True) == "https://www.youtube.com/playlist?list=PL123"
    assert canonical_url("https://example.com/x", True) == "https://example.com/x"


def test_progress_regex():
    m = DL_RE.match("[download]  45.5% of ~ 10.00MiB at 5.00MiB/s ETA 00:01")
    assert m.group(1) == "45.5" and m.group(4) == "00:01"
    assert rate_to_bytes("2KiB") == 2048


def test_dupes_by_video_id(tmp_path):
    a = tmp_path / "Clip A [abcDEfg1ijk].mp4"
    b = tmp_path / "Other name [abcDEfg1ijk].mkv"
    c = tmp_path / "unrelated.mp4"
    a.write_bytes(b"1" * 100)
    b.write_bytes(b"2" * 200)
    c.write_bytes(b"3" * 300)
    files = [(p.name, str(p), p.stat().st_size) for p in (a, b, c)]
    groups = find_dupe_groups(files)
    assert set(groups) == {a.name, b.name}
    assert all(conf for _, conf in groups.values())


def test_phash_ignores_flat_frames():
    flat = [[0, 1.0]] * 8
    assert not phash_match(flat, flat)


def test_media_server_ranges(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "v.mp4").write_bytes(bytes(range(256)) * 4)
    (tmp_path / "notes.txt").write_text("x")
    srv = MediaServer(str(tmp_path)).start()
    try:
        import json
        listing = json.load(urllib.request.urlopen(srv.url + "api/files"))
        assert [f["rel"] for f in listing["files"]] == ["sub/v.mp4"]
        req = urllib.request.Request(srv.url + listing["files"][0]["url"],
                                     headers={"Range": "bytes=10-19"})
        r = urllib.request.urlopen(req)
        assert r.status == 206 and r.read() == bytes(range(10, 20))
        page = urllib.request.urlopen(srv.url).read()
        assert b"MULTIPLAY" in page
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/wrongtoken/api/files")
            assert False, "token not enforced"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        srv.stop()


def _files(tmp_path, *names):
    out = []
    for i, name in enumerate(names):
        p = tmp_path / name
        p.write_bytes(name.encode() * (i + 5))
        out.append((name, str(p), p.stat().st_size))
    return out


def test_shared_tags_are_not_video_ids(tmp_path):
    files = _files(
        tmp_path,
        "Song One [OFFICIAL] [aaaaBBB1ccc].mp4", "Other Tune [OFFICIAL] [bbbbCCC2ddd].mp4",
        "Song [REMASTERED].mp4", "Another [REMASTERED].mp4",
        "Day one [20240115].mp4", "Day two [20240115].mp4",
        "A [1080p60fps].mp4", "B [1080p60fps].mp4",
        "C [Official-Video].mp4", "D [Official-Video].mp4")
    assert find_dupe_groups(files) == {}


def test_real_video_ids(tmp_path):
    for name in ("Me [dQw4w9WgXcQ].mp4", "Me [LIVE NOW] [dQw4w9WgXcQ].webm"):
        assert video_id(name) == "dQw4w9WgXcQ"
    assert video_id("Clip [7301234567890123456].mp4") == "7301234567890123456"
    files = _files(tmp_path, "Old title [dQw4w9WgXcQ].mp4", "New title [dQw4w9WgXcQ].mkv")
    assert len(find_dupe_groups(files)) == 2


def test_audio_and_video_of_one_id_are_not_dupes(tmp_path):
    assert find_dupe_groups(_files(tmp_path, "S [dQw4w9WgXcQ].mp4", "S [dQw4w9WgXcQ].mp3")) == {}


def test_saved_ids_ignore_unfinished(tmp_path):
    _files(tmp_path, "A [id1].mp4", "B [id2].f137.mp4", "C [id3].mp4.part",
           "D [id4].mp3", "E [x] [id5].webm")
    assert saved_ids(str(tmp_path), preset_exts("▸ 720p max")) == {"id1", "id5"}
    assert saved_ids(str(tmp_path), preset_exts("▸ audio only (mp3)")) == {"id4"}


def test_active_downloads(tmp_path):
    _files(tmp_path, "Have it [id1].mp4")
    act, exts = ActiveDownloads(), preset_exts("▸ 720p max")
    a, b, c = ("site", "id1"), ("site", "id2"), ("site", "id3")
    assert act.claim("j1", str(tmp_path), exts, [a, b, None]) == ([a], [])
    assert act.claim("j2", str(tmp_path), exts, [b, c]) == ([], [b])
    act.release("j1")
    assert act.claim("j3", str(tmp_path), exts, [b, c]) == ([], [c])


def test_lookup_parsing():
    lines = ["Youtube\tYoutubeTab\turl\tabc\n", "NA\tVimeo\tvideo\t42\n",
             "NA\tGeneric\turl\t9\n", "noise\n"]
    assert parse_lookup(lines) == [("youtube", "abc"), ("vimeo", "42"), None]
    assert known_entry("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == ("youtube", "dQw4w9WgXcQ")
    assert known_entry("https://www.youtube.com/playlist?list=PL1") is None


def test_kill_tree_ends_children():
    """Like yt-dlp.exe: a parent whose child holds the output pipe."""
    child = "import time; print('up', flush=True); time.sleep(60)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    if sys.platform.startswith("win"):
        proc = subprocess.Popen([sys.executable, "-c", parent], stdout=subprocess.PIPE)
    else:
        proc = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE)
    assert proc.stdout.readline().strip() == b"up"
    start = time.time()
    kill_tree(proc)
    proc.stdout.read()          # returns only once nothing holds the pipe
    proc.wait()
    assert time.time() - start < 20


def test_skip_options_survive_yt_dlps_parsing():
    ids = ["-dQw4w9W_cQ", "a&b", "a.b|c", "42"]
    (flag, rule) = shlex.split(skip_options(ids), comments=True)
    assert flag == "--match-filters"
    pattern = rule.replace("\\&", "&").split("'")[1]
    assert all(re.search(pattern, i) for i in ids)
    assert not any(re.search(pattern, i) for i in ("142", "aXb", "c", "axb|c"))
    assert skip_options(["it's"]) == ""
