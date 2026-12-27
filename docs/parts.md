# How version 2.0 fits together

One Python app with a local web server (`ovm.core`). The interface is web pages
in pywebview windows. Each part registers functions; pages call them.

**Integration branch: `claude/project-thread-tqh9xc`.** Branch from it and open
pull requests into it, never into `main` (a push there publishes a release).

## Who owns what

| Part | Files | Page |
| --- | --- | --- |
| Interface | `core/`, `ui/`, `__main__.py`, `util.py`, `theme.py`, `.github/`, `requirements*.txt`, `docs/`, `README.md`, `tests/test_shell.py` | `ui/web/`: main window, with the Download, Folder and Clean up screens |
| Multiplay | `player/`, `tests/test_multiplay*.py` | `player/web/`: its whole page, shown in the main window and in windows of its own |
| Downloads | `downloads/`, `tests/test_downloads*.py` | none, the Interface builds the screen |
| Folder tools | `folder/`, `tests/test_folder*.py` | none, the Interface builds the screens |

Stay in your own files. Need something in `core/`? Ask the Interface thread.
Need a new Python package? Ask first; the exe has to bundle it.

## Rules from Ian

- **No new saved data.** No history, library, favorites, logs or caches on disk.
  Keep state in memory. Settings go through `app.set_settings`, which accepts
  only the names in `core/app.py`.
- **Efficient.** Cheapest check first; no heavy video analysis.
- Duplicates are decided on **every byte**, not samples.
- Never delete a user's file: Recycle Bin only. Edits make new files.
- Same colors: `theme.css`. No scrub bar on every Multiplay tile.
- Messages people see are short, plain sentences.

## Python side

`register(app)` in `downloads/__init__.py`, `folder/__init__.py` and
`player/part.py` is called once at start.

```python
from ovm.core import UserError

def register(app):
    @app.api("folder.scan_duplicates")          # <part>.<name>, keyword arguments
    def scan(folders, recursive=True):
        def work(job):                          # runs on its own thread
            for i, f in enumerate(files):
                job.progress(100 * i / len(files), f"Checking {i} of {len(files)}")
            return {"groups": groups}           # plain JSON data
        return app.jobs.start("folder.scan", "Looking for duplicates", work)
```

- **Quick calls** return JSON data. Anything over ~0.3 s returns a job.
- **Progress:** `job.progress(percent or None, text)`. It also stops the job if
  it was cancelled. `job.check()` does only the second. Call at most ~10 times a second.
- **Cancel:** `job.on_cancel(fn)` to kill a subprocess. Clean up part files.
- **Errors:** `raise UserError("Plain sentence.", "code", "technical detail")`.
  Any other exception is shown as "Something went wrong in the app."
- **Events:** `app.emit("downloads.item", data)` reaches every open page.
- **Quit:** `app.on_close(fn)`. `app.on_busy(fn)`: return True while quitting
  would lose work that isn't a job, such as a running download.
- **Files to a page:** `app.server.media_url(path)` (video, with seeking) or
  `app.server.route("thumb", fn)`. Both give addresses relative to `OVM.base`.
- **Helpers:** `core.media`: `duration(path)` (reads the header, falls back to
  ffprobe), `header_duration`, `probe`, `kind_of`, `find_tool`, `tools_dir`.
- API functions run on several threads at once: lock shared state.

## Page side

Load `../ui/theme.css` and `../ui/ovm.js`.

```js
const list = await OVM.call('folder.list', { path });       // throws OvmError {message, code, detail}
const t = OVM.job('folder.scan_duplicates', { folders }, j => bar(j.percent, j.text));
const result = await t.done;                                // t.cancel(); code 'cancelled'
OVM.on('downloads.item', item => draw(item));               // returns an "off" function
video.src = OVM.url(file.media);
```

`OVM.on('connected', fn)` fires on connect and reconnect: refetch your state then.

## Functions

Paths are absolute. Times are seconds, sizes bytes, speeds bytes per second.
Unknown values are `null`. Adding fields is fine; changing or removing one means
telling the Interface thread. "→ job" means the value is the job's result.

### shell (ready)

`info()`, `set(values)`, `pick_folder(start?)` → path or null,
`pick_files(start?, types?)` → paths, `open_path(path)`, `reveal(path)`,
`screens()` → `[{index,width,height}]`, `open_window(page, title?, screen?, fullscreen?)` → win,
`close_window(win)`, `fullscreen(win?, on?)`. Event `shell.workdir` (path).
A window's own id is `?win=` in its address. Without windows (tests) the ones
that need one fail with code `no_window`.

### downloads

```
Entry  {id, site, url, title, duration, uploader, thumb, live, state: "new"|"have"|"probably"|"check", path}
Item   {id, url, title, thumb, state (see below),
        percent, speed, eta, size, text, error: {code,message,detail,action}|null, path,
        group, group_title, can_finish, method}
Options {folder, preset, format_id, start, end, subtitles: [lang], split_chapters, skip_sponsors,
         live_from_start, sign_in: null|"firefox"|<cookies file>, own_folder, limit_rate, embed_thumb}
```

- `look(url, folder)` → job `{kind: "video"|"playlist"|"channel"|"live", title, url, entries, counts: {new,have,probably,check}, gone, big, incomplete}`.
  `incomplete` is a sentence or null: the site broke the list off partway.
  `new`: not in the folder. In the queue several of them are still `unchecked`, because one can be a repost
  of another. `check`: names settle nothing, only checking the video itself does
