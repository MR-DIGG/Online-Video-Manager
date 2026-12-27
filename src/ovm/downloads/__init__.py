"""Downloads part: links, playlists, the queue and the helper programs.
Owned by the Downloads build; see docs/parts.md."""

from ..core import UserError
from . import catch, tools
from .options import PRESETS, Options
from .queue import Queue
from .sites import Control, Sites, clean_url

BIG = 200       # from this many videos on, show the list before downloading
SEARCH = "ytsearch{}:{}"


def register(app):
    sites = Sites()
    queue = Queue(app, sites)
    app.on_close(queue.close)
    app.on_close(sites.close)
    app.on_busy(queue.busy)
    app.downloads = queue           # for tests

    def listing(job, url, folder, sign_in=None, kind=None):
        control = Control(lambda: job.cancelled)
        job.on_cancel(control.stop)
        o = Options.make({"folder": folder, "sign_in": sign_in}, app.get_settings(), app.workdir)
        _tools(job)
        job.progress(None, "Looking at the link")
        count = [0]

        def each(_info):
            count[0] += 1
            if count[0] % 25 == 0:
                job.progress(None, f"Found {count[0]} so far")
        found = sites.look(url, control, o.sign_in, o.format_args(), each,
                           lambda text: job.progress(None, text))
        job.progress(None, "Checking your folder")
        counts = queue.compare(found, o, control, lambda done, total: job.progress(
            100 * done / total, f"Checking {done} of {total} with the site"))
        return {"kind": kind or found["kind"], "title": found["title"], "url": url,
                "entries": found["entries"], "counts": counts, "gone": found["gone"],
                "incomplete": found["incomplete"],
                "big": len(found["entries"]) >= BIG}

    def _tools(job):
        for name in tools.missing(["yt-dlp"]):
            tools.install(name, lambda done, total: job.progress(
                100 * done / total if total else None, f"Getting {name}"))

    def _link(url):
        url = clean_url(url)
        if not url.lower().startswith(("http://", "https://")):
            raise UserError("That isn't a web link.", "bad_link", url)
        return url

    @app.api("downloads.look")
    def look(url, folder=None, sign_in=None):
        url = _link(url)
        return app.jobs.start("downloads.look", "Looking at a link",
                              lambda job: listing(job, url, folder, sign_in))

    @app.api("downloads.search")
    def search(query, limit=20, folder=None):
        query = " ".join(str(query).split())
        if not query:
            raise UserError("Type something to search for.", "empty")
        url = SEARCH.format(max(1, min(100, int(limit))), query)
        return app.jobs.start("downloads.search", f"Searching for {query}",
                              lambda job: dict(listing(job, url, folder, kind="search"),
                                               title=query))

    @app.api("downloads.formats")
    def formats(url, sign_in=None):
        url = _link(url)

        def work(job):
            control = Control(lambda: job.cancelled)
            job.on_cancel(control.stop)
            _tools(job)
            job.progress(None, "Looking at the video")
            found = sites.look(url, control, sign_in)
            if not found["info"]:
                raise UserError("Quality can only be chosen for a single video.", "not_a_video")
            return choices(found["info"])
        return app.jobs.start("downloads.formats", "Looking at the qualities", work)

    @app.api("downloads.catch")
    def catch_(url):
        url = _link(url)
        if app.windows is None:
            raise UserError("This needs the app's own window.", "no_window")

        def work(job):
            media, title = catch.watch(url, job, catch.open_window)
            return queue.caught(url, media, title)
        return app.jobs.start("downloads.catch", "Watching the page", work)

    app.api("downloads.add")(lambda entries, options=None: queue.add(entries, options))
    app.api("downloads.queue")(queue.snapshot)
    for name in ("check", "stop_check", "download", "stop_download", "try_now", "pause", "resume", "retry", "remove", "reorder",
                 "clear_done", "finish"):
        app.api("downloads." + name)(getattr(queue, name))
    app.api("downloads.presets")(lambda: [{"id": k, "label": v[0], "kind": v[1]}
                                          for k, v in PRESETS.items()])
    app.api("downloads.tools")(tools.status)

    @app.api("downloads.update_tools")
    def update_tools():
        def work(job):
            problems = []
            for i, name in enumerate(tools.GETTERS):
                try:
                    tools.install(name, lambda done, total: job.progress(
                        100 * done / total if total else None,
                        f"Getting {name} ({i + 1} of {len(tools.GETTERS)})"))
                except UserError as exc:
                    problems.append({"id": name, "message": exc.message, "detail": exc.detail})
            return {"tools": tools.status(), "problems": problems}
        return app.jobs.start("downloads.update_tools", "Updating the download tools", work)


def _size(f):
    return f.get("filesize") or f.get("filesize_approx")


def choices(info):
    """The real qualities of a video, one per height, with full file sizes."""
    formats = [f for f in info.get("formats") or [] if f.get("ext") != "mhtml"]
    sounds = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    sound = max(sounds, key=lambda f: (f.get("abr") or f.get("tbr") or 0, _size(f) or 0),
                default=None)
    best = {}
    for f in formats:
        if f.get("vcodec") == "none":
            continue
        # a video that is already joined beats an equal one that isn't
        rank = (f.get("tbr") or 0, _size(f) or 0)
        key = (f.get("height"), round(f.get("fps") or 0) > 30)
        if key not in best or rank > best[key][0]:
            best[key] = (rank, f)
    out = []
    for (height, fast), (_, f) in sorted(best.items(), key=lambda x: (x[0][0] or 0, x[0][1]),
                                         reverse=True):
        add = sound if f.get("acodec") == "none" and sound else None
        sizes = [_size(f)] + ([_size(add)] if add else [])
        label = f"{height}p" if height else f.get("format_note") or f["format_id"]
        out.append({"id": f["format_id"] + (f"+{add['format_id']}" if add else ""),
                    "label": label + (f" {round(f['fps'])} fps" if fast else ""),
                    "height": height, "ext": f.get("ext"),
                    "size": sum(sizes) if all(sizes) else None})
    subs = {lang: (tracks[-1].get("name") if tracks else None) or lang
            for lang, tracks in (info.get("subtitles") or {}).items() if lang != "live_chat"}
    return {"formats": out, "subtitles": [{"lang": k, "name": v} for k, v in sorted(subs.items())]}
