"""Something said on the desktop, outside the window, and the sound with it.

A reminder has to reach somebody who is looking at something else, so it goes
to the desktop's own notifications, where it can stay up with a button on it.

Sent through `gdbus`, which comes with glib and so with every desktop, and
listened to over Qt. The interface numbers its notifications with unsigned
numbers and takes a table of settings beside them. PySide has no way to send
the two in one call, MEASURED: its own call refuses the arguments and invoking
the method by name fails on the table. Closing one takes the number alone, and
that it can send.

The sound is played by mpv, which is needed here anyway, in a process of its
own, so it can be stopped the moment the alarm is answered. A machine without
a session bus, without gdbus or without a sound to play misses that part and
nothing else.
"""

from __future__ import annotations

import configparser
import html
import os
import re
import shutil
from pathlib import Path

from PySide6.QtCore import (Q_ARG, SLOT, QMetaObject, QObject, QProcess, Qt, Signal, Slot)
from PySide6.QtDBus import QDBusConnection, QDBusInterface, QDBusMessage

from . import paths, trace

SERVICE = "org.freedesktop.Notifications"
PATH = "/org/freedesktop/Notifications"
INTERFACE = "org.freedesktop.Notifications"

# How a notification ended, as the interface numbers it. The one of interest
# is the person closing it, which answers it as well as the button does.
CLOSED_BY_HAND = 2

NORMAL, CRITICAL = 1, 2


def _quoted(text: str) -> str:
    """A string the way gdbus reads one, whatever is in it."""
    said = str(text).replace("\\", "\\\\").replace("'", "\\'")
    return "'" + " ".join(said.split()) + "'"


def command(summary: str, body: str, *, number: int = 0, button: tuple[str, str] | None = None,
            stays: bool = False, quiet_for_ms: int = -1) -> list[str]:
    """The gdbus call that shows one. `number` is one already up to change in
    place, and `button` its name and its word. One that stays is marked
    critical, which is what keeps it up and over a fullscreen window."""
    actions = "[" + ", ".join(_quoted(word) for word in (button or ())) + "]"
    hints = (f"{{'urgency': <byte {CRITICAL if stays else NORMAL}>, "
             "'desktop-entry': <'weave'>, 'suppress-sound': <true>}")
    return ["gdbus", "call", "--session", "--timeout", "3", "--dest", SERVICE,
            "--object-path", PATH, "--method", f"{INTERFACE}.Notify",
            _quoted("Weave"), f"uint32 {int(number)}", _quoted("weave"), _quoted(summary),
            # The body is read as markup, and a title is anybody's text.
            _quoted(html.escape(body, quote=False)),
            actions if button else "@as []", hints, f"int32 {0 if stays else quiet_for_ms}"]


def number_in(answer: str) -> int:
    """The number a notification was given, out of gdbus's answer."""
    found = re.search(r"uint32 (\d+)", answer)
    return int(found.group(1)) if found else 0


class Notifier(QObject):
    """Notifications by a name of our own, so whoever shows one need not know
    how the desktop numbers them."""

    # The button was pressed, or the notification closed by hand.
    answered = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._numbers: dict[str, int] = {}
        # Asked to go while its number was still on the way.
        self._unwanted: set[str] = set()
        self._running: set[QProcess] = set()
        self._able = shutil.which("gdbus") is not None and self._listen()

    def _listen(self) -> bool:
        bus = QDBusConnection.sessionBus()
        if not bus.isConnected():
            return False
        for name in ("ActionInvoked", "NotificationClosed"):
            bus.connect(SERVICE, PATH, INTERFACE, name, self, SLOT("_heard(QDBusMessage)"))
        return True

    @Slot(QDBusMessage)
    def _heard(self, message: QDBusMessage) -> None:
        # Every program's notifications are heard here, so most are not ours.
        words = message.arguments()
        if len(words) < 2:
            return
        name = next((one for one, number in self._numbers.items() if number == words[0]), None)
        if name is None:
            return
        if message.member() == "NotificationClosed":
            self._numbers.pop(name, None)
            if words[1] != CLOSED_BY_HAND:
                return
        self.answered.emit(name)

    def show(self, name: str, summary: str, body: str, button: tuple[str, str] | None = None,
             stays: bool = False) -> None:
        """Put one up, or change the one already up under that name."""
        if not self._able:
            return
        self._unwanted.discard(name)
        call = command(summary, body, number=self._numbers.get(name, 0), button=button,
                       stays=stays)
        process = QProcess(self)
        self._running.add(process)

        def done(*_answer) -> None:
            self._running.discard(process)
            number = number_in(bytes(process.readAllStandardOutput()).decode(errors="replace"))
            process.deleteLater()
            if not number:
                trace.mark("notify_failed", name=name)
                return
            self._numbers[name] = number
            if name in self._unwanted:
                self.hide(name)

        process.finished.connect(done)
        process.start(call[0], call[1:])

    def hide(self, name: str) -> None:
        if not self._able:
            return
        number = self._numbers.pop(name, 0)
        if not number:
            self._unwanted.add(name)
            return
        self._unwanted.discard(name)
        QMetaObject.invokeMethod(
            QDBusInterface(SERVICE, PATH, INTERFACE, QDBusConnection.sessionBus()),
            "CloseNotification", Qt.ConnectionType.DirectConnection, Q_ARG("uint", number))

    def say_and_leave(self, summary: str, body: str) -> None:
        """One more thing on the way out, sent by a process that outlives this
        one."""
        if self._able:
            call = command(summary, body)
            QProcess.startDetached(call[0], call[1:])

    def shutdown(self) -> None:
        """Take down what is still up: its button has nobody left to answer."""
        # Waited for first: one whose number has not come back yet cannot be
        # taken down until it has.
        for process in list(self._running):
            process.waitForFinished(500)
        for name in list(self._numbers):
            self.hide(name)


# ---- the sound --------------------------------------------------------------

ALARM = "alarm-clock-elapsed"


def _chosen_theme(config_home: Path) -> str:
    """The sound theme Plasma is set to, when it says."""
    settings = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        settings.read(config_home / "kdeglobals", encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return ""
    return settings.get("Sounds", "Theme", fallback="").strip()


def alarm_file(data_dirs: list[Path] | None = None,
               config_home: Path | None = None) -> Path | None:
    """The desktop's own alarm sound: its theme's, then the ones nearly every
    desktop has, then any theme's that has one."""
    if config_home is None:
        config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if data_dirs is None:
        shared = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
        data_dirs = [paths.data_home(), *(Path(one) for one in shared.split(":") if one)]
    for theme in dict.fromkeys((_chosen_theme(config_home), "ocean", "freedesktop", "*")):
        if not theme or "/" in theme:
            continue
        for root in data_dirs:
            found = sorted((root / "sounds").glob(f"{theme}/stereo/{ALARM}.og[ag]"))
            if found:
                return found[0]
    return None


class Chime(QObject):
    """The alarm, played once, and cut short when it is answered."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._process: QProcess | None = None

    def ring(self) -> None:
        self.stop()
        sound, player = alarm_file(), shutil.which("mpv")
        if sound is None or player is None:
            return
        self._process = QProcess(self)
        self._process.start(player, ["--no-config", "--no-video", "--no-terminal",
                                     "--force-window=no", "--audio-client-name=Weave",
                                     "--", str(sound)])

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.state() != QProcess.ProcessState.NotRunning:
            process.terminate()
            if not process.waitForFinished(300):
                process.kill()
                process.waitForFinished(300)
        process.deleteLater()
