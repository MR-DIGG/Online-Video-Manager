"""Folder tools, tested on videos made here. The ones marked `ffmpeg` need it
installed and are skipped otherwise."""

import os
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import App, UserError  # noqa: E402
from ovm.folder import browse, change, register  # noqa: E402
from ovm.folder.files import read_info, scan_folder  # noqa: E402
from ovm.folder.match import Finder, same_bytes, video_id  # noqa: E402
from ovm.util import Settings  # noqa: E402

ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                            reason="ffmpeg isn't installed")


@pytest.fixture
def app():
    settings = Settings(os.devnull)
    settings.save = lambda: None
    a = App(settings)
    register(a)
    a.start()
    yield a
    a.close()


def finish(job, seconds=90):
    assert job.wait(seconds), "the job never ended"
    if job.error:
        raise UserError(job.error["message"], job.error["code"], job.error["detail"])
    return job.result


def box(kind, *parts):
    body = b"".join(parts)
    return struct.pack(">I4s", len(body) + 8, kind) + body


def tiny_mp4(path, seconds, data=b"x" * 50, w=640, h=360, turned=False):
    """Just enough of an mp4 for the header reader."""
    matrix = struct.pack(">9i", *((0, 65536, 0, -65536, 0, 0, 0, 0, 1 << 30) if turned
                                  else (65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)))
    tkhd = box(b"tkhd", bytes(40), matrix, struct.pack(">II", w << 16, h << 16))
    hdlr = box(b"hdlr", bytes(8), b"vide", bytes(13))
    stsd = box(b"stsd", bytes(4), struct.pack(">I", 1), box(b"avc1", bytes(78)))
    mdia = box(b"mdia", hdlr, box(b"minf", box(b"stbl", stsd)))
    mvhd = box(b"mvhd", bytes(12), struct.pack(">II", 1000, round(seconds * 1000)), bytes(80))
    path.write_bytes(box(b"ftyp", b"isom") + box(b"moov", mvhd, box(b"trak", tkhd, mdia))
                     + box(b"mdat", data))
    return str(path)


# -------------------------------------------------------------------- reading
def test_reads_mp4_header(tmp_path):
    f = read_info(tiny_mp4(tmp_path / "a.mp4", 12.345, turned=True))
    assert (f.duration, f.width, f.height, f.codec) == (12.345, 360, 640, "h264")
    assert f.has_video and not f.has_audio and f.problem is None


def test_finds_unfinished_and_broken(tmp_path):
    whole = tiny_mp4(tmp_path / "a.mp4", 10, b"x" * 5000)
    (tmp_path / "cut.mp4").write_bytes(open(whole, "rb").read()[:-100])
    (tmp_path / "empty.mp4").write_bytes(b"")
    assert read_info(tmp_path / "cut.mp4").problem == "unfinished"
    assert read_info(tmp_path / "empty.mp4").problem == "broken"


def test_scan_skips_pieces_and_trash(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "_OVM_TRASH").mkdir()
    for n in ("a.mp4", "b.f137.mp4", "c.temp.mp4", "sub/d.mp4", "_OVM_TRASH/e.mp4"):
        tiny_mp4(tmp_path / n, 5)
    (tmp_path / "f.mp4.part").write_bytes(b"x")
    assert sorted(f.name for f in scan_folder(tmp_path)) == ["a.mp4", "d.mp4"]
    assert [f.name for f in scan_folder(tmp_path, recursive=False)] == ["a.mp4"]


