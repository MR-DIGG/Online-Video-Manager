# Online Video Manager

A video manager for Windows, in one program.

- **Download**: paste links, search, or give it a whole playlist or channel. It
  looks at your folder first and gets only what you don't have, also when you
  renamed the files. When a site refuses, it tries other ways and says why if
  none of them work.
- **Folder**: your files with pictures. Rename many at once (with undo), trim,
  join, convert, shrink, take the sound, move, recycle.
- **Clean up**: finds copies. Files of the same size are compared on every byte;
  others by exact length and then a quick look at the picture. You choose what
  goes to the Recycle Bin.
- **Multiplay**: many videos at once, in ten layouts, over one or more screens.

It saves its settings and nothing else: no history, lists or logs.

## Getting the app

Every change to `main` is built automatically on GitHub. The ready-to-run
`OnlineVideoManager.exe` is on the **Latest build** release. Nothing needs
installing: the app fetches the programs it needs (yt-dlp, ffmpeg, deno,
gallery-dl) the first time, into `%LOCALAPPDATA%\OnlineVideoManager`, where
its settings are too.

## Running from source

```
pip install -r requirements.txt
cd src
python -m ovm                         # the app
python -m ovm --multiplay D:\Videos   # only the video wall
python -m ovm --serve D:\Videos       # no window: open the printed address in a browser
python -m pytest -q ../tests
```

## Layout

| Path | What |
| --- | --- |
| `src/ovm/core/` | local server, jobs, settings, media helpers |
| `src/ovm/ui/` | windows, and the pages of the main window |
| `src/ovm/downloads/` | links, playlists, queue, helper programs |
| `src/ovm/folder/` | file list, thumbnails, copies, renaming, editing |
| `src/ovm/player/` | Multiplay |
| `docs/parts.md` | how the parts connect |
| `legacy/` | the original Deck and Multiplay sources |
| `.github/workflows/build.yml` | tests, builds and checks the exe |
