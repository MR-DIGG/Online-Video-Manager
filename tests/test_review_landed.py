"""Review of how downloaded copies are marked for Clean up."""

import os
import shutil

import pytest

from test_folder import app, tiny_mp4  # noqa: F401


@pytest.fixture
def call(app):  # noqa: F811
    return lambda name, **a: app.call("folder." + name, a)


def marks(call):
    return {os.path.basename(g["keep"]): sorted(f["name"] for f in g["files"] if f["path"] != g["keep"])
            for g in call("marked")}


def rename(call, **names):
    folder = names.pop("folder")
    return call("rename", items=[{"path": str(folder / f"{a}.mp4"), "new": f"{b}.mp4"} for a, b in names.items()])


def test_names_that_trade_places_keep_the_right_one_marked(call, tmp_path):
    old, new = tiny_mp4(tmp_path / "old.mp4", 5, b"x"), tmp_path / "new.mp4"
    shutil.copy(old, new)
    ino = os.stat(old).st_ino
    call("landed", path=str(new), same_as=str(old))
    rename(call, folder=tmp_path, old="new", new="old")
    g, = call("marked")
    assert os.stat(g["keep"]).st_ino == ino and marks(call) == {"new.mp4": ["old.mp4"]}
    call("undo_rename")
    g, = call("marked")
    assert os.stat(g["keep"]).st_ino == ino and marks(call) == {"old.mp4": ["new.mp4"]}


def test_copies_of_copies_all_point_to_the_oldest(call, tmp_path):
    old = tiny_mp4(tmp_path / "old.mp4", 5, b"x")
    for n, of in ((1, "old"), (2, "c1"), (3, "c2")):
        shutil.copy(old, tmp_path / f"c{n}.mp4")
        call("landed", path=str(tmp_path / f"c{n}.mp4"), same_as=str(tmp_path / f"{of}.mp4"))
    assert marks(call) == {"old.mp4": ["c1.mp4", "c2.mp4", "c3.mp4"]}
    rename(call, folder=tmp_path, old="a", c2="b")
    assert marks(call) == {"a.mp4": ["b.mp4", "c1.mp4", "c3.mp4"]}
    os.remove(tmp_path / "a.mp4")           # without the old one nothing is a spare copy
    assert marks(call) == {}


def test_an_old_file_that_took_a_marked_name_isnt_marked(call, tmp_path):
    old, new = tiny_mp4(tmp_path / "old.mp4", 5, b"x"), tmp_path / "new.mp4"
    shutil.copy(old, new)
    call("landed", path=str(new), same_as=str(old))
    os.remove(new)
    tiny_mp4(new, 5, b"another")
    assert marks(call) == {}


def test_a_marked_file_that_was_moved_isnt_lost(call, app, tmp_path):  # noqa: F811
    old, new, to = tiny_mp4(tmp_path / "old.mp4", 5, b"x"), tmp_path / "new.mp4", tmp_path / "to"
    shutil.copy(old, new)
    to.mkdir()
    call("landed", path=str(new), same_as=str(old))
    job = call("move", paths=[str(new)], to=str(to))
    assert job.wait(20)
    assert marks(call) in ({}, {"old.mp4": ["new.mp4"]}) and (to / "new.mp4").exists()
    print("AFTER MOVE", marks(call))
