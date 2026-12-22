"""Being told that an announced stream is about to begin.

A bell on the card of an announced stream sets one. It rings a few minutes
before the start, on the desktop and in the window, and stays in the list
under the bell until the stream has ended or it is taken out by hand.

It works only while Weave is open. There is no part of Weave that runs without
its window, on purpose, so one that comes due meanwhile is caught up with at
the next start, when its stream is still on, and is gone when it is not.

Everything about a stream is read back from the database every few seconds
rather than handed over by whoever learned it. Four different things find out
that a stream was moved, began or ended, and this way none of them has to know
that anybody is waiting.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import Property, QObject, Qt, QTimer, Signal, Slot

from . import format as fmt
from . import trace
from .imagecache import qml_source
from .poller import AnnouncementCheck
from .ui.rows_model import RowsModel

HOUR, DAY = 3600, 86400

# How many minutes before the start it rings, the usual one and the others.
LEAD_STATE = "reminder_lead_min"
LEAD_MIN = 5
LEADS = (0, 5, 10, 15, 30)

# From how long before the start a press on the card has mpv wait for it, and
# from when YouTube is asked every minute about the one waited for.
WAIT_FROM_S = 1800
# A streamer is a little late as a rule, so the first minutes after the start
# are the ones in which it most likely begins.
KEEN_FOR_S, KEEN_EVERY_S, WAIT_EVERY_S = 300, 30, 60

# How late an alarm may still ring for a start that has passed. Later than
# that, a machine woken up or a Weave just opened, only a stream known to be on
# is worth ringing for.
RING_LATE_S = 120

# How often what the database says is read again, in seconds.
LOOK_EVERY_S = 5

# What `moved` says about a start that was put elsewhere: that it was, and that
# somebody has seen it since.
MOVED, MOVED_SEEN = 1, 2

# How far ahead a reminder is worth a word when Weave is closed.
CLOSING_WITHIN_S = 12 * HOUR

ROLES = ("id", "key", "title", "channelKey", "channelTitle", "thumbnail", "startsAt",
         "whenText", "ringing", "isLive")


# ---- the rules ---------------------------------------------------------------

def rings_at(starts_at: int, lead_s: int) -> int:
    return int(starts_at) - int(lead_s)


def should_ring(row: dict, now: int, lead_s: int) -> bool:
    """Whether this one is to ring now, having not rung yet.

    One set when the alarm's own time had already passed was set by somebody
    looking at the card, so it rings when the stream begins instead.
    """
    if row["rang_at"]:
        return False
    if row["live_status"] == "is_live":
        return True
    at = rings_at(row["starts_at"], lead_s)
    return row["set_at"] < at <= now <= row["starts_at"] + RING_LATE_S


def worth_asking(starts_at: int, checked_at: int | None, now: int, lead_s: int,
                 waited_for: bool = False) -> bool:
    """Whether YouTube is to be asked again about a stream not begun yet.

    Once a day while it is far off, then an hour, a quarter of an hour and a
    minute before the alarm. Past the start the live check asks, every round,
    and one with a reminder comes first there. A stream mpv is waiting for is
    asked about every minute from half an hour before, and twice that often in
    the minutes in which it is expected.
    """
    if not checked_at:
        return True
    since = now - checked_at
    if waited_for and now >= starts_at - WAIT_FROM_S:
        keen = 0 <= now - starts_at < KEEN_FOR_S
        return since >= (KEEN_EVERY_S if keen else WAIT_EVERY_S)
    if now >= starts_at:
        return False
    marks = (starts_at - HOUR, starts_at - HOUR // 4, rings_at(starts_at, lead_s) - 60)
    return since >= DAY or any(checked_at < mark <= now for mark in marks)


def countdown(starts_at: int, now: int) -> str:
    """How long there is to wait, short enough for the end of a line. Seconds
    only once it is a matter of minutes, since a number that changes every
    second draws the eye."""
    left = int(starts_at) - int(now)
    if left <= 0:
        return ""
    if left <= 300:
        return f"{left // 60}:{left % 60:02d}"
    minutes = -(-left // 60)
    if minutes < 60:
        return f"in {minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 10 and minutes:
        return f"in {hours} h {minutes} min"
    if hours < 48:
        return f"in {hours} h"
    return f"in {hours // 24} days"


def lead_words(lead_min: int) -> str:
    return f"{lead_min} min before" if lead_min else "At the start"


class Reminders(QObject):
    """The ones set, in the shape the list under the bell draws, and the alarm."""

    changed = Signal()
    nowChanged = Signal()
    leadChanged = Signal()
    # One rang, which opens the list.
    rang = Signal(str)
    # The stream, a heading and the words, for a box over a video in mpv.
    said = Signal(str, str, str)
    # Something to say on the card that was pressed: the key, the words, and
    # whether it is still going on.
    cardNote = Signal(str, str, bool)
    # The stream something was just learned about, so whoever shows it reads
    # it again.
    learned = Signal(str)
    # A stream was taken down before it began, reminder or not.
    calledOff = Signal(str)

    def __init__(self, db, cfg, launch: Callable, notifier=None, chime=None,
                 parent: QObject | None = None, clock: Callable[[], float] = time.time) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        # Starts a worker, or answers False when the window is on its way out.
        self._launch = launch
        self._notifier = notifier
        self._chime = chime
        self._clock = clock
        self._model = RowsModel(ROLES, self)
        self._rows: list[dict] = []
        self._news = 0
        self._now = int(clock())
        self._ticks = 0
        self._check: AnnouncementCheck | None = None
        # Pressed on a card nothing here knows the start of, and asked about.
        self._asking: set[str] = set()
        # Stores a video that is only in a list so far, and says whether this
        # stream is already being watched or waited for. Given by the bridge.
        self.keep: Callable[[str], bool] = lambda _key: True
        self.watching: Callable[[str], bool] = lambda _key: False
        # The stream mpv is waiting for, if any, with when it was asked about.
        self._waited: tuple[str, str] | None = None
        self._waited_checked: int | None = None
        if notifier is not None:
            notifier.answered.connect(self._answered)
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.timeout.connect(self._tick)

    def start(self) -> None:
        """Begin keeping time, once whoever is to hear of it listens. One that
        came due while Weave was closed can ring in here."""
        self._look()

    # ---- what the window reads ---------------------------------------------

    model = Property(QObject, lambda self: self._model, constant=True)
    count = Property(int, lambda self: len(self._rows), notify=changed)
    # How many have something to say that nobody has looked at yet, which is the
    # number on the bell. How many are set is no news to whoever set them.
    news = Property(int, lambda self: self._news, notify=changed)
    ringing = Property(bool, lambda self: any(self._rings(row) for row in self._rows),
                       notify=changed)
    now = Property(int, lambda self: self._now, notify=nowChanged)

    def _get_lead(self) -> int:
        lead = self._db.get_int(LEAD_STATE, LEAD_MIN)
        return lead if lead in LEADS else LEAD_MIN

    leadMinutes = Property(int, _get_lead, notify=leadChanged)
    leads = Property("QVariantList", lambda _self: [
        {"value": one, "label": lead_words(one)} for one in LEADS], constant=True)

    @Slot(int)
    def setLead(self, minutes: int) -> None:
        if minutes in LEADS and minutes != self._get_lead():
            self._db.set_state(LEAD_STATE, str(minutes))
            self.leadChanged.emit()
            self._look()

    @Slot(str, result=bool)
    def isSet(self, key: str) -> bool:
        return any(row["video_key"] == key for row in self._rows)

    @Slot(int, int, result=str)
    def left(self, starts_at: int, now: int) -> str:
        return countdown(starts_at, now)

    @staticmethod
    def _rings(row: dict) -> bool:
        return bool(row["rang_at"]) and not row["seen_at"]

    @classmethod
    def _is_news(cls, row: dict) -> bool:
        """It rings, its start was moved, or it went on the air, and that has
        not been seen."""
        if cls._rings(row):
            return True
        if row["live_status"] == "is_live":
            return (row["told_at"] or 0) > (row["seen_at"] or 0)
        return row["moved"] == MOVED

    def _shaped(self, row: dict) -> dict:
        starts = fmt.start_time_text(row["starts_at"], self._now)
        live = row["live_status"] == "is_live"
        return {
            "id": row["video_key"], "key": row["video_key"], "title": row["title"],
            "channelKey": row["channel_key"], "channelTitle": row["channel_title"] or "",
            "thumbnail": qml_source(row["thumbnail_url"]),
            "startsAt": 0 if live else row["starts_at"],
            "whenText": "Live now" if live
                        else f"moved to {starts}" if row["moved"]
                        else "Waiting for it to start" if row["starts_at"] <= self._now
                        else starts,
            "ringing": self._rings(row), "isLive": live,
        }

    # ---- setting and unsetting ---------------------------------------------

    @Slot(str)
    def toggle(self, key: str) -> None:
        if self.isSet(key):
            self.remove(key)
        else:
            self.add(key)

    @Slot(str)
    def add(self, key: str) -> None:
        """Set one, asking for the start first where nothing knows it."""
        if not key.startswith("yt:") or key in self._asking:
            return
        if not self.keep(key):
            self.cardNote.emit(key, "No reminder for this one", False)
            return
        found = self._db.video(key) or {}
        if found.get("scheduled_at"):
            self._db.set_reminder(key, int(found["scheduled_at"]), int(self._clock()))
            trace.mark("reminder_set", key=key)
            self._look()
            return
        self._asking.add(key)
        self.cardNote.emit(key, "Asking when it starts", True)
        self._look()

    @Slot(str)
    def remove(self, key: str) -> None:
        self._forget(key)
        self._look()

    @Slot(str)
    def gotIt(self, key: str) -> None:
        """The alarm was heard. The card stays."""
        row = next((one for one in self._rows if one["video_key"] == key), None)
        if self._chime is not None:
            self._chime.stop()
        if self._notifier is not None:
            self._notifier.hide(key)
        if row is not None and self._rings(row):
            self._db.note_reminder(key, seen_at=int(self._clock()))
            self._look()

    @Slot()
    def looked(self) -> None:
        """Somebody had the list open, so nothing in it is news any more. One
        that rings stays so until it is answered."""
        seen = [row for row in self._rows if self._is_news(row) and not self._rings(row)]
        for row in seen:
            self._db.note_reminder(row["video_key"], **(
                {"seen_at": int(self._clock())} if row["live_status"] == "is_live"
                else {"moved": MOVED_SEEN}))
        if seen:
            self._look()

    def _answered(self, name: str) -> None:
        self.gotIt(name)

    def _forget(self, key: str) -> None:
        row = next((one for one in self._rows if one["video_key"] == key), None)
        if row is not None and self._rings(row) and self._chime is not None:
            self._chime.stop()
        if self._notifier is not None:
            self._notifier.hide(key)
        self._db.drop_reminder(key)

    # ---- the stream mpv waits for ------------------------------------------

    def wait_for(self, key: str, ext_id: str) -> None:
        """Ask about this one as often as somebody sitting in front of it
        deserves, whether or not it has a reminder."""
        self._waited = (key, ext_id)
        self._waited_checked = None
        self._look()

    def stop_waiting(self) -> None:
        self._waited = None
        self._look()

    # ---- keeping time -------------------------------------------------------

    def _tick(self) -> None:
        self._now = int(self._clock())
        self.nowChanged.emit()
        self._ticks += 1
        if self._ticks % LOOK_EVERY_S == 0 or any(
                should_ring(row, self._now, self._get_lead() * 60) for row in self._rows):
            self._look()

    @Slot()
    def look(self) -> None:
        self._look()

    def _look(self) -> None:
        """Read what is known now and do whatever it asks for."""
        self._now = now = int(self._clock())
        lead_s = self._get_lead() * 60
        for row in self._db.reminders():
            self._follow(row, now, lead_s)
        self._rows = sorted(self._db.reminders(), key=lambda row: (
            not self._rings(row), row["live_status"] != "is_live", row["starts_at"]))
        shaped = [self._shaped(row) for row in self._rows]
        news = sum(self._is_news(row) for row in self._rows)
        if shaped != self._model.rows() or news != self._news:
            self._news = news
            self._model.show(shaped)
            self.changed.emit()
        self._ask(now, lead_s)
        wanted = bool(self._rows or self._asking or self._waited)
        if wanted != self._timer.isActive():
            if wanted:
                self._timer.start()
            else:
                self._timer.stop()

    def _follow(self, row: dict, now: int, lead_s: int) -> None:
        key = row["video_key"]
        if row["unavailable_at"]:
            self._called_off(row)
            return
        if row["live_status"] not in ("is_upcoming", "is_live"):
            # It ran, and there is nothing left to be told about.
            self._forget(key)
            return
        due = row["scheduled_at"]
        if due and due != row["starts_at"] and row["live_status"] == "is_upcoming":
            said = {"starts_at": due}
            if abs(due - row["starts_at"]) >= 60:
                said["moved"] = MOVED
            if rings_at(due, lead_s) > now and row["rang_at"]:
                # Rung for a start that has been put back, so it rings again.
                said.update(rang_at=None, seen_at=None)
                if self._notifier is not None:
                    self._notifier.hide(key)
            self._db.note_reminder(key, **said)
            row.update(said)
        if row["live_status"] == "is_live" and self.watching(key) and (
                not row["told_at"] or self._is_news(row)):
            # In front of it already, or in front of an mpv that is putting it
            # on right now. Nothing is left to be told, least of all with an
            # alarm over the stream's own sound.
            self._db.note_reminder(key, told_at=row["told_at"] or now,
                                   rang_at=row["rang_at"] or now, seen_at=now)
            if self._chime is not None:
                self._chime.stop()
            if self._notifier is not None:
                self._notifier.hide(key)
        elif should_ring(row, now, lead_s):
            self._ring(row, now)
        elif row["live_status"] == "is_live" and not row["told_at"]:
            self._say_live(row, now)

    def _ring(self, row: dict, now: int) -> None:
        key, live = row["video_key"], row["live_status"] == "is_live"
        self._db.note_reminder(key, rang_at=now, **({"told_at": now} if live else {}))
        heading = "Live now" if live else self._starts_in(row["starts_at"], now)
        trace.mark("reminder_rang", key=key, live=int(live))
        if self._notifier is not None:
            self._notifier.show(key, heading, self._words(row), ("gotit", "Got it"), stays=True)
        if self._chime is not None:
            self._chime.ring()
        self.said.emit(key, heading, row["title"])
        self.rang.emit(key)

    def _say_live(self, row: dict, now: int) -> None:
        """The quiet word that it has really begun, which is not always when
        it was due."""
        key = row["video_key"]
        self._db.note_reminder(key, told_at=now)
        if self._notifier is not None:
            if self._rings(row):
                # Still up from the alarm, so that one changes its words.
                self._notifier.show(key, "Live now", self._words(row), ("gotit", "Got it"),
                                    stays=True)
            else:
                self._notifier.show(f"live {key}", "Live now", self._words(row))
        self.said.emit(key, "Live now", row["title"])

    def _called_off(self, row: dict) -> None:
        self._forget(row["video_key"])
        if self._notifier is not None:
            self._notifier.show(f"off {row['video_key']}", "Called off", self._words(row))

    @staticmethod
    def _words(row: dict) -> str:
        return "  ·  ".join(one for one in (row["title"], row["channel_title"]) if one)

    @staticmethod
    def _starts_in(starts_at: int, now: int) -> str:
        minutes = round((starts_at - now) / 60)
        if minutes < 1:
            return "Starting now"
        return f"Starts in {minutes} minute{'' if minutes == 1 else 's'}"

    # ---- asking YouTube ------------------------------------------------------

    def _ask(self, now: int, lead_s: int) -> None:
        if self._check is not None:
            return
        streams = {key: key.split(":", 1)[1] for key in sorted(self._asking)}
        for row in self._rows:
            if row["live_status"] == "is_upcoming" and worth_asking(
                    row["starts_at"], row["checked_at"], now, lead_s):
                streams[row["video_key"]] = row["ext_id"]
        if self._waited is not None:
            key, ext_id = self._waited
            found = self._db.video(key) or {}
            if found.get("live_status") == "is_upcoming" and worth_asking(
                    int(found.get("scheduled_at") or now), self._waited_checked, now, lead_s,
                    waited_for=True):
                streams[key] = ext_id
        if not streams:
            return
        self._check = AnnouncementCheck(self._db, self._cfg, list(streams.items()), self)
        self._check.answered.connect(self._on_answered)
        self._check.calledOff.connect(self._on_called_off)
        # One that died has answered nothing, and left at that it would be
        # started again at every look.
        self._check.crashed.connect(
            lambda _why, asked=tuple(streams): [self._on_answered(one, False) for one in asked])
        # Let go of here rather than asked whether it still runs: whoever
        # launches it deletes it once it has finished.
        self._check.finished.connect(self._check_done, Qt.ConnectionType.QueuedConnection)
        if not self._launch(self._check):
            self._check = None

    @Slot()
    def _check_done(self) -> None:
        self._check = None

    def _on_answered(self, key: str, answered: bool) -> None:
        """Asked, and written down whatever came of it, so a request that
        failed is not made again every few seconds. The alarm then rings by
        the time last known, which is better than not at all."""
        now = int(self._clock())
        if self._waited is not None and self._waited[0] == key:
            self._waited_checked = now
        if self.isSet(key):
            self._db.note_reminder(key, checked_at=now)
        if key in self._asking:
            self._asking.discard(key)
            self._settle(key, answered, now)
        self.learned.emit(key)
        self._look()

    def _settle(self, key: str, answered: bool, now: int) -> None:
        """A bell pressed on a stream with no known start, now asked about."""
        found = self._db.video(key) or {}
        if found.get("live_status") == "is_live":
            self.cardNote.emit(key, "It is live now", False)
        elif found.get("scheduled_at") and found.get("live_status") == "is_upcoming":
            self._db.set_reminder(key, int(found["scheduled_at"]), now)
            self._db.note_reminder(key, checked_at=now)
            self.cardNote.emit(key, "Reminder set", False)
        else:
            self.cardNote.emit(key, "No start time yet" if answered else "YouTube did not answer",
                               False)

    def _on_called_off(self, key: str) -> None:
        if self._waited is not None and self._waited[0] == key:
            # There is nothing more to ask about it.
            self._waited = None
        if key in self._asking:
            self._asking.discard(key)
            self.cardNote.emit(key, "It was called off", False)
        row = next((one for one in self._rows if one["video_key"] == key), None)
        if row is not None:
            self._called_off(row)
        self.calledOff.emit(key)
        self._look()

    # ---- closing ---------------------------------------------------------------

    def closing_words(self) -> tuple[str, str] | None:
        """What to say when Weave closes with an alarm still to come, or None."""
        now = int(self._clock())
        coming = [row for row in self._rows if not row["rang_at"]
                  and now < row["starts_at"] <= now + CLOSING_WITHIN_S]
        if not coming:
            return None
        first = coming[0]
        when = fmt.start_time_text(first["starts_at"], now)
        if len(coming) == 1:
            return ("This reminder will not ring while Weave is closed",
                    f"{first['title']} starts {when}")
        return (f"{len(coming)} reminders will not ring while Weave is closed",
                f"The first is {first['title']}, {when}")

    def shutdown(self) -> None:
        self._timer.stop()
        if self._chime is not None:
            self._chime.stop()
        if self._notifier is not None:
            words = self.closing_words()
            self._notifier.shutdown()
            if words:
                self._notifier.say_and_leave(*words)
