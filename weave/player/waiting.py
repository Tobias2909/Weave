"""mpv, waiting for a stream that has not begun.

mpv handed the address of an announced stream has nothing to open. So it is
handed a picture instead, the stream's own with its title under it, and the
time left is drawn over that until the stream is on. Then the stream takes the
picture's place, in the same window.

Everything goes over mpv's own IPC socket, from here: nothing has to be
installed into mpv, and closing the connection takes everything drawn with it.
The picture is handed over as an EDL a day long, because a bare picture is
gone after a second or, in a window set to keep it, is not a thing that can be
waited in. It is held paused, so a screen left alone may go dark as usual.

The box over a video in mpv, which says that a reminder rang, is drawn the
same way.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage, QImageReader, QPainter,
                           QPainterPath)
from PySide6.QtNetwork import QLocalSocket

from .. import net, paths, trace
from ..poller import Worker
from .mpv import WAITING_MARK

# The picture's own size, which is the one mpv's window opens at.
WIDTH, HEIGHT = 1920, 1080
CARD = QRectF(560, 130, 800, 450)
CARD_RADIUS = 22
# The middle of the line the time left is drawn on, and its height.
CLOCK_Y, CLOCK_SIZE = 840, 210
WORDS_SIZE = 72

# Numbers of our own for what is drawn, so nothing else that draws over mpv is
# written over. Above everything, since a controller's shade would dim it.
CLOCK_ID, BOX_ID, ABOVE = 7, 8, 1000

# How long mpv may take to come up with the picture. A cold start with shaders
# to build has been measured at fifteen seconds.
PATIENCE_S = 40
# A stream that is on and still would not open is tried again after this long,
# this often.
AGAIN_AFTER_S, TRIES = 15, 4

BOX_FOR_S = 8


# ---- the picture -------------------------------------------------------------

def _blurred(image: QImage) -> QImage:
    """The picture as a soft ground: made small and drawn large again, three
    times over, which is a blur without anything to do it with."""
    ground = image
    for width in (96, 48, 24):
        ground = ground.scaled(width, width * 9 // 16, Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        ground = ground.scaled(WIDTH // 4, HEIGHT // 4, Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    return ground.scaled(WIDTH, HEIGHT, Qt.AspectRatioMode.IgnoreAspectRatio,
                         Qt.TransformationMode.SmoothTransformation)


def compose(image: QImage | None, title: str, channel: str) -> QImage:
    """What mpv shows: the stream's picture as a card on a dark blur of itself,
    its title and its channel under it, and room below for the time left."""
    sheet = QImage(WIDTH, HEIGHT, QImage.Format.Format_RGB32)
    sheet.fill(QColor(12, 16, 24))
    painter = QPainter(sheet)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if image is not None and not image.isNull():
        painter.drawImage(0, 0, _blurred(image))
        painter.fillRect(sheet.rect(), QColor(5, 8, 14, 140))
        frame = QPainterPath()
        frame.addRoundedRect(CARD, CARD_RADIUS, CARD_RADIUS)
        painter.save()
        painter.setClipPath(frame)
        painter.drawImage(CARD, image)
        painter.restore()

    def line(text: str, top: int, height: int, size: int, weight, colour: QColor) -> None:
        font = QFont()
        font.setPixelSize(size)
        font.setWeight(weight)
        room = QRectF(160, top, WIDTH - 320, height)
        painter.setFont(font)
        painter.setPen(colour)
        painter.drawText(room, Qt.AlignmentFlag.AlignCenter, QFontMetrics(font).elidedText(
            " ".join(text.split()), Qt.TextElideMode.ElideRight, int(room.width())))

    line(title, 610, 64, 44, QFont.Weight.DemiBold, QColor(255, 255, 255))
    line(channel, 674, 44, 30, QFont.Weight.Normal, QColor(255, 255, 255, 175))
    painter.end()
    return sheet


def picture_file(ext_id: str) -> Path:
    return paths.runtime_dir() / f"{WAITING_MARK}{ext_id}.png"


def address(picture: Path) -> str:
    """The picture as something mpv plays for a day."""
    name = str(picture)
    return f"edl://!no_chapters;%{len(name.encode())}%{name},0,86400"


class PictureMaker(Worker):
    """Fetches the stream's picture and makes the waiting one of it."""

    made = Signal(str, str)      # the stream, and the file

    def __init__(self, key: str, ext_id: str, title: str, channel: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._key = key
        self._ext_id = ext_id
        self._title = title
        self._channel = channel

    def _fetch(self) -> QImage | None:
        fetcher = net.Fetcher(net.Throttle(1, 0.0), timeout=6, attempts=1, cancel=self._cancel)
        # The largest every upload of a decent size has, then the one that
        # always exists, whose bands above and below are cut off.
        for name in ("hq720", "hqdefault"):
            try:
                said = fetcher.get_bytes(f"https://i.ytimg.com/vi/{self._ext_id}/{name}.jpg")
            except net.Cancelled:
                return None
            except Exception as exc:
                trace.mark("waiting_picture", size=name, why=type(exc).__name__)
                continue
            buffer = QBuffer()
            buffer.setData(said)
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            image = QImageReader(buffer).read()
            if image.isNull():
                continue
            tall = image.width() * 9 // 16
            if image.height() > tall:
                image = image.copy(0, (image.height() - tall) // 2, image.width(), tall)
            return image
        return None

    def work(self) -> None:
        target = picture_file(self._ext_id)
        # A picture that could not be had is no reason not to wait.
        sheet = compose(self._fetch(), self._title, self._channel)
        if not self.cancelled and sheet.save(str(target)):
            self.made.emit(self._key, str(target))


# ---- talking to mpv ------------------------------------------------------------

class Line(QObject):
    """A connection to mpv's socket that is listened to while the window goes
    on with its own work. One connection for as long as something is drawn,
    since what is drawn belongs to it."""

    opened = Signal()
    closed = Signal()
    heard = Signal(dict)

    def __init__(self, where: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._where = str(where)
        self._until = 0.0
        self._open = False
        self._socket = QLocalSocket(self)
        self._socket.connected.connect(self._on_connected)
        self._socket.disconnected.connect(self._on_gone)
        self._socket.errorOccurred.connect(self._on_error)
        self._socket.readyRead.connect(self._read)
        self._retry = QTimer(self)
        self._retry.setSingleShot(True)
        self._retry.setInterval(200)
        self._retry.timeout.connect(self._connect)

    def open(self, patience_s: float) -> None:
        """Connect, trying again until mpv is there or the patience is up."""
        self._until = time.monotonic() + patience_s
        self._connect()

    def _connect(self) -> None:
        if self._socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            self._socket.connectToServer(self._where)

    def _on_connected(self) -> None:
        self._open = True
        self.opened.emit()

    def _on_error(self, *_why) -> None:
        if self._open:
            return
        if time.monotonic() < self._until:
            self._retry.start()
        else:
            self.closed.emit()

    def _on_gone(self) -> None:
        if self._open:
            self._open = False
            self.closed.emit()

    def _read(self) -> None:
        while self._socket.canReadLine():
            try:
                said = json.loads(bytes(self._socket.readLine().data()))
            except ValueError:
                continue
            if isinstance(said, dict):
                self.heard.emit(said)

    @property
    def up(self) -> bool:
        return self._open

    def say(self, *words) -> None:
        self._send({"command": list(words)})

    def watch(self, number: int, name: str) -> None:
        self.say("observe_property", number, name)

    def draw(self, number: int, words: str, size: tuple[int, int]) -> None:
        self._send({"command": {"name": "osd-overlay", "id": number, "format": "ass-events",
                                "data": words, "res_x": size[0], "res_y": size[1],
                                "z": ABOVE}})

    def wipe(self, number: int) -> None:
        self._send({"command": {"name": "osd-overlay", "id": number, "format": "none",
                                "data": ""}})

    def _send(self, message: dict) -> None:
        if self._open:
            self._socket.write(json.dumps(message).encode() + b"\n")
            self._socket.flush()

    def close(self) -> None:
        """Hang up without a word to whoever listens, once mpv has taken what
        was said."""
        self._retry.stop()
        self._until = 0.0
        self._open = False
        self.blockSignals(True)
        self._socket.disconnectFromServer()
        self.deleteLater()


def _plain(text: str) -> str:
    """Words that mean nothing to the subtitle language they are drawn in."""
    said = " ".join(str(text).split())
    return said.replace("\\", "\\\u2060").replace("{", "\\{").replace("}", "\\}")


def clock_text(left_s: int) -> str:
    hours, rest = divmod(max(0, int(left_s)), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def clock_events(left_s: int | None, size: dict, words: str = "Waiting for the stream") -> str:
    """The time left, in the middle of its line of the picture, wherever the
    window has put the picture. Once it is up, or nobody knows it, words."""
    wide, tall = size.get("w") or WIDTH, size.get("h") or HEIGHT
    left, top = size.get("ml") or 0, size.get("mt") or 0
    shown_w = max(1, wide - left - (size.get("mr") or 0))
    shown_h = max(1, tall - top - (size.get("mb") or 0))
    counting = left_s is not None and left_s > 0
    height = (CLOCK_SIZE if counting else WORDS_SIZE) * shown_h / HEIGHT
    return (f"{{\\an5\\pos({left + shown_w / 2:.0f},{top + shown_h * CLOCK_Y / HEIGHT:.0f})"
            f"\\fs{height:.0f}\\bord0\\shad0\\1c&HFFFFFF&}}"
            + (clock_text(left_s) if counting else _plain(words)))


# ---- the wait ------------------------------------------------------------------

class Waiting(QObject):
    """One stream mpv is waiting for, or none."""

    # Which one it is, and whether there is one.
    changed = Signal()
    # The picture is up in mpv.
    shown = Signal(str)
    # It is over, and why: "on" when the stream took over, "other" when
    # another video did, "closed" when mpv went, "failed" when it never came.
    over = Signal(str, str)

    def __init__(self, player, launch, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._player = player
        self._launch = launch
        self.key = ""
        self._url = ""
        self._starts_at: int | None = None
        self._title = ""
        self._words = "Waiting for the stream"
        self._picture: Path | None = None
        self._line: Line | None = None
        self._seen = False
        self._path = None
        self._size: dict = {}
        # The stream has been asked for in the picture's place.
        self._swapping = False
        self._tries = 0
        self._clock = QTimer(self)
        self._clock.setInterval(250)
        self._clock.timeout.connect(self._draw)
        self._drawn = ""
        self._again = QTimer(self)
        self._again.setSingleShot(True)
        self._again.setInterval(AGAIN_AFTER_S * 1000)
        self._again.timeout.connect(self._swap)

    def begin(self, key: str, ext_id: str, url: str, title: str, channel: str,
              starts_at: int | None) -> bool:
        """Have mpv wait for this one, in place of whatever it plays."""
        if key == self.key:
            return True
        self.stop()
        maker = PictureMaker(key, ext_id, title, channel, self)
        maker.made.connect(self._on_made)
        maker.crashed.connect(lambda _why: self._end("failed"))
        self.key, self._url, self._title = key, url, title
        self._starts_at = starts_at
        self._words = "Waiting for the stream"
        if not self._launch(maker):
            self.key = ""
            return False
        trace.mark("waiting_begin", key=key)
        self.changed.emit()
        return True

    def _on_made(self, key: str, picture: str) -> None:
        if key != self.key:
            Path(picture).unlink(missing_ok=True)
            return
        self._picture = Path(picture)
        if not self._player.play(address(self._picture), live=True):
            self._end("failed")
            return
        self._line = Line(self._player.socket_path, self)
        self._line.opened.connect(self._on_opened)
        self._line.closed.connect(lambda: self._end("closed" if self._seen else "failed"))
        self._line.heard.connect(self._on_heard)
        self._line.open(PATIENCE_S)
        QTimer.singleShot(PATIENCE_S * 1000, self, lambda line=self._line: self._not_come(line))

    def _not_come(self, line) -> None:
        """Never up, or up and still playing something else, because it queued
        the picture or somebody was quicker."""
        if self._line is line and not self._seen:
            self._end("other" if line.up else "failed")

    def _on_opened(self) -> None:
        for number, name in enumerate(("path", "osd-dimensions", "pause"), 1):
            self._line.watch(number, name)

    def _on_heard(self, said: dict) -> None:
        event, name, data = said.get("event"), said.get("name"), said.get("data")
        if event == "property-change" and name == "osd-dimensions" and isinstance(data, dict):
            self._size = data
            self._draw()
        elif event == "property-change" and name == "pause":
            self._paused(data)
        elif event == "property-change" and name == "path":
            self._on_path(data)
        elif event == "playback-restart" and self._swapping and self._path == self._url:
            # Playing, so the picture kept behind it is not needed any more.
            self._line.say("playlist-remove", 1)
            self._end("on")

    def _on_path(self, path) -> None:
        self._path = path
        if self._picture is not None and path == address(self._picture):
            if self._swapping:
                self._not_yet()
            if not self._seen:
                self._seen = True
                trace.mark("waiting_shown", key=self.key)
                self.shown.emit(self.key)
            # For this one file alone, and gone with it: no place to resume
            # it from is kept, and the window is named after the stream.
            self._line.say("set_property", "file-local-options/save-position-on-quit", False)
            self._line.say("set_property", "file-local-options/force-media-title",
                           f"Waiting for {self._title}")
            self._line.say("set_property", "pause", True)
            # What a Weave closed earlier may have left on it.
            self._line.say("show-text", "", 1)
            self._drawn = ""
            self._clock.start()
            self._draw()
        elif path and self._seen and path != self._url:
            # Held for the picture's sake, and the next video is not to stand
            # still for it.
            self._line.say("set_property", "pause", False)
            self._end("other")

    def _paused(self, paused) -> None:
        """Held still for as long as it waits, whoever lets it run: the
        handover does, a moment after the picture is up."""
        if self._seen and not self._swapping and paused is False:
            self._line.say("set_property", "pause", True)

    def _draw(self) -> None:
        if self._line is None or not self._seen or self._swapping:
            return
        left = None if self._starts_at is None else self._starts_at - int(time.time())
        events = clock_events(left, self._size, self._words)
        if events != self._drawn:
            self._drawn = events
            self._line.draw(CLOCK_ID, events, (self._size.get("w") or WIDTH,
                                               self._size.get("h") or HEIGHT))

    # ---- what is learned meanwhile ----------------------------------------

    def holds(self, url: str) -> bool:
        """Whether this address is the picture waited in."""
        return self._picture is not None and url == address(self._picture)

    def set_start(self, starts_at: int | None) -> None:
        self._starts_at = starts_at
        self._draw()

    def say(self, words: str) -> None:
        """Words in the place of the clock, for a stream that is not coming."""
        self._starts_at, self._words = None, words
        self._draw()

    def go(self) -> None:
        """The stream is on. Put it where the picture is."""
        if not self.key or self._swapping or self._again.isActive() or self._tries >= TRIES:
            return
        if not self._seen:
            # It began before mpv had the picture up, so it is said again.
            QTimer.singleShot(500, self, self.go)
            return
        self._swap()

    def _swap(self) -> None:
        if self._line is None or not self._seen:
            return
        self._swapping = True
        self._tries += 1
        trace.mark("waiting_swap", key=self.key, tries=self._tries)
        self._player.expect(live=True)
        self._clock.stop()
        self._line.say("loadfile", self._url, "replace")
        # Behind it, so an mpv that cannot open the stream comes back to the
        # picture by itself rather than closing with nothing left to play.
        self._line.say("loadfile", address(self._picture), "append")
        self._line.say("set_property", "pause", False)
        self._line.wipe(CLOCK_ID)

    def _not_yet(self) -> None:
        """Said to be on, and mpv could not open it. The first moments of a
        stream can be like that, so it is tried again a little later."""
        self._swapping = False
        if self._tries >= TRIES:
            self.say("The stream would not open")
        else:
            self._again.start()

    # ---- the end -------------------------------------------------------------

    def _end(self, why: str) -> None:
        key = self.key
        if not key:
            return
        self._let_go()
        trace.mark("waiting_over", key=key, why=why)
        self.over.emit(key, why)

    def stop(self) -> None:
        """Give up waiting, without a word about it."""
        if self.key:
            self._let_go()

    def leave(self) -> None:
        """Weave is closing, and nobody is left to put the stream on. The
        picture says so rather than counting down to nothing: mpv keeps what
        it was told in its own message, which outlives the connection."""
        if self._line is not None and self._seen and not self._swapping:
            self._line.say("show-text", "Weave was closed, so the stream will not start here "
                                        "by itself", 3_600_000)
        self.stop()

    def _let_go(self) -> None:
        self._clock.stop()
        self._again.stop()
        if self._line is not None:
            self._line.wipe(CLOCK_ID)
            self._line.close()
        if self._picture is not None:
            self._picture.unlink(missing_ok=True)
        self.key = self._url = self._title = self._drawn = ""
        self._line = self._picture = self._starts_at = None
        self._seen = self._swapping = False
        self._path = None
        self._tries, self._size = 0, {}
        self.changed.emit()


# ---- the box -------------------------------------------------------------------

BOX_X, BOX_Y, BOX_W, BOX_H = 48, 48, 760, 132


def _bgr(colour: str) -> str:
    """A theme's colour the way the subtitle language writes one."""
    found = QColor(colour) if colour else QColor()
    if not found.isValid():
        found = QColor(50, 224, 205)
    return f"&H{found.blue():02X}{found.green():02X}{found.red():02X}&"


def box_events(heading: str, words: str, size: dict, accent: str = "") -> str:
    """A dark box at the top left with two lines in it, as large as the window
    makes it."""
    wide, scale = size.get("w") or WIDTH, (size.get("h") or HEIGHT) / HEIGHT

    def at(x: float, y: float) -> str:
        return f"{x * scale:.0f},{y * scale:.0f}"

    def block(x, y, w, h, colour, alpha) -> str:
        w, h = w * scale, h * scale
        return (f"{{\\an7\\pos({at(x, y)})\\bord0\\shad0\\1c{colour}\\1a{alpha}\\p1}}"
                f"m 0 0 l {w:.0f} 0 {w:.0f} {h:.0f} 0 {h:.0f}{{\\p0}}")

    def line(text, y, height, extra) -> str:
        right = min(wide, (BOX_X + BOX_W - 20) * scale)
        return (f"{{\\an7\\pos({at(80, y)})\\fs{height * scale:.0f}\\bord0\\shad0\\q2"
                f"\\clip(0,0,{right:.0f},{(BOX_Y + BOX_H) * scale:.0f}){extra}}}{_plain(text)}")

    return "\n".join((block(BOX_X, BOX_Y, BOX_W, BOX_H, "&H140E0A&", "&H28&"),
                      block(BOX_X, BOX_Y, 8, BOX_H, _bgr(accent), "&H00&"),
                      line(heading, 62, 38, "\\b1\\1c&HFFFFFF&"),
                      line(words, 112, 34, "\\1c&HD8D0C8&")))


def in_box(mouse: dict, size: dict) -> bool:
    scale = (size.get("h") or HEIGHT) / HEIGHT
    x, y = mouse.get("x"), mouse.get("y")
    if not mouse.get("hover", True) or x is None or y is None:
        return False
    return (BOX_X * scale <= x <= (BOX_X + BOX_W) * scale
            and BOX_Y * scale <= y <= (BOX_Y + BOX_H) * scale)


class Box(QObject):
    """A few words over whatever mpv plays, gone after a few seconds or at a
    click on them. Every other click stays mpv's: the button is taken only
    while the pointer is on the box."""

    def __init__(self, where: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._where = where
        self._line: Line | None = None
        self._says = ("", "")
        self._accent = ""
        self._size: dict = {}
        self._taken = False
        self._gone = QTimer(self)
        self._gone.setSingleShot(True)
        self._gone.setInterval(BOX_FOR_S * 1000)
        self._gone.timeout.connect(self.hide)

    def show(self, heading: str, words: str, accent: str = "") -> None:
        self.hide()
        self._says, self._accent = (heading, words), accent
        self._line = Line(self._where, self)
        self._line.opened.connect(self._on_opened)
        self._line.closed.connect(self.hide)
        self._line.heard.connect(self._on_heard)
        # No patience: a player that is not there has nobody in front of it.
        self._line.open(0)

    def _on_opened(self) -> None:
        self._line.say("define-section", "weave-box",
                       "MBTN_LEFT script-message weave-box\nMBTN_LEFT_DBL ignore", "force")
        self._line.watch(1, "osd-dimensions")
        self._line.watch(2, "mouse-pos")
        self._gone.start()

    def _on_heard(self, said: dict) -> None:
        name, data = said.get("name"), said.get("data")
        if said.get("event") == "client-message" and said.get("args") == ["weave-box"]:
            self.hide()
        elif name == "osd-dimensions" and isinstance(data, dict):
            self._size = data
            self._line.draw(BOX_ID, box_events(*self._says, data, self._accent),
                            (data.get("w") or WIDTH, data.get("h") or HEIGHT))
        elif name == "mouse-pos" and isinstance(data, dict):
            over = in_box(data, self._size)
            if over != self._taken:
                self._taken = over
                self._line.say("enable-section" if over else "disable-section", "weave-box")

    def hide(self) -> None:
        self._gone.stop()
        line, self._line = self._line, None
        self._taken, self._size = False, {}
        if line is not None:
            line.say("disable-section", "weave-box")
            line.wipe(BOX_ID)
            line.close()