# ------------------------------------------------------------------- matching
def test_same_bytes_reads_everything(tmp_path):
    base = bytes(range(256)) * 4096 * 9         # 9 MB: spans several chunks
    late = bytearray(base)
    late[len(base) // 2] ^= 1                   # one byte, far from both ends
    for name, data in {"a": base, "b": base, "late": late, "c": base}.items():
        (tmp_path / name).write_bytes(data)
    paths = [str(tmp_path / n) for n in ("a", "late", "b", "c")]
    assert same_bytes(paths) == [[paths[0], paths[2], paths[3]]]


def test_same_bytes_stops_at_first_difference(tmp_path):
    for n in "ab":
        (tmp_path / n).write_bytes(n.encode() * 20_000_000)
    read = []
    assert same_bytes([str(tmp_path / n) for n in "ab"], read.append) == []
    assert sum(read) <= 2 * 65536


def test_identical_copies(tmp_path):
    a = tiny_mp4(tmp_path / "clip (1).mp4", 10)
    b = tiny_mp4(tmp_path / "clip.mp4", 10)
    tiny_mp4(tmp_path / "other.mp4", 90, b"y" * 50)
    finder = Finder()
    # the same folder twice must not make a file its own duplicate
    groups = finder.scan([str(tmp_path), str(tmp_path)])["groups"]
    assert [(g["kind"], g["keep"].path, len(g["files"])) for g in groups] == [("identical", b, 2)]
    finder.not_duplicates([a, b])
    assert finder.scan([str(tmp_path)])["groups"] == []


def test_video_id_needs_the_same_length(tmp_path):
    tiny_mp4(tmp_path / "Old [dQw4w9WgXcQ].mp4", 100, b"1" * 10)
    tiny_mp4(tmp_path / "New [dQw4w9WgXcQ].mp4", 100.6, b"2" * 20)
    tiny_mp4(tmp_path / "Part [dQw4w9WgXcQ].mp4", 20, b"3" * 30)
    group, = Finder().scan([str(tmp_path)])["groups"]
    assert group["kind"] == "same_video"
    assert {f.name[:3] for f in group["files"]} == {"Old", "New"}


def test_video_id():
    assert video_id("Me [LIVE NOW] [dQw4w9WgXcQ].webm") == "dQw4w9WgXcQ"
    for name in ("A [1080p60fps].mp4", "Day [20240115].mp4", "C [Official-Video].mp4"):
        assert video_id(name) is None


# ------------------------------------------------------------------- browsing
def test_natural_order():
    names = ["clip 10.mp4", "Clip 2.mp4", "2.mp4", "clip.mp4"]
    assert sorted(names, key=browse.natural)[1:3] == ["Clip 2.mp4", "clip 10.mp4"]


def test_list(app, tmp_path):
    tiny_mp4(tmp_path / "v 10.mp4", 7)
    tiny_mp4(tmp_path / "v 2.mp4", 7)
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "sub").mkdir()
    out = app.call("folder.list", {"path": str(tmp_path)})
    assert [f["name"] for f in out["files"]] == ["notes.txt", "v 2.mp4", "v 10.mp4"]
    assert out["dirs"] == [{"name": "sub", "path": str(tmp_path / "sub")}]
    assert out["files"][1]["duration"] == 7 and out["files"][0]["media"] is None
    with pytest.raises(UserError):
        app.call("folder.list", {"path": str(tmp_path / "gone")})


# ------------------------------------------------------------------- renaming
def names(folder):
    return sorted(os.listdir(folder))


def test_rename_and_undo(tmp_path):
    # "1.mp4" and "2.mp4" swap places, and a subtitle follows its video
    b = tiny_mp4(tmp_path / "2.mp4", 5, b"was two")
    a = tiny_mp4(tmp_path / "1.mp4", 5, b"was one")
    (tmp_path / "1.en.srt").write_text("sub")
    before = {n: (tmp_path / n).read_bytes() for n in names(tmp_path)}
    r = change.Renamer()
    assert r.rename([{"path": a, "new": "2.mp4"}, {"path": b, "new": "1.mp4"}])["done"] == 2
    assert b"was one" in (tmp_path / "2.mp4").read_bytes()
    assert names(tmp_path) == ["1.mp4", "2.en.srt", "2.mp4"]
    assert r.can_undo and r.undo()["failed"] == []
    assert {n: (tmp_path / n).read_bytes() for n in names(tmp_path)} == before
    assert not r.can_undo


