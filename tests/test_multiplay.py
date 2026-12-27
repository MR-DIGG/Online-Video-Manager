import json
import os
import shutil
import subprocess
import sys
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.player.part import find_videos  # noqa: E402
from ovm.ui.shell import build_app  # noqa: E402
from ovm.util import Settings  # noqa: E402

WEB = os.path.join(os.path.dirname(__file__), "..", "src", "ovm", "player", "web")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="no ffmpeg")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="no node")


@pytest.fixture
def app(tmp_path):
    a = build_app(Settings(str(tmp_path / "settings.json"))).start()
    yield a
    a.close()


def call(app, name, **args):
    r = urllib.request.Request(app.server.url + "api/multiplay." + name, json.dumps(args).encode())
    return json.load(urllib.request.urlopen(r, timeout=10))


def finish(app, reply):
    job = app.jobs.get(reply["result"]["job"])
    assert job.wait(60)
    return job


def touch(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def make_video(path, *codec, seconds=2):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=160x90:r=10",
                    "-t", str(seconds), *codec, str(path)], check=True)
    return str(path)


def node(script):
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, cwd=WEB)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_find_videos_lists_each_file_once(tmp_path):
    a = touch(tmp_path / "one" / "a.mp4")
    b = touch(tmp_path / "one" / "sub" / "b.mkv")
    touch(tmp_path / "one" / "notes.txt")
    c = touch(tmp_path / "two" / "c.webm")
    one, two = str(tmp_path / "one"), str(tmp_path / "two")
    assert find_videos([one], []) == [(a, "a.mp4"), (b, "sub/b.mkv")]
    assert find_videos([one, two], [a, c]) == [
        (a, "one/a.mp4"), (b, "one/sub/b.mkv"), (c, "two/c.webm")]
    assert find_videos([], [c]) == [(c, "two/c.webm")]


def test_open_serves_the_page_and_the_videos(app, tmp_path):
    touch(tmp_path / "v" / "a b.mp4", b"0123456789")
    got = call(app, "open", folders=[str(tmp_path / "v")])["result"]
    assert [f["name"] for f in got["files"]] == ["a b.mp4"]
    assert urllib.request.urlopen(app.server.url + got["files"][0]["url"]).read() == b"0123456789"
    page = urllib.request.urlopen(app.server.url + "multiplay/index.html").read().decode()
    for name in ("wall.js", "panel.js", "echo.js", "saver.js", "setups.js", "layout.js", "beat.js", "wall.css"):
        assert name in page
        assert urllib.request.urlopen(app.server.url + "multiplay/" + name).status == 200
    assert call(app, "open", folders=[str(tmp_path / "gone")])["error"]["code"] == "no_folder"


@needs_ffmpeg
def test_lengths_arrive_as_events(app, tmp_path):
    good, odd = make_video(tmp_path / "a.mp4"), make_video(tmp_path / "b.avi")
    bad = touch(tmp_path / "c.mp4", b"nonsense" * 100)
    events = app.subscribe()
    finish(app, call(app, "lengths", paths=[good, odd, bad], tag=7))
    seen = {}
    while not events.empty():
        kind, data = events.get()
        if kind == "multiplay.lengths":
            assert data["tag"] == 7
            seen.update(data["lengths"])
    assert seen[good] == pytest.approx(2, abs=0.2) and seen[odd] == pytest.approx(2, abs=0.2)
    assert seen[bad] is None


@needs_ffmpeg
def test_playable_copy_leaves_the_original_alone(app, tmp_path):
    src = make_video(tmp_path / "old.avi", "-c:v", "mpeg2video")
    before = open(src, "rb").read()
    job = finish(app, call(app, "convert", path=src))
    assert job.state == "done" and os.path.basename(job.result["path"]) == "old (playable).mp4"
    assert open(src, "rb").read() == before
    # a second copy never replaces the first
    assert finish(app, call(app, "convert", path=src)).result["path"].endswith("old (playable) 2.mp4")

    broken = touch(tmp_path / "broken.mp4", b"nonsense" * 100)
    job = finish(app, call(app, "convert", path=broken))
    assert job.state == "failed" and job.error["code"] == "convert_failed"
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part")]


