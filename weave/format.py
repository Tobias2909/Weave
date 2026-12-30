"""Display formatting. Pure functions, so they are cheap to test and contain
every rounding decision in one place."""

from __future__ import annotations

import re
import time
from datetime import date

_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
             "Saturday", "Sunday")

_AGE_STEPS = (
    (60, 1, "second"),
    (3600, 60, "minute"),
    (86400, 3600, "hour"),
    (604800, 86400, "day"),
    (2629800, 604800, "week"),
    (31557600, 2629800, "month"),
)


def age_text(published_at: int | None, now: int | None = None) -> str:
    """Relative age, in the shape YouTube uses. Empty when unknown."""
    if not published_at:
        return ""
    now = int(time.time()) if now is None else now
    delta = now - int(published_at)
    if delta < 0:
        return "just now"          # clock skew, or a premiere dated ahead
    if delta < 60:
        return "just now"
    for limit, divisor, unit in _AGE_STEPS:
        if delta < limit:
            value = delta // divisor
            return f"{value} {unit}{'s' if value != 1 else ''} ago"
    years = delta // 31557600
    return f"{years} year{'s' if years != 1 else ''} ago"


def span_text(seconds: int) -> str:
    """A stretch of time ahead, in the units an age is said in: "4 hours",
    "35 minutes". Under a minute is said as such rather than as seconds,
    since nobody waits for those."""
    if seconds < 60:
        return "under a minute"
    for limit, divisor, unit in _AGE_STEPS[1:]:
        if seconds < limit:
            value = seconds // divisor
            return f"{value} {unit}{'s' if value != 1 else ''}"
    years = seconds // 31557600
    return f"{years} year{'s' if years != 1 else ''}"


def upcoming_text(scheduled_at: int | None, now: int | None = None) -> str:
    """When an announced stream is due, for the card badge. A missing time
    still lets the card say "Upcoming" on its own rather than nothing."""
    if not scheduled_at:
        return "Upcoming"
    now = int(time.time()) if now is None else now
    delta = int(scheduled_at) - now
    if delta <= 0:
        return "Starting soon"
    if delta < 60:
        return "Starts in seconds"
    for limit, divisor, unit in _AGE_STEPS:
        if delta < limit:
            value = delta // divisor
            return f"Starts in {value} {unit}{'s' if value != 1 else ''}"
    return "Starts later"


def start_time_text(scheduled_at: int | None, now: int | None = None) -> str:
    """When an announced stream begins, on the clock this machine is set to.

    The badge already says how long there is to wait, which answers a different
    question from the one somebody deciding whether to be there asks. So this
    is the wall clock rather than another relative phrase, and it is local
    because a time in anybody else's zone is a puzzle rather than an answer.
    """
    if not scheduled_at:
        return ""
    when = time.localtime(int(scheduled_at))
    today = time.localtime(int(time.time()) if now is None else int(now))
    clock = f"{when.tm_hour:02d}:{when.tm_min:02d}"
    # Calendar days apart, not chunks of 24 hours. A stream at nine tomorrow
    # morning is tomorrow whether it is now noon or midnight.
    days = (date(when.tm_year, when.tm_mon, when.tm_mday)
            - date(today.tm_year, today.tm_mon, today.tm_mday)).days
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if 1 < days < 7:
        return f"{_WEEKDAYS[when.tm_wday]} at {clock}"
    month = _MONTHS[when.tm_mon - 1]
    if when.tm_year != today.tm_year:
        return f"{when.tm_mday} {month} {when.tm_year} at {clock}"
    return f"{when.tm_mday} {month} at {clock}"


def count_text(value: int | None) -> str:
    """Compact counts. None becomes an empty string rather than a zero, so the
    UI can tell "no data yet" from "genuinely nothing"."""
    if value is None:
        return ""
    if value < 1000:
        return str(value)
    for size, letter in ((1000, "K"), (1_000_000, "M")):
        said = f"{value / size:.1f}"
        # Judged by what would be written: 999999 rounds up to a thousand
        # thousands, which is said as the next unit.
        if float(said) < 1000:
            return said.removesuffix(".0") + letter
    return f"{value / 1_000_000_000:.1f}".removesuffix(".0") + "B"


def every_text(seconds: int | None) -> str:
    """A polling interval as a person would say it. Clock form is for a video,
    not for how often something is asked, where 0:15:00 reads as a length."""
    seconds = int(seconds or 0)
    if seconds <= 0:
        return ""
    if seconds % 86400 == 0:
        days = seconds // 86400
        return "every day" if days == 1 else f"every {days} days"
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return "every hour" if hours == 1 else f"every {hours} h"
    if seconds % 60 == 0:
        return f"every {seconds // 60} min"
    return f"every {seconds} s"


def duration_text(seconds: int | None) -> str:
    """Clock form. Empty when the duration is not known yet, which is the
    normal state for a video that RSS found but no sweep has reached."""
    if not seconds or seconds < 0:
        return ""
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