- `search(query, limit=20, folder)` → job, same shape, kind `"search"`
- `formats(url)` → job `{formats: [{id,label,height,ext,size}], subtitles: [{lang,name}]}`
- `add(entries, options)` → Items. `entries` are Entry objects or plain links. Starts nothing.
- Checking and downloading are two things, each started and stopped by itself. Neither starts the other:
  - `check(ids=None)`: compares videos with the folder and with the rest of the queue, and downloads nothing.
    Without ids it takes what is `unchecked` or `unsure`. `stop_check()` keeps what was found so far
  - `download(ids=None, unchecked=False)`: downloads right away. With ids exactly those, whatever their state.
    Without ids what is `new`, or with `unchecked` what is `unchecked` or `unsure`. During a check, what turns
    out to be new follows. `stop_download()` puts what was waiting back to `new` or `unchecked`
- `try_now()`: ends the break a site asked for, for whatever is going on already
- Item states: `unchecked`, `new` (checked, not here), `waiting` (about to download), `running`, `paused`,
  `same` (same video as another one in the queue), `unsure` (couldn't be checked), `done`, `failed`
- `queue()` → `{items, checking, downloading, notice, check}`: `notice` is a sentence or null. `check` stays after
  it ended: `{running, done, total, have, same, new, unknown, failed, how, text, note}`. `notice` and `note` only
  inform; nothing stops because of them
- `pause(ids)`, `resume(ids)`, `retry(ids, options?)` (both go on by themselves), `remove(ids)`, `reorder(ids)`,
  `clear_done()`, `finish(ids)` (stop a live recording and keep it)
- `presets()` → `[{id,label,kind}]`, kind is video or audio
- `tools()` → `[{id,name,version,why}]`; `update_tools()` → job, result
  `{tools, problems: [{id,message,detail}]}`
- Events: `downloads.item` (Item), `downloads.queue` (same as `queue()`), `downloads.check` (its `check`)
- `error.action`: `"sign_in"`, `"update_tools"`, `"open_page"`, `"retry"` or null
- The queue never recycles or deletes a finished file. An exact copy that slipped through stays, with
  the text "Exact copy of …". Texts that start with "Already" or "Same" mean nothing was downloaded
- A playlist link given to `add` becomes a finished Item with `counts` and
  `probably` (Entries to offer); its new videos follow with `group` = its id
- `catch(url)` → job, result the queued Item: play a page in a window and catch
  its video

### folder

```
File {path, name, folder, size, mtime, kind: "video"|"audio"|"other", duration, width, height, media, status, key}
```

`status` is a list: `"landed"` (arrived since the app opened), `"new"` (last 24
hours), `"rename"` (doesn't fit the saved naming pattern), `"unfinished"`. Empty
or only `new` means sorted in. It is worked out each time and never saved.

- `list(path, recursive=False)` → `{path, parent, dirs: [{name,path}], files: [File], counts, pattern: {template,next,pad} or null}`. Must be quick: leave `width`/`height` null if they'd cost time.
- `details(paths)` → job; sends event `folder.details` `[{path,duration,width,height,codec}]` as it goes
- Pictures at `thumb/?path=<path>` (jpeg, held in memory)
- `scan(folders, recursive, deep=False, since=None)` (exact copies; `deep` also finds the same video in another quality, and broken files) → job `{groups: [{id, kind: "identical"|"same_video"|"maybe", why, files: [File], keep: path}], broken: [{path, why}], note: text or null, looked: n}`.
  `since` looks only for copies of what came in lately: `"landed"` or a number of hours. The files of a group also have `landed`
- `landed(path, same_as=None)`: Downloads calls it for each file it saved. `same_as` is an older file with the same bytes;
  the new one stays in the folder and is marked for Clean up. Kept in memory only. Event `folder.marked`
- `marked()` → groups of those marked downloads, as in `scan`. Recycling only ever happens from Clean up
- `not_duplicates(paths)` (this session only), `recycle(paths)` → `{done, failed: [{path,message}]}`
- `recycle_copies([{kind, keep, extras}])` (each `{path,size,mtime,key}`) → job, same result; refuses what changed since the scan.
  `changed_files(files)` → paths that are gone or different
- `rename_preview(paths, template, start, pad, order)` → `[{path, old, new, problem}]`;
  `rename(items)` → `{done, failed}`; `undo_rename()`; `can_undo()`
- `move(paths, to)` → job `{done, failed}`
- `edit(action, paths, options)` → job `{paths, failed}`. Actions: `trim` `{start,end,exact}`, `join`, `convert` `{format}`, `shrink` `{height}`, `extract_audio` `{format}`
- Event `folder.changed` (folder path) after anything on disk changed

Rename templates use `[number]`, `[name]`, `[date]`, `[length]` and `[resolution]`
(`[increment]` from 1.1 still means `[number]`). `order` is `"name"` or `"date"`.

For repeat playlists, Downloads decides new / have / probably in
`downloads/have.py`. It reads the local files with `folder/files.py`:

```python
def scan_folder(folder, recursive=True, progress=None, cancelled=None):
    """Objects with path, name, ext, size, mtime, duration, width, height,
    has_video, has_audio and problem ("unfinished", "broken" or None)."""
```

### multiplay

Its functions and page are its own. The main window shows
`multiplay/index.html?embed=1` in a frame that fills the space right of the
menu, so in `embed` mode the page brings its own controls but no app title.
Sent to the frame with `postMessage`: `{type: "play", folders: [..], paths: [..], mode?: "compare"}`
when someone picks videos in the Folder or Clean up screen, and `{type: "visible", on: bool}`:
stop playing when hidden. The frame sends `{type: "fullscreen", on: bool}` to get
the whole window, and is sent the same with `on: false` when that ends.

## Try it

```
cd src && python -m ovm --serve <folder>     # prints an address; open it in any browser
python -m pytest -q tests
```
