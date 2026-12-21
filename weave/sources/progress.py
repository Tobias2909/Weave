"""Reading resume positions out of mpv's own state.

mpv records where playback stopped when it quits. Going on to the next entry of
its playlist is not quitting and leaves nothing, so Weave keeps a place of its
own beside these files, and the later of the two is what a card shows.

Each resume file is named after the uppercase MD5 of
the exact URL string mpv was handed, which is why Weave hands out canonical
URLs with no extra parameters. Verified against a real state directory, where
every one of the 662 files that records its own URL hashes to its own name.

A file that played to the end leaves no resume file at all, so the presence of
one means partially watched. That pairs with the watched table rather than
competing with it.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

START_LINE = re.compile(r"^start=([0-9.]+)", re.M)


def default_dir() -> Path:
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")
    return Path(state) / "mpv" / "watch_later"


def filename_for(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest().upper()


def place_for(url: str, directory: Path | None = None) -> tuple[float, float] | None:
    """Seconds into the given URL and when that was written down, or None when
    there is no resume file."""
    target = (directory or default_dir()) / filename_for(url)
    try:
        with open(target, errors="replace") as held:
            text = held.read()
            written = os.fstat(held.fileno()).st_mtime
    except OSError:
        return None
    match = START_LINE.search(text)
    if not match:
        return None
    try:
        seconds = float(match.group(1))
    except ValueError:
        return None
    return (seconds, written) if seconds > 0 else None


def position_for(url: str, directory: Path | None = None) -> float | None:
    """Seconds into the given URL, or None when there is no resume file."""
    found = place_for(url, directory)
    return found[0] if found else None


def positions_for(urls: list[str], directory: Path | None = None) -> dict[str, float]:
    """Look up many at once. One stat and one small read per URL, which is
    cheaper than listing a directory holding a couple of thousand files."""
    return {url: place[0] for url, place in places_for(urls, directory).items()}


def places_for(urls: list[str],
               directory: Path | None = None) -> dict[str, tuple[float, float]]:
    """The same, each with when it was written down, for whoever has a place
    of its own to weigh against it."""
    root = directory or default_dir()
    found: dict[str, tuple[float, float]] = {}
    for url in urls:
        place = place_for(url, root)
        if place is not None:
            found[url] = place
    return found
