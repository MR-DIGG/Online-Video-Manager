# Online Video Manager

A desktop video manager for Windows, in the warm "Deck" look.

- **Download** – paste links, queue them, and download with yt-dlp (parallel jobs, format presets, playlists, thumbnails).
- **Browse** – the working folder's contents, open files, go up/down folders.
- **Find duplicates** – by video id, identical bytes, or matching frames; send the smaller copy to the Recycle Bin.
- **Relabel** – batch rename a folder with a numbered template.
- **Multiplay** – play a whole folder as a video wall (collage of short clips, or full videos in columns).

## Getting the app

Every change to `main` is built automatically on GitHub. The ready-to-run
`OnlineVideoManager.exe` is on the **Latest build** release (and in each run's artifacts).
Nothing needs installing. yt-dlp is downloaded on first use with **⟳ UPDATE YT-DLP**;
ffmpeg on PATH is recommended for merging formats and duplicate detection.

Settings and the scan cache live in `%LOCALAPPDATA%\OnlineVideoManager`.

## Running from source

```
pip install -r requirements.txt
cd src
python -m ovm                       # main window
python -m ovm --multiplay D:\Videos # just the video wall
```

## Layout

| Path | What |
| --- | --- |
| `src/ovm/app.py` | main window (Deck) |
| `src/ovm/downloader.py` | yt-dlp presets, progress parsing, install/update |
| `src/ovm/dupes.py` | duplicate detection, Recycle Bin, scan cache |
| `src/ovm/player/` | Multiplay: local media server, window, web page |
| `assets/` | icon |
| `legacy/` | the original Deck and Multiplay sources |
| `.github/workflows/build.yml` | builds and smoke-tests the exe |