@needs_node
def test_layouts_fill_the_wall_without_overlap():
    worst = node("""
      const L = require('./layout.js'); let worst = 0;
      const check = boxes => {
        let area = 0;
        boxes.forEach((a, i) => {
          area += a.w * a.h;
          if (a.w < 0.04 || a.h < 0.04) worst = 9;
          boxes.slice(i + 1).forEach(b => {
            const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
            if (w > 1e-6 && h > 1e-6) worst = 9;
          });
        });
        worst = Math.max(worst, Math.abs(area - 1));
      };
      const rnd = L.random(1);
      for (let n = 1; n <= 20; n++) for (let seed = 0; seed < 30; seed++) {
        let b = L.mosaic(n, 16 / 9, seed); check(b);
        for (let k = 0; k < 10; k++) {          // drag random edges about
          b = L.moveEdge(b, Math.floor(rnd() * n), rnd() < .5 ? 'x' : 'y', rnd() < .5, rnd(), 0.05); check(b);
        }
      }
      for (let r = 1; r < 7; r++) for (let c = 1; c < 7; c++) check(L.grid(r, c));
      for (let n = 1; n <= 12; n++) for (const s of ['left', 'middle', 'right']) check(L.spotlight(n, s));
      console.log(JSON.stringify(worst));""")
    assert worst < 1e-6


@needs_node
def test_beats_are_found():
    got = node("""
      const B = require('./beat.js'), sr = 11025, T = 30, p = 60 / 110, x = new Float32Array(sr * T);
      for (let t = 0.25; t < T - 0.3; t += p) for (let i = 0; i < sr * 0.2; i++)
        x[Math.floor(t * sr) + i] += Math.exp(-i / (sr * 0.04)) * Math.sin(2 * Math.PI * 60 * i / sr);
      const r = B.detect(x, sr), off = r.beats.map(b => Math.abs((b - 0.25) / p - Math.round((b - 0.25) / p)) * p);
      console.log(JSON.stringify({ bpm: r.bpm, n: r.beats.length, worst: Math.max(...off.slice(1, -1)), silent: B.detect(new Float32Array(sr * 10), sr).beats.length }));""")
    assert got["bpm"] == pytest.approx(110, abs=1.5)
    assert 50 <= got["n"] <= 57 and got["worst"] < 0.04 and got["silent"] == 0


@needs_node
def test_compare_shows_copies_as_large_as_possible():
    assert node("""
      const { bestGrid } = require('./layout.js');
      console.log(JSON.stringify([bestGrid(2, 1.4, 16 / 9), bestGrid(2, 16 / 9, 9 / 16), bestGrid(4, 16 / 9, 16 / 9)]));""") == [
        {"rows": 2, "cols": 1}, {"rows": 1, "cols": 2}, {"rows": 2, "cols": 2}]


@needs_node
def test_quick_setups_only_use_settings_that_exist():
    got = node("""
      const fs = require('fs'), wall = fs.readFileSync('wall.js', 'utf8');
      const S = eval('(' + wall.match(/const defaults = \\(\\) => \\((\\{[\\s\\S]*?\\n  \\})\\);/)[1] + ')');
      const SETUPS = eval(fs.readFileSync('setups.js', 'utf8') + ';SETUPS'), all = SETUPS.flatMap(g => g[1]);
      console.log(JSON.stringify({ n: all.length, names: new Set(all.map(a => a[0])).size,
        odd: all.flatMap(a => Object.keys(a[2]).filter(k => !(k in S))) }));""")
    assert got == {"n": 14, "names": 14, "odd": []}
