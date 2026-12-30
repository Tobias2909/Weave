"""The live bar and the Twitch login behind half of it."""

from __future__ import annotations

import time

from PySide6.QtCore import Property, QObject, QTimer, QUrl, Qt, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from ... import format as fmt, ids, tokens
from ...imagecache import live_source, qml_source
from ...poller import LiveWatcher, TwitchLogin
from ..live_model import LiveModel
from .signals import Signals

# The same, on a card of the live bar, whose picture has room for one word.
COPIED_LIVE_NOTE = "Copied"


class LiveArea(Signals):
    """Who is live."""

    def _set_up_live(self) -> None:
        self._live: LiveWatcher | None = None
        # Raised while a live check is in flight.
        self._live_checking = False
        # Nothing is shown in the live bar until the first check has answered.
        # Twitch takes a few seconds while YouTube is there at once, and a bar
        # that appears and then grows again a moment later looks broken.
        self._live_ready = False
        # The cards of the live bar, changed where they stand on every check.
        self._live_model = LiveModel(self)
        # When the bar last asked for fresh frames. Held still while the bar
        # is rolled up, so a bar nobody can see fetches no pictures.
        self._live_frames_at = time.time()
        # Hidden streams drawn as well, faded, after the others. A look for the
        # moment rather than a setting, so it is not kept.
        self._live_show_hidden = False
        self._twitch: TwitchLogin | None = None
        self._twitch_status = ""
        self._twitch_needs_login = False

    def _get_twitch_connected(self) -> bool:
        return tokens.load() is not None

    def _live_rows(self) -> list[dict]:
        if not self._live_collapsed:
            self._live_frames_at = time.time()
        hidden = self._db.hidden_streams()
        rows = []
        seen = set()
        for row in self._db.live_now():
            # A channel can be live twice on YouTube, so a broadcast is told
            # apart by its video where it has one.
            key = row.get("video_key") or row["channel_key"]
            if key in seen:
                continue
            seen.add(key)
            # Only a Twitch frame changes while the stream runs, so only that
            # is asked for again. A YouTube stream keeps the picture it was
            # given; see imagecache.LIVE_PICTURE_S.
            picture = (live_source(row.get("thumbnail_url"), self._live_frames_at)
                       if row["platform"] == "twitch"
                       else qml_source(row.get("thumbnail_url")))
            rows.append({
                "id": key,
                "channelKey": row["channel_key"],
                "platform": row["platform"],
                "login": row.get("login") or "",
                "name": row.get("display_name") or row.get("channel_title") or "",
                "title": row.get("title") or "",
                "game": row.get("game") or "",
                "viewers": int(row.get("viewers") or 0),
                "viewersText": fmt.count_text(row.get("viewers") or None),
                "thumbnail": picture,
                "avatar": qml_source(row.get("avatar_url")),
                "isHidden": row["channel_key"] in hidden,
            })
        return rows

    def _refresh_live(self) -> None:
        rows = self._live_rows()
        tucked = [row for row in rows if row["isHidden"]]
        # Hidden ones after all the others when they are asked for, so they
        # never push a wanted stream along and are easy to find to bring back.
        shown = [row for row in rows if not row["isHidden"]]
        if self._live_show_hidden:
            shown += tucked
        self._live_model.show(shown, hidden=len(tucked))

    def _get_twitch_status(self) -> str:
        return self._twitch_status

    def _get_twitch_needs_login(self) -> bool:
        return self._twitch_needs_login

    liveModel = Property(QObject, lambda self: self._live_model, constant=True)
    twitchStatus = Property(str, _get_twitch_status, notify=Signals.twitchChanged)
    twitchNeedsLogin = Property(bool, _get_twitch_needs_login, notify=Signals.twitchChanged)
    twitchConnected = Property(bool, _get_twitch_connected, notify=Signals.twitchChanged)

    def _get_live_collapsed(self) -> bool:
        return self._live_collapsed

    liveCollapsed = Property(bool, _get_live_collapsed, notify=Signals.liveChanged)
    # Every card at once rather than one row of them, kept like the folding.
    liveAll = Property(bool, lambda self: self._live_all, notify=Signals.liveChanged)
    liveShowHidden = Property(bool, lambda self: self._live_show_hidden, notify=Signals.liveChanged)

    def _get_live_ready(self) -> bool:
        return self._live_ready

    liveReady = Property(bool, _get_live_ready, notify=Signals.liveChanged)

    def _set_live_checking(self, value: bool) -> None:
        if value != self._live_checking:
            self._live_checking = value
            self.liveChanged.emit()

    # ---- twitch ----------------------------------------------------------

    @Slot()
    def connectTwitch(self) -> None:
        if self._at_it(self._twitch):
            return
        self._twitch_status = "asking Twitch for a code"
        self.twitchChanged.emit()
        self._twitch = TwitchLogin(self._db, self._cfg, self)
        self._twitch.codeReady.connect(self._on_twitch_code)
        self._twitch.finished_login.connect(self._on_twitch_done)
        self._twitch.failed.connect(self._on_twitch_failed)
        self._launch(self._twitch)

    @Slot()
    def expectLiveCheck(self) -> None:
        """Say the bar is working before the first check has even begun.

        The first check is scheduled a moment after the window opens and a
        Twitch answer arrives in a fraction of a second, so a flag raised only
        while the request is in flight was on screen too briefly to read. This
        raises it at the point the check is promised instead. Every end of the
        check lowers it again, and a check that never starts at all is caught
        by the guard below.
        """
        self._set_live_checking(True)
        QTimer.singleShot(15000, self._live_check_gave_up)

    def _live_is_ready(self) -> None:
        """The first answer has landed, so the bar may show itself."""
        if not self._live_ready:
            self._live_ready = True
            self.liveChanged.emit()

    def _live_check_gave_up(self) -> None:
        """Nothing may leave the bar saying it is working for ever."""
        if not self._at_it(self._live):
            self._set_live_checking(False)

    @Slot()
    def refreshLive(self) -> None:
        if self._at_it(self._live):
            return
        self._live = LiveWatcher(self._db, self._cfg, self)
        self._live.updated.connect(self._on_live)
        self._live.twitchLogin.connect(self._on_twitch_login)
        self._live.failed.connect(self._on_live_failed)
        # Lowering the flag on finished covers every way a check can end, so
        # the bar cannot be left saying it is working when nothing is.
        self._live.finished.connect(self._on_live_done,
                                    Qt.ConnectionType.QueuedConnection)
        if self._launch(self._live):
            self._set_live_checking(True)

    @Slot(bool)
    def setLiveCollapsed(self, value: bool) -> None:
        if value == self._live_collapsed:
            return
        self._live_collapsed = value
        self._db.set_state("live_collapsed", "1" if value else "0")
        self.liveChanged.emit()

    @Slot(bool)
    def setLiveAll(self, value: bool) -> None:
        if value == self._live_all:
            return
        self._live_all = value
        self._db.set_state("live_all", "1" if value else "0")
        self.liveChanged.emit()

    @Slot(bool)
    def setLiveShowHidden(self, value: bool) -> None:
        if value == self._live_show_hidden:
            return
        self._live_show_hidden = value
        self.liveChanged.emit()

    @Slot(str)
    def hideStream(self, channel_key: str) -> None:
        """Keep a channel's streams out of the live bar, for good."""
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        self._db.hide_stream(channel_key, row["name"] if row else "")
        self.liveChanged.emit()

    @Slot(str)
    def showStream(self, channel_key: str) -> None:
        """Let a hidden channel's streams back into the bar."""
        if self._db.unhide_stream(channel_key):
            self.liveChanged.emit()

    @Slot(str)
    def copyLiveLink(self, channel_key: str) -> None:
        """Put the address of a stream on the clipboard, the one a press would
        hand to mpv: the broadcast itself on YouTube, the channel on Twitch."""
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        if not row:
            return
        QGuiApplication.clipboard().setText(ids.watch_url(row["platform"], row["login"]))
        self._set_status("address copied")
        self._set_card_note(channel_key, COPIED_LIVE_NOTE)

    @Slot(str)
    def playLive(self, channel_key: str) -> None:
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        if not row:
            return
        if self._plays_here(channel_key):
            twitch = row["platform"] == "twitch"
            self._play_items([{
                "key": f"twitch:{row['login']}" if twitch else f"yt:{row['login']}",
                "title": row.get("title") or row.get("name") or "",
                "channel": row.get("name") or "",
                "channelId": "",
                "channelKey": channel_key,
                "thumbnail": row.get("thumbnail") or "",
                "url": ids.watch_url(row["platform"], row["login"]),
                "live": True,
                "login": row["login"] if twitch else "",
            }])
            return
        if row["platform"] == "twitch":
            url = ids.watch_url("twitch", row["login"])
            started = self._player.play(url, twitch_login=row["login"], live=True)
        else:
            started = self._player.play(ids.watch_url("youtube", row["login"]), live=True)
        self._set_status(f"playing {row['name']}")
        if started:
            # A live tile carries its channel rather than a video, so that is
            # what the chip is matched against there.
            self._set_starting(channel_key)

    def _on_twitch_code(self, user_code: str, address: str) -> None:
        """The address already contains the code, so the browser lands on a
        page with nothing to type."""
        self._twitch_status = f"approve {user_code} in the browser"
        self.twitchChanged.emit()
        QDesktopServices.openUrl(QUrl(address))

    def _on_twitch_done(self, imported: int) -> None:
        self._twitch_needs_login = False
        self._twitch_status = (f"Twitch connected, {imported} followed channels added"
                               if imported else "Twitch connected")
        self.twitchChanged.emit()
        self._set_status(self._twitch_status)
        self.reload()
        self.refreshLive()

    def _on_twitch_failed(self, message: str) -> None:
        self._twitch_status = f"Twitch login failed, {message}"
        self.twitchChanged.emit()
        self._set_status(self._twitch_status)

    def _on_twitch_login(self, connected: bool) -> None:
        if self._twitch_needs_login == connected:
            self._twitch_needs_login = not connected
            self._twitch_status = "" if connected else "not connected to Twitch"
            self.twitchChanged.emit()

    def _on_live(self, count: int) -> None:
        self._live_checking = False
        self._live_ready = True
        self.liveChanged.emit()
        # It asks about announced streams as well, so it can be the one that
        # finds a stream somebody waits for.
        if getattr(self, "_reminders", None) is not None:
            self._reminders.look()
            self._look_after_the_wait()

    def _on_live_failed(self, message: str) -> None:
        # A check that failed has still answered as far as the bar is
        # concerned. Waiting for a success that may never come would keep
        # whatever is live hidden for the rest of the evening.
        self._live_is_ready()
        self._set_live_checking(False)
        self._set_status(f"could not check {message}")

    @Slot()
    def _on_live_done(self) -> None:
        """A check has stopped, whichever way it stopped.

        Delivered queued, so a check that started in the meantime would
        otherwise be cut short by the previous one ending. The sender is
        compared against the current worker for that reason.
        """
        worker = self.sender()
        if worker is not None and self._live is not None and self._live is not worker:
            return
        # Cancelled or finished with nothing to say, the bar has still waited
        # long enough. Anything else leaves it folded away for good.
        self._live_is_ready()
        self._set_live_checking(False)