def test_rename_never_overwrites(tmp_path):
    a = tiny_mp4(tmp_path / "a.mp4", 5)
    b = tiny_mp4(tmp_path / "b.mp4", 5)
    (tmp_path / "taken.mp4").write_bytes(b"precious")
    r = change.Renamer()
    out = r.rename([{"path": a, "new": "fine.mp4"}, {"path": b, "new": "taken.mp4"}])
    assert out["done"] == 0 and len(out["failed"]) == 1
    assert names(tmp_path) == ["a.mp4", "b.mp4", "taken.mp4"]
    for bad in ("../x.mp4", "CON.mp4", "a:b.mp4", ""):
        assert r.rename([{"path": a, "new": bad}])["done"] == 0


def test_rename_rolls_back(tmp_path, monkeypatch):
    paths = [tiny_mp4(tmp_path / f"{n}.mp4", 5) for n in "abc"]
    real, calls = os.rename, []

    def flaky(x, y):
        calls.append(x)
        if len(calls) == 3:
            raise PermissionError("in use")
        real(x, y)
    monkeypatch.setattr(change.os, "rename", flaky)
    with pytest.raises(UserError):
        change.Renamer().rename([{"path": p, "new": f"n{i}.mp4"} for i, p in enumerate(paths)])
    assert names(tmp_path) == ["a.mp4", "b.mp4", "c.mp4"]


def test_rename_preview(tmp_path):
    paths = [tiny_mp4(tmp_path / f"clip {n}.mp4", 65) for n in (10, 2)]
    (tmp_path / "notes.txt").write_text("x")
    items = change.preview([*paths, str(tmp_path / "notes.txt")],
                           r"\1 [number] [name] [resolution] [length]", 1, 2)
    assert [i["new"] for i in items] == ["_1 01 clip 2 360p 1m05s.mp4", "_1 02 clip 10 360p 1m05s.mp4"]
    same = change.preview(paths, "[length]")
    assert [bool(i["problem"]) for i in same] == [False, True]
    assert change.preview(paths[:1], "clip [number]", None)[0]["new"] == "clip 11.mp4"
    with pytest.raises(UserError):
        change.preview(paths, "all the same")


def test_move_keeps_both(app, tmp_path):
    a = tiny_mp4(tmp_path / "a.mp4", 5, b"new")
    (tmp_path / "a.srt").write_text("s")
    (tmp_path / "to").mkdir()
    (tmp_path / "to" / "a.mp4").write_bytes(b"old")
    out = finish(app.call("folder.move", {"paths": [a, str(tmp_path / "gone.mp4")],
                                          "to": str(tmp_path / "to")}))
    assert out["done"] == [str(tmp_path / "to" / "a (2).mp4")] and len(out["failed"]) == 1
    assert names(tmp_path / "to") == ["a (2).mp4", "a (2).srt", "a.mp4"]
    assert (tmp_path / "to" / "a.mp4").read_bytes() == b"old"


def test_recycle(app, tmp_path):
    a = tiny_mp4(tmp_path / "a.mp4", 5)
    out = app.call("folder.recycle", {"paths": [a, str(tmp_path)]})
    assert out["done"] == [a] and len(out["failed"]) == 1
    assert not os.path.exists(a) and tmp_path.is_dir()


# --------------------------------------------------- with real, made-up videos
def make(path, *args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args), str(path)], check=True)
    return str(path)


@pytest.fixture(scope="module")
def videos(tmp_path_factory):
    """a.* are one video in several forms; b is another of the same length."""
    d = tmp_path_factory.mktemp("videos")
    x264 = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    for name, src, sound in (("a", "mandelbrot=s=480x270:r=25", "aevalsrc=0.4*sin(500*t)*abs(sin(4*t*t))"),
                             ("b", "testsrc2=s=480x270:r=25", "sine=300")):
        make(d / f"{name}.mp4", "-f", "lavfi", "-i", src, "-f", "lavfi", "-i", sound,
             "-t", 12, *x264, "-c:a", "aac")
    make(d / "a small.webm", "-i", d / "a.mp4", "-vf", "scale=240:-2", "-c:v", "libvpx",
         "-b:v", "200k", "-deadline", "realtime", "-c:a", "libopus")
    make(d / "a copy.mkv", "-i", d / "a.mp4", "-c", "copy")
    # one still picture, two different songs
    for name, tone in (("still 1", "3*t*t"), ("still 2", "5*t+cos(3*t)")):
        make(d / f"{name}.mp4", "-f", "lavfi", "-i", "smptebars=s=320x180:r=5",
             "-f", "lavfi", "-i", f"aevalsrc=0.4*sin(900*t)*abs(sin({tone}))",
             "-t", 15, *x264, "-c:a", "aac")
    return d


