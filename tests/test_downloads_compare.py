"""Recognizing renamed files by their bytes, against local addresses."""

import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
if not shutil.which("ffmpeg"):
    pytest.skip("needs ffmpeg", allow_module_level=True)

from ovm.downloads import frames  # noqa: E402
from ovm.downloads.compare import HAVE, NEW, SAME, Comparer, Remote  # noqa: E402
from ovm.downloads.failures import Failure  # noqa: E402
from ovm.downloads.options import AUDIO, VIDEO  # noqa: E402
from ovm.folder.files import scan_folder  # noqa: E402


def ff(*args, cwd=None):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, cwd=cwd)


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    """Five videos of exactly the same length, in every form sites use."""
    d = tmp_path_factory.mktemp("web")
    for n in range(5):
        src = d / f"{n}.mp4"
        ff("-f", "lavfi", "-i", f"testsrc2=s=160x90:r=25:d=12,hue=h={n * 60},noise=alls=12:allf=t:all_seed={n}",
           "-f", "lavfi", "-i", f"anoisesrc=d=12:seed={n}", "-c:v", "libx264", "-preset", "veryfast",
           "-g", 50, "-c:a", "aac", src)
        ff("-i", src, "-map", "0:v", "-c", "copy", "-movflags",
           "+frag_keyframe+empty_moov+default_base_moof", d / f"{n}-v.mp4")
        ff("-i", src, "-map", "0:v", "-c", "copy", "-movflags", "+faststart", d / f"{n}-w.mp4")
        ff("-i", src, "-map", "0:a", "-c", "copy", d / f"{n}-a.m4a")
        ff("-i", src, "-c", "copy", "-f", "hls", "-hls_time", 4, "-hls_list_size", 0, f"{n}.m3u8", cwd=d)
        ff("-i", src, "-c", "copy", "-f", "hls", "-hls_time", 4, "-hls_list_size", 0, "-hls_segment_type",
           "fmp4", "-hls_fmp4_init_filename", f"{n}i.mp4", f"{n}f.m3u8", cwd=d)

    class Handler(BaseHTTPRequestHandler):
        ranges = True

        def log_message(self, *a):
            pass

        def do_GET(self):
            data = (d / self.path.strip("/")).read_bytes()
            rng = self.headers.get("Range") if Handler.ranges else None
            if rng:
                a, b = map(int, rng[6:].split("-"))
                part = data[a:b + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {a}-{a + len(part) - 1}/{len(data)}")
                data = part
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield d, f"http://127.0.0.1:{srv.server_port}/", Handler
    srv.shutdown()


def form(url, name, **kw):
    return dict({"format_id": "x", "url": url + name, "protocol": "https", "vcodec": "v",
                 "acodec": "a"}, **kw)


def forms(url, n):
    return {
        "whole": [form(url, f"{n}.mp4")],
        "pieces": [form(url, f"{n}.m3u8", protocol="m3u8_native")],
        "mp4 pieces": [form(url, f"{n}f.m3u8", protocol="m3u8_native")],
        "apart": [form(url, f"{n}-v.mp4", acodec="none"), form(url, f"{n}-a.m4a", vcodec="none")],
        "apart, whole header": [form(url, f"{n}-w.mp4", acodec="none")],
    }


def saved(web, kind, n, out):
    """The file yt-dlp would have left for that form."""
    d = web
    if kind == "whole":
        shutil.copy(d / f"{n}.mp4", out)
    elif "pieces" in kind:
        ff("-i", d / f"{n}{'f' if 'mp4' in kind else ''}.m3u8", "-c", "copy", out)
    else:
        ff("-i", d / f"{n}-{'w' if 'whole' in kind else 'v'}.mp4", "-i", d / f"{n}-a.m4a", "-c", "copy", out)


@pytest.mark.parametrize("kind", ["whole", "pieces", "mp4 pieces", "apart", "apart, whole header"])
def test_equally_long_videos_are_told_apart(web, tmp_path, kind):
    d, url, _ = web
    for n in (0, 1, 2):
        saved(d, kind, n, tmp_path / f"clip {9 - n}.mp4")
    saved(d, kind, 4, tmp_path / "something else.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    got = {n: c.check(n, {"formats": forms(url, n)[kind]}) for n in (3, 2, 1, 0)}
    assert got == {3: (NEW, None), **{n: (HAVE, str(tmp_path / f"clip {9 - n}.mp4")) for n in (0, 1, 2)}}
    assert c.how()


def test_a_file_that_was_given_a_cover_is_still_recognized(web, tmp_path):
    d, url, _ = web
    ff("-i", d / "0.mp4", "-map", "0", "-c", "copy", "-metadata", "comment=" + "x" * 500, tmp_path / "a.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c.check(0, {"formats": forms(url, 0)["whole"]})[0] == HAVE
    assert c.check(1, {"formats": forms(url, 1)["whole"]})[0] == NEW


def test_untouched_and_repackaged_files_in_one_folder(web, tmp_path):
    """Matching some files by size mustn't stop the search for the others."""
    d, url, _ = web
    for n in (0, 1):
        shutil.copy(d / f"{n}.mp4", tmp_path / f"clip {n}.mp4")
    for n in (2, 3):
        ff("-i", d / f"{n}.mp4", "-c", "copy", "-metadata", "title=Mine", tmp_path / f"clip {n}.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    for n in range(4):
        fmt = form(url, f"{n}.mp4", filesize=(d / f"{n}.mp4").stat().st_size)
        assert c.check(n, {"formats": [fmt]}) == (HAVE, str(tmp_path / f"clip {n}.mp4"))
    assert c.check(4, {"formats": forms(url, 4)["whole"]}) == (NEW, None)


def test_the_same_size_isnt_enough(web, tmp_path):
    d, url, _ = web
    data = bytearray((d / "0.mp4").read_bytes())
    data[len(data) // 2] ^= 1
    (tmp_path / "a.mp4").write_bytes(data)
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c._same_file(Remote(form(url, "0.mp4"), "vide")) == []


def test_a_site_without_ranges_or_with_nothing(web, tmp_path):
    d, url, handler = web
    shutil.copy(d / "0.mp4", tmp_path / "a.mp4")
    files = scan_folder(str(tmp_path))
    handler.ranges = False
    try:
        assert Comparer(files, VIDEO).check(0, {"formats": forms(url, 0)["whole"]})[0] == HAVE
    finally:
        handler.ranges = True
    dead = [form("http://127.0.0.1:9/", "x.mp4")]
    with pytest.raises(Failure):        # it may work later
        Comparer(files, VIDEO).check(0, {"formats": dead})


def test_sound(web, tmp_path):
    d, url, _ = web
    ff("-i", d / "1-a.m4a", "-c", "copy", "-metadata", "title=hello", tmp_path / "a.m4a")
    c = Comparer(scan_folder(str(tmp_path)), AUDIO)
    assert c.check(0, {"formats": forms(url, 0)["apart"]})[0] == NEW
    assert c.check(1, {"formats": forms(url, 1)["apart"]})[0] == HAVE


def test_still_pictures_have_no_fingerprint():
    assert list(frames.keys([900] + [37] * 100, [0])) == []
    assert frames.from_ts(b"junk" * 500) is None and frames.from_fragment(b"junk" * 500) is None


@pytest.mark.parametrize("kind", ["whole", "pieces", "mp4 pieces", "apart", "apart, whole header"])
def test_two_videos_of_the_queue(web, tmp_path, kind):
    """A repost has its own link and file, but the same content."""
    d, url, _ = web
    c = Comparer([], VIDEO)
    assert [c.check(n, {"formats": forms(url, n)[kind]}, True) for n in (0, 1)] == [(NEW, None)] * 2
    assert c.check("again", {"formats": forms(url, 1)[kind]}, True) == (SAME, 1)
    assert c.check(2, {"formats": forms(url, 2)[kind]}, True) == (NEW, None)


def test_the_same_picture_with_other_sound(web, tmp_path):
    d, url, _ = web

    def info(v, a):
        return {"requested_formats": [{"format_id": "v"}, {"format_id": "a"}], "formats": [
            form(url, f"{v}-v.mp4", acodec="none", format_id="v"),
            form(url, f"{a}-a.m4a", vcodec="none", format_id="a")]}
    c = Comparer([], VIDEO)
    assert [c.check(k, info(*k), True) for k in ((0, 0), (0, 1), (1, 1))] == [(NEW, None)] * 3
    assert c.check("again", info(0, 1), True) == (SAME, (0, 1))
    # the same with a file: a second video may only share it if it sounds the same
    saved(d, "apart", 2, tmp_path / "clip.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c.check(1, info(2, 2), True)[0] == c.check(2, info(2, 2), True)[0] == HAVE
    assert c.check(3, info(2, 3), True) == (NEW, None)


def test_webm_pieces(web, tmp_path):
    """Sites often keep the best picture in a .webm, which is saved as .mp4."""
    d, url, _ = web
    for n in (0, 1):
        ff("-i", d / f"{n}.mp4", "-an", "-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", 8,
           "-b:v", "300k", "-g", 50, d / f"{n}.webm")
    ff("-i", d / "0.webm", "-c", "copy", tmp_path / "clip.mp4")
    c = Comparer(scan_folder(str(tmp_path)), VIDEO)
    assert c.check(1, {"formats": [form(url, "1.webm", acodec="none")]}, True) == (NEW, None)
    assert c.check(0, {"formats": [form(url, "0.webm", acodec="none")]}, True)[0] == HAVE
