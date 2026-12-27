"""Folder tools part: browsing, duplicates, renaming and editing.
See docs/parts.md for the functions."""

import os


def register(app):
    from ..core import UserError
    from . import browse, change, edit, match, status
    from .files import key_text, read_info

    finder, thumbs, renamer = match.Finder(), browse.Thumbs(), change.Renamer()
    statuses = status.Statuses()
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
        return browse.listing(path, recursive, app.server.media_url, statuses,
                              app.settings.get("rename_template"))

    @app.api("folder.details")
    def details(paths):
        return app.jobs.start("folder.details", "Reading files", lambda job: browse.details(
            job, paths, lambda lot: app.emit("folder.details", lot)))

    def as_group(gid, kind, why, files, keep):
        return {"id": gid, "kind": kind, "why": why, "keep": keep.path,
                "files": [dict(as_file(f), landed=statuses.arrived(f)) for f in files]}

    @app.api("folder.scan")
    def scan(folders, recursive=True, deep=False, since=None):
        """since: only look for copies of what came in lately: "landed" (since
        the app was opened) or a number of hours. None: every file."""
        hours = None if since == "landed" else since

        def work(job):
            found = finder.scan(folders, recursive, job, deep, statuses.arrived,
                                (lambda f: statuses.arrived(f, hours)) if since else None)
            groups = [as_group(f"g{n}", g["kind"], g["why"], g["files"], g["keep"])
                      for n, g in enumerate(found["groups"], 1)]
            why = {"unfinished": "The end of the file is missing.",
                   "broken": "It can't be read as a video or sound file."}
            broken = [{"path": f.path, "why": why[f.problem]} for f in found["broken"]]
            broken += [{"path": p, "why": "A download that never finished."}
                       for p in (browse.leftovers(folders, recursive) if not since else ())]
            return {"groups": groups, "broken": broken, "note": None, "looked": found["looked"]}
        for f in folders:
            if not os.path.isdir(f):
                raise UserError("That folder doesn't exist.", "no_folder", str(f))
        return app.jobs.start("folder.scan", "Looking for duplicates", work)

    @app.api("folder.landed")
    def landed(path, same_as=None):
        """For Downloads: a file was saved. It stays where it is, also if it
        has the same bytes as an older file."""
        statuses.landed([path], same_as)
        if same_as:
            app.emit("folder.marked", None)

    @app.api("folder.marked")
    def marked():
        """Downloaded copies of files that were already there, as groups."""
        groups = []
        for keep, extras in statuses.copies().items():
            try:
                files = [read_info(p, quick=True) for p in (keep, *extras)]
            except OSError:
                continue            # it went this very moment
            groups.append(as_group(f"d{key_text(files[0].key)}", "identical",
                                   "Every byte is the same. Found after downloading.", files, files[0]))
        return groups

    @app.api("folder.not_duplicates")
    def not_duplicates(paths):
        finder.not_duplicates(paths)
        statuses.not_copies(paths)

    @app.api("folder.recycle")
    def recycle(paths):
        out = change.recycle(paths)
        changed(out["done"])
        return out

    @app.api("folder.recycle_copies")
    def recycle_copies(groups):
        def work(job):
            out = change.recycle_copies(job, groups)
            changed(out["done"])
            return out
        return app.jobs.start("folder.recycle", "Recycling extra copies", work)

    @app.api("folder.changed_files")
    def changed_files(files):
        return change.changed_files(files)

    @app.api("folder.rename_preview")
    def rename_preview(paths, template, start=1, pad=0, order="name"):
        return change.preview(paths, template, start, pad, order)

    @app.api("folder.rename")
    def rename(items):
        out = renamer.rename(items)
        statuses.renamed(out.pop("moves"))
        if out["done"]:
            changed(i["path"] for i in items)
        return out

    @app.api("folder.undo_rename")
    def undo_rename():
        out = renamer.undo()
        statuses.renamed(out.pop("moves"))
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
                out = change.move(job, paths, to)
                statuses.landed(out["done"])
                return out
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
