"""Download choices, and the yt-dlp options they turn into."""

import os
import re
from dataclasses import dataclass, field, fields

from ..core import UserError
from ..core.media import AUDIO_EXTS, VIDEO_EXTS

VIDEO, AUDIO = "video", "audio"

# id -> (label, kind, yt-dlp options). Ids are saved in the settings.
PRESETS = {
    "best_mp4": ("Best quality (mp4)", VIDEO, ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]),
    "best_any": ("Best quality (any file type)", VIDEO, ["-f", "bv*+ba/b"]),
    "1080p": ("Up to 1080p", VIDEO, ["-f", "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
                                     "--merge-output-format", "mp4"]),
    "720p": ("Up to 720p", VIDEO, ["-f", "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
                                   "--merge-output-format", "mp4"]),
    "480p": ("Up to 480p", VIDEO, ["-f", "bv*[height<=480]+ba/b[height<=480]/bv*+ba/b",
                                   "--merge-output-format", "mp4"]),
    "mp3": ("Sound only (mp3)", AUDIO, ["-f", "ba/b", "-x", "--audio-format", "mp3"]),
    "m4a": ("Sound only (m4a)", AUDIO, ["-f", "ba[ext=m4a]/ba/b", "-x", "--audio-format", "m4a"]),
    "audio": ("Sound only (original)", AUDIO, ["-f", "ba/b", "-x"]),
}
DEFAULT_PRESET = "best_mp4"
EXACT_CUT_LIMIT = 600       # longer parts are cut at the nearest keyframe


@dataclass
class Options:
    folder: str = ""
    preset: str = DEFAULT_PRESET
    format_id: str = None
    start: float = None
    end: float = None
    subtitles: list = field(default_factory=list)
    split_chapters: bool = False
    skip_sponsors: bool = False
    live_from_start: bool = False
    sign_in: str = None         # None, "firefox" or the path of a cookies file
    own_folder: bool = False
    limit_rate: int = None      # bytes per second
    embed_thumb: bool = False

    @classmethod
    def make(cls, values, settings=None, workdir=""):
        """From what the page sent, filled up from the saved settings."""
        values = {k: v for k, v in (values or {}).items() if v is not None}
        names = {f.name for f in fields(cls)}
        if set(values) - names:
            raise UserError("That download option doesn't exist.", "bad_option",
                            ", ".join(sorted(set(values) - names)))
        for name in ("preset", "embed_thumb", "own_folder", "limit_rate"):
            if settings and name not in values and settings.get(name) is not None:
                values[name] = settings[name]
        if values.get("preset") not in PRESETS:     # missing, or a 1.1 name
            values["preset"] = DEFAULT_PRESET
        o = cls(**values)
        o.folder = os.path.abspath(o.folder or workdir)
        if not os.path.isdir(o.folder):
            raise UserError("That folder doesn't exist.", "no_folder", o.folder)
        for name in ("start", "end"):
            v = getattr(o, name)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
                raise UserError("The start and end must be times.", "bad_time")
        if o.start is not None and o.end is not None and o.end <= o.start:
            raise UserError("The end has to come after the start.", "bad_time")
        if o.limit_rate is not None:
            o.limit_rate = max(0, int(o.limit_rate)) or None
        if o.format_id and not re.fullmatch(r"[\w.+\-/*\[\]<>=:]+", o.format_id):
            raise UserError("That quality doesn't exist.", "bad_option", o.format_id)
        if any(not re.fullmatch(r"[\w.\-*]+", str(x)) for x in o.subtitles):
            raise UserError("That subtitle language doesn't exist.", "bad_option")
        return o

    @property
    def kind(self):
        return PRESETS[self.preset][1]

    @property
    def is_part(self):
        return self.start is not None or self.end is not None

    @property
    def file_types(self):
        """Endings that count as this kind of file. A video is a video, but
        an mp3 doesn't stand in for an m4a."""
        return {"mp3": {".mp3"}, "m4a": {".m4a"}}.get(self.preset) \
            or (VIDEO_EXTS if self.kind == VIDEO else AUDIO_EXTS)

    @property
    def converts_sound(self):
        """The saved file is re-encoded, so its size says nothing."""
        return self.preset == "mp3"

    def format_args(self):
        if self.format_id:
            return ["-f", self.format_id, "--merge-output-format",
                    "mp4/mkv"] if self.kind == VIDEO else ["-f", self.format_id, "-x"]
        return list(PRESETS[self.preset][2])


def clock(seconds):
    s = int(seconds)
    text = f"{s // 60 % 60}m{s % 60:02d}s"
    return f"{s // 3600}h{text}" if s >= 3600 else text


def sign_in_args(sign_in):
    if not sign_in:
        return []
    if sign_in == "firefox":
        return ["--cookies-from-browser", "firefox"]
    if os.path.isfile(sign_in):
        return ["--cookies", sign_in]
    raise UserError("The sign-in file doesn't exist.", "no_sign_in_file", str(sign_in))


def safe_name(text, fallback="Other"):
    """A folder name that Windows accepts."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text or "").strip(" .")[:100].strip(" .")
    if not text or re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", text):
        return fallback
    return text


def name_template(o, again=0, name=None):
    """yt-dlp's name for the file. Parts and repeats get names of their own,
    so they never collide with the full video."""
    name = name.replace("%", "%%") if name else "%(title).180B [%(id)s]"
    if o.is_part:
        end = clock(o.end) if o.end is not None else "end"
        name += f" ({clock(o.start or 0)}-{end})"
    if again:
        name += f" ({again + 1})"
    return name + ".%(ext)s"


def download_args(o, folder, again=0, live=False, duration=None, name=None):
    """Everything that describes the wanted file, for one video."""
    args = o.format_args()
    if live and not o.format_id:
        # one stream that holds both, so that stopping leaves a usable file
        args = ["-f", "b/bv*+ba"] if o.kind == VIDEO else args
    args += ["-o", name_template(o, again, name), "-P", folder,
             "--no-overwrites", "--continue", "-N", "4"]
    if o.limit_rate:
        args += ["--limit-rate", str(o.limit_rate)]
    if o.is_part:
        end = o.end if o.end is not None else "inf"
        args += ["--download-sections", f"*{o.start or 0}-{end}"]
        stop = o.end if o.end is not None else duration
        if stop is not None and stop - (o.start or 0) <= EXACT_CUT_LIMIT:
            args.append("--force-keyframes-at-cuts")
    if o.subtitles:
        args += ["--write-subs", "--write-auto-subs", "--sub-langs", ",".join(o.subtitles),
                 "--convert-subs", "srt"]
        if o.kind == VIDEO:
            args.append("--embed-subs")
    if o.split_chapters:
        args += ["--split-chapters", "-o",
                 "chapter:%(title).120B [%(id)s] - %(section_number)03d %(section_title).80B.%(ext)s"]
    if o.skip_sponsors:
        args += ["--sponsorblock-remove", "sponsor,selfpromo,interaction"]
    if o.embed_thumb:
        args.append("--embed-thumbnail")
    if live:
        args += ["--hls-use-mpegts"]
        if o.live_from_start:
            args.append("--live-from-start")
    return args
