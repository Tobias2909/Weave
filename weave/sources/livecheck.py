"""Viewer counts for YouTube streams, and whether they are still on air.

The subscriptions sweep says a video is live but never how many are watching,
measured as NA on every live row. Without a number those streams cannot be
ordered against Twitch, which does report one, so they would always sit at the
end of the bar however busy they are.

One small call per stream fixes both halves of that. It costs about two and a
half seconds, and it also reports whether the stream is still running, so one
that has ended leaves the bar at once instead of waiting up to a full feed
refresh to disappear.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

from ..config import Config
from ..cookies import args as cookie_args
from ..net import Throttle
from . import ytdlp

WATCH_URL = "https://www.youtube.com/watch?v={video_id}"

# What yt-dlp calls a video behind a channel's membership. Measured against a
# real one, with and without cookies: the word arrives on stdout even though
# there are no formats to play, so this call learns it for free while it is
# asking the viewer count. Nothing cheaper says so anywhere.
MEMBERS_ONLY = "subscriber_only"


class LiveCheckError(RuntimeError):
    pass


class CalledOff(LiveCheckError):
    """The video was taken down or made private, in the site's own words. A
    refusal or a request that failed says nothing of the kind."""


# Looked for before the reason is put into words for the window, since a
# private video is reported with an offer to sign in, which reads as a login
# that ran out.
_CALLED_OFF = re.compile(r"private video|video (?:has been removed|is private|"
                         r"is no longer available|has been deleted)|removed by the uploader|"
                         r"account (?:associated with this video )?has been terminated",
                         re.IGNORECASE)


@dataclass(frozen=True)
class LiveState:
    ext_id: str
    viewers: int | None
    still_live: bool
    # When an announced stream is due, which is the one thing the subscriptions
    # sweep never carries. Only meaningful while the state is is_upcoming.
    starts_at: int | None = None
    upcoming: bool = False
    # Behind the channel's membership. Nothing else says so: it is absent from
    # the channel feeds, and the subscriptions feed reports availability as NA
    # for every entry, measured over a thousand of them. This call is the one
    # place it shows, and it costs nothing extra because the call is already
    # being made for the viewer count.
    members_only: bool = False
    # Whether there is anything to play. The word behind a membership is the
    # same whether or not you hold one, so availability alone cannot tell a
    # member from anybody else; what separates them is that a member is given
    # formats. Also free, from the same call.
    playable: bool = False
    # An ordinary video, which is what a premiere is once it has run. Not a
    # stream that ended, which YouTube calls was_live and keeps as a recording.
    ordinary: bool = False


def _said(text: str) -> bool:
    """Whether yt-dlp answered this field at all. NA is how it says it could
    not, and an empty string is how a shorter line reaches here."""
    text = text.strip()
    return bool(text) and text != "NA"


def _number(text: str) -> int | None:
    text = text.strip()
    try:
        return int(float(text))
    except ValueError:
        return None


def parse_line(ext_id: str, text: str) -> LiveState:
    line = next((row for row in text.splitlines() if row.strip()), "")
    parts = line.split("|")
    status = parts[1].strip() if len(parts) > 1 else ""
    # Older output had three fields, and four before the format was added.
    # Tolerated, so a line from before either was asked for still yields the
    # viewer count rather than being thrown away.
    availability = parts[3].strip() if len(parts) > 3 else ""
    playable = _said(parts[4]) if len(parts) > 4 else False
    return LiveState(
        ext_id,
        _number(parts[0] if parts else ""),
        status == "is_live",
        _number(parts[2]) if len(parts) > 2 else None,
        status == "is_upcoming",
        availability == MEMBERS_ONLY,
        playable,
        status == "not_live",
    )


def check(cfg: Config, ext_id: str, throttle: Throttle | None = None,
          cancel: threading.Event | None = None, timeout: float = 90.0) -> LiveState:
    command = ["yt-dlp", "--no-warnings", "--simulate",
               # An announced stream has no formats yet, and without this
               # yt-dlp treats that as an error, prints nothing and takes the
               # start time with it. Measured against a real one: with the
               # flag it answers is_upcoming and the timestamp, without it the
               # only thing on the terminal is a sentence about how long there
               # is to wait.
               "--ignore-no-formats-error",
               *cookie_args(cfg),
               "--print",
               "%(concurrent_view_count)s|%(live_status)s|%(release_timestamp)s"
               "|%(availability)s|%(format_id)s",
               WATCH_URL.format(video_id=ext_id)]
    result = ytdlp.run(command, LiveCheckError, "the live check", throttle, cancel, timeout)
    if result.returncode != 0 and not result.stdout.strip():
        if _CALLED_OFF.search(result.stderr or ""):
            raise CalledOff("the stream was taken down or made private")
        raise ytdlp.blame(result, LiveCheckError, "the live check")
    return parse_line(ext_id, result.stdout)
