"""Folder tools part: browsing, duplicates, renaming and editing.
See docs/parts.md for the functions."""

import os


def register(app):
    from ..core import UserError
    from . import browse, change, edit, match

    finder, thumbs, renamer = match.Finder(), browse.Thumbs(), change.Renamer()
    app.on_close(thumbs.close)

    def changed(paths):
        for folder in sorted({os.path.dirname(os.path.abspath(p)) for p in paths}):
            app.emit("folder.changed", folder)

    def as_file(info):
        return browse.as_file(info, app.server.media_url)

    def thumb(_rest, query):
        try:
            at = float(query["at"]) if "at" in query else None
        except ValueError:
            at = None
        return "image/jpeg", thumbs.get(query.get("path", ""), at)

    app.server.route("thumb", thumb)

    @app.api("folder.list")
    def list_(path, recursive=False):
        return browse.listing(path, recursive, app.server.media_url)

    @app.api("folder.details")
    def details(paths):
        return app.jobs.start("folder.details", "Reading files", lambda job: browse.details(
            job, paths, lambda lot: app.emit("folder.details", lot)))

    @app.api("folder.scan")
    def scan(folders, recursive=True):
        def work(job):
            found = finder.scan(folders, recursive, job)
            groups = [{"id": f"g{n}", "kind": g["kind"], "why": g["why"],
                       "files": [as_file(f) for f in g["files"]], "keep": g["keep"].path}
                      for n, g in enumerate(found["groups"], 1)]
            why = {"unfinished": "The end of the file is missing.",
                   "broken": "It can't be read as a video or sound file."}
            broken = [{"path": f.path, "why": why[f.problem]} for f in found["broken"]]
            broken += [{"path": p, "why": "A download that never finished."}
                       for p in browse.leftovers(folders, recursive)]
            return {"groups": groups, "broken": broken, "note": found["note"]}
        for f in folders:
            if not os.path.isdir(f):
                raise UserError("That folder doesn't exist.", "no_folder", str(f))
        return app.jobs.start("folder.scan", "Looking for duplicates", work)

    @app.api("folder.not_duplicates")
    def not_duplicates(paths):
        finder.not_duplicates(paths)

    @app.api("folder.recycle")
    def recycle(paths):
        out = change.recycle(paths)
        changed(out["done"])
        return out

    @app.api("folder.rename_preview")
    def rename_preview(paths, template, start=1, pad=0, order="name"):
        return change.preview(paths, template, start, pad, order)

    @app.api("folder.rename")
    def rename(items):
        out = renamer.rename(items)
        if out["done"]:
            changed(i["path"] for i in items)
        return out

    @app.api("folder.undo_rename")
    def undo_rename():
        out = renamer.undo()
        for folder in out.pop("folders"):
            app.emit("folder.changed", folder)
        return out

    @app.api("folder.can_undo")
    def can_undo():
        return renamer.can_undo

    @app.api("folder.move")
    def move(paths, to):
        def work(job):
            try:
                return change.move(job, paths, to)
            finally:
                changed([*paths, os.path.join(to, "x")])
        return app.jobs.start("folder.move", "Moving files", work)

    @app.api("folder.edit")
    def edit_(action, paths, options=None):
        def work(job):
            out = edit.edit(job, action, paths, options or {})
            changed(out["paths"])
            return out
        return app.jobs.start("folder.edit", "Making a new file", work)
