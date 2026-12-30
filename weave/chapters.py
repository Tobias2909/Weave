"""The chapters of a video, which in the music are the songs of an album.

Both players show them the same way: marks on the bar, the name of the one
playing, and what the pointer says over the bar.
"""

from __future__ import annotations

import json


def parse(text: str) -> tuple[dict, ...]:
    """The chapters yt-dlp printed, if the video has any.

    A video with none prints NA, and the address is another line of the same
    output, so the whole of it is looked at rather than a line counted off.
    Anything without a title or a start is dropped: a mark on the bar that
    cannot be named is worse than no mark.
    """
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("["):
            continue
        try:
            found = json.loads(line)
        except ValueError:
            continue
        if not isinstance(found, list):
            continue
        out = []
        for one in found:
            if not isinstance(one, dict):
                continue
            title = str(one.get("title") or "").strip()
            start = one.get("start_time")
            end = one.get("end_time")
            if not title or not isinstance(start, (int, float)):
                continue
            out.append({"title": title, "start": float(start),
                        "end": float(end) if isinstance(end, (int, float)) else 0.0})
        return tuple(out)
    return ()


def marks(found: tuple[dict, ...] | None, length: float) -> list[dict]:
    """Where each one begins, for the marks on the bar.

    Handed over with each start already a fraction of the whole, because the
    bar is drawn in fractions and a length of zero is a real state here, right
    up until mpv reports one.
    """
    if not found or length <= 0:
        return []
    return [{"title": one["title"], "start": one["start"],
             "at": max(0.0, min(1.0, one["start"] / length))}
            for one in found if one["start"] < length]


def name_at(found: tuple[dict, ...] | None, seconds: float) -> str:
    """Which one is playing at that moment.

    The last that has begun, so a video whose first chapter starts part way in
    says nothing over the beginning rather than naming the one that comes
    after. One rule, used by the line under the title and by what the pointer
    says over the bar, so the two can never disagree about the same second.
    """
    name = ""
    for one in found or ():
        if one["start"] > seconds:
            break
        name = one["title"]
    return name
