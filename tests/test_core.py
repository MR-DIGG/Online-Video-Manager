import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.downloader import DL_RE, canonical_url, rate_to_bytes  # noqa: E402
from ovm.dupes import find_dupe_groups, phash_match  # noqa: E402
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
    a = tmp_path / "Clip A [abcdefghijk].mp4"
    b = tmp_path / "Other name [abcdefghijk].mkv"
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