@ffmpeg
def test_finds_the_same_video_in_other_forms(app, videos):
    out = finish(app.call("folder.scan", {"folders": [str(videos)]}))
    assert out["note"] is None and out["broken"] == []
    group, = out["groups"]
    assert group["kind"] == "same_video"
    assert {f["name"] for f in group["files"]} == {"a.mp4", "a copy.mkv", "a small.webm"}
    assert not group["keep"].endswith("a small.webm")


@ffmpeg
def test_lengths_agree_with_ffprobe(videos):
    for f in scan_folder(videos):
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", f.path], capture_output=True, text=True).stdout
        assert abs(f.duration - float(out)) < 0.05
        assert f.has_audio and f.has_video and f.width


@ffmpeg
def test_thumbnail(app, videos):
    url = f"{app.server.url}thumb/?path={quote(str(videos / 'a.mp4'))}"
    assert urllib.request.urlopen(url).read(3) == b"\xff\xd8\xff"
    start = time.time()
    urllib.request.urlopen(url).read()
    assert time.time() - start < 0.1            # from memory
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(f"{app.server.url}thumb/?path={quote(str(videos / 'gone.mp4'))}")


@ffmpeg
@pytest.mark.parametrize("action,paths,options,seconds", [
    ("trim", ["a.mp4"], {"start": 2.5, "end": 6}, 3.5),
    ("trim", ["a.mp4"], {"start": 2.5, "end": 6, "exact": False}, None),
    ("join", ["a.mp4", "a.mp4"], {}, 24),
    ("join", ["a.mp4", "still 1.mp4", "a small.webm"], {}, 39),
    ("convert", ["a small.webm"], {"format": "mp4"}, 12),
    ("convert", ["a.mp4"], {"format": "mkv"}, 12),
    ("shrink", ["a.mp4"], {"height": 144}, 12),
    ("extract_audio", ["a.mp4"], {"format": "mp3"}, 12),
    ("extract_audio", ["a.mp4"], {"format": "m4a"}, 12),
])
def test_edits(app, videos, tmp_path, action, paths, options, seconds):
    src = [shutil.copy(videos / p, tmp_path / f"it's {i} {p}") for i, p in enumerate(paths)]
    before = {str(p): open(p, "rb").read() for p in src}
    out = finish(app.call("folder.edit", {"action": action, "paths": list(map(str, src)),
                                          "options": options}))
    new, = out["paths"]
    assert new not in before
    assert all(open(p, "rb").read() == data for p, data in before.items())
    assert len(os.listdir(tmp_path)) == len(src) + 1        # nothing left behind
    info = read_info(new)
    assert info.problem is None and info.has_audio
    if seconds:
        assert abs(info.duration - seconds) < 0.25
    # and it really plays from start to end
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", new, "-f", "null", "-"], capture_output=True)
    assert r.returncode == 0 and r.stderr == b""


@ffmpeg
def test_cancelled_edit_leaves_nothing(app, tmp_path):
    src = make(tmp_path / "long.mp4", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30", "-t", 60,
               "-c:v", "libx264", "-preset", "ultrafast")
    job = app.call("folder.edit", {"action": "convert", "paths": [src], "options": {"format": "webm"}})
    time.sleep(1)
    job.cancel()
    assert job.wait(20) and job.state == "cancelled"
    assert names(tmp_path) == ["long.mp4"]