# What counts as an address inside a description. Two shapes, because people
# write both: one with a scheme, and one that begins at www and leaves the
# scheme to be assumed. The run stops at whitespace and at the three
# characters that cannot appear in markup without being escaped first, so a
# link can never swallow the tag built around it.
_ADDRESS = re.compile(r"""(?xi)
    \b
    (?:
        https?://[^\s<>"']+
      | www\.[^\s<>"']+
    )
""")

# What a sentence puts after an address rather than inside it. A closing
# bracket is only trimmed when nothing opened it inside the address, since
# plenty of real addresses carry a matched pair.
_TRAILING = ".,;:!?'\""
_CLOSERS = {")": "(", "]": "["}


def _tidy(address: str) -> tuple[str, str]:
    """Split an address from the punctuation a sentence left on its end."""
    after = ""
    while address:
        last = address[-1]
        unopened = (last in _CLOSERS
                    and address.count(_CLOSERS[last]) < address.count(last))
        if last not in _TRAILING and not unopened:
            break
        after = last + after
        address = address[:-1]
    return address, after


def _escaped(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


# A time written in a description, 3:25 or 1:02:03, standing on its own rather
# than inside a longer run of digits and colons.
_TIME = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?![\d:])")

# A channel's handle, @name, which YouTube makes a link to that channel wherever
# it is written. Three to thirty letters, digits, underscores, hyphens and full
# stops, in any script. Not after a letter or digit, which is an email address,
# and not after a slash or another @, which is part of something else.
_HANDLE = re.compile(r"(?<![\w@/.])@(\w[\w.\-]{2,29})")
_HANDLE_HOME = "https://www.youtube.com/@"

# Where a pressed time goes. Not an address anybody could type, so nothing a
# description says can be mistaken for one.
SEEK = "weave-seek:"


def _seconds(found: re.Match) -> int | None:
    hours, minutes, seconds = found.group(1), int(found.group(2)), int(found.group(3))
    if seconds >= 60 or (hours is not None and minutes >= 60):
        return None
    return (int(hours) * 3600 if hours else 0) + minutes * 60 + seconds


def _handled(escaped: str) -> str:
    """Handles in a piece of already escaped text, made into the address of
    the channel they name. Escaping leaves every character of a handle alone,
    so this can run on what was escaped."""
    def one(found: re.Match) -> str:
        whole = found.group(1)
        # A sentence that ends right after a handle leaves its full stop on it.
        name = whole.rstrip(".-")
        if len(name) < 3:
            return found.group(0)
        return f'<a href="{_HANDLE_HOME}{name}">@{name}</a>{whole[len(name):]}'

    return _HANDLE.sub(one, escaped)


def title_linked(title: str) -> str:
    """A title as markup when a handle in it is worth pressing, else empty.

    Empty for the common case, so a title with nothing to press stays plain
    text and is drawn exactly as it always was.
    """
    if "@" not in (title or ""):
        return ""
    marked = _handled(_escaped(title))
    return marked if "<a " in marked else ""


def _timed(escaped: str, within_s: float | None) -> str:
    """Times in a piece of already escaped text, made pressable.

    Only a time that exists in the video, the way YouTube does it, so a date
    or a score written in the description stays words. Escaping leaves digits
    and colons alone, so this can run on what was escaped.
    """
    def one(found: re.Match) -> str:
        at = _seconds(found)
        if at is None or (within_s is not None and at > within_s):
            return found.group(0)
        return f'<a href="{SEEK}{at}">{found.group(0)}</a>'

    return _TIME.sub(one, escaped)


def linked(text: str, times: bool = False, within_s: float | None = None) -> str:
    """A description as markup, with its addresses made pressable.

    Qt draws this as StyledText, which is the only format that gives a Label
    an `<a href>` to report when it is pressed. Two consequences follow and
    both are handled here rather than left to the caller.

    Everything that is not an address is escaped, because an ampersand or an
    angle bracket in somebody's description would otherwise be read as markup
    and disappear. And every newline becomes a break, because StyledText
    collapses runs of whitespace, so a description written in paragraphs would
    arrive as one long line.

    Always returns markup, even for a description with no address in it, so
    the Label can be told once what format it is reading instead of switching
    between two and re-laying itself out on every song.

    With `times`, a time written in it becomes pressable too, pointing at
    `SEEK` and the second it names, and only up to `within_s` when the length
    is known. Never inside an address, which is linked as a whole first.

    A channel's handle, @name, always becomes that channel's address, which
    the window answers by opening the channel rather than the browser.
    """
    if not text:
        return ""

    def words(part: str) -> str:
        escaped = _handled(_escaped(part))
        return _timed(escaped, within_s) if times else escaped

    out: list[str] = []
    at = 0
    for found in _ADDRESS.finditer(text):
        address, after = _tidy(found.group(0))
        if not address:
            continue
        out.append(words(text[at:found.start()]))
        # An address written from www alone is still an address. The scheme is
        # assumed for the browser and left out of what is drawn, which is what
        # was written.
        target = address if address.lower().startswith("http") else "https://" + address
        out.append(f'<a href="{_escaped(target)}">{_escaped(address)}</a>')
        out.append(words(after))
        at = found.end()
    out.append(words(text[at:]))
    return "".join(out).replace("\n", "<br>")
