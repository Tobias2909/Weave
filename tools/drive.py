"""Drive the real window without a display.

A clean boot proves almost nothing about an interface. It never opens a menu,
never commits a popup and never switches a view, and those are exactly the
places a binding reaches for an id it cannot see. This boots the actual
window on the offscreen platform, walks it the way a person would, collects
every warning the QML engine raises, and reports.

Run from the repository root:

    python tools/drive.py smoke --offline
    python tools/drive.py smoke --offline --screenshot /tmp/weave.png

Point it at a scratch home first, or it opens the real database:

    XDG_CONFIG_HOME=/tmp/w/c XDG_STATE_HOME=/tmp/w/s XDG_CACHE_HOME=/tmp/w/k \\
        python tools/drive.py smoke --offline

The helpers at the top are the reusable part. Three things do not work from
PySide and are not retried here. `Menu.itemAt` returns None, a view's
delegates are not children of the view so `findChildren` cannot reach them,
and a QML `MenuItem` has no `text` attribute in Python, so entries are found
by `hasattr(child, "click")` and their label read with `QQmlProperty`. Do not
install a message handler either, a Python one deadlocks with Qt's threads;
the caller reads stderr instead.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import (QCoreApplication, QEventLoop, QMetaObject, QObject,  # noqa: E402
                            Qt, QTimer)
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtQml import QQmlProperty  # noqa: E402

# A colour nothing in any theme uses, so finding it in a picture of the window
# can only mean the seeded artwork was drawn.
ARTWORK = (255, 0, 255)

# What the walk would have put on the desktop: the name it went by and its
# heading.
NOTIFIED: list[tuple[str, str]] = []


# ---- helpers ---------------------------------------------------------------

def find(window, name: str) -> QObject | None:
    """A named object anywhere under the window. Give things an objectName."""
    if QQmlProperty.read(window, "objectName") == name:
        return window
    return window.findChild(QObject, name)


def read(obj, name: str):
    return QQmlProperty.read(obj, name)


def write(obj, name: str, value) -> None:
    QQmlProperty.write(obj, name, value)


def call(obj, method: str) -> None:
    """Call a QML function with no arguments."""
    QMetaObject.invokeMethod(obj, method)


def menu_entries(menu) -> list[tuple[str, QObject]]:
    """The clickable entries of a Menu, in order, with their labels."""
    found = []
    for child in menu.findChildren(QObject):
        if hasattr(child, "click"):
            label = QQmlProperty.read(child, "text")
            if label is not None:
                found.append((str(label), child))
    return found


def click_entry(menu, label: str) -> bool:
    for text, item in menu_entries(menu):
        if text.strip().lstrip("✓").strip() == label:
            item.click()
            return True
    return False


# Bumped every time the walk waits, which is the only thing it does between
# presses, so a watchdog can tell a walk that is working from one that has
# hung. Read through beat(), never assigned from outside.
_beats = 0


def beat() -> int:
    return _beats


# How long the loop has to have nothing to do before a settle is called over,
# and the least any settle costs. Four frames at sixty, which covers a repaint
# asked for one frame ahead and not yet queued.
QUIET_S = 0.08
LEAST_S = 0.03


def settle(seconds: float) -> None:
    """Let the event loop run until it has nothing left to do.

    The seconds are a CEILING and not a duration. A walk of fixed sleeps is a
    walk of guesses about how long a view takes to build, and nearly every one
    of them was spent idle: 233 of them added up to 96 s of a 102 s walk, on a
    machine where no core rose at all. Waiting for the loop to go quiet costs
    what the work costs instead, and a machine slower than this one simply
    stays busy longer, so nothing here is tighter than it was.

    What this cannot see is a timer scheduled for later, which leaves the loop
    quiet until it fires. Anything waiting on one of those wants wait_until,
    which asks the question rather than counting.
    """
    global _beats
    _beats += 1
    # Asked through a loop of its own rather than through the application,
    # because this is the one shape of the call that answers whether there was
    # anything to do. It drives the same events either way.
    loop = QEventLoop()
    end = time.monotonic() + seconds
    least = time.monotonic() + min(LEAST_S, seconds)
    quiet_since = None
    while time.monotonic() < end:
        busy = loop.processEvents(QEventLoop.ProcessEventsFlag.AllEvents)
        now = time.monotonic()
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        elif now >= least and now - quiet_since >= QUIET_S:
            return
        time.sleep(0.005)


def wait_until(answer, seconds: float = 3.0) -> bool:
    """Let the loop run until something is true, or give up.

    A fixed settle is a guess about how long a view takes to build, and the
    software renderer takes longer than this one, so a guess that holds here
    fails in the suite.
    """
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if answer():
            return True
        settle(0.1)
    return answer()


def screenshot(window, path: str) -> bool:
    image = window.grabWindow()
    return bool(image.save(path))


def item_named(root, name: str):
    """A named item anywhere below this one, walking the visual tree.

    A Repeater's delegates are not QObject children of anything, so findChild
    cannot see them or anything inside them. The tree they are in is the
    visual one, which is what this walks.
    """
    if root is None:
        return None
    for child in root.childItems():
        if QQmlProperty.read(child, "objectName") == name:
            return child
        found = item_named(child, name)
        if found is not None:
            return found
    return None


def find_reply_left(words, ground) -> float:
    """Where the reply holding these words begins, picture and all.

    The words sit beside the reply's picture, so the reply's own left edge is
    the edge of the list the words belong to, found by going up to it.
    """
    item = words
    while item is not None and QQmlProperty.read(item, "objectName") != "commentReplies":
        item = item.parentItem()
    return item.mapToItem(ground, 0, 0).x() if item is not None else float("nan")


def items_named_like(root, prefix: str) -> list:
    """Every named item below this one whose name begins with the prefix.

    The visual tree again, since these are delegates, and more than one of
    them, which is what item_named cannot answer.
    """
    found = []
    if root is None:
        return found
    for child in root.childItems():
        if str(QQmlProperty.read(child, "objectName") or "").startswith(prefix):
            found.append(child)
        found.extend(items_named_like(child, prefix))
    return found


def visible_children(item) -> list:
    """What a positioner has actually laid out, which is where a Repeater puts
    its delegates. The Repeater itself is a child with no size, and is left out
    along with anything the positioner skipped.
    """
    if item is None:
        return []
    return [child for child in item.childItems()
            if QQmlProperty.read(child, "visible")
            and QQmlProperty.read(child, "width") > 0
            and QQmlProperty.read(child, "height") > 0]


def source_of(item) -> str:
    """An image source as the string it was given. Read back it is a QUrl,
    whose repr is not the address."""
    value = QQmlProperty.read(item, "source")
    return value.toString() if hasattr(value, "toString") else str(value or "")


def colour_count(image: QImage, rgb: tuple[int, int, int], tolerance: int = 24) -> int:
    """How many pixels of a picture are about this colour.

    A missing picture is exactly the thing being guarded against, and a source
    string that reads correctly proves only that the binding ran. This looks at
    what was actually painted.
    """
    if image is None or image.isNull():
        return 0
    small = image.convertToFormat(QImage.Format.Format_RGB32)
    want = QColor(*rgb)
    found = 0
    for y in range(0, small.height(), 2):
        for x in range(0, small.width(), 2):
            pixel = QColor(small.pixel(x, y))
            if (abs(pixel.red() - want.red()) <= tolerance
                    and abs(pixel.green() - want.green()) <= tolerance
                    and abs(pixel.blue() - want.blue()) <= tolerance):
                found += 1
    return found


def colours_across(image: QImage, x: float, y: float, width: float) -> int:
    """How many different colours a horizontal run of pixels holds.

    A strip of bare window is one colour and a strip with cards in it is
    several, so this says whether something is being covered without needing
    to know which theme is on.
    """
    if image is None or image.isNull():
        return 0
    small = image.convertToFormat(QImage.Format.Format_RGB32)
    row = int(y)
    if row < 0 or row >= small.height():
        return 0
    seen = set()
    for step in range(int(x), min(int(x + width), small.width()), 4):
        seen.add(QColor(small.pixel(step, row)).name())
    return len(seen)


def artwork_file() -> str:
    """A small picture on disk, so the walk has something real to draw without
    reaching the network. Returned as a URL, which is what QML wants."""
    from weave import paths

    path = paths.CACHE_DIR / "drive-artwork.png"
    image = QImage(16, 16, QImage.Format.Format_RGB32)
    image.fill(QColor(*ARTWORK))
    image.save(str(path))
    return path.as_uri()


# Where the walk is, for anything that has to say so afterwards. A warning
# that only ever appears on the runner cannot be chased without it, and a
# round of pushing to find out which step raised one is a round wasted.
WHERE = {"step": "starting"}


def step(name: str) -> None:
    WHERE["step"] = name
    # To stderr, because that is where Qt prints the warnings this exists to
    # place. A warning the engine raises arrives through the driver and is
    # labelled below; one Qt prints past it, DelegateModel::cancel among them,
    # reaches the harness as a line of stderr and nothing else, so the only
    # way to say where it happened is to be on the same stream in order.
    print(f"[walk] {name}", file=sys.stderr, flush=True)


class Warnings:
    """Every warning the QML engine raises while the window is driven."""

    def __init__(self, engine) -> None:
        self.lines: list[str] = []
        engine.warnings.connect(self._on_warnings)

    def _on_warnings(self, errors) -> None:
        for error in errors:
            self.lines.append(f"{error.toString()}  [during {WHERE['step']}]")


# ---- keeping the network out ------------------------------------------------

def go_offline() -> None:
    """Make every request and every subprocess fail fast, so the walk never
    touches the network or yt-dlp and finishes in seconds."""
    from weave import net, process
    from weave.sources import ytmusic

    def no_request(*_a, **_k):
        raise net.Cancelled("offline")

    def no_process(*_a, **_k):
        raise FileNotFoundError("offline")

    def no_music(*_a, **_k):
        raise ytmusic.MusicError("offline")

    net.Fetcher.get_bytes = no_request
    net.Fetcher.post_json = no_request
    process.run = no_process
    ytmusic.client = no_music

    # A Twitch chat is a socket of its own rather than a request.
    from weave.sources import twitchchat

    def no_socket():
        raise OSError("offline")

    twitchchat._connect = no_socket

    # And an alarm neither reaches the desktop nor makes a sound. What would
    # have been shown is kept, for the walk to read.
    from weave import notify

    def not_shown(self, name, summary, *_a, **_k):
        NOTIFIED.append((name, summary))

    notify.Notifier.show = not_shown
    notify.Notifier.say_and_leave = lambda *_a, **_k: None
    notify.Chime.ring = lambda *_a, **_k: None

    # Pressing a card hands the address to the configured player, and on a
    # machine that has one that is a real player. Its socket lives in the
    # scratch runtime dir, so it never reaches one already running: it starts
    # a fresh one with the machine's own mpv configuration, which asks yt-dlp
    # about an invented address with the browser's cookies, fails, and quits,
    # and quitting closes the panel under whatever step the walk has reached.
    # The command is still resolved, so whether a press would reach a player
    # is decided exactly as before; only the starting is left out.
    import subprocess
    import types

    from weave.player import mpv as player

    class NeverStarted:
        """A player that was handed an address and is still going."""

        def poll(self):
            return None

    player.subprocess = types.SimpleNamespace(
        Popen=lambda *_a, **_k: NeverStarted(), DEVNULL=subprocess.DEVNULL)


def scratch_missing() -> list[str]:
    """The homes that would put a walk or a probe in the real collection.

    Unset counts, and so does one set to the real place. The database lives
    under the state home, so a probe that boots or seeds without its own puts
    sample rows into the real one, and on 2026-10-01 one replaced every real
    playlist with sixty made up ones. The guard used to be in main() alone,
    and a probe that imports this file and calls boot() never goes there.
    """
    real = {"XDG_STATE_HOME": Path.home() / ".local" / "state",
            "XDG_CONFIG_HOME": Path.home() / ".config",
            "XDG_CACHE_HOME": Path.home() / ".cache"}
    missing = []
    for name, home in real.items():
        value = os.environ.get(name)
        if not value or Path(value).expanduser().resolve() == home.resolve():
            missing.append(name)
    return missing


def refuse_the_real_collection() -> None:
    missing = scratch_missing()
    if missing:
        raise SystemExit("refusing to touch the real collection: set "
                         + ", ".join(missing) + " to a scratch directory")


def seed() -> None:
    """A channel with a few videos, so the grid and the menus have something
    to act on, and a music section longer than the row it is shown in."""
    refuse_the_real_collection()
    import json
    import time

    from weave import paths
    from weave.db import Database, VideoRow

    paths.ensure_dirs()
    db = Database(paths.DB_FILE)
    db.add_channel("yt:UCsmokesmokesmokesmokes1", "youtube", "UCsmokesmokesmokesmokes1", "Smoke")
    db.upsert_videos([
        VideoRow("youtube", f"smokevid{i:03d}", "yt:UCsmokesmokesmokesmokes1", f"Video {i}",
                 published_at=1_700_000_000 + i, duration_s=600 + i)
        for i in range(6)
    ])
    # Kept without being followed, the way a channel behind a saved video is.
    # Putting this one in a group follows it for that group alone, and All must
    # not gain its video, which is what the walk checks.
    db.remember_channel("yt:UCsmokesmokesmokesmokes2", "youtube",
                        "UCsmokesmokesmokesmokes2", "Smoke two")
    db.upsert_videos([
        VideoRow("youtube", "smokegroupvid", "yt:UCsmokesmokesmokesmokes2",
                 "Video in a group only", published_at=1_700_000_100, duration_s=700),
    ])
    # Written where the music view reads what was on the shelves last time, so
    # the sections are there without a request. Forty entries, which is more
    # than a row holds at any window width worth drawing, and each with a
    # picture on disk so a missing one is a fault and not the network.
    art = artwork_file()
    db.set_state("music_shelves", json.dumps([{
        "title": "Listen again",
        # The address of whoever made it, which every real shelf entry carries
        # now and which is what makes the name under a tile worth pressing.
        # Stored shelves without it are treated as stale and fetched again, so
        # a seed without it would leave the page empty.
        "items": [{"title": f"Track {i}", "subtitle": "Someone",
                   "videoId": f"smoketrack{i:02d}", "playlistId": f"RDsmoke{i:02d}",
                   "artistId": "UC" + "s" * 22,
                   "thumbnail": art} for i in range(40)],
    }]))
    db.set_state("music_shelves_at", str(int(time.time())))
    db.close()


# ---- the walk ----------------------------------------------------------------

class Smoke:
    def __init__(self, shot: str | None, loud: bool = False) -> None:
        self.shot = shot
        # Say each answer as it is found rather than only in the report at the
        # end. A walk that dies takes an unprinted report with it, and a
        # segfault in the middle of one left no output at all to work from,
        # which is the worst possible thing for a harness to do.
        self.loud = loud
        self.checks: list[tuple[str, bool, str]] = []
        self.warnings: Warnings | None = None

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.checks.append((name, bool(ok), detail))
        if self.loud:
            print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail else ""),
                  flush=True)

    def now_playing(self, bridge, window) -> None:
        """The page about the song, and the block of words under the picture.

        What goes wrong here is invisible at rest, so it is asked rather than
        looked at: a face that is not there must take no room, and a long
        description must not be allowed to eat the picture.
        """
        # The queue the keys probe put up, rather than another one. What is
        # wanted here is the words about a song, and swapping the queue under
        # the views that draw it is what leaves a row half built.
        step("the Now playing page")
        audio = bridge._audio
        playing = audio._queue[0]["key"] if audio._queue else ""
        audio._facts[playing] = {
            "views": 1500, "likes": 90, "channel": "Somebody",
            "published_at": 1256453853,
            "description": ("A line about it, see https://example.test/a?b=1&c=2 "
                            "and a < b. " * 40),
        }
        audio.factsChanged.emit()
        settle(0.3)
        bridge.showNowPlaying()
        settle(0.8)
        self.check("the Now playing page opens",
                   read(bridge, "viewKind") == "nowplaying")

        facts = find(window, "nowPlayingFacts")
        self.check("the facts under the picture say what the resolve learned",
                   "1.5K views" in str(read(facts, "text")), str(read(facts, "text")))

        # The channel of this song is a stranger, so there is no face for it.
        # An empty picture that is still visible holds a round hole open, which
        # is what reading the wrong property did.
        face = find(window, "nowPlayingAvatar")
        self.check("no face is drawn for a channel nobody follows",
                   not read(face, "visible"),
                   f"source {read(face, 'source')}")

        # The description is there whole, in room of its own under the words,
        # scrolling there. The picture keeps the size it has with two lines of
        # description, and nothing above moves while it scrolls.
        said = find(window, "nowPlayingDescription")
        area = find(window, "nowPlayingDescriptionArea")
        frame = find(window, "nowPlayingFrame")
        title = find(window, "nowPlayingTitle")
        stage_item = find(window, "nowPlayingStage")
        self.check("the whole description is there, not two lines of it",
                   read(said, "lineCount") > 8 and not read(said, "truncated"),
                   f"{read(said, 'lineCount')} lines, truncated {read(said, 'truncated')}")
        box = find(window, "nowPlayingDescriptionBox")
        bottom = read(box, "y") + read(box, "height")
        # The foot of the Video tab, which is the foot of the page under the
        # row of tabs.
        video_part = find(window, "nowPlayingVideoPart")
        self.check("in a box of its own down to the foot of the page",
                   read(area, "visible") is True and read(box, "visible") is True
                   and abs(bottom - read(video_part, "height")) < 1
                   and abs(video_part.mapToItem(stage_item, 0, read(video_part, "height")).y()
                           - read(stage_item, "height")) < 1
                   and area.mapToItem(box, 0, 0).y() > 0,
                   f"ends at {bottom:.0f} of {read(video_part, 'height'):.0f}")
        # A notch of the wheel is three lines here, not the grid's step.
        glide = [child for child in window.findChildren(QObject)
                 if read(child, "flickable") == area]
        self.check("the wheel moves the description three lines a notch",
                   bool(glide) and 30 <= read(glide[0], "step") <= 60,
                   f"step {read(glide[0], 'step') if glide else 'none'}")
        long_frame = read(frame, "height")
        before = (title.mapToItem(stage_item, 0, 0).y(), read(frame, "y"))
        write(area, "contentY", 120.0)
        settle(0.2)
        after = (title.mapToItem(stage_item, 0, 0).y(), read(frame, "y"))
        self.check("scrolling it moves nothing above it",
                   read(area, "contentY") > 0 and before == after,
                   f"contentY {read(area, 'contentY')} {before} then {after}")
        write(area, "contentY", 0.0)
        audio._facts[playing] = dict(audio._facts[playing], description="Two short lines.")
        audio.factsChanged.emit()
        settle(0.3)
        self.check("and the picture is the size it is beside two lines",
                   abs(read(frame, "height") - long_frame) < 1,
                   f"{long_frame:.0f} with a long one, {read(frame, 'height'):.0f} a short")
        self.check("and a short one's box is only as tall as its words",
                   read(box, "height") < 60, f"box {read(box, 'height'):.0f}")
        audio._facts[playing] = dict(audio._facts[playing], description=(
            "A line about it, see https://example.test/a?b=1&c=2 and a < b. " * 40))
        audio.factsChanged.emit()
        settle(0.3)

        # What a description is made of once Qt has it. The words arrive as
        # markup so that an address inside them can be pressed, which puts the
        # burden of escaping everything else on the way in. The label's
        # textFormat is not read here: PySide has no converter for
        # QQuickText::TextFormat and asking for it raises.
        markup = str(read(said, "text"))
        self.check("an address in the description is something to press",
                   '<a href="https://example.test/a?b=1&amp;c=2">' in markup,
                   markup[:120])
        self.check("and the words around it cannot become markup themselves",
                   "&lt;" in markup and "<b" not in markup, markup[:120])

        # ---- the step being waited on ------------------------------------
        #
        # Finding an address takes seconds and opening the stream takes a
        # couple more. Without a word about which of them is happening the
        # artwork simply sits there, which reads the same as nothing
        # happening at all.
        from weave.audio import STAGE_LOOKING

        stage_line = find(window, "nowPlayingVideoStage")
        self.check("nothing is said about a picture nobody is waiting for",
                   not read(stage_line, "visible"), str(read(stage_line, "text")))
        audio._video_stage = STAGE_LOOKING
        audio.videoChanged.emit()
        settle(0.3)
        self.check("the step being waited on is said under the picture",
                   read(stage_line, "visible") is True
                   and str(read(stage_line, "text")) == STAGE_LOOKING,
                   f"{read(stage_line, 'visible')} {read(stage_line, 'text')}")
        # Where it is drawn, not only that it says it is visible. A slot of no
        # height was left at the top of its column, behind the title and the
        # buttons, while every property here said it was showing.
        ground_item = find(window, "nowPlayingStage")
        artist = find(window, "nowPlayingArtist")
        line_y = stage_line.mapToItem(ground_item, 0, 0).y()
        artist_y = artist.mapToItem(ground_item, 0, 0).y()
        self.check("and it is drawn on the row under the title, not behind it",
                   abs(line_y - artist_y) < 4,
                   f"line at {line_y:.0f}, the row under the title at {artist_y:.0f}")
        button = find(window, "nowPlayingFullscreen")
        ground = find(window, "nowPlayingStage")
        line_end = stage_line.mapToItem(ground, stage_line.width(), 0).x()
        button_end = button.mapToItem(ground, button.width(), 0).x()
        self.check("and it ends where the fullscreen button ends",
                   abs(line_end - button_end) < 2, f"{line_end} against {button_end}")

        # The picture being up is the last step and not a wait, so it is said
        # for a moment and then leaves, fading first and giving its room back
        # after. The clock is shortened here; the window's own is four seconds.
        from weave.audio import STAGE_SHOWING

        artist_row = find(window, "nowPlayingArtist")
        rest_y = artist_row.mapToItem(ground, 0, 0).y()
        write(stage_line, "restMs", 250)
        audio._video_stage = STAGE_SHOWING
        audio._video_showing = True
        audio.videoChanged.emit()
        settle(0.15)
        self.check("the picture arriving is said",
                   read(stage_line, "visible") is True
                   and str(read(stage_line, "text")) == STAGE_SHOWING,
                   f"{read(stage_line, 'visible')} {read(stage_line, 'text')}")
        shown_y = artist_row.mapToItem(ground, 0, 0).y()
        wait_until(lambda: read(stage_line, "opacity") == 0, 3.0)
        settle(0.3)
        faded_y = artist_row.mapToItem(ground, 0, 0).y()
        self.check("once it has been said it fades, and nothing under it moves",
                   read(stage_line, "opacity") == 0 and rest_y == shown_y == faded_y,
                   f"opacity {read(stage_line, 'opacity')} rows at "
                   f"{rest_y:.0f} {shown_y:.0f} {faded_y:.0f}")
        audio._video_showing = False
        audio._video_stage = STAGE_LOOKING
        audio.videoChanged.emit()
        wait_until(lambda: read(stage_line, "opacity") == 1, 3.0)
        self.check("the next step brings the line back",
                   read(stage_line, "opacity") == 1
                   and artist_row.mapToItem(ground, 0, 0).y() == rest_y,
                   f"opacity {read(stage_line, 'opacity')}")
        write(stage_line, "restMs", 4000)
        audio._video_stage = ""
        audio.videoChanged.emit()
        settle(0.2)

        # ---- the picture filling the screen ------------------------------
        #
        # The same window made bigger, so what is asked here is that the page
        # takes the whole of it and that everything which is not the picture
        # gets out of the way. The surface itself is not asked about: a render
        # context aborts under the offscreen platform, so video is verified on
        # a real session and the shape of the page is verified here.
        slot = find(window, "nowPlayingSlot")
        # "nowPlayingPage", not the "nowPlayingView" written inside the
        # component: the use site in Main.qml overrides the objectName.
        window_page = find(window, "nowPlayingPage")
        toolbar_before = read(window, "cinema")
        self.check("the window is not filled to begin with", not toolbar_before,
                   str(toolbar_before))
        narrow = read(slot, "width")
        call(window, "enterCinema")
        settle(0.6)
        self.check("the page can fill the window", read(window, "cinema") is True,
                   str(read(window, "cinema")))
        # The width is the window's, whatever that is. Offscreen the screen is
        # smaller than the window Weave opens at, so filling it makes the
        # window NARROWER, and comparing against the width before says nothing.
        self.check("and takes the whole width, over the sidebar",
                   read(slot, "x") == 0
                   and abs(read(slot, "width") - read(window, "width")) < 1,
                   f"x {read(slot, 'x')} width {read(slot, 'width')} "
                   f"window {read(window, 'width')} was {narrow}")
        self.check("the toolbar gives its room back",
                   not read(find(window, "toolBar"), "visible"),
                   "toolbar still visible")
        self.check("the words under the picture are away",
                   not read(find(window, "nowPlayingWords"), "visible"),
                   "words still drawn")
        self.check("and the way back is offered",
                   read(find(window, "nowPlayingLeaveFullscreen"), "visible") is True,
                   str(read(find(window, "nowPlayingLeaveFullscreen"), "visible")))
        bar = find(window, "miniPlayer")
        self.check("the music bar stays over it",
                   read(bar, "visible") is True and read(bar, "opacity") == 1,
                   f"visible {read(bar, 'visible')} opacity {read(bar, 'opacity')}")

        # Stillness takes the bar away and movement brings it back, which is
        # the whole of what makes it a picture rather than a picture with a
        # bar across it. Faded and switched off rather than hidden, so it keeps
        # its height and cannot take a press meant for the picture behind it.
        write(window, "chromeAwake", False)
        settle(0.5)
        self.check("and goes when nothing moves",
                   read(bar, "opacity") == 0 and not read(bar, "enabled"),
                   f"awake {read(window, 'chromeAwake')} "
                   f"dimmed {read(bar, 'dimmed')} "
                   f"opacity {read(bar, 'opacity')} enabled {read(bar, 'enabled')}")
        self.check("without taking its room with it, so it does not jump back",
                   read(bar, "height") > 0, f"height {read(bar, 'height')}")
        call(window, "wakeChrome")
        settle(0.5)
        self.check("and comes back when something does",
                   read(bar, "opacity") == 1 and read(bar, "enabled") is True,
                   f"opacity {read(bar, 'opacity')} enabled {read(bar, 'enabled')}")

        # The picture takes the whole screen rather than a sixteen by nine box
        # inside it. What shape the picture itself is drawn at inside that is
        # mpv's to keep, not the page's.
        stage = find(window, "nowPlayingStage")
        shown = find(window, "nowPlayingFrame")
        self.check("the picture is the screen, not a box on it",
                   abs(read(shown, "width") - read(stage, "width")) < 1
                   and abs(read(shown, "height") - read(stage, "height")) < 1,
                   f"frame {read(shown, 'width')}x{read(shown, 'height')} "
                   f"stage {read(stage, 'width')}x{read(stage, 'height')}")

        # The column beside the song is over the picture now, and only while
        # the hand is in the strip it lives in.
        slot = find(window, "nowPlayingSideSlot")
        column = find(window, "nowPlayingSide")
        self.check("the column beside the song is out of the way",
                   read(slot, "opacity") == 0 and not read(slot, "enabled"),
                   f"opacity {read(slot, 'opacity')} enabled {read(slot, 'enabled')}")
        self.check("and is drawn over the picture rather than beside it",
                   read(column, "parent") is slot,
                   str(read(column, "parent")))
        # What the column does once it is wanted, rather than the hand that
        # wants it. Offscreen there is a pointer and it sits at 0,0, so the
        # watcher keeps correctly deciding that nothing is near the right
        # edge and writing sideNear back to false. It is switched off for
        # these three checks; the screen is left immediately after, and it
        # only ever runs while the screen is filled.
        write(find(window, "nowPlayingSideWatch"), "enabled", False)
        write(window_page, "sideNear", True)
        settle(0.5)
        self.check("being near the right edge brings it back",
                   read(slot, "opacity") == 1 and read(slot, "enabled") is True,
                   f"near {read(window_page, 'sideNear')} "
                   f"opacity {read(slot, 'opacity')} enabled {read(slot, 'enabled')}")
        # The right fifth, or 300 where a fifth is narrower than a column can
        # usefully be. Offscreen the screen is 800 wide, so the floor wins.
        self.check("and it takes the right fifth, or a floor under it",
                   read(slot, "width") <= max(300, read(window, "width") / 5),
                   f"{read(slot, 'width')} of {read(window, 'width')}")
        # It stops above the bar rather than running on to the foot of the
        # screen. The two answer to the same hand in the bottom corner, the
        # bar to movement anywhere and the column to being near the right
        # edge, so a column running the whole height meets the bar there and
        # the two are drawn over each other.
        ground = window.contentItem()
        column_foot = slot.mapToItem(ground, 0, read(slot, "height")).y()
        bar_top = bar.mapToItem(ground, 0, 0).y()
        self.check("and stops above the bar instead of running under it",
                   column_foot <= bar_top,
                   f"column reaches {column_foot}, bar begins at {bar_top}")
        write(window_page, "sideNear", False)
        settle(0.5)
        self.check("and moving away takes it off again",
                   read(slot, "opacity") == 0 and not read(slot, "enabled"),
                   f"opacity {read(slot, 'opacity')} enabled {read(slot, 'enabled')}")

        # Where the picture sits inside the page, which is what the fault
        # below moved. Read before leaving, so there is something to compare
        # the second filling of the screen against.
        first_top = shown.mapToItem(find(window, "nowPlayingStage"), 0, 0).y()

        call(window, "leaveCinema")
        settle(0.6)
        self.check("leaving puts everything back",
                   not read(window, "cinema") and read(slot, "x") > 0,
                   f"cinema {read(window, 'cinema')} x {read(slot, 'x')}")
        self.check("and the words with it",
                   read(find(window, "nowPlayingWords"), "visible") is True,
                   "words still away")
        self.check("and the column goes back beside the song",
                   read(find(window, "nowPlayingSide"), "parent")
                   is find(window, "nowPlayingSideCell"),
                   str(read(find(window, "nowPlayingSide"), "parent")))

        # And again, because this one only went wrong the second time. The
        # column holding the picture used to swap one vertical anchor for
        # another, and two bindings are evaluated one after the other, so for
        # the moment between them it carried a top AND a centre. Qt answers
        # that pair by writing the height, and an item whose height has been
        # written stops following what is inside it, so every screen after the
        # first drew the picture pushed down with a band of nothing above it.
        call(window, "enterCinema")
        settle(0.7)
        again = shown.mapToItem(find(window, "nowPlayingStage"), 0, 0).y()
        self.check("and filling the screen again puts the picture in the same "
                   "place, not lower down",
                   abs(again - first_top) < 1 and abs(again) < 1,
                   f"at {again}, was {first_top}")
        self.check("with the picture still the whole of it",
                   abs(read(shown, "height") - read(stage, "height")) < 1,
                   f"picture {read(shown, 'height')} "
                   f"of {read(stage, 'height')}")
        call(window, "leaveCinema")
        settle(0.6)

        self.recommended_tab(bridge, window)

        # ---- the ground the page carries ---------------------------------
        #
        # The page paints the window's own ground under itself and holds it
        # still against the window while it travels, so that what the page is
        # painted at any height is what the window is painted there. Painted
        # in the page's own box instead, it carried the colours of the arrived
        # page the whole way up, which on a washed theme is a band of the
        # wrong colour crossing the window with a seam along its top edge.
        #
        # Asked as a position rather than looked at, and asked again while the
        # page is moving, which is the half a transform can quietly stop
        # compensating for and the half nothing else here would notice.
        page_ground = find(window, "nowPlayingGround")
        window_ground = find(window, "windowGround")
        landed = page_ground.mapToItem(window_ground, 0, 0)
        self.check("the ground under the page is the window's own, laid over it",
                   abs(landed.x()) < 1 and abs(landed.y()) < 1
                   and abs(read(page_ground, "width") - read(window_ground, "width")) < 1
                   and abs(read(page_ground, "height") - read(window_ground, "height")) < 1,
                   f"{landed.x():.0f},{landed.y():.0f} apart, "
                   f"{read(page_ground, 'width'):.0f}x{read(page_ground, 'height'):.0f} "
                   f"against {read(window_ground, 'width'):.0f}x"
                   f"{read(window_ground, 'height'):.0f}")

        wanted_open = bool(audio._video_wanted)
        bridge.closeNowPlaying()
        # The picture travels with the page, so it is let go only once the
        # page is out of sight. Let go as the page sets off, the artwork came
        # up over the picture halfway down.
        settle(0.02)
        wanted_sliding = bool(audio._video_wanted)
        # How far down the page is, asked of the transform that moves it. The
        # page itself is never moved, so where it sits says nothing.
        moves = read(window_page, "transform")
        shift = moves.at(0) if moves is not None and moves.count() else None
        # Sampled as it drops back into the bar. A fixed wait would land on
        # one moment of the movement or on none of it, so it is asked over and
        # over and every answer has to be the same one.
        worst, moving, furthest = 0.0, 0, 0.0
        for _ in range(12):
            settle(0.04)
            at = page_ground.mapToItem(window_ground, 0, 0)
            worst = max(worst, abs(at.x()) + abs(at.y()))
            travelled = float(read(shift, "y")) if shift is not None else 0.0
            furthest = max(furthest, travelled)
            if travelled > 1:
                moving += 1
        self.check("and stays over it while the page travels", worst < 1,
                   f"{worst:.0f} px apart at the worst of {moving} samples "
                   f"taken on the way, furthest {furthest:.0f} px down")

        # The page has to be away before the queue goes, or the rows it is
        # still drawing are cancelled under it. And the view it lands on has
        # to be one that does not redraw itself when the queue changes, which
        # the music page does through the favourites.
        settle(0.8)
        self.check("the picture is wanted until the page has slid away, and not after",
                   wanted_open and wanted_sliding and not audio._video_wanted,
                   f"open {wanted_open}, sliding {wanted_sliding}, "
                   f"away {bool(audio._video_wanted)}")
        bridge.selectGroup(-1)
        settle(0.6)
        audio._queue = []
        audio._order = []
        audio._at = -1
        audio._idle = True
        audio._facts.clear()
        audio.trackChanged.emit()
        audio.stateChanged.emit()
        settle(0.8)

    def recommended_tab(self, bridge, window) -> None:
        """The tabs over the middle of the Now playing page, the picture that
        waits small in a corner of every tab but the video's, and the
        companion's tiles for the song Weave is playing.

        Nothing is asked of anybody: the answer is put where an answer would
        have been kept."""
        step("the Recommended tab")
        audio = bridge._audio
        names = ("video", "recommended", "words", "comments")
        page = find(window, "nowPlayingPage")
        tabs = [item_named(page, f"nowPlayingTab_{name}") for name in names]
        self.check("the middle has its four tabs, the video's first",
                   None not in tabs
                   and [read(tab, "text") for tab in tabs]
                   == ["Video", "Recommended", "Lyrics", "Comments"]
                   and sorted(tabs, key=lambda tab: read(tab, "x")) == tabs,
                   ", ".join(str(read(tab, "text")) for tab in tabs if tab is not None))
        # The song the walk left playing has no address, and a song with no
        # YouTube id has nothing recommended for it, so it is given one.
        playing = audio._queue[audio._at]
        playing["videoId"] = "walknowsong"
        video_id = bridge._now_video_id()
        cards = [{"video_id": f"walkrec{i:04d}", "title": f"Walk video {i}",
                  "channel": "Walk channel", "channel_id": "UC" + "w" * 22,
                  "duration": "4:00", "views": "", "age": "", "picture": ""}
                 for i in range(6)]
        bridge._companion_cache[video_id] = {
            "chips": [{"label": "Mix", "token": ""}, {"label": "All", "token": ""}],
            "cards": {"Mix": cards, "All": cards[:1]}}
        bridge.chooseCompanionChip("Mix")
        call(tabs[1], "clicked")
        settle(0.9)
        shown = find(window, "nowPlayingFrame")
        tiles = find(window, "nowPlayingRecommended")
        call(tiles, "forceLayout")
        # Drawn, not only counted. A grid with no height counts its tiles
        # and shows none of them.
        drawn = items_named_like(tiles, "nowPlayingTile")
        self.check("the Recommended tab shows the tiles for the song playing",
                   bool(video_id) and read(tiles, "visible") is True
                   and read(tiles, "count") == 6 and read(tiles, "height") > 300
                   and len([tile for tile in drawn if tile.objectName() == "nowPlayingTile"]) == 6,
                   f"{video_id!r}, {read(tiles, 'count')} tiles in {read(tiles, 'height')} px")
        self.check("and the picture waits small in its corner, its real size",
                   abs(read(shown, "width") - 320) < 1 and read(shown, "scale") == 1
                   and not read(find(window, "nowPlayingVideoPart"), "visible")
                   and read(find(window, "nowPlayingBackToVideo"), "visible") is True,
                   f"{read(shown, 'width')} wide at scale {read(shown, 'scale')}")
        slot = find(window, "nowPlayingTabPart")
        corner = shown.mapToItem(slot, 0, 0)
        self.check("at the top left of the tab",
                   abs(corner.x()) < 1 and abs(corner.y()) < 1,
                   f"at {corner.x():.0f},{corner.y():.0f}")
        held = len(audio._queue)
        # Lit for the press, since a tile goes by the bar's switch.
        audio.setPressAdds(True)
        audio._idle = False
        bridge.pressNowRecommended(1)
        audio.setPressAdds(False)
        settle(0.3)
        self.check("a tile pressed goes on the end of the queue, told to add",
                   len(audio._queue) == held + 1
                   and audio._queue[-1]["key"] == "yt:walkrec0001",
                   f"{held} then {len(audio._queue)}")
        self.check("and says it is in the queue",
                   [tile["key"] in read(bridge, "nowQueued")
                    for tile in read(bridge, "nowRecommended")]
                   == [False, True, False, False, False, False])
        # Shared from its menu, it says so on the tile and on its row of the
        # queue, and on nothing else.
        bridge.copyLink("yt:walkrec0001")
        settle(0.3)
        page = find(window, "nowPlayingPage")
        noted = {name: [read(note, "words") for note in items_named_like(page, name)
                        if read(note, "visible")] for name in ("tileNote", "queueNote")}
        self.check("a tile shared says so on it, and its row in the queue does too",
                   noted == {"tileNote": ["Copied, ready to paste"],
                             "queueNote": ["Copied, ready to paste"]}, str(noted))
        bridge._set_card_note("", "")
        menu = find(window, "companionMenu")
        write(menu, "where", "music")
        write(menu, "key", "yt:walkrec0002")
        menu.open()
        settle(0.3)
        inner = {text for name in ("companionMusicBoxMenu", "companionVideoBoxMenu")
                 for text, _ in menu_entries(find(window, name))}
        labels = [text.strip() for text, item in menu_entries(menu)
                  if text not in inner and read(item, "visible")]
        self.check("a tile's menu here is the companion's",
                   labels == ["Play next", "Play now", "Put in a box", "Put in a music box",
                              "Share"], ", ".join(labels))
        menu.close()
        write(menu, "where", "mpv")
        settle(0.2)
        # The queue beside it: the companion's rows on the page, small ones in
        # the bar's popup, one list either way.
        page_rows = [row for row in items_named_like(find(window, "nowPlayingQueue"),
                                                     "queueSongRow")
                     if row.objectName() == "queueSongRow"]
        self.check("the queue beside the page has the companion's big rows",
                   bool(page_rows) and all(abs(row.height() - 88) < 1 for row in page_rows),
                   f"{len(page_rows)} rows, {sorted({row.height() for row in page_rows})}")
        popup_rows = [row for row in items_named_like(find(window, "queuedList"),
                                                      "queueSongRow")
                      if row.objectName() == "queueSongRow"]
        self.check("and the popup over the bar keeps small ones",
                   bool(popup_rows) and all(abs(row.height() - 44) < 1 for row in popup_rows),
                   f"{len(popup_rows)} rows, {sorted({row.height() for row in popup_rows})}")
        menu = find(window, "queueEntryMenu")
        write(menu, "key", "yt:walkrec0001")
        menu.open()
        settle(0.3)
        self.check("a song in the queue can go in a box",
                   bridge._card_song("yt:walkrec0001") is not None
                   and bridge._loose_row("yt:walkrec0001") is not None)
        menu.close()
        settle(0.2)
        # The comments tab: ten more threads a press, read where they were.
        def threads(count):
            return [{"author": f"@walker{i}", "avatar": "", "text": f"Comment {i}. " * 30,
                     "likes": i, "when": "1 day ago", "pinned": False, "byUploader": False,
                     "verified": False, "replies": []} for i in range(count)]
        held_threads = (list(bridge._now_comments), bridge._now_threads, bridge._now_busy)
        bridge._now_busy = ""
        bridge._now_comments = threads(5)
        bridge._now_threads = 5
        call(tabs[3], "clicked")
        bridge._now_busy = ""
        bridge._now_comments = threads(5)
        bridge.nowChanged.emit()
        settle(0.9)
        more = item_named(page, "nowPlayingMoreComments")
        area = find(window, "nowPlayingComments")
        self.check("the comments tab offers more of them",
                   more is not None and read(more, "visible") is True
                   and read(area, "contentHeight") > read(area, "height"),
                   f"{read(area, 'contentHeight')} in {read(area, 'height')}")
        bottom = read(area, "contentHeight") - read(area, "height")
        write(area, "contentY", bottom)
        bridge._now_comments = threads(15)
        bridge._now_threads = 15
        bridge.nowChanged.emit()
        settle(0.4)
        self.check("and more arriving leaves them read where they were",
                   abs(read(area, "contentY") - bottom) < 1
                   and read(area, "contentHeight") > bottom + read(area, "height") + 100,
                   f"at {read(area, 'contentY')}, was {bottom}")
        bridge._now_comments = threads(12)
        bridge._now_threads = 25
        bridge.nowChanged.emit()
        settle(0.3)
        self.check("and an answer short of what was asked is all of them",
                   not read(more, "visible"))
        bridge._now_comments, bridge._now_threads, bridge._now_busy = held_threads
        bridge.nowChanged.emit()
        # Pressed twice, the small picture is the way back and nothing more:
        # the second press used to land on the big one and fill the screen.
        from PySide6.QtCore import QPointF
        from PySide6.QtTest import QTest

        middle = shown.mapToScene(QPointF(read(shown, "width") / 2, read(shown, "height") / 2))
        QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, middle.toPoint())
        settle(0.6)
        self.check("two presses on the small picture go back to the video and no further",
                   read(page, "tab") == "video" and not read(window, "cinema"),
                   f"tab {read(page, 'tab')}, filled {read(window, 'cinema')}")
        self.followed_words(bridge, window, tabs[2], shown)
        call(tabs[0], "clicked")
        settle(0.9)
        rest = find(window, "nowPlayingFrameSlot")
        self.check("back on the video's tab the picture is its full size again",
                   abs(read(shown, "width") - read(rest, "width")) < 1
                   and read(shown, "scale") == 1
                   and read(find(window, "nowPlayingVideoPart"), "visible") is True
                   and not read(slot, "visible"),
                   f"{read(shown, 'width')} of {read(rest, 'width')}")
        audio.removeFromQueue(len(audio._queue) - 1)
        bridge._companion_cache.pop(video_id, None)
        playing.pop("videoId", None)
        settle(0.3)

    def followed_words(self, bridge, window, tab, shown) -> None:
        """The Lyrics tab following the song: the picture where the Video tab
        has it, the line being sung under it with the next one smaller, a step
        to the next line slid up into place, and the words with no timing read
        as one block beside the picture in its corner instead.

        The words are handed over as an answer would hand them, and marked as
        asked, so pressing the tab asks nobody for anything."""
        step("the Lyrics tab")
        audio = bridge._audio
        held = (dict(bridge._now_words), set(bridge._now_read), bridge._now_busy,
                audio._pos)
        lines = [{"at": 0.0, "end": 5.0, "text": "\u266a"},
                 {"at": 5.0, "end": 9.0, "text": "First line of the walk"},
                 {"at": 9.0, "end": 14.0, "text": "Second line of the walk"},
                 {"at": 14.0, "end": 18.0, "text": "Third line of the walk"},
                 {"at": 18.0, "end": 22.0, "text": "Fourth line of the walk"}]
        answer = {"what": "words", "videoId": bridge._now_video_id(), "wordsId": "",
                  "synced": True, "text": "the walk's words", "source": "Source: the walk",
                  "lines": lines}
        bridge._now_busy = ""
        bridge._now_read.add("words")
        audio._pos = 6.0
        bridge._on_now_side(answer)
        call(tab, "clicked")
        rest = find(window, "nowPlayingFrameSlot")
        ground = window.contentItem()
        line = find(window, "nowPlayingSungLine")
        after = find(window, "nowPlayingSungNext")

        def at_rest():
            place, home = shown.mapToItem(ground, 0, 0), rest.mapToItem(ground, 0, 0)
            return (abs(read(shown, "width") - read(rest, "width")) < 1
                    and read(shown, "scale") == 1
                    and abs(place.x() - home.x()) < 1 and abs(place.y() - home.y()) < 1)
        # The picture may be in place already, and then only the fade is left.
        sung, words = find(window, "nowPlayingSung"), find(window, "nowPlayingWords")
        wait_until(lambda: at_rest() and read(sung, "opacity") == 1
                   and read(words, "opacity") == 0, 2.0)
        self.check("the Lyrics tab keeps the picture where the Video tab has it",
                   at_rest(), f"{read(shown, 'width')} of {read(rest, 'width')} at scale "
                              f"{read(shown, 'scale')}")
        self.check("with the line being sung under it and the next one smaller",
                   read(sung, "visible") is True
                   and read(line, "text") == "First line of the walk"
                   and read(after, "text") == "Second line of the walk"
                   and read(after, "font").pixelSize() < read(line, "font").pixelSize()
                   and line.mapToItem(ground, 0, 0).y()
                   > rest.mapToItem(ground, 0, read(rest, "height")).y(),
                   f"{read(line, 'text')!r} then {read(after, 'text')!r}")
        self.check("and the title and description out of the way",
                   read(words, "opacity") == 0 and not read(words, "enabled"))
        grew = []
        line.scaleChanged.connect(lambda: grew.append(line.scale()))
        audio._pos = 10.0
        bridge._follow_words()
        wait_until(lambda: read(line, "scale") == 1 and read(line, "y") == 0
                   and read(after, "opacity") == 1, 2.0)
        self.check("the next line slides up into place",
                   read(line, "text") == "Second line of the walk"
                   and read(after, "text") == "Third line of the walk"
                   and bool(grew) and min(grew) < 0.9 and read(line, "scale") == 1,
                   f"{read(line, 'text')!r}, grew from {min(grew) if grew else 'nothing'}")
        grew.clear()
        audio._pos = 19.0
        bridge._follow_words()
        settle(0.4)
        self.check("and a seek further on puts the line there at once",
                   read(line, "text") == "Fourth line of the walk"
                   and read(after, "text") == "" and not grew,
                   f"{read(line, 'text')!r}, {len(grew)} steps of growing")
        bridge._on_now_side(dict(answer, synced=False, lines=[], text="one\ntwo"))
        wait_until(lambda: abs(read(shown, "width") - 320) < 1, 2.0)
        self.check("words with no timing are a block beside the picture in its corner",
                   abs(read(shown, "width") - 320) < 1
                   and read(find(window, "nowPlayingLyrics"), "visible") is True,
                   f"{read(shown, 'width')} wide")
        bridge._on_now_side(dict(answer, synced=True, lines=[], text=""))
        wait_until(at_rest, 2.0)
        self.check("and a song with none keeps the picture big and says so",
                   at_rest() and read(item_named(window.contentItem(), "nowPlayingSungNone"),
                                      "visible") is True)
        bridge._now_words, bridge._now_read, bridge._now_busy, audio._pos = held
        bridge._set_now_lines([])
        bridge.nowChanged.emit()

    def layers(self, bridge, window) -> None:
        step("the layers")
        """What the Now playing page is drawn over, and what it is drawn under.

        Checked as numbers rather than by eye, because the fault it guards
        against is invisible at rest: the page only meets the view behind it
        while it is moving, and it landed in the right place every time.
        """
        slot = read(find(window, "nowPlayingSlot"), "z")
        for name in ("grid", "detailPanel", "musicView", "settingsView"):
            under = find(window, name)
            if under is None:
                continue
            self.check(f"the page is drawn over {name}", slot > read(under, "z"),
                       f"{slot} against {read(under, 'z')}")
        bar = read(find(window, "miniPlayer"), "z")
        self.check("and under the music bar, which is what it comes out from "
                   "behind", slot < bar, f"{slot} against {bar}")

    def space_bar(self, bridge, window) -> None:
        """The space bar stops and starts the music from anywhere, and is a
        space where something is being typed into.

        Driven with a real key rather than by calling the slot, because the
        thing that can be wrong here is which item the key reaches, and a call
        proves nothing about that.
        """
        from PySide6.QtTest import QTest

        step("the space bar")
        # Off the music page first. Putting a queue up and taking it down
        # tells the window the favourites have changed, which rebuilds the
        # shelves, and rebuilding a model while a row is still being built is
        # what leaves a delegate cancelled at an index that has gone.
        bridge.selectGroup(-1)
        settle(0.6)
        audio = bridge._audio
        audio._queue = [{"key": "yt:spacebaraaa", "title": "One", "url": "",
                         "artist": "Somebody", "thumbnail": artwork_file(),
                         "live": False, "duration_s": 213}]
        audio._order = [0]
        audio._at = 0
        audio._idle = False
        audio._paused = True
        audio.trackChanged.emit()
        audio.stateChanged.emit()
        # Long enough for every view that draws a queue to have finished
        # building its rows. Replacing a model while one is still being built
        # is what QML calls DelegateModel::cancel, and the runner is slow
        # enough to be caught at it where this machine never is.
        settle(0.8)

        call(window.contentItem(), "forceActiveFocus")
        settle(0.2)
        QTest.keyClick(window, Qt.Key_Space)
        # The music comes up on a fade, which is a run of timers with a quiet
        # loop between them, so this asks rather than counting.
        wait_until(lambda: bool(read(audio, "playing")), 5.0)
        self.check("the space bar starts the music from anywhere",
                   bool(read(audio, "playing")))

        # Stopping is a fade rather than a cut, so it is not paused for the
        # half second the fade takes.
        QTest.keyClick(window, Qt.Key_Space)
        settle(1.2)
        self.check("and stops it again", not read(audio, "playing"))

        field = find(window, "searchField")
        call(field, "forceActiveFocus")
        settle(0.2)
        QTest.keyClick(window, Qt.Key_Space)
        settle(0.4)
        self.check("but in the search box it is a space",
                   not read(audio, "playing") and " " in str(read(field, "text")),
                   f"box {read(field, 'text')!r}, playing {read(audio, 'playing')}")
        write(field, "text", "")

        # A press anywhere else takes the typing away from the box, so the key
        # is the music's again; a card takes no focus of its own and the box
        # used to keep it. Offscreen has no pointer, so the press is handed to
        # what the window's two press watches call with it.
        from PySide6.QtCore import QPointF
        from PySide6.QtQml import QQmlExpression, qmlContext

        def pressed_on(item) -> str:
            spot = item.mapToScene(QPointF(float(read(item, "width")) / 2,
                                           float(read(item, "height")) / 2))
            asked = QQmlExpression(qmlContext(window), window,
                                   f"root.letGoOfTyping(Qt.point({spot.x()}, {spot.y()}))")
            asked.evaluate()
            return asked.error().toString() if asked.hasError() else ""

        call(field, "forceActiveFocus")
        settle(0.2)
        trouble = pressed_on(field)
        settle(0.2)
        self.check("a press on the search box leaves the typing in it",
                   not trouble and read(window, "typingSomewhere") is True, trouble)
        trouble = pressed_on(find(window, "grid"))
        settle(0.2)
        QTest.keyClick(window, Qt.Key_Space)
        wait_until(lambda: bool(read(audio, "playing")), 5.0)
        self.check("a press anywhere else takes it away, and the space bar is the music's again",
                   not trouble and bool(read(audio, "playing"))
                   and str(read(field, "text")) == "",
                   trouble or f"box {read(field, 'text')!r}, playing {read(audio, 'playing')}")
        QTest.keyClick(window, Qt.Key_Space)
        settle(1.2)

        call(window.contentItem(), "forceActiveFocus")
        # The queue stays up for the page below, which is about the song it
        # holds. It is taken down once, there.
        settle(0.3)

    def music(self, bridge, window) -> None:
        """The music page: two rows a section, the page behind it, and a
        picture everywhere a track is drawn."""
        step("the music page")
        bridge.showMusic()
        settle(0.6)
        shelves = read(bridge, "musicShelves")
        total = len(shelves[0]["items"]) if shelves else 0
        self.check("the music page has its sections", total > 0, f"{total} entries")

        # Two rows from edge to edge, and the button that opens the rest.
        shelves_area = find(window, "shelfArea")
        tiles = visible_children(item_named(shelves_area, "shelfRow0"))
        more = item_named(shelves_area, "seeAll0")
        row = item_named(shelves_area, "shelfRow0")
        edge = max(read(tile, "x") + read(tile, "width") for tile in tiles)
        self.check("a section is cut to two rows", 0 < len(tiles) < total
                   and len({read(tile, "y") for tile in tiles}) == 2,
                   f"{len(tiles)} tiles of {total}")
        self.check("which fills the page from edge to edge, in the shape of a video",
                   0 <= read(row, "width") - edge < len(tiles)
                   and abs(read(tiles[0], "width") * 9 / 16 - read(tiles[0], "height")) < 1,
                   f"to {edge:.0f} of {read(row, 'width'):.0f}, "
                   f"{read(tiles[0], 'width'):.0f} by {read(tiles[0], 'height'):.0f}")
        self.check("with a See all beside its heading",
                   more is not None and bool(read(more, "visible"))
                   and str(read(more, "text")) == f"See all {total}")
        out_of_sight = [tile for tile in row.childItems()
                        if read(tile, "title") and not read(tile, "visible")]
        self.check("and what does not fit asks for no picture",
                   bool(out_of_sight) and not any(str(read(tile, "picture"))
                                                  for tile in out_of_sight),
                   f"{len(out_of_sight)} out of sight")
        pictures = [str(read(tile, "picture")) for tile in tiles
                    if read(tile, "picture") is not None]
        self.check("the tiles carry a picture", bool(pictures) and all(pictures),
                   f"{len(pictures)} of {len(tiles)}")

        # The whole section, and a place the mouse buttons walk off again.
        bridge.openShelf(0)
        settle(0.5)
        page = find(window, "shelfPage")
        shown = visible_children(find(window, "shelfPageFlow"))
        self.check("See all opens the whole section",
                   bool(read(page, "visible")) and len(shown) == total,
                   f"{len(shown)} of {total}")
        bridge.goBack()
        settle(0.4)
        self.check("walking back leaves the section page", not read(page, "visible"))

        # The button above a section goes to the shelves, never one step back,
        # since one step back from a list reached again later is whatever page
        # was open in between.
        bridge.openShelf(0)
        settle(0.4)
        home = find(window, "musicHomeButton")
        self.check("a section offers the way back to the shelves",
                   home is not None and bool(read(home, "visible"))
                   and read(home, "text") == "Back to music")
        call(home, "clicked")
        settle(0.4)
        self.check("and it lands on the shelves",
                   not read(page, "visible") and read(bridge, "viewKind") == "music")

        # A song can be watched as the video it is, last in its menu.
        song_menu = find(window, "songMenu")
        song_menu.open()
        settle(0.3)
        offered = [text.strip() for text, _ in menu_entries(song_menu)]
        self.check("a song offers to be watched in mpv",
                   bool(offered) and offered[-1] == "Watch in mpv", ", ".join(offered))
        song_menu.close()
        settle(0.2)

        # Pressing a song fills the queue and opens nothing. Offline the
        # station never arrives, which is the point: the decision not to open
        # a list is taken when the tile is pressed, not when rows land.
        steps_before = bool(read(bridge, "canGoBack"))
        bridge.playShelfItem(0, 0)
        settle(0.4)
        self.check("pressing a song opens no list",
                   not read(find(window, "musicResultsList"), "visible")
                   and read(bridge, "viewKind") == "music")
        self.check("and takes no step to walk back from",
                   bool(read(bridge, "canGoBack")) == steps_before)

        # A queue with a picture in it, which is the third place one was lost.
        art = artwork_file()
        bridge._audio.play_items([
            {"key": f"yt:smoketrack{i:02d}", "title": f"Track {i}", "artist": "Someone",
             "thumbnail": art, "live": False, "url": f"https://example.invalid/{i}"}
            for i in range(3)])
        settle(0.5)
        queued = read(bridge._audio, "queue")
        self.check("the queue holds the tracks with their pictures",
                   len(queued) == 3 and all(row["thumbnail"] == art for row in queued),
                   f"{len(queued)} queued")
        self.check("the player draws the artwork beside what is playing",
                   source_of(find(window, "nowPlayingArt")) == art,
                   source_of(find(window, "nowPlayingArt")))

        # With the bar told to add, a press goes behind what plays. Told not
        # to, it takes over, which the press above showed.
        adds = find(window, "pressAddsButton")
        call(adds, "clicked")
        settle(0.2)
        # Offline none of them can play, and a press behind a player that has
        # stopped plays, so it is told that one is.
        bridge._audio._idle = False
        bridge.playShelfItem(0, 4)
        settle(0.3)
        queued = [row["title"] for row in read(bridge._audio, "queue")]
        self.check("with Add to queue lit, a song pressed goes on the end",
                   bool(read(adds, "accent")) and queued == ["Track 0", "Track 1", "Track 2",
                                                             "Track 4"],
                   ", ".join(queued))
        bridge._audio.removeFromQueue(3)
        call(adds, "clicked")
        settle(0.2)
        self.check("and it goes out again", not bool(read(adds, "accent"))
                   and len(read(bridge._audio, "queue")) == 3)

        # The play button on the middle of the bar, wherever the words and the
        # settings either side of it end. A window too narrow for that pushes
        # the buttons left until they keep their distance from the settings,
        # and how narrow that is depends on the font the machine draws the
        # settings' words in: a runner's wider font took three pixels more.
        from PySide6.QtCore import QPointF
        play = find(window, "playButton")
        transport = find(window, "musicTransport")
        settings = find(window, "musicSettings")
        middle = play.mapToScene(QPointF(float(read(play, "width")) / 2, 0)).x()
        half = float(read(window, "width")) / 2
        gap = (settings.mapToScene(QPointF(0, 0)).x()
               - transport.mapToScene(QPointF(float(read(transport, "width")), 0)).x())
        self.check("the play button sits on the middle of the music bar, "
                   "or as near it as the settings leave room for",
                   abs(middle - half) < 1.5 if gap > 25 else (abs(gap - 24) < 1 and middle < half),
                   f"{middle:.1f} of {half:.1f}, {gap:.0f} px clear of the settings")

        # What was painted, rather than what a binding says. A picture that is
        # bound and never drawn is the fault being guarded against.
        if self.shot:
            self.check("music page written", screenshot(window, shot_beside(self.shot, "music")))
        # Asked repeatedly rather than after a guess. The picture is fetched
        # and decoded off this thread, so the loop goes quiet while it happens
        # and a settle is over before the first pixel of it exists.
        drawn = 0

        def painted() -> bool:
            nonlocal drawn
            drawn = colour_count(window.grabWindow(), ARTWORK)
            return drawn > 0

        wait_until(painted, 5.0)
        self.check("the artwork is on the screen", drawn > 0, f"{drawn} pixels")

        popup = find(window, "upNext")
        call(popup, "open")
        settle(0.5)
        rows = read(find(window, "queuedList"), "count")
        in_queue = colour_count(window.grabWindow(), ARTWORK)
        self.check("the queue lists what is coming", rows == 3, f"{rows} rows")
        clear = find(window, "queueClearButton")
        self.check("the queue offers to clear it",
                   clear is not None and bool(read(clear, "visible"))
                   and read(clear, "text") == "Clear")
        self.check("with a picture on every row", in_queue > drawn,
                   f"{in_queue} pixels against {drawn} with the queue shut")
        if self.shot:
            self.check("queue written", screenshot(window, shot_beside(self.shot, "queue")))
        call(popup, "close")
        settle(0.3)
        # Left on the feed, so what follows this starts where it always did.
        bridge.selectGroup(-1)
        settle(0.3)

    def starting(self, bridge, window) -> None:
        """A press has to say something before mpv has a window.

        It is said on the thumbnail that was pressed, so the answer is where
        the eye already is, and the bottom of the window says nothing about
        playing any more.
        """
        # Back on the feed, since the walk arrives here from the settings page
        # and a hidden grid lays out no cards at all.
        bridge.selectGroup(-1)
        settle(0.4)
        # Emptied so the check below is about this press and not about whatever
        # an earlier step left behind.
        bridge._set_notice("")
        grid = find(window, "grid")
        key = read(bridge, "startingKey")
        self.check("nothing is starting to begin with", key == "", key)
        cards = visible_children(read(grid, "contentItem"))
        wash = next((found for found in (item_named(card, "startingWash") for card in cards)
                     if found is not None), None)
        self.check("a card carries the mpv chip", wash is not None)
        self.check("and it is not drawn while nothing starts",
                   wash is not None and not read(wash, "visible"))

        # Which answer is right depends on the machine. mpv is what a video is
        # handed to, so where there is none there is nothing to start and the
        # press correctly marks nothing. Asked of the player rather than of
        # PATH, since a configured command and the wrapper are both answers
        # PATH does not have.
        playable = getattr(bridge._player, "_error", None) is None
        bridge.play("yt:smokevid005")
        settle(0.4)
        washes = [found for found in
                  (item_named(card, "startingWash")
                   for card in visible_children(read(grid, "contentItem")))
                  if found is not None and read(found, "visible")]
        if playable:
            self.check("pressing a card marks it as starting",
                       read(bridge, "startingKey") == "yt:smokevid005",
                       str(read(bridge, "startingKey")))
            self.check("the chip is drawn on exactly one card", len(washes) == 1,
                       f"{len(washes)} of them")
        else:
            self.check("with no mpv on the machine, a press marks nothing",
                       read(bridge, "startingKey") == "" and not washes,
                       f"key {read(bridge, 'startingKey')!r}, {len(washes)} chips")
        self.check("and the bottom of the window says nothing",
                   read(bridge, "notice") == "", str(read(bridge, "notice")))
        if self.shot:
            self.check("starting written", screenshot(window, shot_beside(self.shot, "starting")))

        # mpv never arriving must not leave it there.
        bridge._on_player_failed("mpv is not installed")
        settle(0.3)
        self.check("a failure takes the chip away", read(bridge, "startingKey") == "",
                   str(read(bridge, "startingKey")))

        # Sharing is said on the card too, in the same place and the same
        # shape, since a copied address leaves nothing else on screen. The
        # clipboard written here is the offscreen platform's own.
        from weave.ui.bridge import COPIED_NOTE

        bridge.copyLink("yt:smokevid005")
        settle(0.3)
        noted = [found for found in
                 (item_named(card, "startingWash")
                  for card in visible_children(read(grid, "contentItem")))
                 if found is not None and read(found, "visible")]
        words = item_named(noted[0], "startingWord") if noted else None
        self.check("sharing a card says so on that card and no other",
                   len(noted) == 1 and words is not None
                   and str(read(words, "text")) == COPIED_NOTE,
                   f"{len(noted)} cards, "
                   f"{read(words, 'text') if words is not None else 'no words'}")
        self.check("and not at the foot of the window",
                   read(bridge, "notice") == "", str(read(bridge, "notice")))
        self.check("and it goes again by itself",
                   bridge._card_note_timer.isActive()
                   and bridge._card_note_timer.interval() == 3000,
                   f"active {bridge._card_note_timer.isActive()}")
        bridge._set_card_note("", "")
        settle(0.2)

    def a_stream_that_ended(self, bridge, window) -> None:
        """A card that says live about a broadcast which has finished.

        A card says live because something said so when it was last asked, and
        nothing asks again until the next round reaches that video. Pressing
        one is what finds out, so the answer has to reach the card as well as
        the person: the badge goes and the bottom of the window says why
        nothing is playing.

        The question itself is a request and the walk is offline, so the
        answer is handed over here rather than asked for. What is checked is
        what the answer does.
        """
        from weave import paths
        from weave.db import Database, VideoRow

        step("a stream that has ended")
        grid = find(window, "grid")
        gone = "yt:smokelive01"
        db = Database(paths.DB_FILE)
        db.upsert_videos([VideoRow("youtube", "smokelive01", "yt:UCsmokesmokesmokesmokes1",
                                   "A broadcast", published_at=1_700_000_600,
                                   live_status="is_live")])
        db.set_live_state(gone, 40, True)
        db.close()
        # Read again rather than selected again. The walk is already on All by
        # now, and selecting the view it is on is a no op, so nothing would be
        # read back and the new row would not be in the grid at all.
        bridge.reload()
        settle(0.5)
        call(grid, "forceLayout")
        settle(0.3)

        def badges():
            return [found for found in
                    (item_named(card, "streamBadge")
                     for card in visible_children(read(grid, "contentItem")))
                    if found is not None and read(found, "visible")]

        was_live = len(badges())
        row = bridge._model.row_for_key(gone) or {}
        self.check("the card says it is live", bool(row.get("isLive")),
                   f"live {row.get('isLive')}")

        bridge._set_notice("")
        # What the worker writes before it answers, done here because the
        # question it asks is a request and this walk is offline.
        db = Database(paths.DB_FILE)
        db.set_live_state(gone, None, False)
        db.close()
        bridge._pending_play = (gone, "https://example/watch", "A broadcast", False)
        bridge._on_stream_checked(gone, False, False)
        settle(0.6)
        call(grid, "forceLayout")
        settle(0.3)

        row = bridge._model.row_for_key(gone) or {}
        self.check("and after the answer it does not",
                   not row.get("isLive") and row.get("wasLive"),
                   f"live {row.get('isLive')} was {row.get('wasLive')}")
        self.check("the card wears the mark of a stream that has been",
                   len(badges()) == was_live + 1,
                   f"{len(badges())} against {was_live} before")
        self.check("and the bottom of the window says why nothing is playing",
                   "ended" in str(read(bridge, "notice")), str(read(bridge, "notice")))
        self.check("with nothing left saying it is on its way",
                   read(bridge, "startingKey") == "", str(read(bridge, "startingKey")))
        bridge._set_notice("")

        # Taken out again. Everything below counts the feed, and a step that
        # leaves a video behind quietly breaks whatever counts next.
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("DELETE FROM videos WHERE key=?", (gone,))
        db.close()
        bridge.reload()
        settle(0.5)

        self.a_suggested_stream_that_ended(bridge, window)

    def a_suggested_stream_that_ended(self, bridge, window) -> None:
        """The same answer, on the suggestions page, where it was wrong.

        A suggestion is usually a channel nobody follows, so the video is not
        in `videos` at all and correcting it there reached nothing the card
        reads. It is said on the cached row as well now.

        And the page must survive being told. Reading the rows again is a
        database read and not a request, and a list of the same keys reaches
        the grid as a change to the rows that differ rather than as a fresh
        model, so nothing is fetched, nothing is lost and the page does not
        move under the hand. That is what the last two checks are about.
        """
        from weave import paths
        from weave.db import Database

        step("a suggested stream that has ended")
        gone = "yt:smokelive02"
        db = Database(paths.DB_FILE)
        db.replace_cached(db.RECOMMENDED, [
            {"ext_id": "smokelive02", "title": "A suggested broadcast",
             "channel_name": "Somebody", "channel_ext_id": "UC" + "s" * 22,
             "live_status": "is_live"},
            *[{"ext_id": f"smokesugg{i:02d}", "title": f"Suggestion {i}",
               "channel_name": "Somebody", "channel_ext_id": "UC" + "s" * 22,
               "duration_s": 300} for i in range(30)],
        ])
        db.close()
        bridge.showRecommended()
        settle(0.7)
        grid = find(window, "grid")
        wait_until(lambda: read(grid, "count") > 30, 4.0)
        call(grid, "forceLayout")
        settle(0.3)

        before_count = read(grid, "count")
        write(grid, "contentY", 200.0)
        settle(0.4)
        before_where = read(grid, "contentY")
        row = bridge._model.row_for_key(gone) or {}
        self.check("a suggested stream says it is live", bool(row.get("isLive")),
                   f"live {row.get('isLive')}")

        db = Database(paths.DB_FILE)
        db.set_live_state(gone, None, False)
        db.close()
        bridge._set_notice("")
        bridge._pending_play = (gone, "https://example/watch", "A suggested broadcast", False)
        bridge._on_stream_checked(gone, False, False)
        settle(0.6)

        row = bridge._model.row_for_key(gone) or {}
        self.check("and after the answer the suggestion does not",
                   not row.get("isLive") and row.get("wasLive"),
                   f"live {row.get('isLive')} was {row.get('wasLive')}")
        self.check("the rest of the suggestions are all still there",
                   read(grid, "count") == before_count,
                   f"{read(grid, 'count')} against {before_count}")
        self.check("and the page has not moved under the hand",
                   abs(read(grid, "contentY") - before_where) < 1,
                   f"{before_where:.0f} to {read(grid, 'contentY'):.0f}")

        bridge._set_notice("")
        db = Database(paths.DB_FILE)
        db.replace_cached(db.RECOMMENDED, [])
        db.close()
        bridge.selectGroup(-1)
        settle(0.5)

    def hiding(self, bridge, window) -> None:
        """Taking a card out of sight, and getting it back.

        Hidden is not deleted. What is checked is that the card leaves the
        feed, that the settings page offers it back by name, and that bringing
        it back puts it where it was. The press itself is made through the
        bridge rather than through the menu, since the offscreen platform
        delivers no clicks, but the entry is read off the real menu so that an
        entry nobody can reach would still be caught.
        """
        from weave import paths
        from weave.db import Database

        step("hiding a video")
        bridge.selectGroup(-1)
        settle(0.5)
        grid = find(window, "grid")
        call(grid, "forceLayout")
        settle(0.2)
        before = read(grid, "count")

        menu = find(window, "videoMenu")
        menu.open()
        settle(0.3)
        # The music boxes are a menu inside this one, and their entries are
        # found under it as well. Only the entry that opens them counts here.
        inner = {text for name in ("cardMusicBoxMenu", "cardVideoBoxMenu", "cardGroupMenu")
                 for text, _ in menu_entries(find(window, name))}
        labels = [text.strip() for text, _ in menu_entries(menu) if text not in inner]
        self.check("the video menu offers to hide it",
                   "Hide this video" in labels, ", ".join(labels))
        # The order of that menu is a decision, not an accident: what a press
        # does most often is at the top and the boxes stay at the foot.
        # Then the other place a video can play, which depends on where videos
        # play on the machine running this, after the window's queue, which is
        # there only where videos play in the window. Above them all, the
        # place videos play, drawn only where a press listens.
        # Waiting for a stream and the reminder come after them, and are drawn
        # only on a stream that has not begun.
        wanted = ["Play in ", "Play next", "Add to queue", "Play in ", "Open in ", "Open in ",
                  "Rem", "Hide this video", "Mark as", "Put channel in a group", "Put in a box", "Put in a music box",
                  "Share"]
        first = labels[:len(wanted)]
        self.check("and its entries are in the order they were asked for",
                   all(want in got for want, got in zip(wanted, first)),
                   ", ".join(first))
        queueing = [read(find(window, name), "visible")
                    for name in ("playNextEntry", "addToQueueEntry")]
        self.check("and it queues in the window only where videos play there",
                   queueing == [bridge.videosInWeave] * 2, str(queueing))
        self.check("and a press plays the video here, so the menu does not offer it",
                   read(find(window, "playHereEntry"), "visible") is False)
        menu.close()
        settle(0.2)

        key = bridge._model.key_at(0)
        # A seeded video has no picture, and what is kept about a hidden one
        # is worth checking. An address that never answers is how pictures are
        # seeded everywhere in this walk: geometry is what is being measured.
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE videos SET thumbnail_url=? WHERE key=?",
                         ("https://pictures.invalid/hidden.jpg", key))
        db.close()
        bridge.reload()
        settle(0.4)
        bridge.hideVideo(key)
        settle(0.6)
        call(grid, "forceLayout")
        settle(0.2)
        self.check("hiding one takes it out of the feed",
                   read(grid, "count") == before - 1 and bridge._model.row_for_key(key) is None,
                   f"{read(grid, 'count')} against {before}")
        self.check("and the window says where it went",
                   "Settings" in str(read(bridge, "notice")), str(read(bridge, "notice")))

        bridge.showSettings()
        settle(0.7)
        said = find(window, "hiddenCount")
        self.check("the settings page counts what is hidden",
                   said is not None and "1 video is hidden" in str(read(said, "text")),
                   str(read(said, "text")) if said is not None else "no line")
        self.check("and offers the window that holds them",
                   find(window, "openHidden") is not None)
        self.check("with the picture it had, stored plain",
                   str(read(bridge, "hiddenVideos")[0]["thumbnail"]).endswith(
                       "https://pictures.invalid/hidden.jpg"),
                   str(read(bridge, "hiddenVideos")[0]["thumbnail"]))

        # The list itself is a window now, so the page it was on stays about
        # ceilings and caches.
        held = find(window, "hiddenVideosWindow")
        call(held, "open")
        settle(0.5)
        listed = find(window, "hiddenVideos")
        self.check("the window lists what is hidden",
                   listed is not None and bool(read(held, "visible"))
                   and read(listed, "count") == 1,
                   f"count {read(listed, 'count')}" if listed is not None else "no list")

        # A list of several hundred is searched rather than read through, and
        # what is typed has to be able to find nothing as well as something.
        search = find(window, "hiddenSearchField")
        title = str(read(bridge, "hiddenVideos")[0]["title"])
        write(search, "text", "nothing is called this")
        settle(0.3)
        nothing = find(window, "hiddenNothing")
        self.check("a search that matches nothing says so",
                   read(listed, "count") == 0 and bool(read(nothing, "visible")),
                   f"count {read(listed, 'count')}")
        write(search, "text", title[:6])
        settle(0.3)
        self.check("and one that matches finds it",
                   read(listed, "count") == 1, f"count {read(listed, 'count')}")
        write(search, "text", "")
        settle(0.2)
        call(held, "close")
        settle(0.3)

        bridge.unhideVideo(key)
        settle(0.5)
        self.check("bringing it back empties the list",
                   read(bridge, "hiddenCount") == 0,
                   f"{read(bridge, 'hiddenCount')} left")
        bridge.selectGroup(-1)
        settle(0.6)
        call(grid, "forceLayout")
        settle(0.2)
        self.check("and puts the card back where it was",
                   read(grid, "count") == before
                   and bridge._model.row_for_key(key) is not None,
                   f"{read(grid, 'count')} against {before}")
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE videos SET thumbnail_url=NULL WHERE key=?", (key,))
        db.close()
        bridge.reload()
        settle(0.3)
        bridge._set_notice("")

    def panel_scale(self, bridge, window) -> None:
        """The panel is dragged wider to read it, so what is in it grows.

        A wider panel that kept eleven pixel text only fitted more of the same
        squint. The narrowest it goes is the size it has always been, on
        purpose: that size was right for that width, and only the widening
        needed an answer.
        """
        step("the panel grows with the panel")
        was = read(bridge, "panelWidth")
        bridge.selectGroup(-1)
        settle(0.4)
        key = bridge._model.key_at(0)
        bridge.openDetail(key)
        # Settled first. Opening one asks for its comments, that ask fails
        # offline, and the failure empties the list, so comments put in before
        # it answered would be thrown away again.
        settle(0.8)
        # Comments of this shape rather than real ones, since what is measured
        # is how big they are drawn and the walk is offline.
        from weave.imagecache import qml_source

        bridge._detail_comments = [{
            "author": "Somebody", "text": "A comment long enough to wrap over a line.",
            "when": "2 days ago", "likes": 12,
            "avatar": qml_source("https://pictures.invalid/a.jpg"),
            "pinned": False, "byUploader": False,
            "replies": [{
                "author": "Somebody else", "text": "An answer to it.",
                "when": "1 day ago", "likes": 2,
                "avatar": qml_source("https://pictures.invalid/b.jpg"),
                "pinned": False, "byUploader": False,
            }],
        }]
        bridge._detail_loading = False
        bridge.detailChanged.emit()
        settle(0.7)

        panel = find(window, "detailPanel")
        bridge.setPanelWidth(300)
        settle(0.5)
        title = find(window, "detailTitle")
        # A Repeater's delegates are not QObject children of anything, so the
        # comment has to be looked for in the visual tree.
        words = item_named(window.contentItem(), "commentText")
        self.check("the panel draws a title and a comment",
                   title is not None and words is not None,
                   f"title {'yes' if title else 'no'}, comment {'yes' if words else 'no'}, "
                   f"open {read(bridge, 'detailOpen')}, "
                   f"comments {len(read(bridge, 'detailComments'))}")
        if title is None or words is None:
            bridge.setPanelWidth(was)
            bridge.closeDetail()
            return
        # The picture at the top is the video's card in the panel, so a right
        # press on it opens the menu a card has, about this video.
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtTest import QTest

        picture = find(window, "detailPicture")
        menu = find(window, "videoMenu")
        write(window, "menuKey", "")
        at = picture.mapToScene(QPointF(read(picture, "width") / 2,
                                        read(picture, "height") / 2))
        QTest.mouseClick(window, Qt.RightButton, Qt.NoModifier,
                         QPoint(round(at.x()), round(at.y())))
        settle(0.4)
        self.check("a right press on the panel's picture opens the card's menu for it",
                   bool(read(menu, "opened")) and read(window, "menuKey") == key,
                   f"open {read(menu, 'opened')}, about {read(window, 'menuKey')}")
        menu.close()
        settle(0.2)
        # Copying from it says so on this picture, since the card may be on
        # another page by now, and about no other video.
        note = item_named(picture, "detailNote")
        quiet = bool(read(note, "visible"))
        bridge.copyLink(key)
        settle(0.2)
        said_so = bool(read(note, "visible")) and str(read(note, "words"))
        bridge._set_card_note("yt:someoneelse", "Copied, ready to paste")
        settle(0.2)
        self.check("a link copied from it is said on the panel's picture",
                   not quiet and said_so == "Copied, ready to paste"
                   and not read(note, "visible"), f"{quiet}, {said_so!r}")
        bridge._set_card_note("", "")
        # A reply starts where the words it answers start, past that
        # comment's picture, so the two cannot be read as one list. At the old
        # eighteen pixels its picture sat half under its parent's.
        # Looked for inside the panel only. The Now playing page draws its own
        # comments with the same component, and one of those, hidden behind a
        # closed page, is what a search of the whole window can find first.
        said = items_named_like(panel, "commentText")
        if len(said) >= 2:
            parent_x = said[0].mapToItem(panel, 0, 0).x()
            reply_picture_x = find_reply_left(said[1], panel)
            self.check("a reply begins where the words it answers begin",
                       abs(reply_picture_x - parent_x) < 1,
                       f"reply {reply_picture_x:.0f} words {parent_x:.0f}")
        else:
            self.check("a reply begins where the words it answers begin", False,
                       f"{len(said)} comments drawn")
        # Found afresh on every look. The panel's own reading of the comments
        # can answer late on a busy machine and build the threads again, and
        # a line held from before that belongs to a delegate on its way out.
        def drawn_line():
            found = item_named(panel, "commentThreadLine")
            return found if found is not None and read(found, "visible") is True \
                and read(found, "height") > 0 else None

        wait_until(lambda: drawn_line() is not None, 3.0)
        line = item_named(panel, "commentThreadLine")
        self.check("and a line runs down beside the replies",
                   drawn_line() is not None,
                   "none" if line is None
                   else f"visible {read(line, 'visible')} height {read(line, 'height')}")
        # Before the call answers, the description and the comments are both
        # being waited for, and the heading says so.
        bridge._detail_loading = True
        bridge.detailChanged.emit()
        settle(0.2)
        heading = find(window, "detailCommentsHeading")
        self.check("before it answers, the heading waits for both",
                   str(read(heading, "text")) == "Loading description and comments",
                   str(read(heading, "text")))
        bridge._detail_loading = False
        bridge.detailChanged.emit()
        settle(0.2)
        # The description, above the comments. Three lines at rest with a way
        # to the rest, and a time in it is something to press only while mpv
        # is playing this very video.
        long_words = ("First line of it.\n0:00 Opening\n3:25 The middle\n"
                      + "More about how it was made and who helped. " * 12)
        bridge._keep_extra(key, {"description": long_words, "duration_s": 600})
        bridge.detailChanged.emit()
        settle(0.4)
        box = find(window, "detailDescriptionBox")
        told = find(window, "detailDescription")
        more = find(window, "detailDescriptionMore")
        heading = find(window, "detailCommentsHeading")
        bridge._detail_loading = True
        bridge.detailChanged.emit()
        settle(0.2)
        self.check("while more comments load under a description, only they are named",
                   str(read(heading, "text")) == "Loading comments", str(read(heading, "text")))
        bridge._detail_loading = False
        bridge.detailChanged.emit()
        settle(0.2)
        self.check("the description is above the comments, three lines at rest",
                   box is not None and read(box, "visible") is True
                   and read(told, "lineCount") == 3 and read(told, "truncated") is True
                   and read(more, "visible") is True,
                   "missing" if box is None else
                   f"{read(told, 'lineCount')} lines, more {read(more, 'visible')}")
        write(box, "open", True)
        settle(0.3)
        self.check("and all of it once opened, with a way to close it",
                   read(told, "truncated") is False and read(told, "lineCount") > 3
                   and str(read(more, "text")) == "Show less",
                   f"{read(told, 'lineCount')} lines, {read(more, 'text')}")
        write(box, "open", False)
        self.check("a time in it is plain while mpv plays something else",
                   "weave-seek:" not in str(read(told, "text")))
        bridge._mpv_key = key
        bridge.detailChanged.emit()
        settle(0.2)
        self.check("and pressable while mpv plays this video",
                   'href="weave-seek:205"' in str(read(told, "text")),
                   str(read(told, "text"))[:120])
        bridge._mpv_key = ""
        bridge.detailChanged.emit()
        settle(0.2)
        narrow_title = float(read(title, "font.pixelSize"))
        narrow_words = float(read(words, "font.pixelSize"))
        self.check("at its narrowest it is the size it always was",
                   narrow_title == 15 and narrow_words == 12,
                   f"title {narrow_title:.0f} comment {narrow_words:.0f}")

        bridge.setPanelWidth(560)
        settle(0.6)
        wide_title = float(read(title, "font.pixelSize"))
        wide_words = float(read(words, "font.pixelSize"))
        self.check("and pulled wide everything in it is bigger",
                   wide_title > narrow_title and wide_words > narrow_words,
                   f"title {narrow_title:.0f} to {wide_title:.0f}, "
                   f"comment {narrow_words:.0f} to {wide_words:.0f}")
        self.check("but not a different application, a third bigger at most",
                   wide_words <= narrow_words * 1.36 and wide_title <= narrow_title * 1.36,
                   f"title x{wide_title / narrow_title:.2f} "
                   f"comment x{wide_words / narrow_words:.2f}")
        self.check("and the panel itself is as wide as it was asked to be",
                   float(read(panel, "width")) == 560, f"{read(panel, 'width'):.0f}")

        bridge.setPanelWidth(was)
        bridge.closeDetail()
        settle(0.4)

    def a_link_in_a_description(self, bridge, window) -> None:
        """A YouTube video behind a link comes up on a card beside the press.

        A video stored here is known without asking, so its card is whole at
        once, and a link with a time in it marks that time on the picture.
        """
        from PySide6.QtCore import QPointF

        step("a link in a description")
        bridge.selectGroup(-1)
        settle(0.4)
        known = bridge._video_for_detail("yt:smokevid005") or {}
        write(window, "lastPress", QPointF(400, 300))
        bridge.openLink("https://www.youtube.com/watch?v=smokevid005&t=90")
        settle(0.4)
        card = find(window, "linkPreview")
        title = find(window, "linkPreviewTitle")
        self.check("a YouTube link comes up on a card rather than in a browser",
                   card is not None and read(card, "visible") is True
                   and str(read(title, "text")) == str(known.get("title") or ""),
                   "missing" if card is None else str(read(title, "text")))
        placed = card.mapToItem(None, 0, 0)
        self.check("beside where it was pressed",
                   350 < placed.x() < 420 and 300 < placed.y() < 340,
                   f"at {placed.x():.0f},{placed.y():.0f}")
        mark = find(window, "linkPreviewMark")
        start = find(window, "linkPreviewStart")
        timed = bool(known.get("duration_s")) and known["duration_s"] > 90
        self.check("and the link's time is marked on the picture and said",
                   (not timed or read(mark, "visible") is True)
                   and "1:30" in str(read(start, "text")),
                   f"mark {read(mark, 'visible')} {read(start, 'text')}")
        # Sharing it puts the address on the clipboard, the link's time with
        # it, and the card says so for a moment. The clipboard is the
        # offscreen platform's own.
        from PySide6.QtGui import QGuiApplication

        bridge.previewShare()
        settle(0.2)
        share = find(window, "linkPreviewShare")
        self.check("sharing it copies the address with its time and says so",
                   QGuiApplication.clipboard().text().endswith("smokevid005&t=90s")
                   and "Copied" in str(read(share, "text")),
                   f"{QGuiApplication.clipboard().text()} {read(share, 'text')}")
        bridge.closePreview()
        settle(0.2)
        self.check("and it goes away again", not read(card, "visible"))

    def telling_youtube_music(self, bridge, window) -> None:
        """The one write Weave can make, which is off until it is switched on.

        Only the switch and what it says are walked. What it sends is a request
        to somebody's account, and the walk is offline and nobody's account.
        """
        step("telling YouTube Music what was heard")
        bridge.showSettings()
        settle(0.6)
        switch = find(window, "reportListens")
        self.check("telling YouTube Music is off until switched on",
                   switch is not None and read(bridge, "reportListens") is False
                   and str(read(switch, "text")) == "Kept to Weave",
                   "missing" if switch is None else str(read(switch, "text")))
        bridge.setReportListens(True)
        settle(0.2)
        self.check("and says so once it is on",
                   str(read(switch, "text")) == "Told to YouTube Music"
                   and read(switch, "accent") is True, str(read(switch, "text")))
        bridge.setReportListens(False)
        settle(0.2)
        bridge.selectGroup(-1)
        settle(0.4)

    def members_in_a_playlist(self, bridge, window) -> None:
        """A members video in a playlist says so on its card.

        A playlist is where one turns up among everything else, since the
        feeds keep them apart. The listing carries the badge, so the card is
        marked from the reading itself, and pressing it is refused with the
        same sentence the channel's members half gives, rather than handed to
        mpv to fail there.
        """
        from weave import paths
        from weave.db import Database
        from weave.ui.areas.watching import MEMBERS_NOTICE

        step("a members video in a playlist")
        listed = Database(paths.DB_FILE)
        listed.replace_playlists([{"ext_id": "PL0000000000000000000010", "title": "Mixed"}])
        listed.replace_playlist_items("PL0000000000000000000010", [
            {"ext_id": "smokememb01", "title": "For members", "channel_name": "Smoke",
             "members_only": True},
            {"ext_id": "smokeopen01", "title": "For everybody", "channel_name": "Smoke"},
        ])
        listed.close()
        bridge.selectPlaylist("PL0000000000000000000010")
        settle(0.7)
        grid = find(window, "grid")
        call(grid, "forceLayout")
        settle(0.3)
        badges = [found for found in
                  (item_named(card, "membersBadge")
                   for card in visible_children(read(grid, "contentItem")))
                  if found is not None and read(found, "visible")]
        self.check("a members video in a playlist is badged, and only that one",
                   len(badges) == 1, f"{len(badges)} badged")
        # Pressed, it is asked about first, since a video made for members
        # first opens to everybody later, and the card says so while it is.
        # Offline the question cannot be answered, so the mark is taken at its
        # word and the press is refused with the reason.
        from weave.ui.areas.watching import CHECKING_MEMBERS_NOTE

        bridge._set_notice("")
        bridge.play("yt:smokememb01")
        self.check("pressing it asks whether it is still for members, on the card",
                   read(bridge, "cardNoteKey") == "yt:smokememb01"
                   and read(bridge, "cardNote") == CHECKING_MEMBERS_NOTE
                   and read(bridge, "cardNoteBusy") is True,
                   f"{read(bridge, 'cardNoteKey')} {read(bridge, 'cardNote')!r}")
        wait_until(lambda: read(bridge, "notice") == MEMBERS_NOTICE, 5.0)
        self.check("and still for members it says why rather than handing it to mpv",
                   read(bridge, "notice") == MEMBERS_NOTICE
                   and read(bridge, "startingKey") == ""
                   and read(bridge, "cardNote") == "",
                   f"notice {read(bridge, 'notice')!r} starting {read(bridge, 'startingKey')!r}")
        bridge._set_notice("")
        bridge.selectGroup(-1)
        settle(0.4)

    def a_song_that_is_gone(self, bridge, window) -> None:
        """A song pressed and found to be no longer on YouTube.

        A playlist read from YouTube already arrives without its private and
        deleted entries, and the foot of the page says how many were left out.
        One that goes after the list was read cannot be caught that way, so it
        is caught when it is pressed, and the same thing has to happen: out of
        the list, counted with the rest, and said at the foot.

        The discovery itself is a resolve against YouTube and this walk is
        offline, so the answer is handed over here. What is checked is what the
        answer does.
        """
        from weave import paths
        from weave.db import Database

        step("a song that is gone")
        listed = Database(paths.DB_FILE)
        listed.replace_playlists([{"ext_id": "PL0000000000000000000009", "title": "Some songs"}])
        listed.replace_playlist_items("PL0000000000000000000009", [
            {"ext_id": "smokesong01", "title": "A song", "channel_name": "Smoke"},
            {"ext_id": "smokesong02", "title": "Another song", "channel_name": "Smoke"},
        ], skipped=1)
        listed.close()
        bridge.selectPlaylist("PL0000000000000000000009")
        settle(0.7)
        grid = find(window, "grid")
        call(grid, "forceLayout")
        settle(0.3)
        self.check("the playlist holds both of its songs", read(grid, "count") == 2,
                   f"count {read(grid, 'count')}")
        self.check("and says what the reading already left out",
                   "1 video" in str(read(bridge, "playlistSkippedText")),
                   str(read(bridge, "playlistSkippedText")))

        # Through the player, and through the half of it that finds nearly all
        # of them: looking ahead at what the queue will play next. Pressing a
        # song is the rare way to meet one that has gone; ordinarily it comes
        # round in the queue, and the answer arrives minutes early while the
        # song before it is still playing.
        audio = bridge._audio
        audio._queue = [
            {"key": "yt:smokesong02", "title": "Another song", "url": ""},
            {"key": "yt:smokesong01", "title": "A song", "url": ""},
        ]
        audio._order = [0, 1]
        audio._at = 0
        audio._idle = False
        audio.trackChanged.emit()
        audio._on_next_gone("yt:smokesong01")
        settle(0.7)
        self.check("one found gone while looking ahead leaves the queue",
                   [entry["key"] for entry in audio._queue] == ["yt:smokesong02"],
                   str([entry["key"] for entry in audio._queue]))
        self.check("and what was playing keeps playing",
                   audio.track.get("key") == "yt:smokesong02",
                   str(audio.track.get("key")))
        call(grid, "forceLayout")
        settle(0.3)
        self.check("and the list it was in",
                   read(grid, "count") == 1
                   and bridge._model.row_for_key("yt:smokesong01") is None,
                   f"count {read(grid, 'count')}")
        self.check("and it is counted with the rest that were left out",
                   "2 videos" in str(read(bridge, "playlistSkippedText")),
                   str(read(bridge, "playlistSkippedText")))
        # And says it about the right song. The one playing carries on
        # without trouble, so a notice that says "that one" points at the wrong
        # song and reads as a complaint about what is being heard.
        self.check("and the window says what happened to it",
                   "deleted" in str(read(bridge, "notice")), str(read(bridge, "notice")))
        self.check("naming the one that went and not the one playing",
                   str(read(bridge, "notice")).startswith("The next one"),
                   str(read(bridge, "notice")))

        audio._queue = []
        audio._order = []
        audio._at = -1
        audio._idle = True
        audio.trackChanged.emit()
        audio.stateChanged.emit()
        bridge._set_notice("")
        bridge.selectGroup(-1)
        settle(0.5)

    def announcements(self, bridge, window) -> None:
        """A stream that has not begun says when it will, in the panel as well.

        The badge on the card says how long there is to wait, which answers a
        different question from the one somebody deciding whether to be there
        asks.
        """
        import time as clock

        from weave import paths
        from weave.db import Database

        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE videos SET live_status='is_upcoming', scheduled_at=? "
                         "WHERE key='yt:smokevid005'", (int(clock.time()) + 5 * 3600,))
        db.close()
        bridge.selectGroup(-1)
        bridge.reload()
        settle(0.5)
        bridge.openDetail("yt:smokevid005")
        settle(0.6)
        says = read(bridge, "detail").get("startsText", "")
        self.check("the panel says when an announced stream begins", says != "", says)
        row = bridge._model.row_for_key("yt:smokevid005")
        self.check("and the card is not dimmed for being one",
                   row is not None and row.get("isUpcoming") is True)
        self.reminders(bridge, window)
        bridge.closeDetail()
        settle(0.3)

    def reminders(self, bridge, window) -> None:
        """The bell: on the card, in the top bar and in the panel, and what it
        does when one rings."""
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        key = "yt:smokevid005"
        held = bridge._reminders
        # The clock is turned rather than waited for.
        real_clock = held._clock

        def press(item, button=Qt.MouseButton.LeftButton) -> None:
            at = item.mapToScene(QPointF(item.width() / 2, item.height() / 2))
            QTest.mouseClick(window, button, Qt.KeyboardModifier.NoModifier,
                             QPoint(round(at.x()), round(at.y())))
            settle(0.4)

        bells = find(window, "bellList")
        press(find(window, "bellPress"))
        self.check("the bell opens its list with nothing in it, saying how to add one",
                   read(bells, "visible") and read(find(window, "bellListEmpty"), "visible"))
        press(find(window, "bellPress"))
        self.check("and the bell closes it again", not read(bells, "visible"))

        grid = find(window, "grid")
        on_card = [item for item in items_named_like(read(grid, "contentItem"), "cardBell")
                   if read(item, "visible")]
        self.check("only the announced stream has a bell on its card", len(on_card) == 1,
                   f"{len(on_card)} of them")
        press(on_card[0])
        self.check("a press on it sets a reminder", held.isSet(key))
        self.check("and opens nothing else", read(bridge, "startingKey") == "")
        self.check("the panel says it is set",
                   read(find(window, "detailReminder"), "text") == "Reminder set")
        self.check("and the bar shows no number for it, which would say there is news",
                   not read(find(window, "bellCount"), "visible"))

        start = held._db.reminders()[0]["starts_at"]
        held._clock = lambda: start - 200
        held._look()
        settle(0.5)
        self.check("when it rings the list opens by itself", read(bells, "visible"))
        self.check("and the bell has a number on it", read(find(window, "bellCount"), "visible"))
        self.check("and the desktop is told",
                   NOTIFIED[-1:] == [(key, "Starts in 3 minutes")], str(NOTIFIED[-1:]))
        cards = [item for item in read(find(window, "bellCards"), "contentItem").childItems()
                 if read(item, "objectName") == "bellCard"]
        self.check("with the stream marked", len(cards) == 1 and read(cards[0], "ringing"))
        self.check("and its seconds counted",
                   read(item_named(cards[0], "bellCardCountdown"), "text") == "3:20",
                   str(read(item_named(cards[0], "bellCardCountdown"), "text")))
        press(cards[0], Qt.MouseButton.RightButton)
        menu = find(window, "videoMenu")
        self.check("a right click on it opens the menu every card has", read(menu, "visible"))
        self.check("which offers to remove the reminder",
                   read(find(window, "reminderEntry"), "text") == "Remove the reminder")
        press(find(window, "copyLinkEntry"))
        self.check("sharing from there says so on the small card, in the list still open",
                   read(bells, "visible")
                   and read(item_named(cards[0], "bellCardNote"), "words") == "Copied",
                   str(read(item_named(cards[0], "bellCardNote"), "words")))
        press(item_named(cards[0], "bellCardGotIt"))
        self.check("Got it stops the ringing and the card stays",
                   not held.ringing and held.isSet(key) and read(bells, "visible"))
        self.check("and the number goes with it", not read(find(window, "bellCount"), "visible"))
        press(item_named(cards[0], "bellCardRemove"))
        self.check("and its cross takes it out", not held.isSet(key))
        held._clock = real_clock
        bells.close()
        settle(0.3)

    def chapters(self, bridge, window) -> None:
        """A track that is really an album, marked on the bar.

        A YouTube video is often a whole record with its songs as chapters
        rather than published one by one. Without them the bar is one long
        block with nothing to say that it is six songs, and the name above it
        is the name of the upload. They come back in the same call that
        resolves the address, so they cost nothing.

        Put in by hand here. Getting them for real is a request, and the walk
        is offline; that the call brings them back is proved against yt-dlp
        itself, and what this checks is that they reach the bar and the line.
        """
        real = [
            {"title": "One", "start": 0.0, "end": 312.0},
            {"title": "Two", "start": 312.0, "end": 637.0},
            {"title": "Three", "start": 637.0, "end": 904.0},
        ]
        audio = bridge._audio
        audio._queue = [{"key": "yt:albumaaaaa", "title": "A whole record",
                         "artist": "Somebody", "url": "https://example/watch"}]
        audio._order = [0]
        audio._at = 0
        audio._chapters["yt:albumaaaaa"] = tuple(real)
        audio._dur = 904.0
        audio._pos = 700.0
        audio._idle = False
        audio.trackChanged.emit()
        audio.progressChanged.emit()
        audio.stateChanged.emit()
        settle(0.6)

        root = window.contentItem()
        track = find(window, "musicScrubTrack")
        marks = [one for one in items_named_like(root, "chapterMark")
                 if read(one, "visible")]
        # The one at the very start is where the bar begins, so a mark there
        # would be a line drawn on the edge of it.
        self.check("a track that is an album is marked where its songs start",
                   len(marks) == 2, f"{len(marks)} marks for {len(real)} songs")
        width = float(read(track, "width")) if track is not None else 0.0
        placed = [(float(read(one, "x")), song["start"] / 904.0)
                  for one, song in zip(sorted(marks, key=lambda m: read(m, "x")),
                                       real[1:], strict=False)]
        self.check("and each mark is as far along as its song is",
                   width > 0 and all(abs(x - want * width) < 2 for x, want in placed),
                   ", ".join(f"{x:.0f} wanted {want * width:.0f}" for x, want in placed))

        # What the pointer says over the bar. The hover itself cannot be made
        # here, since the offscreen platform delivers no synthetic input, so
        # what is checked is that it is built, sits where it should, and reads
        # from the same rule as the line under the title.
        peek = find(window, "chapterPeek")
        self.check("the bar has something to say under the pointer",
                   peek is not None and float(read(peek, "height")) > 0)
        self.check("and it hangs above the bar rather than under it",
                   float(read(peek, "y")) + float(read(peek, "height")) <= 0,
                   f"y {read(peek, 'y'):.0f} height {read(peek, 'height'):.0f}")
        self.check("and is kept inside the window at the very start of a track",
                   float(read(peek, "x")) >= 4, f"x {read(peek, 'x'):.0f}")
        self.check("and names the song at the point it is over, from one rule",
                   str(read(peek, "song")) == str(bridge._audio.songAt(read(peek, "along"))),
                   f"{read(peek, 'song')!r} against {bridge._audio.songAt(read(peek, 'along'))!r}")

        # The wheel over the bar. The offscreen platform delivers no synthetic
        # input, so what the turn does is proved in the player's own tests and
        # what is checked here is that the bar has something to catch it.
        wheel = find(window, "musicScrubWheel")
        self.check("the bar catches the wheel as well as the pointer",
                   wheel is not None and read(wheel, "enabled") is True)

        # The list of songs, on the page about the song. Opened and closed
        # again here, because the queue is replaced further down this step and
        # replacing a model under a page that is drawing it is what leaves a
        # row half built.
        bridge.showNowPlaying()
        settle(0.7)
        button = find(window, "nowPlayingChaptersButton")
        chapter_list = find(window, "nowPlayingChapters")
        self.check("the page offers the chapters by name",
                   button is not None and str(read(button, "text")).startswith("Chapters"),
                   str(read(button, "text")) if button is not None else "no button")
        if button is not None and chapter_list is not None:
            call(button, "click")
            settle(0.4)
            self.check("and pressing it lists every one of them",
                       read(chapter_list, "visible") is True
                       and read(chapter_list, "count") == len(real),
                       f"visible {read(chapter_list, 'visible')} "
                       f"count {read(chapter_list, 'count')}")
            self.check("and says what pressing it again would do",
                       str(read(button, "text")).startswith("Hide the chapters"),
                       str(read(button, "text")))
            call(button, "click")
            settle(0.4)
            self.check("which puts the list away",
                       read(chapter_list, "visible") is False)
        bridge.closeNowPlaying()
        settle(0.6)

        line = find(window, "musicSecondLine")
        self.check("the line under the title names the song, not the upload",
                   str(read(line, "text")) == "Three", str(read(line, "text")))
        audio._pos = 400.0
        audio.progressChanged.emit()
        settle(0.3)
        self.check("and follows the playhead into the next one",
                   str(read(line, "text")) == "Two", str(read(line, "text")))

        # A track with none of them is the ordinary case and must not change.
        audio._chapters.clear()
        audio.progressChanged.emit()
        audio.trackChanged.emit()
        settle(0.4)
        left = [one for one in items_named_like(root, "chapterMark")
                if read(one, "visible")]
        self.check("a track with no songs in it carries no marks", not left,
                   f"{len(left)} left over")
        self.check("and the pointer has no song to name over it",
                   str(read(peek, "song")) == "", str(read(peek, "song")))
        self.check("and its line says who it is by instead",
                   str(read(line, "text")) == "Somebody", str(read(line, "text")))

        # A broadcast has no length, and mpv says it has fourteen seconds
        # because that is the window it is holding. Believed, the bar filled
        # and reset every fourteen seconds and the word live went out the
        # moment the sound came in.
        audio._queue = [{"key": "source:1", "title": "A radio", "artist": "",
                         "url": "https://example/watch", "live": True}]
        audio._dur = 14.98
        audio._pos = 7.0
        audio.trackChanged.emit()
        audio.progressChanged.emit()
        settle(0.5)
        word = find(window, "musicLiveWord")
        self.check("a broadcast is not given a length by the window mpv holds",
                   read(audio, "isLive") is True and read(audio, "length") == 0,
                   f"isLive {read(audio, 'isLive')} length {read(audio, 'length')}")
        self.check("so it says live rather than counting to fourteen seconds",
                   read(word, "visible") is True)
        self.check("and has no bar to drag, since there is nowhere to drag to",
                   read(find(window, "musicScrubTrack"), "visible") is False)

        audio._queue[0]["live"] = False
        audio._dur = 254.0
        audio.trackChanged.emit()
        audio.progressChanged.emit()
        settle(0.5)
        self.check("an ordinary track keeps its length and its bar",
                   read(audio, "length") == 254 and read(word, "visible") is False
                   and read(find(window, "musicScrubTrack"), "visible") is True,
                   f"length {read(audio, 'length')}")

        audio._queue = []
        audio._order = []
        audio._at = -1
        audio._dur = 0.0
        audio._pos = 0.0
        audio._idle = True
        audio.trackChanged.emit()
        audio.stateChanged.emit()
        settle(0.3)

    def members(self, bridge, window) -> None:
        """A channel's members half.

        What is behind a membership is in no other feed, so nothing is read
        until the button on the channel page is pressed. Pressed here by hand
        in the database rather than through the button, since the button makes
        a request and this walk is offline.

        Three things to hold. The rows stay out of the feed and out of the
        videos half, because for almost every channel they cannot be opened.
        The half exists only once something is in it. And a press there is
        refused, with the picture saying so beforehand.
        """
        from weave import paths
        from weave.db import Database

        channel = "yt:UCsmokesmokesmokesmokes1"
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE videos SET members_only=1 WHERE key='yt:smokevid004'")
            conn.execute("UPDATE channels SET members_wanted=1, members=1 WHERE key=?",
                         (channel,))
        db.close()
        bridge.selectGroup(-1)
        bridge.reload()
        settle(0.5)
        grid = find(window, "grid")
        call(grid, "forceLayout")
        settle(0.3)
        self.check("a members only video is out of the feed",
                   bridge._model.row_for_key("yt:smokevid004") is None)

        bridge.openChannel(channel)
        settle(0.5)
        self.check("and out of the channel's videos half",
                   bridge._model.row_for_key("yt:smokevid004") is None)
        tab = find(window, "channelMembersTab")
        self.check("the channel offers a members half once there is one",
                   tab is not None and read(tab, "visible") is True,
                   f"visible {read(tab, 'visible') if tab is not None else 'no button'}")
        # find rather than item_named: a QQuickWindow has no childItems, so a
        # visual walk has to start at its content item, and this one is
        # reachable as a plain child by name.
        button = find(window, "channelMembers")
        self.check("and the header carries the button that fills it",
                   button is not None and read(button, "visible") is True
                   and "Members" in str(read(button, "text")),
                   str(read(button, "text")) if button is not None else "no button")

        # A channel that sells nothing keeps the button and says why on the
        # banner. It used to lose the button instead, which says nothing about
        # what happened and looks like a button that broke.
        bridge._on_no_membership(channel)
        settle(0.4)
        note = find(window, "membersNote")
        words = find(window, "membersNoteText")
        self.check("a channel with no membership keeps its button",
                   read(button, "visible") is True)
        self.check("and says so over its banner",
                   note is not None and read(note, "visible") is True
                   and "No membership videos" in str(read(words, "text")),
                   str(read(words, "text")) if words is not None else "nothing said")
        self.check("and offers to look again",
                   words is not None and "again" in str(read(words, "text")).lower())

        # And when there is one, whether it can be opened is the thing worth
        # saying, since that is what decides whether a press goes anywhere.
        bridge._on_channel_members(channel, 1)
        settle(0.4)
        self.check("one you cannot open says that instead",
                   words is not None and "cannot be opened" in str(read(words, "text")),
                   str(read(words, "text")) if words is not None else "nothing said")
        db = Database(paths.DB_FILE)
        db.set_member_of(channel, True)
        db.close()
        bridge._on_channel_members(channel, 1)
        settle(0.4)
        self.check("and one you hold says it will play",
                   words is not None and "holds" in str(read(words, "text")),
                   str(read(words, "text")) if words is not None else "nothing said")
        # The answer takes itself away after twenty seconds, and the bar
        # along its foot IS that timer rather than a second one kept beside it,
        # so what is drawn and the moment the words go cannot drift apart.
        bar = find(window, "membersNoteBar")
        started = float(read(note, "spent"))
        settle(1.2)
        moved = float(read(note, "spent"))
        self.check("the answer draws its own time running out",
                   bar is not None and moved > started and moved < 1,
                   f"{started:.3f} to {moved:.3f} of the way")
        self.check("and the bar is as far along as the time is",
                   abs(float(read(bar, "width"))
                       - (float(read(note, "width")) - 4) * moved) < 6,
                   f"bar {read(bar, 'width'):.0f} px of {read(note, 'width'):.0f}")

        # Being told the same thing twice is still being told it again, and the
        # words alone cannot say so, so the second answer would otherwise run
        # out the first one's clock and vanish early.
        bridge._on_no_membership(channel)
        settle(0.4)
        self.check("and the same answer again starts its time over",
                   float(read(note, "spent")) < moved,
                   f"{moved:.3f} then {read(note, 'spent'):.3f}")

        bridge.clearMembersNote()
        settle(0.3)
        self.check("and the answer goes when its time is up",
                   read(note, "visible") is False)
        # Put the membership back to one nobody holds, which is what the press
        # below is about. Holding one is what makes the press work, and that is
        # checked where mpv is checked rather than by starting a player here.
        db = Database(paths.DB_FILE)
        db.set_member_of(channel, False)
        db.close()
        bridge.reload()
        settle(0.3)
        call(grid, "forceLayout")
        settle(0.3)

        bridge.showChannelTab("members")
        settle(0.5)
        call(grid, "forceLayout")
        settle(0.3)
        self.check("the half holds it", bridge._model.row_for_key("yt:smokevid004") is not None)

        marked = [found for found in
                  (item_named(card, "membersBadge")
                   for card in visible_children(read(grid, "contentItem")))
                  if found is not None and read(found, "visible")]
        self.check("a members only video is marked on its picture",
                   len(marked) == 1, f"{len(marked)} of them")
        word = item_named(marked[0], "membersWord") if marked else None
        self.check("and the mark is a word rather than a symbol",
                   word is not None and str(read(word, "text")) == "MEMBERS",
                   str(read(word, "text")) if word is not None else "no word")

        bridge._set_notice("")
        bridge.play("yt:smokevid004")
        settle(0.4)
        self.check("pressing it starts nothing",
                   read(bridge, "startingKey") == "", str(read(bridge, "startingKey")))
        self.check("and the window says why rather than nothing at all",
                   "members" in str(read(bridge, "notice")).lower(),
                   str(read(bridge, "notice")))
        bridge._set_notice("")
        # Put the walk back where it found it, since everything after this
        # counts the cards in the feed.
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE videos SET members_only=0 WHERE key='yt:smokevid004'")
            conn.execute("UPDATE channels SET members_wanted=0, members=NULL, "
                         "member_of=0 WHERE key=?", (channel,))
        db.close()
        bridge.showChannelTab("videos")
        bridge.selectGroup(-1)
        bridge.reload()
        settle(0.4)

    def suggestions(self, bridge, window) -> None:
        """The suggestions page says how old it is and carries its own button.

        It was one button in the toolbar, which nobody read as belonging to
        the page under it.
        """
        root = window.contentItem()
        bridge.showRecommended()
        settle(0.6)
        state = item_named(root, "recommendedState")
        button = item_named(root, "recommendedRefresh")
        self.check("the suggestions page carries its own button",
                   button is not None and str(read(button, "text")) == "Fresh recommendations",
                   str(read(button, "text")) if button is not None else "missing")
        self.check("and says how old they are",
                   state is not None and str(read(state, "text")) != "",
                   str(read(state, "text")) if state is not None else "missing")
        self.check("the bar no longer offers the same thing twice",
                   str(read(find(window, "viewAction"), "text")) == "",
                   str(read(find(window, "viewAction"), "text")))
        # It sits outside the grid, so scrolling cannot take it away. That is
        # what it did as the grid's own header, which builds and drops it as
        # the view moves.
        grid = find(window, "grid")
        write(grid, "contentY", 600.0)
        settle(0.4)
        write(grid, "contentY", 0.0)
        settle(0.5)
        bar = item_named(root, "recommendedHeader")
        self.check("and scrolling does not take the row away",
                   bar is not None and read(bar, "visible")
                   and read(item_named(root, "gridHeader"), "height") > 0,
                   f"height {read(item_named(root, 'gridHeader'), 'height')}")

        # Asking again is said at the top, beside the button that asked, where
        # it can be seen. At the foot of the window it went unnoticed. Handed
        # over rather than asked for, since the walk is offline; what is
        # checked is where the words land and that the answer takes them away.
        from weave.ui.names import RECOMMENDED

        bridge._set_page_reading(RECOMMENDED, "", "Asking YouTube what it suggests")
        settle(0.3)
        reading = item_named(root, "recommendedReading")
        self.check("asking for fresh suggestions is said at the top of the page",
                   reading is not None and read(reading, "visible") is True
                   and not read(item_named(root, "recommendedState"), "visible"),
                   "missing" if reading is None else f"visible {read(reading, 'visible')}")
        self.check("and not at the foot of the window",
                   not read(find(window, "noticeBar"), "visible"),
                   str(read(bridge, "notice")))
        bridge._on_recommended_failed("offline")
        settle(0.3)
        self.check("and the answer takes the words away again",
                   not read(reading, "visible")
                   and read(item_named(root, "recommendedState"), "visible") is True,
                   f"reading {read(reading, 'visible')}")
        bridge._set_page_reading(RECOMMENDED, "", "Asking YouTube what it suggests")

        bridge.selectGroup(-1)
        settle(0.4)
        self.check("the words do not follow the feed home",
                   read(bridge, "pageReading") == "", str(read(bridge, "pageReading")))
        bridge._set_page_reading()
        self.check("and none of it follows the feed home",
                   item_named(root, "recommendedRefresh") is None
                   or not read(item_named(root, "recommendedRefresh"), "visible"))

    def strangers(self, bridge, window) -> None:
        """A result from a channel nothing is stored about.

        Its picture would be a page fetch per channel on the page, against a
        ceiling the sweep already spends most of, so there is none. What there
        has to be is a way through to the channel, and before this the only
        one was a line of twelve pixel text.
        """
        root = window.contentItem()
        bridge.search("probe")
        settle(0.4)
        bridge._search_scope = "youtube"
        bridge._on_web_results("probe", 1, [{
            "ext_id": "strangervid", "title": "From a stranger",
            "channel_name": "A Stranger", "channel_ext_id": "UCstrangerstrangerstra",
            "duration_s": 300, "views": 10, "published_at": 1_700_000_000,
            "thumbnail_url": None, "live_status": None, "scheduled_at": None,
        }])
        settle(0.6)
        row = bridge._model.row_at(0)
        self.check("a result names the channel behind it",
                   row["channelKey"] == "yt:UCstrangerstrangerstra" and row["channelTitle"] != "",
                   f"{row['channelKey']} {row['channelTitle']}")
        self.check("and has no picture for it, which costs nothing",
                   row["channelAvatar"] == "")
        mark = item_named(root, "channelInitial")
        self.check("so the card draws a letter to press instead",
                   mark is not None and read(mark, "visible") and read(mark, "width") == 44,
                   f"{read(mark, 'width') if mark else 'missing'} px")
        # The name is a link too. Handlers declared inside the Text itself
        # were never offered the press, which is why only the picture worked.
        card = next(iter(visible_children(read(find(window, "grid"), "contentItem"))), None)
        self.check("the name beside it is a link as well",
                   item_named(card, "channelLink") is not None)
        bridge.openChannel(row["channelKey"])
        settle(0.5)
        self.check("and pressing it reaches that channel",
                   read(bridge, "viewKind") == "channel", read(bridge, "viewKind"))
        # All is one of the lists the groups menu offers on a channel page.
        offered = read(bridge, "groups")
        self.check("the groups menu can put a channel in All",
                   any(row["id"] < 0 for row in offered),
                   ", ".join(str(row["name"]) for row in offered))
        bridge.selectGroup(-1)
        settle(0.3)

    def channel_albums(self, bridge, window) -> None:
        """A channel's music, arranged as the records it came out on.

        The records are handed over here rather than read, since reading them
        is a call each and this walk makes none. What is proved is the drawing:
        a block per record, the songs of one in a row under its name, and that
        pressing one reaches the bridge with the record it is on. That last
        one matters more than it looks: the tile is built inside the block's
        own delegate, and a delegate that cannot see the scope around it
        silently does nothing.
        """
        step("a channel's music as records")
        key = "yt:UCsmokesmokesmokesmokes1"
        bridge.openChannel(key)
        settle(0.4)
        bridge.showChannelTab("music")
        settle(0.5)
        bridge._channel_music_busy = False
        bridge._channel_music = [{"key": "yt:albumsong1", "title": "One",
                                  "artist": "Somebody", "thumbnail": ""}]
        bridge._channel_music_groups = [
            {"title": "A Record", "year": "2026", "kind": "album", "shuffled": False,
             # A real file on disk. An address that never answers reaches the
             # network here, because a record's cover is drawn straight rather
             # than through the picture cache.
             "picture": artwork_file(),
             "songs": [{"key": "yt:albumsong1", "title": "One", "artist": "Somebody",
                        "thumbnail": "", "artistId": ""},
                       {"key": "yt:albumsong2", "title": "Two", "artist": "Somebody",
                        "thumbnail": "", "artistId": ""}]},
            {"title": "Singles", "year": "", "kind": "singles", "shuffled": True,
             "picture": "",
             "songs": [{"key": "yt:singlesong1", "title": "Alone", "artist": "Somebody",
                        "thumbnail": "", "artistId": ""}]},
        ]
        bridge.channelTabChanged.emit()
        settle(0.6)

        root = window.contentItem()
        titles = [str(read(one, "text")) for one in items_named_like(root, "groupTitle")]
        self.check("a channel's music is drawn as one block per record",
                   titles == ["A Record", "Singles"], ", ".join(titles))
        notes = [str(read(one, "text")) for one in items_named_like(root, "groupNote")]
        self.check("an album says what it is and how much is on it",
                   notes and "Album" in notes[0] and "2 songs" in notes[0],
                   notes[0] if notes else "no note")
        self.check("and the singles say they are heard in no order",
                   len(notes) > 1 and "no order" in notes[1],
                   notes[1] if len(notes) > 1 else "no note")
        pictures = items_named_like(root, "groupPicture")
        drawn = [one for one in pictures if read(one, "visible")]
        self.check("a record with no cover holds no room open for one",
                   len(drawn) == 1, f"{len(drawn)} of {len(pictures)} drawn")

        tiles = items_named_like(root, "groupSong")
        self.check("every song on every record is drawn", len(tiles) == 3,
                   f"{len(tiles)} tiles")
        # The press itself, through the real signal. What is being asked is
        # whether the tile can see which record it is on, which nothing but a
        # press ever evaluates.
        played = []
        bridge._audio_play_items = None
        real = bridge.playChannelGroupSong

        def remember(group_index, index):
            played.append((group_index, index))

        bridge.playChannelGroupSong = remember
        QMetaObject.invokeMethod(tiles[2], "chosen")
        settle(0.3)
        bridge.playChannelGroupSong = real
        self.check("and pressing one names the record it is on",
                   played == [(1, 0)], str(played))

        bridge.selectGroup(-1)
        settle(0.3)

    def music_boxes(self, bridge, window) -> None:
        """Boxes of songs, the music settings page, and a shelf put out of
        sight there."""
        step("boxes of songs and the music settings")
        bridge.showMusic()
        settle(0.4)
        root = window.contentItem()
        chips = lambda: visible_children(find(window, "boxChips"))  # noqa: E731
        self.check("the music page opens on its tabs, Shelves, Favorites and a new box",
                   len(chips()) == 3, f"{len(chips())} chips")
        made = bridge.createMusicBox("Walk box")
        settle(0.3)
        self.check("a new box joins the row", made > 0 and len(chips()) == 4,
                   f"{len(chips())} chips")

        bridge.putSongInBox("shelf", 0, 0, made)
        self.check("a song goes in it", made in bridge.songBoxes("shelf", 0, 0))
        bridge.showMusicTab(made)
        settle(0.4)
        tiles = visible_children(find(window, "boxTiles"))
        self.check("its tab shows its songs as tiles",
                   read(find(window, "boxArea"), "visible")
                   and not read(find(window, "shelfArea"), "visible") and len(tiles) == 1,
                   f"{len(tiles)} tiles")
        bridge.takeOutOfMusicTab(0)
        settle(0.3)
        self.check("and a song taken out of it leaves the tab",
                   len(visible_children(find(window, "boxTiles"))) == 0
                   and read(find(window, "boxEmpty"), "visible"))
        bridge.showMusicTab(-1)
        settle(0.3)
        self.check("the Shelves tab brings the shelves back",
                   read(find(window, "shelfArea"), "visible"))

        # The dots beside Music, and the page they open.
        row = find(window, "musicRow")
        dots = item_named(row, "sidebarRowAction") if row is not None else None
        self.check("Music has its dots in the sidebar",
                   dots is not None and bool(read(dots, "visible")) and read(dots, "text") == "\u22ef")
        bridge.showMusicSettings()
        settle(0.5)
        page = find(window, "musicSettingsView")
        self.check("the music settings page opens", page is not None and bool(read(page, "visible"))
                   and read(bridge, "viewKind") == "musicSettings")
        boxes = [r for r in items_named_like(root, "musicBoxRow") if read(r, "visible")]
        self.check("it lists the boxes, Favorites first", len(boxes) == 2
                   and read(boxes[0], "modelData")["fixed"], f"{len(boxes)} rows")
        shelves = read(bridge, "shelfSettings")
        rows = [r for r in items_named_like(root, "shelfSettingsRow") if read(r, "visible")]
        self.check("and every shelf", len(rows) == len(shelves) > 0, f"{len(rows)} of {len(shelves)}")
        self.check("what moved out of the main settings is here",
                   item_named(page, "videoCeiling") is not None
                   and item_named(page, "reportListens") is not None
                   and item_named(find(window, "settingsView"), "videoCeiling") is None)

        # A box into a playlist is asked about first, and nothing here presses
        # the button that writes. A playlist into a box picks from a list.
        makers = [b for b in items_named_like(root, "musicBoxMakePlaylist") if read(b, "visible")]
        self.check("every box offers to become a playlist", len(makers) == len(boxes),
                   f"{len(makers)} of {len(boxes)}")
        from PySide6.QtCore import Q_ARG, QMetaObject
        asking = find(window, "makePlaylist")
        QMetaObject.invokeMethod(asking, "ask", Q_ARG("QVariant", made),
                                 Q_ARG("QVariant", "Smoke box"), Q_ARG("QVariant", 1))
        settle(0.4)
        self.check("and asks before it writes, with the box's name offered",
                   bool(read(asking, "visible"))
                   and read(item_named(root, "makePlaylistName"), "text") == "Smoke box"
                   and read(asking, "privacy") == "PRIVATE")
        call(asking, "close")
        settle(0.3)
        picking = find(window, "playlistToBox")
        call(picking, "pick")
        settle(0.4)
        # The walk has no playlists of its own this early, so the list is
        # checked against what the bridge offers rather than for a number.
        self.check("a playlist can be picked to copy into a box",
                   bool(read(picking, "visible"))
                   and len(read(picking, "shown")) == len(bridge.playlistsForBoxes()),
                   f"{len(read(picking, 'shown'))} shown of {len(bridge.playlistsForBoxes())}")
        call(picking, "close")
        settle(0.3)

        before = len(read(bridge, "musicShelves"))
        bridge.setShelfHidden(shelves[0]["title"], True)
        self.check("a shelf put out of sight leaves the page",
                   len(read(bridge, "musicShelves")) == before - 1)
        bridge.setShelfHidden(shelves[0]["title"], False)
        bridge.deleteMusicBox(made)
        bridge.showMusic()
        settle(0.4)
        self.check("and a box thrown away leaves the row", len(chips()) == 3,
                   f"{len(chips())} chips")

    def watching(self, bridge, window) -> None:
        """A video played in the window rather than handed to mpv.

        Offline, so nothing is found and nothing plays: what is checked is
        where a press goes, the page it opens and the queue beside it, the
        companion leaving the sidebar, and the way back out.
        """
        step("a video played in the window")
        was = bridge.videosInWeave
        bridge.showSettings()
        settle(0.4)
        card = find(window, "videosCard")
        here = find(window, "videosInWeave")
        self.check("the settings page says where videos play, first of all",
                   card is not None and bool(read(card, "visible")) and here is not None)
        bridge.setVideosInWeave(True)
        settle(0.3)
        self.check("and its switch follows the choice",
                   here is not None and bool(read(here, "accent")))
        root = window.contentItem()
        rows = [find(window, name) for name in ("videoQualityRow", "videoCaptionsRow")]
        heights = [item_named(root, f"videoQuality_{height}") for height in (0, 1080)]
        on = find(window, "videoCaptionsOn")
        shown = [bool(read(row, "visible")) for row in rows if row is not None]
        call(heights[1], "clicked")
        call(on, "clicked")
        settle(0.2)
        picked = (bridge._video.quality, bridge._video.captionsOn, bool(read(heights[1], "accent")))
        call(heights[0], "clicked")
        call(find(window, "videoCaptionsOff"), "clicked")
        settle(0.2)
        kinds = [item_named(root, f"sponsorKind_{name}") for name in ("sponsor", "filler")]
        hidden = [bool(read(kind, "visible")) for kind in kinds if kind is not None]
        call(find(window, "sponsorOn"), "clicked")
        settle(0.2)
        shown_kinds = [bool(read(kind, "visible")) for kind in kinds if kind is not None]
        call(item_named(root, "sponsor_filler_skip"), "clicked")
        settle(0.2)
        filler = {one["key"]: one["action"] for one in bridge._video.sponsorCategories}["filler"]
        call(item_named(root, "sponsor_filler_button"), "clicked")
        call(find(window, "sponsorOff"), "clicked")
        settle(0.2)
        self.check("SponsorBlock is off, with its credit, and its kinds show once it is on",
                   hidden == [False, False] and shown_kinds == [True, True] and filler == "skip"
                   and not bridge._video.sponsorOn
                   and "CC BY-NC-SA 4.0" in str(read(find(window, "sponsorWords"), "text")),
                   f"hidden {hidden}, shown {shown_kinds}, filler {filler}")
        self.check("in the window's mode it also sets the quality and the captions",
                   shown == [True, True] and picked == (1080, True, True)
                   and bridge._video.quality == 0 and not bridge._video.captionsOn
                   and str(read(heights[0], "text")).startswith("Auto ("),
                   f"rows {shown}, picked {picked}")
        companion = find(window, "companionRow")
        self.check("in the window's mode the companion leaves the sidebar",
                   companion is not None and not bool(read(companion, "visible")))
        key = bridge._model.key_at(0)
        bridge.play(key)
        settle(0.6)
        page = find(window, "watchPage")
        queue = bridge._video.queue
        self.check("a press opens the page a video plays on",
                   read(bridge, "viewKind") == "watching" and page is not None
                   and bool(read(page, "visible")),
                   read(bridge, "viewKind"))
        self.check("with the video in its queue",
                   [entry["key"] for entry in queue] == [key], str(len(queue)))
        row = find(window, "watchingRow")
        self.check("and a way back to it in the sidebar",
                   row is not None and bool(read(row, "visible")))
        surface = find(window, "watchingVideo")
        self.check("its picture is drawn by the video's own player",
                   surface is not None and read(surface, "player") == "video")
        title = find(window, "watchingTitle")
        self.check("the title is the video's",
                   title is not None and read(title, "text") == queue[0]["title"],
                   read(title, "text") if title is not None else "none")
        self.check("the cards it was opened over are put away under it",
                   not read(find(window, "grid"), "visible")
                   and not read(find(window, "detailPanel"), "visible"))
        self.where_presses_land_on_the_page(bridge, window, key)
        self.the_menus_on_the_picture(bridge, window, key)
        self.sponsorblock_on_the_picture(bridge, window, key)
        # The card menu waits a video its turn in the window's queue. Plain
        # videos, since a stream not on air yet is refused.
        menu = find(window, "videoMenu")
        plain = [row["key"] for row in (bridge._model.row_at(index)
                                        for index in range(read(find(window, "grid"), "count")))
                 if row["key"] != key and row["key"].startswith("yt:")
                 and not (row["isUpcoming"] or row["isLocked"] or row["isLive"])]
        second, third = plain[:2]
        clicked = []
        for other, entry in ((second, "Add to queue"), (third, "Play next")):
            write(window, "menuKey", other)
            menu.open()
            settle(0.3)
            clicked.append(click_entry(menu, entry))
            settle(0.3)
        queued = [entry["key"] for entry in bridge._video.queue]
        self.check("the card menu puts a video in the window's queue, next or last",
                   clicked == [True, True] and queued == [key, third, second],
                   f"clicked {clicked}, queue {len(queued)}")
        self.the_tabs_of_the_video_page(bridge, window, key)
        bridge.closeWatching()
        settle(0.4)
        self.check("closing it walks back", read(bridge, "viewKind") != "watching",
                   read(bridge, "viewKind"))
        # Left, the picture waits in the corner of the window: the page's own
        # picture moved there rather than a second one made.
        settle(0.4)
        frame = find(window, "watchingFrame")
        corner = find(window, "videoCorner")
        chrome = find(window, "watchCornerChrome")
        self.check("left, its picture waits in the corner of the window, bare at rest",
                   bool(read(corner, "visible")) and frame.parentItem() == corner
                   and (read(frame, "width"), read(frame, "height")) == (384.0, 216.0)
                   and read(chrome, "opacity") == 0,
                   f"corner {read(corner, 'visible')}, in it {frame.parentItem() == corner}, "
                   f"{read(frame, 'width')}x{read(frame, 'height')}")
        grips = [find(window, f"watchCornerGrip{edge}") for edge in ("Left", "Top", "Corner")]
        video = bridge._video
        video.setCornerWidth(500)
        settle(0.3)
        grown = (read(corner, "width"), read(corner, "height"))
        video.setCornerWidth(384)
        settle(0.3)
        self.check("its free edges make it bigger or smaller, the shape of a picture",
                   all(grip is not None and bool(read(grip, "visible")) for grip in grips)
                   and grown == (500.0, 281.0) and read(corner, "width") == 384.0,
                   f"grips {[grip is not None for grip in grips]}, at 500 {grown}")
        bridge.showWatching()
        settle(0.6)
        self.check("and comes back to its page with it",
                   frame.parentItem() == find(window, "watchingStage")
                   and not bool(read(corner, "visible")),
                   f"corner {read(corner, 'visible')}")
        # The wheel over the sidebar knows the way back to the video is there,
        # last of the pages at the top, and that the companion is not.
        bridge.stepSelection(-1)
        settle(0.4)
        over = read(bridge, "viewKind")
        bridge.stepSelection(1)
        settle(0.6)
        self.check("the wheel over the sidebar steps off Now watching and back onto it",
                   over == "music" and read(bridge, "viewKind") == "watching",
                   f"over it {over}, back {read(bridge, 'viewKind')}")
        self.check("and its row says the key that opens it",
                   str(read(find(window, "watchingRow"), "hint")) == "Ctrl+5",
                   str(read(find(window, "watchingRow"), "hint")))
        bridge.stopWatching()
        settle(0.4)
        self.check("the cross stops it and the queue goes, and the corner with it",
                   not bridge._video.hasQueue and read(bridge, "viewKind") != "watching"
                   and not bool(read(corner, "visible")))
        self.waiting_for_a_stream(bridge, window, plain[0])
        # A box plays one card at a press, and all of it from the bar.
        box_id = bridge.createBox("Walk box")
        for other in plain[:3]:
            bridge.addToBox(box_id, other)
        bridge.selectBox(box_id)
        settle(0.5)
        shown = [bridge._model.key_at(index) for index in range(read(find(window, "grid"),
                                                                     "count"))]
        self.check("a box offers to play all of it",
                   read(find(window, "viewAction"), "text") == "Play all",
                   read(find(window, "viewAction"), "text"))
        call(window, "doViewAction")
        settle(0.5)
        self.check("and all of it fills the window's queue in the order shown",
                   [entry["key"] for entry in bridge._video.queue] == shown
                   and read(bridge, "viewKind") == "watching",
                   f"{len(bridge._video.queue)} queued")
        bridge.stopWatching()
        settle(0.4)
        bridge.deleteBox(box_id)
        settle(0.3)
        self.chat_beside_a_broadcast(bridge, window)
        bridge.setVideosInWeave(was)
        settle(0.3)

    def chat_beside_a_broadcast(self, bridge, window) -> None:
        """A broadcast's chat in the column beside it, switched with the
        queue, and its places while the picture fills the screen. Offline the
        chat reads nothing, so lines are handed to it the way its reader would
        hand them."""
        from weave import chat as walk_chat
        from weave.sources import twitchchat

        step("the chat beside a broadcast")
        chat = bridge._chat
        bridge._play_items([{"key": "twitch:walkstream", "title": "A walk on air",
                             "channel": "Walker", "channelId": "", "channelKey": "",
                             "thumbnail": "", "url": "https://www.twitch.tv/walkstream",
                             "live": True, "login": "walkstream"}])
        settle(0.6)
        root = window.contentItem()
        switch = [find(window, name) for name in ("watchingShowQueue", "watchingShowChat")]
        holder = find(window, "watchingChatHolder")
        self.check("a broadcast opens its column on the chat, with the queue a press away",
                   chat.available and chat.column == "chat"
                   and all(one is not None and read(one, "visible") for one in switch)
                   and bool(read(switch[1], "accent")) and bool(read(holder, "visible"))
                   and not read(find(window, "watchingQueue"), "visible"),
                   f"available {chat.available}, column {chat.column}")
        self.check("and the chat is read while it is on screen", chat._shown)
        chat._emotes["https://walk.invalid/emote"] = (artwork_file(), False, 1.0)
        chat._extra = {"WalkEmote": twitchchat.Emote("WalkEmote", "https://walk.invalid/emote")}
        tags = "badges=moderator/1;color=#1E90FF;display-name=Walker;user-id=7;id=w{n}"
        for number in range(3):
            chat._take(twitchchat.parse_line(
                f"@{tags.format(n=number)} :walker!walker@walker.tmi.twitch.tv PRIVMSG "
                f"#walkstream :hello WalkEmote number {number}"))
        chat._take(twitchchat.parse_line(
            r"@id=w9;msg-id=sub;system-msg=Walker\ssubscribed!;user-id=7 "
            ":tmi.twitch.tv USERNOTICE #walkstream"))
        chat._release()
        settle(0.5)
        lines = items_named_like(root, "chatLine")
        names = [read(one, "text") for one in items_named_like(root, "chatAuthor")]
        emotes = items_named_like(root, "chatEmote")
        notices = [read(one, "text") for one in items_named_like(root, "chatNotice")
                   if read(one, "visible")]
        self.check("its lines are drawn: the name, the emote, the notice",
                   len(lines) == 4 and names.count("Walker") >= 3 and len(emotes) == 3
                   and str(read(emotes[0], "source").toString()).startswith("file:")
                   and notices == ["\u2605  Walker subscribed!"],
                   f"{len(lines)} lines, names {names}, {len(emotes)} emotes, notices {notices}")
        chat._take(twitchchat.Cleared("7"))
        settle(0.3)
        left = [row["kind"] for row in chat.model.rows]
        self.check("a ban takes that person's lines away, and leaves what Twitch said",
                   len(items_named_like(root, "chatLine")) == 1 and left == ["notice"],
                   f"left {left}")
        view = find(window, "chatView")
        # The wheel glides, three rows a notch, rather than jumping.
        glide = [child for child in window.findChildren(QObject)
                 if read(child, "flickable") == view]
        unit = read(find(window, "chatList"), "unit")
        self.check("the wheel glides through the chat, three rows a notch",
                   bool(glide) and read(glide[0], "step") == 3 * unit,
                   f"step {read(glide[0], 'step') if glide else 'none'} for rows of {unit}")
        # A young chat, shorter than its column but longer than a small place
        # and the lines built beyond it, squeezed into that place and back:
        # the margin that sits it at the bottom changed the lines the view
        # holds, which changed the margin, a loop Qt cut short with a warning
        # and a margin left from before.
        was = (window.width(), window.height())
        window.resize(1977, 1227)
        settle(0.4)
        tall = " ".join(["the quick brown fox jumps over a lazy dog"] * 5)
        for number in range(80):
            if read(view, "contentHeight") >= 820:
                break
            chat._take(twitchchat.parse_line(
                f"@badges=;color=#1E90FF;display-name=Walker;user-id=8;id=y{number} "
                ":walker!walker@walker.tmi.twitch.tv PRIVMSG #walkstream :"
                + (tall if number < 6 else "hi")))
            chat._release()
            settle(0.1)
        young = read(view, "contentHeight")
        for size in ((1400, 520), (1977, 1227)):
            window.resize(*size)
            settle(0.5)
        margin = max(0.0, read(view, "height") - read(view, "contentHeight") - 4)
        self.check("a young chat squeezed and back still sits at the bottom, by its newest line",
                   young >= 820 and read(view, "height") > young
                   and abs(read(view, "topMargin") - margin) < 1 and read(view, "atYEnd") is True,
                   f"{young:.0f} tall in {read(view, 'height'):.0f}, margin "
                   f"{read(view, 'topMargin'):.0f} for {margin:.0f}")
        window.resize(*was)
        settle(0.4)
        plain = "@badges=;color=#1E90FF;display-name=Walker;user-id=7;id=f{n}"
        for number in range(walk_chat.KEEP + 10):
            chat._take(twitchchat.parse_line(
                f"@{plain.format(n=number)} :walker!walker@walker.tmi.twitch.tv PRIVMSG "
                f"#walkstream :line {number}"))
        chat._release()
        settle(0.5)
        chat._take(twitchchat.parse_line(
            f"@{plain.format(n='last')} :walker!walker@walker.tmi.twitch.tv PRIVMSG "
            "#walkstream :the newest line"))
        chat._release()
        settle(0.5)
        self.check("a full chat keeps following its newest line, one in and one out",
                   chat.model.count == walk_chat.KEEP and read(view, "atYEnd") is True
                   and bool(read(view, "pinned")),
                   f"{chat.model.count} lines, at the end {read(view, 'atYEnd')}")
        video = bridge._video
        video._behind = 42.0
        video.behindChanged.emit()
        settle(0.3)
        behind = find(window, "watchBehind")
        back = find(window, "watchGoLive")
        mark = find(window, "watchLiveMark")
        self.check("a broadcast behind its present says by how much, with a way back",
                   read(behind, "visible") is True and read(behind, "text") == "·   0:42 behind"
                   and read(back, "visible") is True
                   and str(read(mark, "color").name()) != "#e0283a",
                   f"{read(behind, 'text')}, button {read(back, 'visible')}")
        video._behind = 0.0
        video.behindChanged.emit()
        call(switch[0], "clicked")
        settle(0.3)
        self.check("the queue is a press away, and the chat is not read behind it",
                   chat.column == "queue" and read(find(window, "watchingQueue"), "visible")
                   and not read(holder, "visible") and not chat._shown)
        call(switch[1], "clicked")
        settle(0.3)
        for name, colour in (("Darkname", "#000000"), ("Bluename", "#0000FF")):
            chat._take(twitchchat.parse_line(
                f"@badges=;color={colour};display-name={name};user-id=8;id=d{name} "
                f":dark!dark@dark.tmi.twitch.tv PRIVMSG #walkstream :can you read me"))
        chat._release()
        was_mode = chat.fullMode
        chat.setFullMode("beside")
        call(window, "enterCinema")
        settle(0.6)
        beside = find(window, "watchingChatBeside")
        mode_button = find(window, "watchChatMode")
        self.check("filling the screen, the chat can sit in a black column beside the picture",
                   read(window, "cinema") is True and bool(read(beside, "visible"))
                   and str(read(beside, "color").name()) == "#000000"
                   and chat._shown and read(mode_button, "text") == "Chat: Beside",
                   f"beside {read(beside, 'visible')}, shown {chat._shown}, "
                   f"button {read(mode_button, 'text')}")

        def brightness(item) -> float:
            shade = read(item, "color")
            parts = [value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
                     for value in (shade.redF(), shade.greenF(), shade.blueF())]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
        dark_names = {read(one, "text"): round(brightness(one), 2)
                      for one in items_named_like(beside, "chatAuthor")
                      if read(one, "text") in ("Darkname", "Bluename")}
        self.check("a name picked too dark to read on black is lifted until it reads",
                   len(dark_names) == 2 and min(dark_names.values()) >= 0.18, str(dark_names))
        chat.cycleFullMode()
        settle(0.4)
        over = find(window, "watchingChatOver")
        box = chat.overBox
        self.check("or over it in a panel of its own, where it was left",
                   chat.fullMode == "over" and bool(read(over, "visible"))
                   and abs(read(over, "x") - box[0] * read(find(window, "watchPage"), "width")) < 1,
                   f"mode {chat.fullMode}, over {read(over, 'visible')}")
        lit = read(over, "lit")
        write(window, "chromeAwake", False)
        settle(0.5)
        self.check("whose frame goes with the controls when the pointer is still",
                   lit is True and read(over, "lit") is False
                   and read(over, "border.color").alpha() == 0,
                   f"lit {lit} then {read(over, 'lit')}")
        write(window, "chromeAwake", True)
        chat.cycleFullMode()
        settle(0.4)
        self.check("or not at all",
                   chat.fullMode == "full" and not read(over, "visible")
                   and not read(beside, "visible") and not chat._shown)
        call(window, "leaveCinema")
        settle(0.5)
        chat.setFullMode(was_mode)
        bridge.stopWatching()
        settle(0.4)
        self.check("stopped, the chat goes with the broadcast",
                   not chat.available and chat.model.count == 0 and chat._reader is None)
        self.chat_replay_beside_a_past_broadcast(bridge, window)

    def chat_replay_beside_a_past_broadcast(self, bridge, window) -> None:
        """A past broadcast whose chat YouTube kept plays it back with the
        video. Offline the replay reads nothing, so a part of it is handed to
        the room the way its reader would hand it."""
        from weave.sources import youtubechat

        step("the chat replay beside a past broadcast")
        chat = bridge._chat
        video = bridge._video
        key = "yt:walkreplay1"
        bridge._play_items([{"key": key, "title": "A walk that was on air",
                             "channel": "Walker", "channelId": "", "channelKey": "",
                             "thumbnail": "", "live": False,
                             "url": "https://www.youtube.com/watch?v=walkreplay1"}])
        settle(0.5)
        self.check("an ordinary video has no chat", not chat.available)
        video._extras[key] = {"chat_replay": True}
        video.extrasChanged.emit()
        settle(0.5)
        self.check("one whose chat was kept opens its column on the replay",
                   chat.available and chat.platform == "replay" and chat.column == "chat"
                   and chat._shown, f"{chat.platform}, column {chat.column}")

        def said(name):
            return youtubechat.Said(name, "UCwalker", "Walker", (), (("hello", None),), 0)
        chat._take(("replay", chat._round, youtubechat.ReplayBatch(
            ((1000, said("r1")), (2000, said("r2")), (50000, said("r3"))), "more")))
        chat.setPosition(5.0)
        chat._release(chat._position)
        settle(0.4)
        drawn = [read(one, "text") for one in items_named_like(window.contentItem(), "chatAuthor")
                 if read(one, "visible")]
        self.check("its lines come as the video reaches them",
                   [row["key"] for row in chat.model.rows] == ["r1", "r2"] and len(drawn) == 2,
                   f"{[row['key'] for row in chat.model.rows]}, {len(drawn)} drawn")
        chat.setPosition(600.0)
        self.check("and a seek starts it again there", chat.model.count == 0)
        bridge.stopWatching()
        settle(0.4)

    def the_tabs_of_the_video_page(self, bridge, window, key: str) -> None:
        """Recommended and Comments beside the video playing in the window,
        the music page's tabs aimed at it, with the picture small in a corner."""
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        page = find(window, "watchPage")
        tabs = [item_named(page, f"watchingTab_{name}")
                for name in ("video", "recommended", "comments")]
        self.check("the video's page has its three tabs, the video's first",
                   None not in tabs
                   and [read(tab, "text") for tab in tabs] == ["Video", "Recommended", "Comments"],
                   ", ".join(str(read(tab, "text")) for tab in tabs if tab is not None))
        video_id = key.split(":", 1)[1]
        cards = [{"video_id": f"walkwrec{i:03d}", "title": f"Walk video {i}",
                  "channel": "Walk channel", "channel_id": "UC" + "w" * 22,
                  "duration": "4:00", "views": "", "age": "", "picture": ""}
                 for i in range(5)]
        bridge._companion_cache[video_id] = {
            "chips": [{"label": "Mix", "token": ""}, {"label": "All", "token": ""}],
            "cards": {"Mix": cards, "All": cards[:1]}}
        call(tabs[1], "clicked")
        settle(0.9)
        tiles = find(window, "watchingRecommended")
        first = [chip["label"] for chip in read(bridge, "watchRecommendedChips") if chip["chosen"]]
        self.check("beside a video the Recommended tab starts on All, not on a mix",
                   first == ["All"] and read(tiles, "count") == 1,
                   f"chosen {first}, {read(tiles, 'count')} tiles")
        bridge.chooseCompanionChip("Mix")
        settle(0.4)
        call(tiles, "forceLayout")
        drawn = [tile for tile in items_named_like(tiles, "watchingTile")
                 if tile.objectName() == "watchingTile"]
        self.check("the Recommended tab shows the tiles for the video playing",
                   read(tiles, "visible") is True and read(tiles, "count") == 5
                   and len(drawn) == 5, f"{read(tiles, 'count')} tiles")
        frame = find(window, "watchingFrame")
        self.check("and the picture waits small in its corner, its real size",
                   abs(read(frame, "width") - 320) < 1 and read(frame, "scale") == 1
                   and not read(find(window, "watchingVideoPart"), "visible")
                   and read(find(window, "watchingBackToVideo"), "visible") is True,
                   f"{read(frame, 'width')} wide at scale {read(frame, 'scale')}")
        # The menu first: a tile played is a new video, and the tiles beside
        # it are that one's.
        menu = find(window, "companionMenu")
        write(menu, "where", "watch")
        write(menu, "index", 2)
        write(menu, "key", "yt:walkwrec002")
        menu.open()
        settle(0.3)
        added = click_entry(menu, "Add to queue")
        settle(0.3)
        write(menu, "where", "mpv")
        self.check("a tile's menu puts one on the end of the window's queue",
                   added and bridge._video.queue[-1]["key"] == "yt:walkwrec002",
                   bridge._video.queue[-1]["key"])
        bridge.playWatchRecommended(1)
        settle(0.4)
        queued = [entry["key"] for entry in bridge._video.queue]
        self.check("and a tile pressed plays at once, after the one it was beside",
                   queued[:2] == [key, "yt:walkwrec001"]
                   and bridge._video.queueIndex == 1, ", ".join(queued))

        bridge._watch_comments = [{"author": "Walker", "avatar": "", "text": "At 0:30 it starts",
                                   "likes": 3, "when": "1 day ago", "replies": []}]
        bridge._watch_on = bridge._watch_key()
        bridge.watchSideChanged.emit()
        call(tabs[2], "clicked")
        settle(0.6)
        said = read(bridge, "watchComments")
        self.check("the Comments tab shows what was read for it, times pressable",
                   read(find(window, "watchingComments"), "visible") is True
                   and len(said) == 1 and "weave-seek:30" in said[0]["markup"],
                   said[0]["markup"] if said else "none")

        at = frame.mapToScene(QPointF(read(frame, "width") / 2, read(frame, "height") / 2))
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(round(at.x()), round(at.y())))
        settle(0.6)
        self.check("a press on the small picture goes back to it",
                   read(find(window, "watchPage"), "tab") == "video"
                   and read(find(window, "watchingVideoPart"), "visible") is True)

        # A stream on YouTube has nothing to read under it while it is on, and
        # a Twitch stream only its picture.
        video = bridge._video
        entry = video._queue[video._at]
        was = dict(entry)

        def names():
            return [str(read(tab, "text")) for tab in items_named_like(page, "watchingTab_")
                    if read(tab, "visible")]

        entry["live"] = True
        video.trackChanged.emit()
        settle(0.3)
        live = names()
        entry["login"] = "somebody"
        video.trackChanged.emit()
        settle(0.3)
        twitch = read(find(window, "watchingTabs"), "visible")
        entry.clear()
        entry.update(was)
        video.trackChanged.emit()
        settle(0.3)
        self.check("a live stream has no Comments tab, and a Twitch one no tabs at all",
                   live == ["Video", "Recommended"] and twitch is False,
                   f"live {live}, Twitch tabs shown {twitch}")

    def waiting_for_a_stream(self, bridge, window, key: str) -> None:
        """An announced stream sat down for on the page, with nothing playing
        there until it begins, and the word of a reminder over a full screen."""
        import re
        import time as clock

        from PySide6.QtCore import Q_ARG, QMetaObject, QPoint, QPointF
        from PySide6.QtTest import QTest

        db, video = bridge._db, bridge._video
        was = db.video(key)
        db.set_upcoming(key, int(clock.time()) + 600)
        bridge.selectGroup(-1)
        bridge.reload()
        settle(0.5)
        QMetaObject.invokeMethod(window, "askAboutCard", Q_ARG("QVariant", key),
                                 Q_ARG("QVariant", was["channel_key"]), Q_ARG("QVariant", False))
        settle(0.3)
        names = ("playNextEntry", "addToQueueEntry", "playElsewhereEntry", "waitEntry")
        offered = [bool(read(find(window, name), "visible")) for name in names]
        said = str(read(find(window, "waitEntry"), "text"))
        find(window, "videoMenu").close()
        settle(0.2)
        self.check("the menu of a stream not begun offers to wait for it, and not to play it",
                   offered == [False, False, False, True] and said == "Open in Weave and wait",
                   f"{offered} {said}")
        bridge.play(key)
        settle(0.7)
        sheet = find(window, "watchingWaiting")
        big, small = find(window, "waitingBig"), find(window, "waitingSmall")
        left = str(read(find(window, "waitingClock"), "text"))
        self.check("a press shortly before the start opens the page with the time left on it",
                   read(bridge, "viewKind") == "watching" and bool(read(sheet, "visible"))
                   and bool(read(big, "visible")) and not read(small, "visible")
                   and re.fullmatch(r"(9:5\d|10:00)", left) is not None, left)
        self.check("under its title",
                   read(find(window, "waitingTitle"), "text") == was["title"])
        idle = [name for name in ("watchPlayButton", "watchClock", "watchSpeed", "watchingOpening")
                if read(find(window, name), "visible")]
        self.check("with nothing there to play, wind or hurry", idle == [], ", ".join(idle))
        bridge.closeWatching()
        settle(0.9)
        self.check("in the corner only the time left is on its picture",
                   bool(read(small, "visible")) and not read(big, "visible")
                   and re.fullmatch(r"(9:5\d|10:00)",
                                    str(read(find(window, "waitingSmallClock"), "text")))
                   is not None and not read(find(window, "watchCornerPause"), "visible"))
        video.set_start(int(clock.time()) - 5)
        settle(0.4)
        self.check("and words once the time is up",
                   read(find(window, "waitingSmallClock"), "text") == "Waiting for the stream")
        bridge.showWatching()
        settle(0.5)

        box = find(window, "saidBox")
        bridge._say_over_a_video("yt:another", "Starts in 5 minutes", "Another stream")
        settle(0.2)
        self.check("a reminder has no box over a page, where its list opens",
                   not read(box, "visible"))
        call(window, "toggleCinema")
        settle(0.5)
        bridge._say_over_a_video(key, "Starts in 5 minutes", "The one waited for")
        settle(0.2)
        own = bool(read(box, "visible"))
        bridge._say_over_a_video("yt:another", "Starts in 5 minutes", "Another stream")
        settle(0.2)
        self.check("over a full screen it has one, though not for the stream waited for",
                   not own and bool(read(box, "visible"))
                   and read(find(window, "saidWords"), "text") == "Another stream")
        at = box.mapToScene(QPointF(box.width() / 2, box.height() / 2))
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                         QPoint(round(at.x()), round(at.y())))
        settle(0.2)
        self.check("which a press takes away", not read(box, "visible"))
        call(window, "toggleCinema")
        settle(0.4)
        bridge.stopWatching()
        settle(0.6)
        self.check("the cross ends the waiting", not video.waiting and not read(sheet, "visible"))
        with db.conn as conn:
            conn.execute("UPDATE videos SET live_status=?, scheduled_at=? WHERE key=?",
                         (was["live_status"], was["scheduled_at"], key))
        bridge.reload()
        settle(0.3)

    def where_presses_land_on_the_page(self, bridge, window, key: str) -> None:
        """Which item a real press on the video page reaches.

        Real presses rather than calls, since what went wrong was the item
        that took them: a press between the page's parts went through to the
        cards under it, and a press on a button counted on the picture too.
        """
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        def spot(item, x, y):
            at = item.mapToScene(QPointF(x, y))
            return QPoint(round(at.x()), round(at.y()))

        page = find(window, "watchPage")
        catch = find(window, "watchingCatch")
        side = find(window, "watchingSide")
        caught = []
        for at in (spot(page, 8, read(page, "height") / 2),
                   spot(side, -8, read(side, "height") / 2)):
            QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, at)
            caught.append(bool(read(catch, "pressed")))
            QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, at)
            settle(0.2)
        self.check("a press between the page's parts stays on the page",
                   caught == [True, True] and read(bridge, "viewKind") == "watching"
                   and [entry["key"] for entry in bridge._video.queue] == [key],
                   f"caught {caught}, view {read(bridge, 'viewKind')}")

        surface = find(window, "watchingSurface")
        button = find(window, "watchPlayButton")
        on_button = spot(button, read(button, "width") / 2, read(button, "height") / 2)
        on_picture = spot(surface, read(surface, "width") / 2, read(surface, "height") / 3)
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, on_button)
        shared = bool(read(surface, "pressed"))
        # Let go off the button, so the press is not a tap and plays nothing.
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, on_picture)
        settle(0.2)
        self.check("a press on a button over the picture is the button's alone",
                   not shared)

        corner = find(window, "watchFullscreen")
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier,
                         spot(corner, read(corner, "width") / 2, read(corner, "height") / 2))
        settle(0.4)
        pressed_full = read(window, "cinema")
        call(window, "leaveCinema")
        settle(0.4)
        self.check("a button over the picture still answers a press",
                   pressed_full is True, f"filled {pressed_full}")

        # A left press pauses and plays and the right one does nothing, with
        # the video as it is once its picture is up.
        video = bridge._video
        was = (video._idle, video._paused, video._showing)
        video._idle, video._paused, video._showing = False, False, True
        video.stateChanged.emit()
        video.videoChanged.emit()
        settle(0.2)
        paused = []
        for button in (Qt.LeftButton, Qt.RightButton, Qt.LeftButton):
            QTest.mouseClick(window, button, Qt.NoModifier, on_picture)
            # Past the time a second press would make the pair.
            settle(0.6)
            paused.append(video._paused)
        self.check("a left press on the picture pauses and plays, a right one does nothing",
                   paused == [True, True, False], str(paused))

        QTest.mouseDClick(window, Qt.LeftButton, Qt.NoModifier, on_picture)
        settle(0.4)
        filled = read(window, "cinema")
        kept = video._paused
        call(window, "leaveCinema")
        settle(0.4)
        self.check("two presses on the picture fill the screen, and leave it playing",
                   filled is True and not read(window, "cinema") and kept is False
                   and read(bridge, "viewKind") == "watching",
                   f"filled {filled}, paused {kept}")
        video._idle, video._paused, video._showing = was
        video.stateChanged.emit()
        video.videoChanged.emit()

    def quick_boxes(self, bridge, window) -> None:
        """A press on Put in a box takes the first box, and on Put in a music
        box the favourites, a second press takes it out again, and the menu
        of all of them is left for the pointer resting on the entry."""
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        model = bridge._model
        key = model.key_at(0)
        first = read(bridge, "boxes")[0]["id"]
        menu = find(window, "videoMenu")
        found = []
        for name, entry_text in (("cardVideoBoxMenu", "Put in a box"),
                                 ("cardMusicBoxMenu", "Put in a music box")):
            for _ in range(2):
                write(window, "menuKey", key)
                find(window, "cardVideoBoxMenu").setProperty(
                    "holding", bridge.boxesHolding(key))
                find(window, "cardMusicBoxMenu").setProperty(
                    "holding", bridge.cardSongBoxes(key))
                menu.open()
                settle(0.3)
                entry = next((item for text, item in menu_entries(menu)
                              if text.strip() == entry_text), None)
                if entry is None:
                    found.append(None)
                    menu.close()
                    continue
                at = entry.mapToScene(QPointF(read(entry, "width") / 2,
                                              read(entry, "height") / 2))
                QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier,
                                 QPoint(round(at.x()), round(at.y())))
                settle(0.4)
                held = (first in bridge.boxesHolding(key) if name == "cardVideoBoxMenu"
                        else 0 in bridge.cardSongBoxes(key))
                found.append((held, bool(read(menu, "opened")),
                              bool(read(find(window, name), "opened"))))
                menu.close()
                settle(0.2)
        self.check("a press on Put in a box puts it in the first box and a second takes it out, "
                   "and the same with the favourites",
                   found == [(True, False, False), (False, False, False)] * 2, str(found))
        # Resting on the entry still opens the menu of every box. A control
        # takes whether it follows hover from the platform, and offscreen says
        # no, so it is told to here; on Wayland it is on by itself (measured).
        menu.open()
        settle(0.3)
        entry = next((item for text, item in menu_entries(menu)
                      if text.strip() == "Put in a box"), None)
        rested = None
        if entry is not None:
            write(entry, "hoverEnabled", True)
            at = entry.mapToScene(QPointF(read(entry, "width") / 2, read(entry, "height") / 2))
            QTest.mouseMove(window, QPoint(round(at.x()) - 6, round(at.y())))
            settle(0.1)
            QTest.mouseMove(window, QPoint(round(at.x()), round(at.y())))
            settle(0.6)
            rested = bool(read(find(window, "cardVideoBoxMenu"), "opened"))
        menu.close()
        settle(0.3)
        self.check("and resting the pointer on it opens the menu of every box", rested is True,
                   str(rested))

    def the_menus_on_the_picture(self, bridge, window, key: str) -> None:
        """Speed, captions and quality over the picture, and the frame the bar
        shows under the pointer, as a video whose resolve brought them all."""
        import os
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtTest import QTest

        def spot(item, fx, fy):
            at = item.mapToScene(QPointF(read(item, "width") * fx, read(item, "height") * fy))
            return QPoint(round(at.x()), round(at.y()))

        def entries(menu):
            listed = menu.property("contentItem")
            inner = listed.property("contentItem") if listed is not None else None
            return [(str(read(child, "text")), child) for child in
                    (inner.childItems() if inner is not None else [])
                    if read(child, "text") is not None and hasattr(child, "click")]

        root = window.contentItem()
        video = bridge._video
        sheet = os.path.join(os.environ.get("XDG_CACHE_HOME", "/tmp"), "walk-storyboard.png")
        picture = QImage(960, 540, QImage.Format.Format_RGB32)
        picture.fill(QColor("#336699"))
        picture.save(sheet)
        was = (video._idle, video._paused, video._showing, video._dur, video._pos)
        video._idle, video._paused, video._showing = False, False, True
        video._dur, video._pos = 300.0, 10.0
        video._extras[key] = {
            "heights": [1440, 720],
            "captions": [{"code": "de", "name": "German", "auto": False,
                          "url": "file:///walk/de.vtt"},
                         {"code": "en", "name": "English", "auto": True,
                          "url": "file:///walk/en.vtt"}],
            "storyboard": {"sheets": [f"file://{sheet}"], "width": 320, "height": 180,
                           "columns": 3, "rows": 3, "fps": 0.03}}
        # Fetched under a ceiling of 1440 and come back at it, whatever the
        # screen of the walk makes Auto.
        video._under = 1440
        video._fetched[f"{key}@1440"] = 1440
        for signal in (video.stateChanged, video.videoChanged, video.progressChanged,
                       video.extrasChanged):
            signal.emit()
        settle(0.3)
        speed, captions, quality = (find(window, name) for name in
                                    ("watchSpeed", "watchCaptions", "watchQuality"))
        self.check("the picture offers its speed, captions and quality",
                   read(speed, "text") == "1×" and read(captions, "visible") is True
                   and str(read(quality, "text")).startswith("Auto ("),
                   f"{read(speed, 'text')}, CC {read(captions, 'visible')}, "
                   f"{read(quality, 'text')}")

        frame = find(window, "watchingFrame")
        QTest.mouseMove(window, spot(frame, 0.5, 0.4) - QPoint(8, 0))
        settle(0.2)
        QTest.mouseMove(window, spot(frame, 0.5, 0.4))
        settle(0.4)
        opened = []
        for button, name in ((speed, "watchSpeedMenu"), (captions, "watchCaptionMenu"),
                             (quality, "watchQualityMenu")):
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, spot(button, 0.5, 0.5))
            settle(0.4)
            menu = find(window, name)
            opened.append((name, bool(read(menu, "opened")),
                           [text.strip() for text, _ in entries(menu)]))
            if name == "watchSpeedMenu":
                pick = next((item for text, item in entries(menu) if text.strip() == "1.5×"), None)
            elif name == "watchCaptionMenu":
                pick = next((item for text, item in entries(menu)
                             if text.strip() == "German"), None)
            else:
                # The height it already plays at, so nothing is fetched again
                # in a walk that has no network to fetch it from.
                pick = next((item for text, item in entries(menu) if text.strip() == "1440p"),
                            None)
            if pick is not None:
                pick.click()
            settle(0.4)
        self.check("a press on each opens its menu, with what this video offers",
                   [one[1] for one in opened] == [True, True, True]
                   and opened[1][2] == ["Off   ✓", "German", "English (auto)"]
                   and opened[2][2] == ["Auto (1440p)   ✓", "1440p", "720p"],
                   "; ".join(f"{name} {up} {labels}" for name, up, labels in opened))
        self.check("and what is picked in them takes hold",
                   video.speed == 1.5 and video.captionShowing and video.quality == 1440
                   and read(quality, "text") == "1440p" and bool(read(captions, "on")),
                   f"speed {video.speed}, caption {video.captionShowing}, "
                   f"quality {video.quality} '{read(quality, 'text')}'")
        menus_closed = not any(read(find(window, name), "opened") for name in
                               ("watchSpeedMenu", "watchCaptionMenu", "watchQualityMenu"))
        # The wheel over the bar, as over the music's. Offscreen delivers no
        # synthetic wheel, so what a turn does is the player's own tests' and a
        # real window's; here the bar's pressing strip has something to catch it,
        # ahead of the volume the picture gives the wheel.
        scrub = find(window, "watchScrubWheel")
        self.check("the video's bar catches the wheel as well as the pointer",
                   scrub is not None and read(scrub, "enabled") is True
                   and scrub.parent() is find(window, "watchSeekArea"))

        bar = find(window, "watchSeekBar")
        QTest.mouseMove(window, spot(bar, 0.5, 0.5) - QPoint(6, 0))
        settle(0.2)
        QTest.mouseMove(window, spot(bar, 0.5, 0.5))
        settle(0.6)
        peek = find(window, "watchSeekPeek")
        shot = find(window, "watchSeekShot")
        self.check("the bar shows the frame under the pointer from the storyboard",
                   menus_closed and read(peek, "visible") is True
                   and str(read(shot, "source").toString()).endswith("walk-storyboard.png")
                   and read(shot, "implicitWidth") == 960
                   and round(read(shot, "width")) == 600,
                   f"peek {read(peek, 'visible')}, sheet {read(shot, 'source')}, "
                   f"{read(shot, 'implicitWidth')} wide drawn {read(shot, 'width')}")
        QTest.mouseMove(window, spot(find(window, "watchingSide"), 0.5, 0.5))
        settle(0.2)
        video.setSpeed(1.0)
        video.setCaption(-1)
        video.setQuality(0)
        video._extras.pop(key, None)
        video._idle, video._paused, video._showing, video._dur, video._pos = was
        for signal in (video.stateChanged, video.videoChanged, video.progressChanged,
                       video.extrasChanged):
            signal.emit()
        settle(0.3)

    def sponsorblock_on_the_picture(self, bridge, window, key: str) -> None:
        """The parts SponsorBlock's users marked: spans on the bar, a sponsor
        skipped with an Undo, an intro offered with a button, all pressed for
        real. The answer is put where a request would have left it."""
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest
        from weave.sources.sponsorblock import Segment

        def press(item):
            at = item.mapToScene(QPointF(read(item, "width") / 2, read(item, "height") / 2))
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier,
                             QPoint(round(at.x()), round(at.y())))
            settle(0.3)

        video = bridge._video
        was = (video._idle, video._paused, video._showing, video._dur, video._pos)
        video._idle, video._paused, video._showing = False, False, True
        video._dur = 300.0
        video._segments[key] = (Segment("intro", 0.0, 10.0, "walk-intro", 300.0),
                                Segment("sponsor", 60.0, 90.0, "walk-sponsor", 300.0))
        video.setSponsorBlock(True)
        settle(0.3)
        marks = items_named_like(find(window, "watchSeekTrack"), "watchSegmentMark")
        self.check("the bar marks what SponsorBlock's users marked, in its colours",
                   len(marks) == 2 and str(read(marks[1], "color").name()) == "#00d400",
                   f"{len(marks)} marks")
        pill = find(window, "watchingSegmentPill")
        words = find(window, "watchingSegmentWords")
        video._on_position(2.0)
        settle(0.3)
        offered = (bool(read(pill, "visible")), read(words, "text"))
        press(find(window, "watchingSegmentPress"))
        past_intro = video._pos
        video._on_position(61.0)
        settle(0.3)
        skipped = (video._pos, read(words, "text"))
        press(find(window, "watchingSegmentPress"))
        undone = video._pos
        video._on_position(61.0)
        settle(0.3)
        self.check("an intro is offered with a button and a sponsor skipped with an undo",
                   offered == (True, "Skip intro") and past_intro == 10.0
                   and skipped == (90.0, "Skipped sponsor") and undone == 60.0
                   and video._pos == 61.0 and not read(pill, "visible"),
                   f"offered {offered}, past {past_intro}, skipped {skipped}, undone {undone}, "
                   f"then at {video._pos} pill {read(pill, 'visible')}")
        video._buffer_watch.stop()
        video._buffered = ((0.0, 0.5),)
        video.bufferChanged.emit()
        settle(0.3)
        seek_track = find(window, "watchSeekTrack")
        fetched = items_named_like(seek_track, "watchBuffered")
        self.check("the bar shows how much of the video is fetched, lighter than the rest",
                   len(fetched) == 1
                   and abs(read(fetched[0], "width") - read(seek_track, "width") / 2) < 1,
                   f"{len(fetched)} spans")
        video._buffered = ()
        video.bufferChanged.emit()
        video.setSponsorBlock(False)
        video._segments.pop(key, None)
        video._idle, video._paused, video._showing, video._dur, video._pos = was
        for signal in (video.stateChanged, video.videoChanged, video.progressChanged,
                       video.sponsorChanged):
            signal.emit()
        settle(0.3)

    def where_videos_play_in_the_wizard(self, bridge, window) -> None:
        """The two pictures on the welcome page are the two buttons. Pressed
        for real, since a TapHandler cannot be called."""
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtTest import QTest

        root = window.contentItem()
        bridge.stepWizard(-1)
        settle(0.4)
        was = bridge.videosInWeave
        places = item_named(root, "wizardVideoPlaces")
        in_mpv, in_weave = item_named(root, "wizardInMpv"), item_named(root, "wizardInWeave")
        self.check("the page on where videos play shows both ways",
                   places is not None and bool(read(places, "visible"))
                   and in_mpv is not None and in_weave is not None)

        def press(item):
            at = item.mapToScene(QPointF(read(item, "width") / 2, read(item, "height") / 2))
            QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier,
                             QPoint(round(at.x()), round(at.y())))
            settle(0.3)

        queued = len(bridge._video.queue)
        press(in_weave)
        weave_picked = bridge.videosInWeave and bool(read(in_weave, "chosen"))
        # Where videos play in the window, a press that reached a card under
        # the pages would fill the window's queue, which makes it visible.
        hidden = read(bridge, "wizardHidden")
        press(item_named(root, "wizardBody"))
        press(item_named(root, "wizardHideWords"))
        words_took_it = read(bridge, "wizardHidden") != hidden
        bridge.setWizardHidden(hidden)
        press(in_mpv)
        mpv_picked = not bridge.videosInWeave and bool(read(in_mpv, "chosen"))
        self.check("and pressing a picture picks that way",
                   weave_picked and mpv_picked, f"weave {weave_picked}, mpv {mpv_picked}")
        self.check("and no press on the pages reaches the cards under them",
                   words_took_it and len(bridge._video.queue) == queued,
                   f"words {words_took_it}, queued {len(bridge._video.queue) - queued}")
        bridge.setVideosInWeave(was)
        bridge.stepWizard(1)
        settle(0.3)

    def the_companion(self, bridge, window) -> None:
        """What YouTube puts beside the song mpv plays, and mpv's playlist.

        Nothing is asked of anybody here: the answer is put where an answer
        would have been kept, and mpv's playlist is said the way the watcher
        says it.
        """
        step("the companion page")
        bridge.showCompanion()
        settle(0.5)
        page = find(window, "companionView")
        self.check("the companion page opens from its row",
                   page is not None and bool(read(page, "visible"))
                   and read(bridge, "viewKind") == "companion"
                   and not read(find(window, "grid"), "visible")
                   and not read(find(window, "detailPanel"), "visible"))
        self.check("and says what it is waiting for",
                   "Nothing is playing" in read(bridge, "companionNote"))
        cards = [{"video_id": f"walkcomp{i:03d}", "title": f"Walk song {i}",
                  "channel": "Walk band", "channel_id": "", "duration": "3:00", "views": "",
                  "age": "", "picture": ""} for i in range(9)]
        bridge._companion_cache["walknowplay"] = {
            "chips": [{"label": "Mix", "token": ""}, {"label": "All", "token": ""}],
            "cards": {"Mix": cards, "All": cards[:2]}}
        bridge._companion_known["walknowplay"] = {"title": "The walk song"}
        bridge._companion_video = "walknowplay"
        bridge._on_mpv_playlist([
            {"url": "https://www.youtube.com/watch?v=walknowplay", "current": True, "title": ""},
            {"url": "https://www.youtube.com/watch?v=walkcomp003", "current": False,
             "title": ""}])
        bridge.companionChanged.emit()
        settle(0.5)
        tiles = find(window, "companionTiles")
        call(tiles, "forceLayout")
        self.check("its tiles are the mix", read(tiles, "count") == 9,
                   f"{read(tiles, 'count')} tiles")
        self.check("and the one in mpv's queue says so",
                   [card["key"] in read(bridge, "companionQueued")
                    for card in read(bridge, "companionCards")].count(True) == 1)
        self.check("mpv's playlist is beside them", read(find(window, "companionQueue"),
                                                        "count") == 2)
        bridge.chooseCompanionChip("All")
        settle(0.3)
        self.check("a chip shows what it holds", read(tiles, "count") == 2)
        bridge.chooseCompanionChip("Mix")
        menu = find(window, "companionMenu")
        write(menu, "key", "yt:walkcomp001")
        menu.open()
        settle(0.3)
        inner = {text for name in ("companionMusicBoxMenu", "companionVideoBoxMenu")
                 for text, _ in menu_entries(find(window, name))}
        # The end of the queue is offered on the video page's tiles alone.
        labels = [text.strip() for text, item in menu_entries(menu)
                  if text not in inner and read(item, "visible")]
        self.check("a tile's menu puts it in mpv first, then in a box",
                   labels == ["Play next", "Play now", "Put in a box", "Put in a music box",
                              "Share"], ", ".join(labels))
        menu.close()
        settle(0.2)
        # An entry of mpv's playlist has its boxes and its address too.
        menu = find(window, "queueEntryMenu")
        write(menu, "key", "yt:walkcomp003")
        menu.open()
        settle(0.3)
        inner = {text for name in ("queueEntryMusicBoxMenu", "queueEntryVideoBoxMenu")
                 for text, _ in menu_entries(find(window, name))}
        labels = [text.strip() for text, _ in menu_entries(menu) if text not in inner]
        self.check("an entry of mpv's queue offers its boxes and its address",
                   labels == ["Put in a box", "Put in a music box", "Share"], ", ".join(labels))
        menu.close()
        settle(0.2)
        bridge._on_mpv_playlist([])
        bridge._companion_cache.clear()
        bridge._companion_video = ""
        bridge.selectGroup(-1)
        settle(0.4)

    def music_favourites_anywhere(self, bridge, window) -> None:
        """A song reaches the music boxes, favourites first, from any card.

        It used to be offered only where a press already listened, which is a
        playlist marked as music and the listening history. A Twitch entry is
        a channel rather than a video and is still left out.
        """
        step("music boxes from any card")
        menu = find(window, "videoMenu")
        write(window, "menuKey", "twitch:somebody")
        menu.open()
        settle(0.4)
        entries = dict((text.strip(), item) for text, item in menu_entries(menu))
        kept = entries.get("Put in a music box")
        self.check("a Twitch card is offered no music boxes",
                   kept is not None and read(kept, "visible") is False,
                   str(read(kept, "visible")) if kept is not None else "no entry")
        write(window, "menuKey", "yt:smokevid005")
        settle(0.3)
        self.check("an ordinary video is, wherever it is drawn",
                   kept is not None and read(kept, "visible") is True,
                   str(read(kept, "visible")) if kept is not None else "no entry")
        menu.close()
        settle(0.3)
        write(window, "menuKey", "")


    def favourite_from_a_card(self, bridge, window) -> None:
        """A favourite made from a card keeps the channel it is on.

        After scrolling, like every step that leaves the feed and comes back,
        since that check reads where the grid sits after a view change.
        """
        step("a favourite made from a card")
        bridge.selectGroup(-1)
        settle(0.4)
        # Made a favourite from a card, it keeps the channel its video is on,
        # and the name under it leads to that channel. It kept no channel at
        # all before, so pressing the name did nothing.
        row = bridge._model.row_for_key("yt:smokevid005") or {}
        channel = str(row.get("channelKey") or "")
        bridge.putCardInMusicBox("yt:smokevid005", 0)
        settle(0.2)
        kept_row = next((found for found in bridge._db.music_favorites()
                         if found["key"] == "yt:smokevid005"), None)
        maker = kept_row["artist_id"] if kept_row is not None else None
        self.check("a favourite made from a card keeps the channel it is on",
                   channel.startswith("yt:") and maker == channel.split(":", 1)[1],
                   f"channel {channel} kept {maker}")
        if maker:
            bridge.openArtistChannel(maker)
            settle(0.4)
            self.check("and its name leads to that channel, on its videos",
                       read(bridge, "viewKind") == "channel"
                       and bridge._view_channel == channel
                       and read(bridge, "channelTab") == "videos",
                       f"{read(bridge, 'viewKind')} {bridge._view_channel} "
                       f"{read(bridge, 'channelTab')}")
        bridge.putCardInMusicBox("yt:smokevid005", 0)
        settle(0.2)
        bridge.selectGroup(-1)
        settle(0.4)

        # A name whose channel has to be looked up says so beside where it was
        # pressed, until the answer. The press itself
        # cannot be made offscreen, so where it landed is written instead.
        from PySide6.QtCore import QPointF

        write(window, "lastPress", QPointF(300, 400))
        bridge._start_channel_looking()
        settle(0.3)
        pill = find(window, "lookingPill")
        placed = pill.mapToItem(None, 0, 0) if pill is not None else None
        self.check("a name being looked up says so beside the press",
                   pill is not None and read(pill, "visible") is True
                   and placed is not None
                   and 300 < placed.x() < 340 and 400 < placed.y() < 440,
                   "missing" if placed is None else f"at {placed.x():.0f},{placed.y():.0f}")
        bridge._stop_channel_looking()
        settle(0.3)
        self.check("and it goes when it answers", not read(pill, "visible"),
                   f"visible {read(pill, 'visible')}")

    def channel_playlists(self, bridge, window) -> None:
        """The playlists half of a channel page.

        Fed by hand, since reading the tab is a request and this walk makes
        none. What it proves is the half itself: the tabs, the tiles, opening
        one and keeping it.
        """
        from weave import paths
        from weave.db import Database, VideoRow
        from weave.sources.playlists import Playlist

        key = "yt:UCsmokesmokesmokesmokes1"
        listed = Database(paths.DB_FILE)
        # More than a screenful on purpose: the box for finding one by name
        # only appears once there is enough to look through, and the view
        # builds the tiles it draws rather than all of them, so both need a
        # list longer than a row.
        listed.replace_channel_playlists(key, [
            Playlist(f"PL{n:022d}", f"List {n}" + (" of songs" if n % 2 else ""),
                     f"https://i.ytimg.com/vi/list{n}/hq.jpg")
            for n in range(40)])
        listed.close()
        bridge.openChannel(key)
        settle(0.5)
        self.check("a channel opens on its videos", read(bridge, "channelTab") == "videos",
                   read(bridge, "channelTab"))
        root = window.contentItem()
        streamsTab = item_named(root, "channelStreamsTab")
        # The other seeded channel, which has one video and has never streamed.
        bridge.openChannel("yt:UCsmokesmokesmokesmokes2")
        settle(0.5)
        self.check("a channel that has never streamed offers no streams half",
                   streamsTab is not None and read(streamsTab, "visible") is False)

        # A stream of theirs, stored the way the streams feed stores one.
        stored = Database(paths.DB_FILE)
        stored.upsert_videos([VideoRow("youtube", "smokestream", key, "A stream that ended",
                                       published_at=1_700_000_500, live_status="was_live")])
        held = len(stored.feed(channel_key=key, hide_watched=False))
        stored.close()
        bridge.selectGroup(-1)
        settle(0.3)
        bridge.openChannel(key)
        settle(0.5)
        self.check("and one that has offers it",
                   read(streamsTab, "visible") is True)
        videos = read(find(window, "grid"), "count")
        bridge.showChannelTab("streams")
        settle(0.5)
        streams = read(find(window, "grid"), "count")
        badges = [item for item in items_named_like(root, "streamBadge")
                  if read(item, "visible")]
        self.check("a recording of a stream is badged as one",
                   len(badges) == 1, f"{len(badges)} badged")
        self.check("the two halves are the whole channel between them and nothing twice",
                   streams >= 1 and videos >= 1 and videos + streams == held,
                   f"{videos} videos, {streams} streams, {held} stored")
        bridge.showChannelTab("videos")
        settle(0.4)
        bridge.showChannelTab("playlists")
        settle(0.6)
        tiles = read(bridge, "channelPlaylists")
        self.check("and its playlists are a half of their own", len(tiles) == 40,
                   f"{len(tiles)} listed")
        self.check("with no count until one is opened",
                   all(tile["itemsText"] == "" for tile in tiles))
        self.check("and a picture from the listing, which costs no request",
                   all(tile["thumbnail"] != "" for tile in tiles),
                   ", ".join(str(tile["thumbnail"])[:24] for tile in tiles))
        self.check("drawn as tiles", item_named(root, "playlistTile") is not None)

        # A Flow of every tile built a card, a picture and a fetch for all of
        # them at once, which is what a channel listing a thousand playlists
        # made expensive. A view builds what it draws and a little ahead.
        built = len(items_named_like(root, "playlistTile"))
        self.check("and built by the view rather than all at once", built < len(tiles),
                   f"{built} of {len(tiles)} built")

        finder = item_named(root, "playlistSearchField")
        counted = item_named(root, "playlistCount")
        self.check("a box for finding one by name is offered",
                   finder is not None and read(finder, "visible") is True)
        self.check("with how many there are beside it",
                   "40 playlists" in str(read(counted, "text")), str(read(counted, "text")))
        write(finder, "text", "of songs")
        settle(0.4)
        self.check("typing in it leaves the ones that match",
                   "20 of 40" in str(read(counted, "text")), str(read(counted, "text")))
        self.check("and it looks through what is stored, so nothing is asked for",
                   len(read(bridge, "channelPlaylists")) == 40)
        write(finder, "text", "nothing is called this")
        settle(0.4)
        word = item_named(root, "playlistsWord")
        self.check("a name nothing carries says so rather than drawing nothing",
                   read(word, "visible") is True
                   and "No playlist here by that name." == str(read(word, "text")),
                   str(read(word, "text")))
        write(finder, "text", "")
        settle(0.4)

        bridge.openChannelPlaylist(tiles[0]["key"], tiles[0]["title"])
        settle(0.5)
        self.check("opening one shows it", read(bridge, "viewKind") == "playlist"
                   and read(bridge, "viewPlaylist") == tiles[0]["key"],
                   f"{read(bridge, 'viewKind')} {read(bridge, 'viewPlaylist')}")
        self.check("and it stays out of your own playlists",
                   not any(row["ext_id"] == tiles[0]["key"] for row in read(bridge, "playlists")))

        bar = item_named(root, "playlistHeader")
        self.check("a bar above it says where it came from",
                   bar is not None and read(bar, "visible") is True)
        back = item_named(root, "playlistBack")
        self.check("with the channel named on the way back",
                   back is not None and "Smoke" in str(read(back, "text")),
                   str(read(back, "text")) if back else "no button")
        call(back, "clicked")
        settle(0.5)
        self.check("and pressing it lands on the playlists half again",
                   read(bridge, "viewKind") == "channel"
                   and read(bridge, "channelTab") == "playlists",
                   f"{read(bridge, 'viewKind')} {read(bridge, 'channelTab')}")

        bridge.openChannelPlaylist(tiles[0]["key"], tiles[0]["title"])
        settle(0.5)
        keep = item_named(root, "playlistKeep")
        self.check("the bar offers keeping it", read(keep, "text") == "Keep",
                   str(read(keep, "text")))
        # And turning it round, kept or not, which the button says.
        turn = item_named(root, "playlistReverse")
        self.check("the bar offers turning it round", read(turn, "text") == "Reverse",
                   str(read(turn, "text")))
        call(turn, "clicked")
        settle(0.4)
        self.check("and says so once it is", read(turn, "text") == "Reversed"
                   and bridge._db.playlist_reversed(tiles[0]["key"]), str(read(turn, "text")))
        call(turn, "clicked")
        settle(0.3)
        call(keep, "clicked")
        settle(0.4)
        self.check("and says so once it is kept", read(keep, "text") == "Kept",
                   str(read(keep, "text")))
        bridge.keepPlaylist(tiles[0]["key"], False)
        settle(0.3)

        bridge.keepPlaylist(tiles[0]["key"], True)
        settle(0.4)
        self.check("keeping it gives it a place of its own",
                   [row["ext_id"] for row in read(bridge, "keptPlaylists")] == [tiles[0]["key"]],
                   ", ".join(str(row["title"]) for row in read(bridge, "keptPlaylists")))

        # The wheel over the sidebar walks the selection rather than scrolling,
        # so a section it does not know about cannot be reached with a wheel at
        # all. The kept ones were drawn below the last entry it walked.
        bridge.keepPlaylist(tiles[0]["key"], True)
        settle(0.4)
        bridge.selectGroup(-1)
        settle(0.3)
        reached = False
        for _ in range(40):
            bridge.stepSelection(1)
            if read(bridge, "sidebarPlaylist") == tiles[0]["key"]:
                reached = True
                break
        settle(0.4)
        self.check("the wheel reaches the kept ones at the foot of the sidebar",
                   reached and read(bridge, "viewPlaylist") == tiles[0]["key"],
                   f"{read(bridge, 'viewKind')} {read(bridge, 'viewPlaylist')}")

        heading = find(window, "keptHeading")
        self.check("the section has a heading of its own, with room to be seen",
                   heading is not None and read(heading, "visible") is True
                   and float(read(heading, "height")) > 0,
                   f"height {read(heading, 'height') if heading else 'no heading'}")

        chooser = find(window, "keptChooser")
        call(chooser, "open")
        settle(0.4)
        self.check("they have a settings window of their own",
                   read(chooser, "opened") is True)
        rows = items_named_like(root, "keptDrop")
        self.check("with a way to let one go", len(rows) == 1, f"{len(rows)} rows")
        self.check("its order is changed by a handle, not by arrows",
                   len(items_named_like(root, "keptGrip")) == 1
                   and not items_named_like(root, "keptUp"))
        call(rows[0], "clicked")
        settle(0.4)
        self.check("which takes it out of the section",
                   read(bridge, "keptPlaylists") == [])
        call(chooser, "close")
        settle(0.3)
        bridge.selectGroup(-1)
        settle(0.3)

    def bar(self, bridge, window) -> None:
        """The line in the bar has to say all of what it says.

        It was cut short with plenty of bar left over, because its cell was
        sized from the label's own implicit width, which the label then elided
        to fit the cell.
        """
        label = find(window, "status")
        for text in ("feeds 12 of 15", "durations 1 of 1",
                     "455 subscriptions found, 12 newly tracked"):
            bridge._set_status(text)
            settle(0.35)
            self.check(f"the bar says {text.split()[0]} in full",
                       read(label, "width") >= read(label, "implicitWidth") - 1,
                       f"{read(label, 'width'):.0f} of {read(label, 'implicitWidth'):.0f}")

    def live_cards(self, bridge, window) -> None:
        """The streamer's face on a live card, and what a long title does.

        It used to sit in the row with the name, in a column that is centred
        and grows with what is in it, so a title needing two lines pushed the
        face to within two pixels of the top of the card, inside a corner eight
        pixels round and over the coloured edge. Nothing can move it now, which
        is what this measures, with the worst title the card can be given.
        """
        from weave import paths
        from weave.db import Database

        # An address rather than a file, because qml_source blanks anything
        # that is not http and an empty avatar draws nothing to measure. It
        # never answers, which is fine: what is being measured is where the
        # face sits, not what is in it.
        art = "https://pictures.invalid/live-face.jpg"
        db = Database(paths.DB_FILE)
        rows = []
        for index, title in enumerate(
                ["Short one",
                 "A much longer stream title that will certainly wrap onto two lines"]):
            login = f"streamer{index}"
            db.add_channel(f"twitch:{login}", "twitch", login, f"Streamer {index}", art)
            rows.append({"channel_key": f"twitch:{login}", "login": login,
                         "display_name": f"Streamer {index}", "title": title,
                         "game": "A game", "viewers": 900 + index,
                         "started_at": 1, "thumbnail_url": art})
        db.replace_live("twitch", rows)
        db.close()
        # The bar shows only once a check has answered and only while it is
        # unrolled. Neither is true by itself in a walk that never asks
        # anything, so both are said here rather than waited for.
        bridge._live_ready = True
        bridge._live_collapsed = False
        bridge.liveChanged.emit()
        settle(1.0)
        self.check("the live bar unrolls for them",
                   float(read(find(window, "liveBar"), "height")) > 100,
                   f"{read(find(window, 'liveBar'), 'height'):.0f} px tall")

        root = window.contentItem()
        faces = [one for one in items_named_like(root, "streamAvatarRing")
                 if read(one, "visible")]
        self.check("a live card carries the streamer's face", len(faces) == 2,
                   f"{len(faces)} of them")
        self.check("and it is worth seeing rather than a dot",
                   all(float(read(one, "width")) >= 26 for one in faces),
                   ", ".join(f"{read(one, 'width'):.0f}" for one in faces))

        worst = 0.0
        card_height = 0.0
        radius = 0.0
        for one in faces:
            card = one.parent().parent()          # the ring's picture, then the card
            top = one.mapToItem(card, 0, 0).y()
            bottom = top + float(read(one, "height"))
            card_height = float(read(card, "height"))
            radius = float(read(card, "radius"))
            worst = max(worst, radius - top, bottom - (card_height - radius))
        self.check("and no title can push it onto the card's edge",
                   worst <= 0.5,
                   f"{worst:.1f} px into a {radius:.0f} px corner of a "
                   f"{card_height:.0f} px card")

        db = Database(paths.DB_FILE)
        db.replace_live("twitch", [])
        db.close()
        bridge._live_ready = False
        bridge.liveChanged.emit()
        settle(0.4)

    def every_live_card(self, bridge, window) -> None:
        """A check leaves the cards where they are, and Show all fits them.

        Every check used to hand the bar a new list, and a bar scrolled along
        to find somebody was sent back to its start each time: 900 px to 0,
        measured. Show all puts every card in rows down the bar, as many rows
        as it takes, and One row puts them back.
        """
        from weave import paths
        from weave.db import Database

        art = "https://pictures.invalid/live-frame.jpg"
        db = Database(paths.DB_FILE)
        rows = []
        for index in range(14):
            login = f"allstreamer{index:02d}"
            db.add_channel(f"twitch:{login}", "twitch", login, f"All Streamer {index}", art)
            rows.append({"channel_key": f"twitch:{login}", "login": login,
                         "display_name": f"All Streamer {index}", "title": "A stream",
                         "game": "A game", "viewers": 2000 - index * 10,
                         "started_at": 1, "thumbnail_url": art})
        db.replace_live("twitch", rows)
        db.close()
        bridge._live_ready = True
        bridge._live_collapsed = False
        bridge.liveChanged.emit()
        settle(1.0)

        live = find(window, "liveBar")
        strip = find(window, "liveStrip")
        write(strip, "contentX", 300.0)
        settle(0.2)
        db = Database(paths.DB_FILE)
        with db.conn as conn:
            conn.execute("UPDATE live_streams SET viewers = viewers + 7")
        db.close()
        bridge.liveChanged.emit()
        settle(0.4)
        self.check("a check leaves a scrolled bar where it was",
                   abs(float(read(strip, "contentX")) - 300) < 1,
                   f"contentX {read(strip, 'contentX')}")

        twitch = [row["thumbnail"] for row in bridge._live_model.rows()]
        self.check("a Twitch frame is asked for again every five minutes",
                   twitch and all("#live=" in picture for picture in twitch),
                   twitch[0] if twitch else "no rows")

        def cards():
            return [one.parent().parent()
                    for one in items_named_like(window.contentItem(), "streamAvatarRing")]

        bridge.setLiveAll(True)
        settle(0.8)
        per_row = int(read(live, "perRow"))
        lines = -(-14 // per_row)
        wanted = min(34 + lines * 82, int(read(live, "ceiling")))
        self.check("Show all unrolls the bar to every row of cards",
                   abs(float(read(live, "height")) - wanted) < 1,
                   f"{read(live, 'height')} of {wanted}, {per_row} across")
        width = float(read(strip, "width"))
        height = float(read(strip, "height"))
        outside = [card for card in cards()
                   if float(read(card, "x")) + float(read(card, "width")) > width + 1
                   or float(read(card, "y")) + float(read(card, "height")) > height + 1]
        self.check("and every card is inside it", len(cards()) == 14 and not outside,
                   f"{len(cards())} cards, {len(outside)} outside")
        right = max(float(read(card, "x")) + float(read(card, "width")) for card in cards())
        self.check("and each row reaches across the bar", abs(right - width) < 2,
                   f"rows end at {right:.0f} of {width:.0f}")
        self.check("from the start of it", abs(float(read(strip, "contentX"))) < 1,
                   f"contentX {read(strip, 'contentX')}")
        self.check("and it is remembered",
                   Database(paths.DB_FILE).get_state("live_all", "") == "1")

        bridge.setLiveAll(False)
        settle(0.8)
        self.check("One row rolls it back up",
                   abs(float(read(live, "height")) - 116) < 1,
                   f"{read(live, 'height')}")
        self.check("with every card back in the one row",
                   all(abs(float(read(card, "y"))) < 1 for card in cards()),
                   ", ".join(f"{read(card, 'y')}" for card in cards()[:4]))

        # A stream that is always on and never wanted, kept out by its channel.
        heading = find(window, "liveHeading")
        hidden_button = find(window, "liveHiddenButton")
        self.check("nothing is hidden to begin with",
                   not read(hidden_button, "visible"), str(read(hidden_button, "visible")))
        bridge.hideStream("twitch:allstreamer00")
        settle(0.5)
        self.check("a hidden stream leaves the bar",
                   len(cards()) == 13 and read(heading, "text").endswith("13"),
                   f"{len(cards())} cards, {read(heading, 'text')}")
        self.check("and a button says one is hidden",
                   read(hidden_button, "visible") is True
                   and read(hidden_button, "text").endswith("1"),
                   f"{read(hidden_button, 'visible')} {read(hidden_button, 'text')}")

        bridge.setLiveShowHidden(True)
        settle(0.5)
        tucked = [card for card in cards() if read(card, "isHidden")]
        self.check("pressed, it comes back after all the others, faded",
                   len(cards()) == 14 and len(tucked) == 1
                   and int(read(tucked[0], "index")) == 13
                   and float(read(tucked[0], "opacity")) < 1,
                   f"{len(cards())} cards, {len(tucked)} hidden, "
                   + (f"at {read(tucked[0], 'index')} opacity {read(tucked[0], 'opacity')}"
                      if tucked else ""))
        self.check("and the heading still counts only the others",
                   read(heading, "text").endswith("13"), read(heading, "text"))

        menu = find(window, "streamMenu")
        write(live, "menuKey", "twitch:allstreamer00")
        write(live, "menuHidden", True)
        call(menu, "open")
        settle(0.3)
        entry = find(window, "streamHideEntry")
        self.check("its menu offers to show it again",
                   read(entry, "text") == "Show this stream again", read(entry, "text"))
        # And its address, the way a video card's menu has it. A Twitch stream
        # is its channel's page, which is what a press hands mpv too.
        from PySide6.QtGui import QGuiApplication

        from weave.ui.areas.live import COPIED_LIVE_NOTE

        QGuiApplication.clipboard().setText("")
        self.check("its menu offers to share it too",
                   click_entry(menu, "Share"), ", ".join(t for t, _ in menu_entries(menu)))
        settle(0.3)
        noted = [card for card in cards() if read(item_named(card, "streamNote"), "visible")]
        word = item_named(noted[0], "streamNoteWord") if noted else None
        self.check("sharing a stream copies its address and says so on its card alone",
                   QGuiApplication.clipboard().text() == "https://www.twitch.tv/allstreamer00"
                   and len(noted) == 1 and read(noted[0], "channelKey") == "twitch:allstreamer00"
                   and word is not None and read(word, "text") == COPIED_LIVE_NOTE,
                   f"{QGuiApplication.clipboard().text()!r}, {len(noted)} cards noted")
        # The streamer's face is lifted over the frames, and the note first
        # went under it, so the face hid the start of the word.
        if noted:
            note = item_named(noted[0], "streamNote")
            siblings = note.parentItem().childItems()
            mine = next(at for at, one in enumerate(siblings) if one.objectName() == "streamNote")
            over = [one.objectName() or type(one).__name__
                    for at, one in enumerate(siblings)
                    if at != mine and one.isVisible()
                    and (one.z() > note.z() or (one.z() == note.z() and at > mine))]
            face = item_named(noted[0], "streamAvatarRing")
            self.check("and the note is drawn over the whole picture, the face included",
                       not over and face is not None and face.isVisible(),
                       f"under {', '.join(over)}" if over else f"face shown {face is not None}")
        self.check("and the menu goes", not read(menu, "visible"), str(read(menu, "visible")))
        bridge._set_card_note("", "")
        settle(0.3)

        bridge.showStream("twitch:allstreamer00")
        settle(0.5)
        self.check("shown again, it is back in its place",
                   len(cards()) == 14 and not any(read(card, "isHidden") for card in cards())
                   and not read(hidden_button, "visible"),
                   f"{len(cards())} cards, button {read(hidden_button, 'visible')}")
        bridge.setLiveShowHidden(False)
        settle(0.3)

        db = Database(paths.DB_FILE)
        db.replace_live("twitch", [])
        db.close()
        bridge._live_ready = False
        bridge.liveChanged.emit()
        settle(0.4)

    def following(self, bridge, window) -> None:
        """Following a channel by name, which the plus above the list offers.

        It was a box in the toolbar beside the search box, which asked people
        to know the difference between the two before they had used either.
        """
        root = window.contentItem()
        self.check("the toolbar holds one box, not two", find(window, "addField") is None)
        menu = find(window, "channelsMenu")
        menu.open()
        settle(0.3)
        entries = [text.strip() for text, _ in menu_entries(menu)]
        self.check("the plus offers both things it could mean",
                   entries == ["Follow a channel", "New group"], ", ".join(entries))
        menu.close()
        settle(0.2)

        popup = find(window, "followChannel")
        popup.open()
        settle(0.4)
        self.check("following one opens its own box",
                   item_named(root, "followField") is not None)
        bridge.addChannel("definitely not a channel")
        settle(0.4)
        answer = item_named(root, "followAnswer")
        self.check("and it says when a reference is not one",
                   answer is not None and read(answer, "visible"),
                   str(read(answer, "text")) if answer is not None else "missing")
        popup.close()
        settle(0.3)

    def boxes(self, bridge, window) -> None:
        """A box is ordered by hand the way a group is."""
        first = bridge.createBox("Alpha")
        second = bridge.createBox("Beta")
        settle(0.3)
        menu = find(window, "boxMenu")
        write(menu, "boxId", first)
        write(menu, "boxName", "Alpha")
        menu.open()
        settle(0.3)
        entries = [text.strip() for text, _ in menu_entries(menu)]
        self.check("the box menu is in the order it is meant to be in",
                   entries == ["Rename", "Move up", "Move down", "Delete the box"],
                   ", ".join(entries))
        menu.close()
        settle(0.2)
        names = [box["name"] for box in read(bridge, "boxes")]
        bridge.moveBox(second, -1)
        settle(0.3)
        moved = [box["name"] for box in read(bridge, "boxes")]
        self.check("a box can be moved up", moved.index("Beta") < moved.index("Alpha"),
                   f"{', '.join(names)} to {', '.join(moved)}")
        bridge.moveBox(second, 1)
        settle(0.3)
        back = [box["name"] for box in read(bridge, "boxes")]
        self.check("and down again", back == names, ", ".join(back))
        # The same question for a box, which lists its videos.
        bridge.addToBox(first, "yt:smokevid001")
        settle(0.3)
        confirm = find(window, "confirmDelete")
        confirm.ask("box", first, "Alpha")
        settle(0.4)
        self.check("deleting a box asks first too", read(confirm, "visible"))
        self.check("and lists the videos in it",
                   read(find(window, "confirmMembers"), "count") == 1,
                   f"count {read(find(window, 'confirmMembers'), 'count')}")
        call(find(window, "confirmDeleteButton"), "click")
        settle(0.4)
        self.check("and the button on it does the deleting",
                   not any(box["id"] == first for box in read(bridge, "boxes")))

        bridge.deleteBox(second)
        settle(0.3)

    def wizard(self, bridge, window) -> None:
        """The pages a fresh install is walked through.

        Opened by hand here. Whether they open by themselves is a rule about
        channels and Twitch, and this walk has both of those in whatever state
        the steps before it left them.
        """
        root = window.contentItem()
        # The settings page says which theme is in use, and it is built whether
        # or not it is the view showing, so it answers from here too.
        current = find(window, "currentTheme")
        bridge.openWizard()
        settle(0.5)
        # The popup itself is not a visual item, so what is looked for is what
        # it draws.
        self.check("the getting started pages open",
                   read(bridge, "wizardOpen") and item_named(root, "wizardTitle") is not None)
        self.check("they begin at the welcome",
                   str(read(item_named(root, "wizardTitle"), "text")) == "Welcome to Weave",
                   str(read(item_named(root, "wizardTitle"), "text")))
        self.check("with nothing to go back to", not read(item_named(root, "wizardBack"), "enabled"))

        titles = []
        while str(read(item_named(root, "wizardNext"), "text")) != "Done":
            bridge.stepWizard(1)
            settle(0.3)
            titles.append(str(read(item_named(root, "wizardTitle"), "text")))
            if len(titles) > 8:
                break
        self.check("and walk through the rest", len(titles) >= 3 and all(titles),
                   ", ".join(titles))
        self.check("one of them asks where search suggestions come from",
                   "Search suggestions" in titles, ", ".join(titles))
        self.check("and one where videos play, before how it is used",
                   titles[-2:] == ["How videos play", "How it is used"], ", ".join(titles))

        self.check("the last one finishes rather than going on",
                   str(read(item_named(root, "wizardNext"), "text")) == "Done",
                   str(read(item_named(root, "wizardNext"), "text")))
        if self.shot:
            self.check("wizard written", screenshot(window, shot_beside(self.shot, "wizard")))

        self.where_videos_play_in_the_wizard(bridge, window)

        # The themes are tried here rather than described, so the buttons have
        # to be the real ones and pressing one has to change the window.
        # Back onto the page that holds them, two before the last one the walk
        # above ended on.
        bridge.stepWizard(-2)
        settle(0.4)
        was = str(read(current, "text"))
        buttons = items_named_like(item_named(root, "wizardThemes"), "wizardTheme")
        self.check("the themes can be tried from the pages", len(buttons) > 3,
                   f"{len(buttons)} of them")
        other = next(item for item in buttons if str(read(item, "text")) != was)
        call(other, "click")
        settle(0.4)
        self.check("and pressing one changes the window",
                   str(read(current, "text")) == str(read(other, "text")),
                   f"{was} to {read(current, 'text')}")
        call(next(item for item in buttons if str(read(item, "text")) == was), "click")
        settle(0.3)
        self.check("and the one it was on can be taken back",
                   str(read(current, "text")) == was, str(read(current, "text")))

        # The import page has to be able to say why it failed, since that is
        # the step that fails and the reason is never obvious.
        bridge.stepWizard(-3)
        bridge._on_import_failed("yt-dlp said: Sign in to confirm you are not a bot")
        settle(0.4)
        said = str(read(item_named(root, "wizardImportState"), "text"))
        self.check("a failed import says what went wrong", "Sign in" in said, said)

        bridge.setWizardHidden(True)
        settle(0.2)
        self.check("the box is remembered", read(bridge, "wizardHidden"))
        bridge.setWizardHidden(False)

        # Not modal on purpose. The overlay a modal popup brings swallows every
        # press that misses the card, and this window has no frame of its own,
        # so that would take away moving and resizing it while these are open.
        # The ground behind is a rectangle with no handler on it instead.
        popup = find(window, "wizard")
        self.check("they do not take the window hostage",
                   popup is not None and not read(popup, "modal") and not read(popup, "dim"))
        dim = find(window, "wizardDim")
        self.check("but the window behind is dimmed", dim is not None and read(dim, "visible"))

        call(item_named(root, "wizardClose"), "click")
        settle(0.4)
        self.check("the cross closes them", not read(bridge, "wizardOpen"))
        self.check("and the ground behind goes with them", not read(dim, "visible"))

    def updates(self, bridge, window) -> None:
        """News of a newer release, at the foot of the panel.

        Fed by hand here. The real answer comes from one request a day, which
        an offline walk must not make and could not rely on anyway.
        """
        line = find(window, "updateLine")
        self.check("nothing is said while there is no newer release",
                   not read(line, "visible"))
        bridge._on_update_found("v99.0.0", "https://example.invalid/releases/99.0.0")
        settle(0.4)
        self.check("a newer release shows at the foot of the panel", read(line, "visible"))
        self.check("and it says which one", read(bridge, "updateVersion") == "99.0.0",
                   str(read(bridge, "updateVersion")))
        self.check("in words rather than a number alone",
                   str(read(find(window, "updateHeadline"), "text")) == "A new version is available",
                   str(read(find(window, "updateHeadline"), "text")))
        self.check("and the list keeps clear of it",
                   read(find(window, "sidebarDrag"), "height") >= 0
                   and read(line, "height") > 0, f"{read(line, 'height'):.0f} px")
        if self.shot:
            self.check("update written", screenshot(window, shot_beside(self.shot, "update")))

        # The case that matters after an update has been installed.
        bridge._on_update_found("v" + str(read(bridge, "version")), "")
        settle(0.3)
        self.check("the version already running is never announced",
                   not read(line, "visible") and read(bridge, "updateVersion") == "",
                   str(read(bridge, "updateVersion")))

    def sidebar_order(self, bridge, window, box_id) -> None:
        """The window's own pages at the top, and that the wheel and the keys
        agree with the eye.

        Both go by a list rather than by what is drawn, so a row moved without
        it leaves the wheel stepping past a page that is plainly there.
        """
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtTest import QTest

        drawn = visible_children(find(window, "sidebarPlaces"))
        rows = [row for row in drawn if read(row, "icon")]
        names = [str(read(row, "label")) for row in rows]
        self.check("the window's own pages are at the top of the sidebar, each with its icon",
                   names == ["Feed", "Recommended", "Companion", "History", "Music"],
                   ", ".join(names))
        places = find(window, "sidebarPlaces")
        listed = find(window, "sidebarColumn")
        self.check("over the lists, which scroll under them",
                   places.mapToScene(QPointF(0, read(places, "height"))).y()
                   <= listed.parentItem().parentItem().mapToScene(QPointF(0, 0)).y() + 0.5)

        bridge.selectGroup(-1)
        settle(0.3)
        walked = [read(rows[0], "label") if read(rows[0], "selected") else "?"]
        for _ in rows[1:]:
            bridge.stepSelection(1)
            settle(0.2)
            walked += [str(read(row, "label")) for row in rows if read(row, "selected")]
        self.check("the wheel walks them in the order they are drawn", walked == names,
                   ", ".join(walked))
        # The box made for this walk is the only list there is.
        bridge.stepSelection(1)
        settle(0.3)
        self.check("and goes on into the lists below",
                   read(bridge, "viewKind") == "box" and read(bridge, "viewId") == box_id,
                   f"{read(bridge, 'viewKind')} {read(bridge, 'viewId')}")

        # Turned quickly, only the mark goes along. Opening every page on the
        # way is what put the window seconds behind the wheel.
        bridge.selectGroup(-1)
        settle(0.3)
        opened = []

        def note_opened():
            opened.append(str(read(bridge, "viewKind")))

        bridge.viewArrived.connect(note_opened)
        for _ in rows[1:]:
            bridge.stepSelection(1)
        marked = [str(read(row, "label")) for row in rows if read(row, "selected")]
        still = read(bridge, "viewKind")
        settle(0.4)
        bridge.viewArrived.disconnect(note_opened)
        self.check("a wheel turned quickly moves the mark and opens only where it rests",
                   marked == names[-1:] and still == "all" and opened == ["music"],
                   f"marked {marked}, on {still}, opened {opened}")

        pressed = []
        for number, row in enumerate(rows, start=1):
            QTest.keyClick(window, getattr(Qt.Key, f"Key_{number}"),
                           Qt.KeyboardModifier.ControlModifier)
            settle(0.2)
            pressed += [str(read(one, "label")) for one in rows if read(one, "selected")]
        self.check("Ctrl and a number opens each by its place from the top", pressed == names,
                   ", ".join(pressed))
        self.check("which each says when it is pointed at",
                   [read(row, "hint") for row in rows]
                   == [f"Ctrl+{number}" for number in range(1, len(rows) + 1)],
                   ", ".join(str(read(row, "hint")) for row in rows))
        bridge.selectGroup(-1)
        settle(0.3)

    def history_button(self, bridge, window) -> None:
        """Reading the history again, on the page rather than in the bar."""
        bridge.showHistory()
        settle(0.4)
        again = find(window, "historyRefresh")
        self.check("the history carries its own read it again button",
                   again is not None and read(again, "visible") is True)
        if again is not None:
            self.check("which says which half it would read",
                       str(read(again, "text")) == "Read it again",
                       str(read(again, "text")))
            bridge.showMusicInHistory(True)
            settle(0.4)
            self.check("and says the other thing over the listening",
                       str(read(again, "text")) == "Read the listening again",
                       str(read(again, "text")))
            # A press there listens, so the video is the menu's first entry,
            # in the place videos play, with the other place straight under
            # it. The same in either mode: the window's queue is left out.
            menu = find(window, "videoMenu")
            inner = {text for name in ("cardMusicBoxMenu", "cardVideoBoxMenu", "cardGroupMenu")
                     for text, _ in menu_entries(find(window, name))}
            was = bridge.videosInWeave
            for in_weave in (True, False):
                bridge.setVideosInWeave(in_weave)
                menu.open()
                settle(0.3)
                here, other = ("Weave", "mpv") if bridge.videosInWeave else ("mpv", "Weave")
                wanted = [f"Play in {here}"]
                if not bridge.videosInWeave or bridge.mpvFound:
                    wanted.append(f"Play in {other}")
                shown = [text.strip() for text, item in menu_entries(menu)
                         if text not in inner and read(item, "visible") is True]
                self.check(f"and over the listening the card menu leads with the video, "
                           f"{here} first and nothing between",
                           shown[:len(wanted) + 1] == wanted + ["Hide this video"],
                           ", ".join(shown[:4]))
                menu.close()
                settle(0.2)
            bridge.setVideosInWeave(was)
            bridge.showMusicInHistory(False)
            settle(0.3)
            # Reading it again is said beside the button, and only over the
            # half being read.
            from weave.ui.names import HISTORY

            reading = find(window, "historyReading")
            bridge._set_page_reading(HISTORY, "videos", "Reading your history")
            settle(0.3)
            over_it = reading is not None and read(reading, "visible") is True
            bridge._history_music = True
            bridge.viewChanged.emit()
            settle(0.3)
            over_other = reading is not None and read(reading, "visible") is True
            bridge._history_music = False
            bridge.viewChanged.emit()
            bridge._set_page_reading()
            settle(0.2)
            self.check("reading the history again is said beside its button",
                       over_it and not over_other,
                       f"over it {over_it}, over the other half {over_other}")
        action = find(window, "viewAction")
        self.check("and the bar no longer offers it",
                   action is not None and not read(action, "visible"),
                   str(read(action, "text")) if action is not None else "no button")
        bridge.selectGroup(-1)
        settle(0.3)

    def group_bar(self, bridge, window, group_id) -> None:
        """The row of buttons over a group, and where the first row starts.

        The history keeps its bar in place, because the two words there are the
        whole page. A group's three are a filter over a grid that gets
        scrolled, so they are drawn over the top of the grid and go with the
        reading. What has to hold either way is that the cards start at the
        same height, which is why the grid carries the room the buttons take as
        a content margin in a group and as a bar above it everywhere else.
        """
        from weave import paths
        from weave.db import Database, VideoRow

        # A channel of this step's own, put back at the end. The two seeded
        # channels are what the rest of the walk counts and searches, and one
        # of them is the channel that has never streamed, so borrowing either
        # of them here quietly broke two checks further down.
        third = "yt:UCsmokesmokesmokesmokes3"
        db = Database(paths.DB_FILE)
        db.remember_channel(third, "youtube", "UCsmokesmokesmokesmokes3", "Smoke three")
        # Enough to scroll, plus one stream, so all three buttons have
        # something different to answer. Remembered rather than followed, so
        # none of it reaches All.
        db.upsert_videos([
            VideoRow("youtube", f"grouponly{i:02d}", third, f"Third {i:02d}",
                     published_at=1_700_000_200 + i, duration_s=300)
            for i in range(20)
        ])
        db.upsert_videos([VideoRow("youtube", "groupstream1", third, "Third stream",
                                   published_at=1_700_000_300, duration_s=3600,
                                   live_status="was_live")])
        db.close()
        bridge.addChannelToGroup(group_id, third)
        settle(0.3)

        grid = find(window, "grid")
        # Measured in the history first, which is the bar this one has to line
        # up with. Its own y plus how far its content is pushed down is where
        # the first card sits, whichever way the room above is made.
        bridge.showHistory()
        settle(0.4)
        history_first = read(grid, "y") - read(grid, "contentY")

        bridge.selectGroup(group_id)
        settle(0.5)
        wait_until(lambda: read(grid, "count") > 20, 4.0)
        call(grid, "forceLayout")
        settle(0.2)

        clip = find(window, "groupBarClip")
        bar = find(window, "groupBar")
        edge = find(window, "groupBarEdge")
        ground = find(window, "groupBarGround")
        self.check("a group has the row of buttons",
                   clip is not None and bar is not None and read(clip, "visible"))
        if clip is None or bar is None or ground is None or edge is None:
            return

        group_first = read(grid, "y") - read(grid, "contentY")
        self.check("and its first row starts where the history's does",
                   abs(group_first - history_first) < 1,
                   f"history {history_first:.0f}, group {group_first:.0f}")
        self.check("the buttons are in place before anything is scrolled",
                   read(bar, "y") == 0, f"y {read(bar, 'y'):.0f}")
        self.check("with no line under them, since nothing is behind them",
                   read(edge, "opacity") == 0, f"opacity {read(edge, 'opacity'):.2f}")
        # The ground behind the buttons is the window's own, held still against
        # the window rather than sliding with them, so the strip is the colour
        # the window is painted at that height whatever the theme washes it
        # with. A flat colour here was the base under the wash and looked it.
        self.check("their ground is the window's own, lined up with it",
                   abs(read(ground, "y") + read(clip, "y") + read(bar, "y")) < 1
                   and abs(read(ground, "x") + read(clip, "x")) < 1,
                   f"ground at {read(ground, 'x'):.0f},{read(ground, 'y'):.0f} "
                   f"clip at {read(clip, 'x'):.0f},{read(clip, 'y'):.0f}")

        # All three, on rows that are already stored, so none of this asks
        # anything of YouTube.
        both = read(grid, "count")
        call(find(window, "groupVideos"), "click")
        settle(0.4)
        videos = read(grid, "count")
        call(find(window, "groupStreams"), "click")
        settle(0.4)
        streams = read(grid, "count")
        call(find(window, "groupAll"), "click")
        settle(0.4)
        self.check("videos and streams are the two halves of all of it",
                   videos + streams == both and videos > 0 and streams > 0,
                   f"all {both}, videos {videos}, streams {streams}")
        self.check("and all of it comes back", read(grid, "count") == both,
                   f"count {read(grid, 'count')}")
        self.check("which half is showing is remembered on the group",
                   str(read(bridge, "groupShows")) == "all",
                   str(read(bridge, "groupShows")))

        room = read(grid, "contentHeight") - read(grid, "height")
        self.check("the group is long enough to scroll", room > 0, f"{room:.0f} px")
        write(grid, "contentY", 300.0)
        settle(0.5)
        self.check("scrolling down takes the buttons out of the way",
                   read(bar, "y") <= -read(clip, "barHeight") + 1, f"y {read(bar, 'y'):.0f}")
        self.check("and out of reach with them", not read(bar, "enabled"))
        self.check("the line is under them once there is a card behind",
                   read(edge, "opacity") == 1, f"opacity {read(edge, 'opacity'):.2f}")
        self.check("and their ground is still held against the window",
                   abs(read(ground, "y") + read(clip, "y") + read(bar, "y")) < 1,
                   f"ground {read(ground, 'y'):.0f} clip {read(clip, 'y'):.0f} "
                   f"bar {read(bar, 'y'):.0f}")
        # And that they take the strip they sat in with them. The ground under
        # them is the whole window and is held still against it, so it stayed
        # behind when they left and went on painting a band of empty window
        # over the top of the grid, hiding whatever card was passing under.
        #
        # Measured rather than reasoned about, and by counting colours per row
        # rather than naming one, so it holds on any of the fourteen themes
        # and whatever the cards happen to be showing: a row of bare window is
        # one flat colour, a row with cards in it is not. With the band left
        # behind, every one of these rows was flat; with it gone, most are not.
        #
        # Offscreen paints nothing until it is asked to, and the first grab of
        # a run comes back before the scene graph has drawn, so it is asked
        # twice and the second one is the picture.
        window.grabWindow()
        settle(0.2)
        frame = window.grabWindow()
        rows = range(32, 86, 6)
        lively = sum(1 for down in rows
                     if colours_across(frame, read(grid, "x") + 4,
                                       read(grid, "y") + down,
                                       read(grid, "width") - 8) > 1)
        self.check("and leave the top of the grid to the cards", lively > 0,
                   f"{lively} of {len(rows)} rows below the top hold more than one colour")

        write(grid, "contentY", 250.0)
        settle(0.5)
        self.check("turning round brings them back", read(bar, "y") == 0,
                   f"y {read(bar, 'y'):.0f}")

        write(grid, "contentY", 900.0)
        settle(0.5)
        self.check("and down again takes them away again",
                   read(bar, "y") <= -read(clip, "barHeight") + 1, f"y {read(bar, 'y'):.0f}")
        write(grid, "contentY", -float(read(grid, "topMargin")))
        settle(0.5)
        self.check("back at the top they are in place with no line",
                   read(bar, "y") == 0 and read(edge, "opacity") == 0,
                   f"y {read(bar, 'y'):.0f} opacity {read(edge, 'opacity'):.2f}")
        if self.shot:
            screenshot(window, shot_beside(self.shot, "groupbar"))

        bridge.selectGroup(-1)
        settle(0.4)
        self.check("and no other view has them",
                   not read(clip, "visible"))

        # Put back, so what the rest of the walk counts is what it seeded.
        db = Database(paths.DB_FILE)
        db.remove_from_group(group_id, third)
        db.remove_channel(third)
        db.close()
        bridge.reload()
        settle(0.3)

    def scrolling(self, bridge, window) -> None:
        """A refresh landing while somebody is reading must not move the page.

        This is the one the reader notices. A poll finishes once a minute and
        reloads the grid, and while the model reset for that, the grid went
        back to the top at what felt like random moments.
        """
        from weave import paths
        from weave.db import Database, VideoRow

        db = Database(paths.DB_FILE)
        db.upsert_videos([
            VideoRow("youtube", f"scrollvid{i:02d}", "yt:UCsmokesmokesmokesmokes1",
                     f"Scroll {i}", published_at=1_600_000_000 + i, duration_s=60)
            for i in range(40)
        ])
        bridge.selectGroup(-1)
        bridge.reload()
        settle(0.4)
        grid = find(window, "grid")
        # The rows reach the model at once and the view lays them out when it
        # next draws, which offscreen it may not hurry to do. Measured with the
        # count already at forty six and the content still the height of two
        # rows, so the layout is asked for rather than waited on.
        wait_until(lambda: read(grid, "count") > 40, 4.0)
        call(grid, "forceLayout")
        settle(0.2)
        room = read(grid, "contentHeight") - read(grid, "height")
        self.check("the feed is long enough to scroll", room > 0,
                   f"{room:.0f} px of room, {read(grid, 'count')} cards")
        QQmlProperty.write(grid, "contentY", 300.0)
        settle(0.3)
        was = read(grid, "contentY")

        # What a poll comes back with almost every time: the same videos.
        bridge.reload()
        settle(0.4)
        self.check("a refresh with the same videos does not move the page",
                   abs(read(grid, "contentY") - was) < 1, f"{was:.0f} to {read(grid, 'contentY'):.0f}")

        # And what it comes back with when something was published.
        db.upsert_videos([VideoRow("youtube", "scrollfresh", "yt:UCsmokesmokesmokesmokes1",
                                   "Fresh", published_at=1_900_000_000, duration_s=60)])
        bridge.reload()
        settle(0.4)
        self.check("a new video arriving does not move it either",
                   abs(read(grid, "contentY") - was) < 1,
                   f"{was:.0f} to {read(grid, 'contentY'):.0f}")
        # Six seeded, forty for the scroll, the stream stored on the channel
        # page above and this one. The seventh seeded video is in a group
        # only, so All never held it, and the stream is here because a stream
        # of a channel you follow belongs in what you follow.
        self.check("and the new video is in the grid",
                   read(grid, "count") == 48, f"count {read(grid, 'count')}")

        # Every video arriving at the top used to carry the grid's current
        # card down with it. Nothing here uses a current card, yet a reset
        # scrolled to wherever it had been carried, so a view changed after a
        # few polls opened part way down the page. Bringing a hidden video
        # back is an arrival at the top that leaves the feed as it was.
        top = bridge._model.key_at(0)
        for _ in range(7):
            bridge.hideVideo(top)
            settle(0.2)
            bridge.unhideVideo(top)
            settle(0.2)
        self.check("arrivals at the top leave no current card behind",
                   read(grid, "currentIndex") == -1, str(read(grid, "currentIndex")))

        # A view change is the case that should go back to the top.
        bridge.showHistory()
        settle(0.3)
        bridge.selectGroup(-1)
        settle(0.4)
        self.check("changing view starts at the top", read(grid, "contentY") <= 0,
                   f"{read(grid, 'contentY'):.0f}")
        db.close()

    def run(self, engine, bridge, window) -> None:
        self.warnings = Warnings(engine)
        step("the boot")
        # The window puts these up itself, on a timer of its own 900 ms after
        # the boot. A settle stops when the loop goes quiet and the loop IS
        # quiet while that timer runs down, so this waits for the thing rather
        # than for a length of time.
        wait_until(lambda: read(bridge, "wizardOpen"), 5.0)
        # A scratch home has channels seeded and no Twitch, which is exactly
        # what the getting started pages are for, so they are already open and
        # everything below is behind them until they are put away.
        self.check("the getting started pages open themselves on a fresh copy",
                   read(bridge, "wizardOpen"))
        bridge.closeWizard()
        settle(0.3)
        # Where videos play is decided per machine when nobody has chosen, by
        # what mpv this one has, so the walk chooses mpv and walks the same on
        # every one. The window's own page is walked by asking for it.
        bridge.setVideosInWeave(False)
        settle(0.2)
        grid = find(window, "grid")
        self.check("grid has the seeded videos", read(grid, "count") == 6,
                   f"count {read(grid, 'count')}")

        # Every view, since a binding that only exists in one of them is only
        # evaluated once that view is shown.
        for name, slot in (("music", "showMusic"), ("debug", "showDebug"),
                           ("settings", "showSettings"),
                           ("recommended", "showRecommended"), ("history", "showHistory")):
            step(f"opening the {name} view")
            getattr(bridge, slot)()
            settle(0.3)
            self.check(f"{name} view opens", read(bridge, "viewKind") == name)
        step("back to All after the views")
        bridge.selectGroup(-1)
        settle(0.3)

        self.music(bridge, window)
        self.music_boxes(bridge, window)
        self.space_bar(bridge, window)
        self.now_playing(bridge, window)
        self.layers(bridge, window)

        # A box, then the video menu, whose boxes are a menu of their own
        # just above Share, the way the boxes of songs are just above that.
        step("the boxes and the video menu")
        box_id = bridge.createBox("Later")
        settle(0.2)
        menu = find(window, "videoMenu")
        menu.open()
        settle(0.3)
        boxes = find(window, "cardVideoBoxMenu")
        inside = [text.strip() for text, _ in menu_entries(boxes)]
        self.check("the boxes menu lists the new box and offers another",
                   any(text.endswith("Later") for text in inside)
                   and inside[-1].endswith("New box…"), ", ".join(inside))
        inner = set(inside) | {text.strip() for name in ("cardMusicBoxMenu", "cardGroupMenu")
                               for text, _ in menu_entries(find(window, name))}
        labels = [text.strip() for text, _ in menu_entries(menu) if text.strip() not in inner]
        self.check("video menu opens with its entries", len(labels) >= 7, ", ".join(labels))
        self.check("the channel's groups, then its boxes, then the music boxes, then Share",
                   labels[-4:] == ["Put channel in a group", "Put in a box",
                                   "Put in a music box", "Share"], ", ".join(labels[-4:]))
        menu.close()
        settle(0.2)
        self.quick_boxes(bridge, window)

        step("the sidebar order and the history's own button")
        self.sidebar_order(bridge, window, box_id)
        self.history_button(bridge, window)

        bridge.deleteBox(box_id)

        # A group made and found in the sidebar list.
        step("the groups")
        before = len(read(bridge, "groups"))
        group_id = bridge.createGroup("Smoke group")
        settle(0.2)
        self.check("a new group appears", len(read(bridge, "groups")) == before + 1)

        # The group's own window, and the rule it exists for: a channel put in
        # a group is followed for that group and All is left as it was.
        other = "yt:UCsmokesmokesmokesmokes2"
        bridge.addChannelToGroup(group_id, other)
        settle(0.3)
        bridge.selectGroup(group_id)
        settle(0.4)
        self.check("the group shows the channel put in it", read(grid, "count") == 1,
                   f"count {read(grid, 'count')}")
        bridge.selectGroup(-1)
        settle(0.4)
        self.check("and All is exactly as it was", read(grid, "count") == 6,
                   f"count {read(grid, 'count')}")

        self.group_bar(bridge, window, group_id)

        menu = find(window, "groupMenu")
        write(menu, "groupId", group_id)
        write(menu, "groupName", "Smoke group")
        menu.open()
        settle(0.3)
        labels = [text.strip() for text, _ in menu_entries(menu)]
        self.check("the group menu is in the order it is meant to be in",
                   labels == ["Rename", "Move up", "Move down", "Manage the group",
                              "Delete the group"], ", ".join(labels))
        menu.close()
        settle(0.2)

        # Deleting asks first, and shows what is inside so the right one goes.
        confirm = find(window, "confirmDelete")
        confirm.ask("group", group_id, "Smoke group")
        settle(0.4)
        self.check("deleting a group asks first", read(confirm, "visible"))
        self.check("and says which one",
                   str(read(find(window, "confirmName"), "text")) == "Smoke group",
                   str(read(find(window, "confirmName"), "text")))
        self.check("and lists what is in it",
                   read(find(window, "confirmMembers"), "count") == 1,
                   f"count {read(find(window, 'confirmMembers'), 'count')}")
        call(find(window, "confirmCancel"), "click")
        settle(0.3)
        self.check("and keeping it changes nothing",
                   not read(confirm, "visible")
                   and any(row["id"] == group_id for row in read(bridge, "groups")))

        # All is managed through the same window, and taking a channel out of
        # it is a decision the next import must not undo.
        write(menu, "groupId", -1)
        menu.open()
        settle(0.3)
        all_entries = [text.strip() for text, item in menu_entries(menu)
                       if read(item, "visible")]
        self.check("the feed offers only what it can do", all_entries == ["Manage the feed"],
                   ", ".join(all_entries))
        menu.close()
        settle(0.2)

        # All, which can be several hundred channels, so it is searched
        # rather than read through, and a reload arriving while somebody is
        # scrolling must not throw them back to the top.
        from weave import paths
        from weave.db import Database

        many = Database(paths.DB_FILE)
        for number in range(20):
            many.add_channel(f"yt:UCdrive{number:018d}", "youtube",
                             f"UCdrive{number:018d}", f"Channel {number:02d}")
        many.close()
        manage = find(window, "manageGroup")
        write(manage, "groupId", -1)
        manage.open()
        settle(0.6)
        rows = find(window, "manageGroupList")
        self.check("All can be managed like a group",
                   read(manage, "everyone").__len__() > 0,
                   f"{len(read(manage, 'everyone'))} channels")
        search = find(window, "manageSearchField")
        self.check("with a search when there are many", search is not None)

        # Something typed into it has to say whether it worked. The status
        # line does, but this window is drawn over it.
        answer = find(window, "manageAddAnswer")
        self.check("nothing is claimed before anything is typed",
                   not read(answer, "visible"), str(read(answer, "text")))
        bridge.addChannelToGroupByRef(-1, "definitely not a channel")
        settle(0.4)
        self.check("a reference that is not one says so",
                   read(answer, "visible") and read(bridge, "addState") == "failed",
                   str(read(answer, "text")))
        bridge.clearAddState()
        settle(0.2)
        self.check("and typing again clears the answer", not read(answer, "visible"))

        # A channel that resolves has to appear in the list it was added to
        # without the window being closed and opened again.
        was = len(read(manage, "everyone"))
        bridge._adding = -1
        bridge._on_channel_added("yt:UCaddedaddedaddedadded1", "youtube",
                                 "UCaddedaddedaddedadded1", "Added by hand")
        settle(0.6)
        self.check("one that is added appears at once",
                   len(read(manage, "everyone")) == was + 1,
                   f"{was} to {len(read(manage, 'everyone'))}")
        write(rows, "contentY", 40.0)
        settle(0.2)
        bridge.groupsChanged.emit()
        settle(0.4)
        self.check("and a reload does not throw the list back to the top",
                   abs(read(rows, "contentY") - 40.0) < 1, f"{read(rows, 'contentY'):.0f}")
        manage.close()
        settle(0.3)

        manage = find(window, "manageGroup")
        write(manage, "groupId", group_id)
        write(manage, "groupName", "Smoke group")
        call(manage, "open")
        settle(0.4)
        rows = find(window, "manageGroupList")
        self.check("the group window lists who is in it",
                   bool(read(manage, "visible")) and read(rows, "count") == 1,
                   f"count {read(rows, 'count')}")
        bridge.removeChannelFromGroup(group_id, other)
        settle(0.4)
        self.check("and empties as the last one is taken out", read(rows, "count") == 0,
                   f"count {read(rows, 'count')}")
        call(manage, "close")
        settle(0.2)
        bridge.deleteGroup(group_id)
        settle(0.2)

        # The two popups open and close cleanly.
        for name in ("playlistChooser", "namePopup"):
            popup = find(window, name)
            call(popup, "open")
            settle(0.3)
            opened = bool(read(popup, "visible"))
            call(popup, "close")
            settle(0.2)
            self.check(f"{name} opens and closes", opened and not read(popup, "visible"))

        # Search, local, then back out of it.
        bridge.search("Video 3")
        settle(0.3)
        self.check("local search shows one match",
                   read(bridge, "viewKind") == "search" and read(grid, "count") == 1)
        # Asking YouTube puts its own filters above the results. Offline the
        # answer never comes, which is fine: the row is about the question.
        filters = find(window, "searchFilters")
        self.check("the local search has no filters", not read(filters, "visible"))
        bridge.searchYouTube()
        settle(0.4)
        self.check("asking YouTube offers its filters", bool(read(filters, "visible")))
        sort = find(window, "searchSort")
        bridge.setSearchFilter("sort", "views")
        settle(0.3)
        self.check("a chosen filter names itself and is lit",
                   str(read(sort, "text")).startswith("Most viewed") and bool(read(sort, "accent")),
                   str(read(sort, "text")))
        bridge.search("Video 4")
        settle(0.3)
        self.check("other words on the same page keep the filters",
                   read(bridge, "searchFilters")["sort"] == "views")
        bridge.search("")
        settle(0.3)
        bridge.search("Video 3")
        settle(0.3)
        self.check("a search begun from another page starts without them",
                   read(bridge, "searchFilters")["sort"] == "relevance")
        bridge.search("")
        settle(0.3)
        self.check("emptying the search returns to the feed", read(bridge, "viewKind") == "all")

        # The settings page. Last, so the picture is of the page rather than
        # of the grid, and so the theme it is drawn in is the one just chosen.
        bridge.showDebug()
        settle(0.2)
        bridge.stepSelection(1)
        settle(0.3)
        self.check("the wheel walks from How things are onto Settings",
                   read(bridge, "viewKind") == "settings", read(bridge, "viewKind"))
        bridge.stepSelection(-1)
        settle(0.3)
        self.check("and back off it the way it came",
                   read(bridge, "viewKind") == "debug", read(bridge, "viewKind"))

        # Both of these pages are a column of rows rather than a grid, and both
        # scrolled at whatever a Flickable does by itself until they were given
        # the wheel step the videos use.
        for page in ("debugView", "settingsView"):
            view = find(window, page)
            self.check(f"{page} lends out the part that scrolls",
                       view is not None and read(view, "scrolls") is not None)

        # The report the page can write, which is the thing somebody sends when
        # nothing is arriving. Written for real, but into the scratch cache
        # rather than where the button puts it.
        #
        # Where it goes is the downloads folder, and that is HOME, which no
        # walk ever scratches: only the XDG directories are pointed somewhere
        # safe. So every run of this walk, and so every run of the suite, left
        # a bundle in the real downloads folder. Hundreds of them, before
        # anybody noticed. The button is still the thing pressed, and only the
        # place it writes to is taken away from it.
        from weave import paths, report as report_bundle
        went_to = paths.CACHE_DIR / "walk-report.zip"
        elsewhere, report_bundle.default_path = report_bundle.default_path, lambda: went_to
        root = window.contentItem()
        save = item_named(root, "exportReport")
        self.check("the page offers to save a report", save is not None)
        try:
            call(save, "clicked")
            ok = wait_until(lambda: read(bridge, "reportPath") != "", 20.0)
        finally:
            report_bundle.default_path = elsewhere
        self.check("and writing one says where it went", ok, read(bridge, "reportPath"))
        self.check("into the place this walk named, not the downloads folder",
                   read(bridge, "reportPath") == str(went_to),
                   str(read(bridge, "reportPath")))
        if ok:
            import zipfile
            with zipfile.ZipFile(read(bridge, "reportPath")) as bundle:
                held = sorted(bundle.namelist())
            self.check("the report holds the checks and the numbers",
                       "checks.txt" in held and "numbers.txt" in held, ", ".join(held))
        line = item_named(root, "reportLine")
        self.check("and the page says so", line is not None and read(line, "visible") is True)

        bridge.showSettings()
        settle(0.4)

        # The theme picker that replaced the toolbar's menu, which is the one
        # thing on the page that changes what the window looks like.
        current = find(window, "currentTheme")
        # A Repeater's delegates are visual children and not QObject children,
        # so findChild cannot reach them and childItems can. They arrive as
        # plain items rather than as buttons too, so the press is invoked
        # rather than called.
        choices = [item for item in find(window, "themeChoices").childItems()
                   if str(read(item, "objectName")).startswith("themeChoice")]
        labels = [str(read(item, "text")) for item in choices]
        self.check("the settings page offers the themes", len(choices) >= 2, ", ".join(labels))
        was = str(read(current, "text"))
        other = next((item for item in choices if str(read(item, "text")) != was), None)
        if other is not None:
            call(other, "click")
            settle(0.3)
            self.check("a theme can be chosen from the page",
                       str(read(current, "text")) == str(read(other, "text")),
                       f"{was} to {read(current, 'text')}")
            call(next(item for item in choices if str(read(item, "text")) == was), "click")
            settle(0.3)
            self.check("and the one it was on chosen again", str(read(current, "text")) == was,
                       str(read(current, "text")))

        # The ceiling for the pictures. Its entries live in a menu, whose
        # items are not visual children of anything reachable here, so the
        # choice is made through the same slot the menu calls and the button
        # is read to prove the binding followed.
        ceiling = find(window, "cacheCeiling")
        offered = [row["megabytes"] for row in read(bridge, "cacheChoices")]
        self.check("the settings page offers a ceiling for the pictures",
                   read(bridge, "cacheCeiling") in offered,
                   f"{read(bridge, 'cacheCeilingText')} of " + ", ".join(str(m) for m in offered))
        self.check("the button says which one is in force",
                   read(bridge, "cacheCeilingText") in str(read(ceiling, "text")),
                   str(read(ceiling, "text")))
        was = read(bridge, "cacheCeiling")
        other = next(m for m in offered if m != was)
        bridge.setCacheCeiling(other)
        settle(0.4)
        self.check("a different one can be chosen", read(bridge, "cacheCeiling") == other,
                   f"{was} to {read(bridge, 'cacheCeiling')}")
        self.check("and the line under the buttons says so",
                   read(bridge, "cacheCeilingText") in str(read(find(window, "cacheSize"), "text")),
                   str(read(find(window, "cacheSize"), "text")))
        bridge.setCacheCeiling(was)
        settle(0.4)
        self.check("and the one it was on chosen again",
                   read(bridge, "cacheCeiling") == was, str(read(ceiling, "text")))

        # And the same fact in the check list, which is what a report of what
        # went wrong is made from. Read off the property the page draws.
        bridge.runChecks(False)
        settle(1.2)
        checks = read(bridge, "checks")
        first = checks[0] if checks else {}
        self.check("the check list leads with which Weave this is",
                   first.get("name") == "Weave" and read(bridge, "version") in first.get("detail", ""),
                   f"{first.get('name')}: {first.get('detail')}")

        # Which copy this is, so the version can be read without a terminal.
        self.check("the page states the version running",
                   str(read(find(window, "runningVersion"), "text")) == read(bridge, "version"),
                   str(read(find(window, "runningVersion"), "text")))
        newest = find(window, "newestVersion")
        self.check("and what the newest one is",
                   str(read(newest, "text")) != "", str(read(newest, "text")))
        self.check("the release page cannot be opened before one is known",
                   not read(find(window, "openRelease"), "enabled"))
        bridge._on_update_found("v99.0.0", "https://example.invalid/releases/99.0.0")
        settle(0.3)
        self.check("a newer one is named here too",
                   "99.0.0" in str(read(newest, "text")), str(read(newest, "text")))
        self.check("and then the release page can be opened",
                   read(find(window, "openRelease"), "enabled"))
        bridge._on_update_found("v" + str(read(bridge, "version")), "")
        settle(0.3)
        self.check("with nothing newer it says so without alarm",
                   "this one" in str(read(newest, "text")), str(read(newest, "text")))

        # What the page says about the cache and the connections, which is
        # read rather than acted on, so an empty one is a binding that failed.
        for name in ("cacheSize", "cookieSource", "musicIdentity", "twitchState",
                     "videosKept"):
            self.check(f"the page states the {name}", str(read(find(window, name), "text")) != "",
                       str(read(find(window, name), "text")))

        self.starting(bridge, window)
        self.panel_scale(bridge, window)
        self.updates(bridge, window)
        self.announcements(bridge, window)
        self.members(bridge, window)
        self.chapters(bridge, window)
        self.suggestions(bridge, window)
        self.strangers(bridge, window)
        self.channel_playlists(bridge, window)
        self.channel_albums(bridge, window)
        self.music_favourites_anywhere(bridge, window)
        self.bar(bridge, window)
        self.live_cards(bridge, window)
        self.every_live_card(bridge, window)
        self.following(bridge, window)
        self.boxes(bridge, window)
        self.wizard(bridge, window)
        self.scrolling(bridge, window)
        # Last, these three, because each puts a row into the feed or takes one
        # out and every step above that counts the feed would count it. The
        # scrolling step is the strict one: it measures where the grid sits
        # after a view change, and a model that was rebuilt rather than reset
        # earlier in the walk leaves it somewhere else.
        self.hiding(bridge, window)
        self.a_stream_that_ended(bridge, window)
        self.a_song_that_is_gone(bridge, window)
        self.favourite_from_a_card(bridge, window)
        self.members_in_a_playlist(bridge, window)
        self.telling_youtube_music(bridge, window)
        self.a_link_in_a_description(bridge, window)
        self.the_companion(bridge, window)
        self.watching(bridge, window)

        if self.shot:
            self.check("screenshot written", screenshot(window, self.shot), self.shot)


def shot_beside(path: str, suffix: str) -> str:
    """A second picture next to the one that was asked for."""
    where = Path(path)
    return str(where.with_name(f"{where.stem}-{suffix}{where.suffix}"))


# How long the walk may go without waiting for anything before it is called
# hung, and the outermost bound whatever it does.
QUIET_LIMIT_S = 90.0
WHOLE_LIMIT_S = 900.0


def boot(walk, quiet_s: float = QUIET_LIMIT_S, whole_s: float = WHOLE_LIMIT_S) -> int:
    """Start the real application, hand the window to `walk`, then quit.

    The walk runs inside one event loop callback, so it quits the application
    itself when it is done and the timer here is only for a walk that never
    finishes. That timer used to be a flat deadline of thirty seconds, and the
    walk grew past it: it then fired in the MIDDLE of a walk, and everything
    after that point ran while the application was already quitting. A
    grabWindow() in that state took the whole process down with a fault inside
    the scene graph, which cost hours and looked like a bug in the pictures.

    So it is a watchdog on the heartbeat rather than a deadline. Every wait the
    walk does bumps a counter; a walk still counting is left alone however long
    it takes, and only one that has gone quiet is cut off. There is still an
    outermost bound, for a walk stuck in a loop that waits for ever.
    """
    refuse_the_real_collection()
    from weave.app import run

    outcome = {"error": ""}
    state = {"beats": -1, "quiet_since": time.monotonic(), "started": time.monotonic()}

    def on_ready(engine, bridge, window):
        def go():
            try:
                walk(engine, bridge, window)
            except Exception as exc:                                # noqa: BLE001
                outcome["error"] = f"{type(exc).__name__}: {exc}"
            QTimer.singleShot(200, QCoreApplication.instance().quit)

        def look():
            now = time.monotonic()
            if beat() != state["beats"]:
                state["beats"] = beat()
                state["quiet_since"] = now
            quiet = now - state["quiet_since"]
            whole = now - state["started"]
            if quiet > quiet_s or whole > whole_s:
                outcome["error"] = (f"the walk stopped answering after {whole:.0f}s "
                                    f"({quiet:.0f}s quiet)")
                watchdog.stop()
                QCoreApplication.instance().quit()

        QTimer.singleShot(50, go)
        watchdog = QTimer()
        watchdog.setInterval(2000)
        watchdog.timeout.connect(look)
        watchdog.start()

    code = run([sys.argv[0]], on_ready=on_ready)
    if outcome["error"]:
        print(outcome["error"], file=sys.stderr)
        return 2
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description="drive the real window offscreen")
    parser.add_argument("what", choices=["smoke"])
    parser.add_argument("--offline", action="store_true",
                        help="fail every request and subprocess at once")
    parser.add_argument("--screenshot", help="write a picture of the window here")
    parser.add_argument("--json", action="store_true", help="report as one JSON line")
    parser.add_argument("--no-seed", action="store_true", help="do not add sample videos")
    args = parser.parse_args()

    missing = scratch_missing()
    # A session always sets this one, and it is the session's own. Unset is
    # not the danger here; the danger is the real one, so it counts as missing
    # until it points somewhere else.
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    if not runtime or runtime.startswith("/run/user"):
        missing.append("XDG_RUNTIME_DIR")
    if missing:
        # This walk writes, and it presses things. It seeds channels and
        # videos, follows one, keeps a playlist and overwrites the music
        # shelves, and against a real collection all of that lands in it.
        # The runtime directory matters just as much: mpv's IPC socket lives
        # there, and a press that reaches a running mpv hands a test video to
        # the player somebody is watching. The test harness points every one
        # of these at a scratch copy, and running the walk by hand has to do
        # the same rather than be trusted to remember.
        print("refusing to walk the real collection and the real player: set "
              + ", ".join(missing) + " to a scratch directory", file=sys.stderr)
        return 2

    if args.offline:
        go_offline()
    if not args.no_seed:
        seed()

    smoke = Smoke(args.screenshot, loud=not args.json)
    code = boot(smoke.run)
    warnings = smoke.warnings.lines if smoke.warnings else ["the window never came up"]
    failed = [name for name, ok, _ in smoke.checks if not ok]
    report = {"checks": [{"name": n, "ok": ok, "detail": d} for n, ok, d in smoke.checks],
              "failed": failed, "warnings": warnings, "exit": code}
    if args.json:
        print(json.dumps(report))
    else:
        # The answers were said as they were found, so only what could not be
        # said until the end is printed here.
        for line in warnings:
            print(f"warning: {line}")
        print(f"{len(smoke.checks) - len(failed)} of {len(smoke.checks)} checks passed, "
              f"{len(warnings)} QML warnings")
    return 1 if failed or warnings or code else 0


if __name__ == "__main__":
    raise SystemExit(main())
