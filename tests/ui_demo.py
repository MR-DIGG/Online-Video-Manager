"""The interface with made-up downloads and files, for looking at screens and
testing them in a browser without the internet or real videos:

    python tests/ui_demo.py
"""

import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ovm.core import App, UserError  # noqa: E402
from ovm.ui import shell  # noqa: E402
from ovm.util import Settings  # noqa: E402

NAMES = ["Coastal drive at dawn", "Mountain pass, full route", "Harbor timelapse",
         "City lights walk", "Desert road at noon", "Night train window",
         "Rain on the old bridge", "Forest trail <b>4K</b>"]


def demo_downloads(app):
    items, lock, state = [], threading.Lock(), {"checking": False, "downloading": False, "n": 0}

    def entries(n):
        return [{"id": f"id{i}", "site": "demo", "url": f"https://example.com/v/{i}",
                 "title": f"{NAMES[i % 8]} {i // 8 + 1}", "duration": 61 + 37 * i, "uploader": "Road films",
                 "thumb": None, "live": False, "path": f"/v/Trip #{i}.mp4" if i >= 12 else None,
                 "state": "new" if i < 12 else "check" if n > 200 and i > 40 else "probably" if i < 15 else "have"} for i in range(n)]

    @app.api("downloads.look")
    def look(url, folder, sign_in=None):
        def work(job):
            job.progress(None, "Reading the list")
            time.sleep(0.3)
            if "bad" in url and not sign_in:
                e = UserError("The site needs you to sign in for this video.", "sign_in", "HTTP Error 403")
                e.to_dict = lambda: {"code": e.code, "message": e.message, "detail": e.detail, "action": "sign_in"}
                raise e
            e = entries(400) if "big" in url else entries(155) if "list" in url else entries(1)
            return {"kind": "playlist" if len(e) > 1 else "video", "title": "Road Trip Mix",
                    "url": url, "entries": e, "counts": {}, "big": len(e) >= 200}
        return app.jobs.start("downloads.look", "Reading", work)

    @app.api("downloads.search")
    def search(query, limit=20, folder=None):
        return app.jobs.start("s", "Searching", lambda job: {
            "kind": "search", "title": f"Results for “{query}”", "url": None, "entries": entries(20)})

    app.api("downloads.presets")(lambda: [{"id": "best", "label": "Best quality (mp4)", "kind": "video"}, {"id": "720", "label": "Up to 720p", "kind": "video"},
                                         {"id": "mp3", "label": "Sound only (mp3)", "kind": "audio"}])
    app.api("downloads.formats")(lambda url, sign_in=None: app.jobs.start("f", "Qualities", lambda job: {
        "formats": [{"id": str(h), "label": f"{h}p", "height": h, "ext": "mp4", "size": h * 400000} for h in (2160, 1440, 1080, 720, 480)],
        "subtitles": [{"lang": "en", "name": "English"}, {"lang": "es", "name": "Spanish"}]}))
    app.api("downloads.tools")(lambda: [{"id": "ytdlp", "name": "yt-dlp", "version": "2026.12.12", "why": "Downloads videos"},
                                        {"id": "deno", "name": "Deno", "version": None, "why": "Needed for YouTube"}])
    app.api("downloads.update_tools")(lambda: app.jobs.start("t", "Tools", lambda job: time.sleep(0.5)))
    back = {}       # what an item was before it was to be downloaded
    snap = app.api("downloads.queue")(lambda: {
        "items": [dict(i) for i in items], "checking": state["checking"], "downloading": state["downloading"],
        "notice": state.get("notice"), "check": state.get("check")})

    def send():
        app.emit("downloads.queue", snap())

    @app.api("downloads.add")
    def add(entries, options):
        new = []
        with lock:
            for e in entries:
                e = {"title": e, "url": e} if isinstance(e, str) else e
                state["n"] += 1
                new.append({"id": state["n"], "url": e["url"], "title": e["title"], "thumb": None,
                            "state": "new" if len(entries) == 1 and e.get("state") != "check" else "unchecked",
                            "percent": None, "speed": None, "eta": None, "size": None, "text": "", "error": None, "path": None})
            items.extend(new)
        send()
        return new

    def checker(todo):
        c = state["check"] = {"running": True, "done": 0, "total": len(todo), "have": 0, "same": 0, "new": 0,
                              "unknown": 0, "failed": 0, "text": None, "note": None,
                              "how": "This site has the same files, so size and content are checked."}
        for n, i in enumerate(todo):
            if not state["checking"]:
                break
            kind = "same" if n % 40 == 7 else "unsure" if n % 40 == 9 else "new" if n % 5 == 0 else "have"
            c["done"] += 1
            c["unknown" if kind == "unsure" else kind] += 1
            i.update(state="done", path="/v/x.mp4", text="Already here") if kind == "have" else i.update(
                state=kind, text={"same": f"Same video as {todo[0]['title']}",
                                  "unsure": "The site refused to give any details about this video."}.get(kind, ""))
            app.emit("downloads.item", dict(i))
            if n % 5 == 0:
                app.emit("downloads.check", dict(c))
            time.sleep(0.01)
        c["running"] = state["checking"] = False
        send()

    def runner():
        while state["downloading"]:
            i = next((i for i in items if i["state"] == "waiting"), None)
            if not i:
                break
            i["state"] = "running"
            fail = i["id"] % 3 == 0
            for p in range(0, 101, 4):
                if not state["downloading"] or i["state"] != "running":
                    break
                i.update(percent=p, speed=8.1e6, eta=(100 - p) // 4)
                app.emit("downloads.item", dict(i))
                if fail and p > 20:
                    i.update(state="failed", error={"code": "sign_in", "message": "This video needs you to sign in.",
                                                    "detail": "ERROR: login required", "action": "sign_in"})
                    break
                time.sleep(0.12)
            else:
                i.update(state="done", percent=100, size=2.1e8, path="/v/x.mp4")
            app.emit("downloads.item", dict(i))
        for i in items:
            if i["state"] in ("waiting", "running"):
                i.update(state=back.get(i["id"], "new"), percent=None)
        state["downloading"] = False
        send()

    def pick(ids, states):
        return [i for i in items if (i["id"] in ids if ids is not None else i["state"] in states)]

    @app.api("downloads.check")
    def check(ids=None):
        todo = pick(ids, ("unchecked", "unsure"))
        if todo and not state["checking"]:
            state["checking"] = True
            threading.Thread(target=checker, args=(todo,), daemon=True).start()
            send()

    @app.api("downloads.download")
    def download(ids=None, unchecked=False):
        for i in pick(ids, ("unchecked", "unsure") if unchecked else ("new",)):
            back[i["id"]] = i["state"] if i["state"] == "new" else "unchecked"
            i.update(state="waiting", text="")
        if not state["downloading"]:
            state["downloading"] = True
            threading.Thread(target=runner, daemon=True).start()
        send()

    app.api("downloads.try_now")(lambda: (state.update(notice=None), send()))
    app.api("downloads.stop_check")(lambda: state.update(checking=False))
    app.api("downloads.stop_download")(lambda: state.update(downloading=False))

    @app.api("downloads.retry")
    def retry(ids, options=None):
        for i in pick(ids, ()):
            i.update(error=None, percent=None)
        download(ids)

    def change(name, fn):
        @app.api("downloads." + name)
        def call(ids):
            fn([i for i in items if i["id"] in ids], ids)
            send()
    change("pause", lambda l, _: [i.update(state="paused") for i in l])
    change("resume", lambda l, ids: download(ids))
    change("remove", lambda l, _: [items.remove(i) for i in l])
    change("reorder", lambda l, ids: items.sort(key=lambda i: ids.index(i["id"])))

    @app.api("downloads.clear_done")
    def clear():
        items[:] = [i for i in items if i["state"] != "done"]
        send()


def demo_folder(app):
    files = [{"path": f"/v/{NAMES[i % 8]} {i}.mp4", "name": f"{NAMES[i % 8]} {i}.mp4", "folder": "/v",
              "size": 1000000 * (i * 37 % 400 + 9), "mtime": 1.79e9 - i * 86400, "kind": "video",
              "duration": 40.0 + i * 13, "width": [1920, 1280, 640][i % 3], "height": [1080, 720, 360][i % 3], "media": None,
              "status": [["landed", "rename"], ["new", "rename"], ["rename"], [], [], []][i % 6] if i < 30 else []}
             for i in range(60)]
    done = {"undo": False}
    demo_files = lambda: files      # noqa: E731

    def thumb(rest, query):
        n = sum(map(ord, query["path"])) % 360
        return "image/svg+xml", (f'<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><defs><linearGradient id="g" x2="1" y2="1">'
                                 f'<stop stop-color="hsl({n},38%,46%)"/><stop offset="1" stop-color="hsl({(n + 60) % 360},35%,18%)"/></linearGradient></defs>'
                                 f'<rect width="160" height="90" fill="url(#g)"/></svg>').encode()
    app.server.route("thumb", thumb)
    app.api("folder.details")(lambda paths: app.jobs.start("d", "Reading", lambda job: None))
    app.api("folder.list")(lambda path, recursive=False: {"path": path, "parent": "/", "dirs": [{"name": "Clips", "path": path}], "files": files})

    @app.api("folder.scan")
    def scan(folders, recursive=True, deep=False, since=None):
        def work(job):
            for i in range(10):
                job.progress(i * 10, f"Checking {i * 6} of 60")
                time.sleep(0.05)
            return {"groups": [{"id": "a", "kind": "identical", "why": "Every byte matches", "files": files[0:4:3], "keep": files[0]["path"]},
                               {"id": "b", "kind": "same_video", "why": "Same length and picture", "files": files[4:7], "keep": files[4]["path"]}],
                    "broken": [{"path": "/v/half.mp4", "why": "Unfinished download"}], "note": None, "looked": 60}
        return app.jobs.start("folder.scan", "Looking", work)
    app.api("folder.marked")(lambda: [])
    app.api("folder.not_duplicates")(lambda paths: None)

    app.api("folder.changed_files")(lambda files: [f["path"] for f in files if f["path"] not in [x["path"] for x in demo_files()]])
    app.api("folder.recycle_copies")(lambda groups: app.jobs.start("r", "Recycling", lambda job: recycle([f["path"] for g in groups for f in g["extras"]])))

    @app.api("folder.recycle")
    def recycle(paths):
        files[:] = [f for f in files if f["path"] not in paths]
        return {"done": paths, "failed": []}

    @app.api("folder.rename_preview")
    def preview(paths, template, start, pad, order):
        if "[number]" not in template and len(paths) > 1:
            raise UserError("Add [number] so each file gets its own name.", "no_number")
        return [{"path": p, "old": os.path.basename(p), "new": template.replace("[number]", str(start + i).zfill(pad)) + ".mp4", "problem": None}
                for i, p in enumerate(paths)]

    @app.api("folder.rename")
    def rename(items):
        done["undo"] = True
        return {"done": items, "failed": []}
    app.api("folder.undo_rename")(lambda: done.update(undo=False) or {"done": [1], "failed": []})
    app.api("folder.can_undo")(lambda: done["undo"])
    app.api("folder.edit")(lambda action, paths, options: app.jobs.start("e", action, lambda job: time.sleep(0.3) or {"paths": ["/v/new.mp4"], "failed": []}))


def build(folder):
    settings = Settings(os.devnull)
    settings.save = lambda: None
    settings.set("workdir", folder)
    app = App(settings)
    demo_downloads(app)
    demo_folder(app)
    from ovm.player import part
    part.register(app)
    shell.register(app)
    return app.start()


if __name__ == "__main__":
    print(build(os.path.expanduser("~")).server.url, flush=True)
    threading.Event().wait()
