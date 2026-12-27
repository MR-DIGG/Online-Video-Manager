"""Turn a downloader's error text into a reason a person can use."""

import re

from ..core import UserError

# (code, pattern, sentence, action). The first match wins, so the specific
# ones come first. `action` is what the interface can offer.
REASONS = [
    ("copy_protected", r"\bDRM\b|copy.?protect|known to use DRM",
     "This video is copy protected, so it can't be downloaded.", None),
    ("no_space", r"No space left|Errno 28|not enough space",
     "The disk is full.", "retry"),
    ("not_yet", r"Premieres in|will begin in|live event (?:will|has not)|is not currently live"
                r"|channel is (?:offline|not (?:currently )?live)|not started yet",
     "This hasn't started yet. Try again once it is on.", "retry"),
    ("robot_check", r"confirm you.{0,3}re not a (?:ro)?bot|captcha",
     "The site wants proof that you are a person. Wait a while, or allow your sign-in.", "sign_in"),
    ("too_many", r"HTTP Error 429|Too Many Requests|rate.?limit|available, try again later",
     "The site wants a break after so many videos.", "retry"),
    ("age", r"confirm your age|age.?restrict|inappropriate for some users",
     "This video is age limited, so the site needs your sign-in.", "sign_in"),
    ("members", r"members.only|join this channel|subscriber|premium (?:user|member|account)|patron|purchase|requires payment",
     "This video is for members or buyers only. It needs a sign-in that has access.", "sign_in"),
    ("private", r"private (?:video|account|profile)|video is private|is private\b",
     "This video is private. It needs a sign-in that has access.", "sign_in"),
    ("sign_in", r"log.?in required|login|sign in|logged.?in|registered users|authenticat|account credentials"
                r"|--cookies|HTTP Error 401|401 Unauthorized",
     "The site needs you to sign in for this video.", "sign_in"),
    ("country", r"geo.?restrict|not (?:made this video )?available (?:in|from) your (?:country|location|region)"
                r"|blocked (?:it )?in your country",
     "This video is blocked in your country.", None),
    ("removed", r"has been (?:removed|deleted)|no longer available|video unavailable|video is unavailable"
                r"|account (?:has been )?(?:terminated|closed)|does not exist|HTTP Error 4(?:04|10)|404 Not Found|410 Gone",
     "This video was removed, or the link is wrong.", None),
    ("tools", r"JavaScript runtime|n challenge|nsig|signature extraction|Requested format is not available"
              r"|Only images are available|ffmpeg (?:is )?not (?:found|installed)|ffprobe and ffmpeg not found"
              r"|ffmpeg could not be found|unable to extract.*player",
     "The download tools need an update.", "update_tools"),
    ("blocked", r"HTTP Error (?:403|503)|403 Forbidden|Cloudflare|anti-bot",
     "The site refused the download.", "open_page"),
    ("unsupported", r"Unsupported URL|No suitable extractor|no video formats found|No media found"
                    r"|Unable to extract|no video (?:could be )?found",
     "No video was found on this page.", "open_page"),
    ("network", r"timed out|Connection (?:reset|refused|aborted)|getaddrinfo|Name or service not known"
                r"|Temporary failure in name|Failed to resolve|Network is unreachable|Remote end closed"
                r"|WinError 1[01]0\d\d|actively refused|Could not connect|Failed to (?:connect|establish)"
                r"|IncompleteRead|HTTP Error 5\d\d|Unable to connect|EOF occurred",
     "The connection failed.", "retry"),
]
_COMPILED = [(c, re.compile(p, re.I), m, a) for c, p, m, a in REASONS]

# Nothing the app may do can change these.
FINAL = {"copy_protected", "no_space", "not_yet", "country", "removed", "too_many"}
# These say something about the site or the connection, not about one video.
WAIT = {"robot_check": 600, "too_many": 600, "network": 30}      # seconds, doubling
NEEDS_SIGN_IN = {"robot_check", "age", "members", "private", "sign_in"}


class Failure(UserError):
    def __init__(self, message, code="unknown", detail="", action="retry"):
        super().__init__(message, code, detail)
        self.action = action
        self.reading = False    # the page worked, the video itself didn't
        self.keys = ()          # the videos it was about, where several were asked for

    def to_dict(self):
        return dict(super().to_dict(), action=self.action)


def explain(text):
    """The Failure that fits a downloader's output."""
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    errors = [x for x in lines if re.search(r"error", x, re.I)]
    detail = "\n".join((errors or lines)[-6:])
    # The error lines decide. Warnings only count when they don't settle it,
    # since a run that failed for one reason often warns about others.
    for source in ("\n".join(errors), "\n".join(lines)):
        for code, pattern, message, action in _COMPILED:
            if pattern.search(source):
                return Failure(message, code, detail, action)
    return Failure("The download failed.", "unknown", detail, "retry")
