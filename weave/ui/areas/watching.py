"""Playing a video, in mpv or in the window, and everything around that."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Property, Slot

from ... import format as fmt, ids, trace
from ...imagecache import qml_source
from ...player.mpv import WRAPPER_NAME
from ...player.waiting import Box, Waiting
from ...poller import DetailFetcher, MembersCheck, StreamCheck
from ...reminders import WAIT_FROM_S
from ...sources import flatlist, playlists as playlist_source
from ..names import ALL, BOX, HISTORY, LISTEN, PLAYLIST, WATCHING
from .signals import Signals

# Where a pressed video plays: handed to mpv, or played on a page in the window.
# Per machine, since it lives in the database: two screens make mpv's own
# window the natural place, one screen makes a page of the window it.
VIDEOS_IN_STATE = "videos_in"
IN_MPV, IN_WEAVE = "mpv", "weave"

# Said on a press that cannot go anywhere. One wording for both the card and
# the headphone, since it is the same address being refused for the same
# reason.
MEMBERS_NOTICE = "that one is for members of the channel"

# Said on a card marked for members while it is asked whether it still is, and
# what the press was for.
CHECKING_MEMBERS_NOTE = "Checking the membership"
WATCH = "watch"

# How long a video handed to mpv may take to report itself and still be sent
# to the time its link asked for.
SEEK_ON_START_LIMIT_S = 60


class WatchingArea(Signals):
    """Playing videos."""

    def _set_up_watching(self) -> None:
        self._chat = None
        # A card whose next press goes the other way: "Play in mpv" in the
        # window's mode, "Play in Weave" in mpv's. Held by key, because a live
        # press is answered only after a question to YouTube.
        self._elsewhere_key = ""
        # Set while the page hands its video to mpv, when the window's player
        # stopping is not the video being over: mpv carries on with it, and
        # the music stays where it is until mpv is done.
        self._handing_to_mpv = False
        # The tabs of the video's page, kept apart from the music page's since
        # the two play different things at once.
        self._watch_tab = "video"
        self._watch_on = ""
        self._stream_check: StreamCheck | None = None
        # A press on a card marked for members, asked about before it is
        # refused. What the press was, so the answer can carry it out, and the
        # one key allowed past the mark while that happens.
        self._members_check: MembersCheck | None = None
        self._pending_members: tuple[str, str] | None = None
        # The press waiting on that question, as the key, the address and the
        # title. Held rather than asked for again, because the view can have
        # moved on by the time the answer arrives and the press was about the
        # thing that was pressed.
        self._pending_play: tuple[str, str, str, bool] | None = None

    def _get_watch_detail(self) -> dict:
        """What is known about the video playing in the window, in the same
        shape: the stored row where there is one, the resolve for the rest."""
        if self._video is None:
            return {}
        key = (self._video.track or {}).get("key") or ""
        detail = dict(self._detail_for(key)) if key else {}
        facts = self._video.trackFacts
        detail = self._with_facts(detail, facts)
        if self._video.isLive:
            self._with_air(detail, facts, key)
        return detail

    def _with_air(self, detail: dict, facts: dict, key: str) -> None:
        """A broadcast's own facts: how many are watching it and since when it
        has been on air, from the round that keeps the live bar if it knows
        this one, and from the resolve that started it if not. The page counts
        the time on air on from the moment itself."""
        if not detail.get("watchingText") and facts.get("watching"):
            detail["watchingText"] = fmt.count_text(facts["watching"])
        # Exactly, as the player says it over the picture.
        count = detail.get("watchingCount") or facts.get("watching")
        if count:
            detail["watchingExact"] = f"{int(count):,}"
        if not detail.get("liveSince") and facts.get("aired_at"):
            detail["liveSince"] = int(facts["aired_at"])
        if key.startswith("twitch:") and not detail.get("gameText") and facts.get("category"):
            detail["gameText"] = str(facts["category"])

    watchDetail = Property("QVariantMap", _get_watch_detail, notify=Signals.watchChanged)

    @Slot(str)
    def play(self, key: str) -> None:
        self._play_card(key, listen=True)

    @Slot(str, result=bool)
    def isAnnounced(self, key: str) -> bool:
        """Whether this is a stream that has not begun, for the menu of its
        card."""
        row = self._card(key) if key.startswith("yt:") else None
        return bool(row and row.get("isUpcoming"))

    @Slot(str, result=bool)
    def isWatched(self, key: str) -> bool:
        return key in self._db.watched_among([key])

    @Slot(str)
    def watchCard(self, key: str) -> None:
        """The card menu's way to the video where a press listens, in the
        music history and in a playlist marked as music: played wherever
        videos play, as a press plays it everywhere else."""
        self._play_card(key, listen=False)

    def _play_card(self, key: str, listen: bool) -> None:
        """A card played. Where its cards are songs, `listen` sends it to the
        music, the way the press means it there."""
        row = self._card(key)
        if not row:
            return
        if row.get("isLocked") and key != self._members_cleared:
            # Marked as behind a membership that is not held. There would be
            # nothing to hand mpv, only a sentence about joining the channel,
            # but the mark is what a listing said when it was read and a video
            # made for members first opens to everybody later. So it is asked
            # about first, and refused only if it still is. A membership that
            # is known to be held is not locked at all and plays like anything
            # else, with nothing asked.
            self._ask_about_the_membership(key, WATCH)
            return
        if row.get("isUpcoming"):
            # An announced stream is still just a listing. Handing its watch
            # URL to mpv crashes it, since there is nothing there yet, so the
            # click opens what can actually be shown right now instead. Unless
            # it may have begun: the card says what was said when it was last
            # asked, and a premiere that ran went on saying "Starting soon"
            # with a video behind it that plays. So that is asked first.
            if self._may_have_begun(key) and self._ask_whether_it_is_still_live(
                    key, str(row.get("url") or ""), str(row.get("title") or ""),
                    announced=True):
                return
            if not self._sit_down_for(key):
                self.openDetail(key)
            return
        if listen and self._view_kind == HISTORY and self._history_music:
            # These are songs, and they were listened to rather than watched.
            self.playAudio(key)
            return
        if listen and self._view_kind == PLAYLIST and self._playing_is_music():
            # A playlist marked as music is listened to rather than watched, so
            # a press means what the headphone on the card means.
            self.playAudio(key)
            return
        login = key.split(":", 1)[1] if key.startswith("twitch:") else None
        # A Twitch entry is only ever a live channel for now, and a YouTube one
        # says so in the row. Either way mpv must not mark it watched.
        live = bool(row["isLive"]) or login is not None
        url = row["url"]
        self._queue_on_start = None
        if (self._view_kind == PLAYLIST and self._view_playlist and not login
                and self._model.row_for_key(key) is not None):
            # Opened from a playlist, so the playlist is what mpv is given,
            # starting on the video that was clicked, or the window closes
            # after one and the list is not a list. The video pressed goes over
            # alone and the rest are put around it once mpv reports it, in the
            # order shown, which is the only way mpv plays a turned round list
            # at all. And only the rest that can be played: the address of the
            # list had mpv read it from YouTube, private and deleted entries
            # and all, and it stumbled on each when it got there.
            reversed_ = self._db.playlist_reversed(self._view_playlist)
            if reversed_ or not self._playlist_may_stop_short():
                before, after, titles = self._playlist_around(row["key"])
                self._queue_on_start = (row["key"], after, time.monotonic(), before, titles)
            else:
                # Stored only as far as a reading goes, so the list's own
                # address is the only way to the rest of it.
                url = ids.playlist_watch_url(row["key"].split(":", 1)[1], self._view_playlist)
        if live and login is None and self._ask_whether_it_is_still_live(
                row["key"], url, str(row.get("title") or "")):
            return
        self._hand_over(row["key"], url, str(row.get("title") or ""), login, live)

    def _playlist_around(self, key: str) -> tuple[list[str], list[str], dict[str, str]]:
        """The addresses ahead of one video of the open playlist and after it,
        in the order it is drawn, and what each is called. What would only be
        refused is left out: a video behind a membership not held, and one
        YouTube no longer has."""
        rows = self._db.playlist_items(self._view_playlist, limit=100000)
        keys = [row["key"] for row in rows]
        if key not in keys:
            return [], [], {}
        playable = [row for row in rows
                    if row["key"] == key
                    or (not (row["members_only"] and not row["member_of"])
                        and row["title"] not in flatlist.UNAVAILABLE_TITLES)]
        at = [row["key"] for row in playable].index(key)
        addresses = [ids.watch_url("youtube", row["ext_id"]) for row in playable]
        titles = {address: row["title"] or "" for address, row in zip(addresses, playable)
                  if row["key"] != key}
        return addresses[:at], addresses[at + 1:], titles

    def _playlist_may_stop_short(self) -> bool:
        """Whether what is stored of the open playlist may be less than the
        list: a reading stops at a fixed depth, and what it left out as private
        or deleted counts towards that depth too."""
        found = self._db.playlist(self._view_playlist) or {}
        held = len(self._db.playlist_items(self._view_playlist, limit=100000))
        return held + int(found.get("skipped") or 0) >= playlist_source.ITEM_CAP

    def _hand_over(self, key: str, url: str, title: str,
                   login: str | None, live: bool) -> None:
        """Give mpv the address, and say on the card that it is on its way.

        Or play it in the window, when that is where videos play, or when this
        one card was asked to go the other way."""
        if self._plays_here(key):
            self._watch_here(key, url, title, login, live)
            return
        if self._player.play(url, twitch_login=login, live=live):
            self._set_status(f"playing {title}")
            self._set_starting(key)

    # ---- videos played in the window ---------------------------------------

    def attach_video(self, video) -> None:
        """Given after construction, like the music."""
        self._video = video
        self.placesChanged.emit()
        video.started.connect(self._on_video_started)
        video.stopped.connect(self._on_video_stopped)
        video.watched.connect(self._on_video_watched)
        video.placeKept.connect(self._on_video_place)
        video.failed.connect(self._on_video_failed)
        video.gone.connect(self._on_video_gone)
        video.trackChanged.connect(self.watchChanged.emit)
        video.factsChanged.connect(self.watchChanged.emit)
        video.trackChanged.connect(self._on_watch_track)
        video.queueChanged.connect(self._on_video_queue_changed)
        video.waitOver.connect(self._on_wait_here_over)
        # A broadcast's viewers are counted again by the round that keeps the
        # live bar, and the page says the new count.
        self.liveChanged.connect(self._on_live_for_watch)

    def _on_live_for_watch(self) -> None:
        if self._video is not None and self._video.isLive:
            self.watchChanged.emit()

    def attach_reminders(self, reminders) -> None:
        """The reminders set on announced streams, given after construction
        like the players. They ask here what only the window knows."""
        self._reminders = reminders
        reminders.keep = self._keep_announced
        self._waiting = Waiting(self._player, self._launch, self)
        self._waiting.changed.connect(self.waitingChanged)
        self._waiting.shown.connect(self._on_wait_shown)
        self._waiting.over.connect(self._on_wait_over)
        self._box = Box(self._player.socket_path, self)
        reminders.watching = lambda key: key in (self._mpv_key, self._watch_key(),
                                                 self._waiting.key)
        reminders.cardNote.connect(self._on_reminder_note)
        reminders.learned.connect(self._on_announcement_learned)
        reminders.calledOff.connect(self._on_called_off)
        reminders.said.connect(self._say_over_a_video)

    # ---- waiting for a stream, in mpv or in the window ---------------------

    def _can_wait(self) -> bool:
        """Whether mpv here can be handed a picture to wait in. A plain mpv
        cannot be talked to, so there a press opens the panel instead."""
        waiting = getattr(self, "_waiting", None)
        return waiting is not None and self._player.can_wait

    mpvWaits = Property(bool, _can_wait, constant=True)
    waitingKey = Property(str, lambda self: self._waiting.key if self._waiting else "",
                          notify=Signals.waitingChanged)

    def _sit_down_for(self, key: str) -> bool:
        """A press on an announced stream near enough to its start: wait for it
        where videos play. Answers whether anything waits, which a plain mpv
        cannot."""
        starts = (self._video_for_detail(key) or {}).get("scheduled_at")
        if not starts or int(starts) - int(time.time()) > WAIT_FROM_S:
            return False
        if self._plays_here(key):
            return self._wait_here(key)
        if not self._can_wait():
            return False
        self.waitInMpv(key)
        return True

    @Slot(str)
    def waitInWeave(self, key: str) -> None:
        """The same on the page a video plays on: the stream's picture and the
        time left, and the stream in its place once it is on."""
        self._wait_here(key)

    def _wait_here(self, key: str) -> bool:
        if self._video is None or self._reminders is None or not self._keep_announced(key):
            return False
        if self._waiting is not None and self._waiting.key == key:
            # Waited for twice, it would play twice.
            self._set_card_note(key, "mpv is already waiting for it", clear_after_s=5)
            return True
        if self._video.waitingKey != key:
            row = self._video_for_detail(key)
            ext_id = key.split(":", 1)[1]
            # The large picture, since the one a card has is small for a page.
            wide = qml_source(f"https://i.ytimg.com/vi/{ext_id}/hq720.jpg")
            self._video.wait_for(dict(self._video_item(key, "", row["title"], None, False),
                                      wide=wide), row["scheduled_at"])
            self._reminders.wait_for(key, ext_id)
            self.openDetail(key)
            self._set_status(f"waiting for {row['title']}")
        self._set_view(WATCHING, -1)
        return True

    @Slot(str)
    def waitInMpv(self, key: str) -> None:
        """Open mpv on the stream's picture and the time left, and put the
        stream there once it is on. From the card menu at any time, and from a
        plain press when it starts soon."""
        if not self._can_wait() or not self._keep_announced(key):
            return
        if self._player.adds_instead():
            # The picture would be put behind the video playing, or beside
            # it, and be in the way there.
            self._reminders.add(key)
            self._set_card_note(key, "Reminder set, mpv is adding videos", clear_after_s=5)
            return
        if self._video is not None and self._video.waitingKey == key:
            # It goes over to mpv rather than being waited for twice.
            self._video.stop()
            self.closeWatching()
        row = self._video_for_detail(key)
        ext_id = key.split(":", 1)[1]
        if self._waiting.begin(key, ext_id, ids.watch_url("youtube", ext_id), row["title"],
                               row["channel_title"] or "", row["scheduled_at"]):
            self._set_starting(key, clear_after_s=40)
            self._reminders.wait_for(key, ext_id)
            self._set_status(f"mpv is waiting for {row['title']}")

    def _look_after_the_wait(self) -> None:
        """What is known of a stream waited for, told to whatever waits."""
        waiting = getattr(self, "_waiting", None)
        if waiting is not None and waiting.key:
            row = self._db.video(waiting.key) or {}
            if row.get("live_status") == "is_upcoming":
                waiting.set_start(row.get("scheduled_at"))
            else:
                # On, or already over and there to be watched.
                waiting.go()
        if self._video is not None and self._video.waitingKey:
            row = self._db.video(self._video.waitingKey) or {}
            if row.get("live_status") == "is_upcoming":
                self._video.set_start(row.get("scheduled_at"))
            else:
                self._video.go(live=row.get("live_status") == "is_live")

    def _on_wait_shown(self, key: str) -> None:
        """The picture is up in mpv. The panel shows the stream from here on,
        the way it does for a video mpv began."""
        self._set_starting("")
        self.openDetail(key)

    def _on_wait_here_over(self, key: str, why: str) -> None:
        self._reminders.stop_waiting(key)
        if why == "other" and not self._reminders.isSet(key):
            self._reminders.add(key)
        elif why == "closed":
            self._let_go_of_the_panel()

    def _on_wait_over(self, key: str, why: str) -> None:
        self._reminders.stop_waiting(key)
        self._set_starting("")
        trace.mark("wait_over", key=key, why=why)
        if why == "other" and not self._reminders.isSet(key):
            # Something else is being watched now, so this is told instead.
            self._reminders.add(key)
        elif why == "failed":
            self._set_status("mpv did not come up to wait for the stream")

    def _on_called_off(self, key: str) -> None:
        for waiting, waited_for in ((self._waiting, self._waiting.key),
                                    (self._video, self._video.waitingKey if self._video else "")):
            if waited_for == key:
                waiting.say("The stream was called off")

    def _say_over_a_video(self, key: str, heading: str, words: str) -> None:
        """A reminder, said over another video as well, in mpv and over one
        that fills the screen here. Not over the stream itself, nor over the
        picture waiting for it."""
        if self._reminders.watching(key):
            return
        self.saidOverPicture.emit(heading, words)
        if self._mpv_running:
            self._box.show(heading, words, str(self._theme.colors.get("accent") or "")
                           if self._theme is not None else "")

    def _keep_announced(self, key: str) -> bool:
        """Store an announced stream that is only in a list so far, since a
        suggestion and a search result are gone with the list they came in.
        Answers whether it is stored, and announced at all. What the list says
        counts as well as what is stored, since the card is drawn from it."""
        for row in (self._video_for_detail(key), self._db.unstored_video(key)):
            if row and row.get("live_status") == "is_upcoming":
                break
        else:
            return False
        if not self._db.remember_video(key):
            return False
        self._db.set_upcoming(key, row.get("scheduled_at"))
        return True

    def _on_reminder_note(self, key: str, words: str, busy: bool) -> None:
        self._set_card_note(key, words, clear_after_s=30 if busy else 3, busy=busy)

    def _on_announcement_learned(self, key: str) -> None:
        """An announced stream was asked about, so its card and the bar may
        say something else now."""
        row = self._db.video(key)
        if row:
            self._model.renew(row)
        self.liveChanged.emit()
        if key == self._detail_key:
            self.detailChanged.emit()
        if key == self._watch_key():
            self.watchChanged.emit()
        self._look_after_the_wait()

    def attach_chat(self, chat) -> None:
        """The chat beside a broadcast in the window, which follows whatever
        the window plays: a past broadcast's as soon as its resolve has said
        the chat was kept, and where the video is, for its replay."""
        self._chat = chat
        if self._video is not None:
            self._video.trackChanged.connect(self._follow_chat)
            self._video.extrasChanged.connect(self._follow_chat)
            self._video.progressChanged.connect(self._chat_position)

    def _follow_chat(self) -> None:
        if self._chat is not None and self._video is not None:
            entry = dict(self._video.track or {})
            entry["chat_replay"] = self._video.has_chat_replay()
            self._chat.follow(entry)

    def _chat_position(self) -> None:
        if self._chat is not None and self._video is not None:
            self._chat.setPosition(self._video.seconds)

    def _get_videos_in_weave(self) -> bool:
        return self._videos_in() == IN_WEAVE

    def _videos_in(self) -> str:
        """Where videos play: what was chosen on the welcome pages or in the
        settings. A copy from before there was a choice was given mpv as it
        was upgraded, since that is how it had always behaved.

        Never chosen, mpv where this machine has one set up for it, and the
        window where it only has the package or none. With no mpv at all it is
        the window whatever was chosen, since there is nothing to hand a video
        to."""
        if not self._player.command:
            return IN_WEAVE
        chosen = self._db.get_state(VIDEOS_IN_STATE)
        if chosen in (IN_MPV, IN_WEAVE):
            return chosen
        return IN_MPV if self._mpv_is_set_up() else IN_WEAVE

    def _mpv_is_set_up(self) -> bool:
        """Whether mpv here was set up for this rather than only installed:
        the wrapper Weave hands videos to, or a player written into the
        config by hand."""
        command = self._player.command or []
        if not command:
            return False
        configured = str(getattr(self._cfg, "player_command", "") or "")
        return configured not in ("", "auto") or Path(command[0]).name == WRAPPER_NAME

    mpvFound = Property(bool, lambda self: bool(self._player.command), notify=Signals.videosInChanged)

    @Slot(bool)
    def setVideosInWeave(self, wanted: bool) -> None:
        self._db.set_state(VIDEOS_IN_STATE, IN_WEAVE if wanted else IN_MPV)
        self.videosInChanged.emit()
        self.placesChanged.emit()

    videosInWeave = Property(bool, _get_videos_in_weave, notify=Signals.videosInChanged)

    def _plays_here(self, key: str) -> bool:
        """Whether this press plays in the window. The setting decides, unless
        the card was asked to go the other way, which it is told once."""
        if self._video is None:
            return False
        here = self._videos_in() == IN_WEAVE
        if key and key == self._elsewhere_key:
            self._elsewhere_key = ""
            here = not here
        return here

    @Slot(str)
    def playElsewhere(self, key: str) -> None:
        """The card menu's Play in the other place: this one video the other
        way, without changing where videos play. A video even where a press
        listens."""
        self._elsewhere_key = key
        self._play_card(key, listen=False)
        if self._elsewhere_key == key and not (
                self._at_it(self._stream_check)):
            # Nothing reached the hand over, so nothing is waiting for it.
            self._elsewhere_key = ""

    @Slot(str, bool)
    def queueVideo(self, key: str, play_next: bool) -> None:
        """The card menu's Play next and Add to queue, where videos play in the
        window: into its queue without stopping what plays. With nothing in
        the queue it plays at once, the way the music's does."""
        if self._video is None or not key:
            return
        row = self._card(key) or {}
        if row.get("isUpcoming"):
            self._set_notice("That stream has not started yet", clear_after_s=4)
            return
        login = key.split(":", 1)[1] if key.startswith("twitch:") else None
        live = bool(row.get("isLive")) or login is not None
        item = self._video_item(key, str(row.get("url") or ""), str(row.get("title") or ""),
                                login, live)
        if not self._video.hasQueue:
            self._play_items([item])
            return
        self._video.add_item(item, play_next)
        self._set_notice("Playing it next" if play_next else "Added to the video queue",
                         clear_after_s=4)
        self._set_status(f"queued {item['title']}")

    @Slot()
    def playBox(self) -> None:
        """A box's Play all: its videos in the order shown, from the first.

        A press on one card plays that one alone, since a box mostly holds
        videos still to be watched one at a time, and this is the way to have
        all of them. In the window they fill its queue. mpv is handed the
        first and the rest are put after it once it reports it, the way a
        turned round playlist is."""
        if self._view_kind != BOX:
            return
        rows = [self._model.row_at(index) for index in range(self._model.rowCount())]
        # Left out is what could only be refused or never end: a stream not on
        # air yet, a video behind a membership not held, and a Twitch channel.
        rows = [row for row in rows if row and not row.get("isUpcoming")
                and not row.get("isLocked") and not row["key"].startswith("twitch:")]
        if not rows:
            self._set_notice("Nothing in this box can be played", clear_after_s=4)
            return
        self._queue_on_start = None
        first = rows[0]
        if self._video is not None and self._videos_in() == IN_WEAVE:
            self._play_items([self._video_item(row["key"], row["url"], str(row.get("title") or ""),
                                               None, bool(row.get("isLive")))
                              for row in rows])
            return
        if len(rows) > 1:
            self._queue_on_start = (first["key"], [row["url"] for row in rows[1:]],
                                    time.monotonic(), [],
                                    {row["url"]: str(row.get("title") or "") for row in rows[1:]})
        if self._player.play(first["url"], live=bool(first.get("isLive"))):
            self._set_status(f"playing {first.get('title') or 'the box'}")
            self._set_starting(first["key"])

    def _video_item(self, key: str, url: str, title: str, login: str | None,
                    live: bool) -> dict:
        """One video as the window's player queues it, from what is stored
        about it where anything is."""
        row = (self._db.video(key) if self._db is not None and not login else None) or {}
        platform, _, ext_id = key.partition(":")
        channel_key = row.get("channel_key") or ""
        channel_id = channel_key.split(":", 1)[1] if channel_key.startswith("yt:") else ""
        return {
            "key": key,
            "title": title or row.get("title") or "",
            "channel": row.get("channel_title") or "",
            "channelId": channel_id,
            "channelKey": channel_key,
            "thumbnail": qml_source(row.get("thumbnail_url")) if row.get("thumbnail_url") else "",
            # The canonical address, never a playlist's: the window's own queue
            # holds the rest of a playlist, one video at a time.
            "url": ids.watch_url("twitch" if login else "youtube", login or ext_id)
                   if platform in ("yt", "twitch") or login else url,
            "live": bool(live),
            "login": login or "",
            "duration_s": row.get("duration_s"),
            "videoId": ext_id if platform == "yt" else "",
        }

    def _watch_here(self, key: str, url: str, title: str, login: str | None,
                    live: bool) -> None:
        item = self._video_item(key, url, title, login, live)
        items = [item]
        if self._view_kind == PLAYLIST and self._view_playlist and not login:
            # Pressed in a playlist, the rest of the playlist follows it, the
            # way mpv is handed the whole list.
            items += self._playlist_items_after(key)
        self._play_items(items)

    def _playlist_items_after(self, key: str) -> list[dict]:
        rows = self._db.playlist_items(self._view_playlist)
        keys = [row["key"] for row in rows]
        if key not in keys:
            return []
        out = []
        for row in rows[keys.index(key) + 1:]:
            if (row["members_only"] and not row["member_of"]) \
                    or row["title"] in flatlist.UNAVAILABLE_TITLES:
                continue
            ext_id = row["key"].split(":", 1)[1]
            # Built outside the entry: a video in the window's queue names its
            # channel rather than an artist, and the guard over the music's
            # entries reads any entry with an address written into it.
            address = ids.watch_url("youtube", ext_id)
            out.append({
                "key": row["key"], "title": row["title"] or "",
                "channel": row["channel_title"] or "",
                "channelId": (row["channel_key"] or "").removeprefix("yt:"),
                "channelKey": row["channel_key"] or "",
                "thumbnail": qml_source(row["thumbnail_url"]) if row["thumbnail_url"] else "",
                "url": address, "live": False, "login": "",
                "duration_s": row["duration_s"], "videoId": ext_id,
            })
        return out

    def _play_items(self, items: list[dict], at_s: float | None = None) -> None:
        if self._video is None or not items:
            return
        self._video.play_list(items, at_s)
        self._set_status(f"playing {items[0].get('title') or 'the video'}")
        self._set_view(WATCHING, -1)

    @Slot()
    def showWatching(self) -> None:
        if self._video is None or not self._video.hasQueue:
            return
        self._set_view(WATCHING, -1)

    @Slot()
    def closeWatching(self) -> None:
        """Leave the page. Walking back when this was the last place landed
        on, the feed otherwise, as the music page does."""
        if self._view_kind != WATCHING:
            return
        if self._nav.previous() is not None:
            self.goBack()
        else:
            self._set_view(ALL, -1)

    @Slot()
    def stopWatching(self) -> None:
        """The cross: the video stops, the queue goes, the page closes."""
        if self._video is not None:
            self._video.stop()
        self.closeWatching()

    def _on_video_started(self, key: str) -> None:
        # The music gives way to the video, as it does to mpv, and the card
        # stops saying it is on its way. The panel beside the feed follows it
        # the way it follows mpv.
        if self._audio is not None:
            self._audio.pause_for_video()
        self._set_starting("")
        self.openDetail(key)

    def _on_video_stopped(self) -> None:
        if self._handing_to_mpv:
            return
        if self._audio is not None:
            self._audio.resume_after_video()
        self._let_go_of_the_panel()

    def _let_go_of_the_panel(self) -> None:
        """Stopped for good rather than come to its end: the panel mirrored it,
        and mirrors nothing now, unless mpv is playing what it shows."""
        if (self._video is not None and not self._video.hasQueue
                and self._detail_key and self._detail_key != self._mpv_key):
            self._drop_detail()

    @Slot()
    def watchInMpv(self) -> None:
        """The page's own button: the video playing here goes to mpv from the
        second it is at, and stops here.

        The wrapper strips a time from the address, so the time is sent to mpv
        once it reports the video, the way the link card's play from a time
        does it."""
        if self._video is None:
            return
        entry = dict(self._video.track or {})
        key = entry.get("key") or ""
        if not key:
            return
        if self._video.waiting and self._can_wait() and self._keep_announced(key):
            # Not begun yet, so mpv is given the waiting rather than the stream.
            self.waitInMpv(key)
            return
        live = bool(entry.get("live"))
        seconds = 0 if live else int(self._video.seconds)
        if seconds > 5:
            self._seek_on_start = (key, seconds, time.monotonic())
        self._handing_to_mpv = True
        try:
            self._video.stop()
        finally:
            self._handing_to_mpv = False
        self.closeWatching()
        if self._player.play(entry.get("url") or "", twitch_login=entry.get("login") or None,
                             live=live):
            self._set_status(f"playing {entry.get('title') or 'the video'} in mpv")
            self._set_starting(key)

    # ---- the tabs of the video's page ---------------------------------------
    #
    # Recommended is the companion's engine aimed at the video playing here,
    # and Comments the panel's reader. While the panel follows the same video,
    # which it does unless somebody opened another one in it, the comments it
    # already read are taken rather than asked for a second time.

    def _watch_key(self) -> str:
        if self._video is None:
            return ""
        return str((self._video.track or {}).get("key") or "")

    def _watch_video_id(self) -> str:
        """The YouTube id of the video playing in the window. Nothing for a
        Twitch stream, beside which YouTube recommends nothing."""
        key = self._watch_key()
        return key.split(":", 1)[1] if key.startswith("yt:") else ""

    def _on_watch_track(self) -> None:
        """A different video, so the tabs are about the last one. Only when it
        really changed: the signal also comes with a stop and a refill."""
        key = self._watch_key()
        if key == self._watch_on:
            return
        self._watch_on = key
        self._watch_comments = []
        self._watch_threads = 5
        self._watch_busy = ""
        if self._at_it(self._watch_detail):
            self._watch_detail.cancel()
        self._watch_detail = None
        self.watchSideChanged.emit()
        self._read_watch_tab()

    def _on_video_queue_changed(self) -> None:
        # The tiles say which of them are queued.
        self.tilesQueuedChanged.emit()
        # And the way back to what is queued has a row of its own.
        self.placesChanged.emit()

    def _read_watch_tab(self) -> None:
        """Ask for what the open tab shows, while the page is open. Nothing is
        fetched for it while it is closed, and opening it asks then."""
        if self._view_kind != WATCHING:
            return
        if self._watch_tab == "comments":
            if not self._watch_comments:
                self.readWatchComments()
        elif self._watch_tab == "recommended":
            self._companion_follow()

    @Slot(str)
    def setWatchTab(self, name: str) -> None:
        self._watch_tab = name
        self._watch_rec_open = name == "recommended"
        if self._watch_rec_open:
            self._companion_follow()

    def _panel_reads_it(self, key: str) -> bool:
        """Whether the panel is reading, or has read, this video's comments."""
        return (key == self._detail_key and not self._detail_closed
                and self._video_for_detail(key) is not None)

    @Slot()
    def readWatchComments(self) -> None:
        key = self._watch_key()
        if not key.startswith("yt:") or self._watch_busy:
            return
        if self._panel_reads_it(key) and self._detail_threads >= self._watch_threads:
            if self._detail_loading:
                self._watch_busy = "comments"
            else:
                self._watch_comments = list(self._detail_comments)
                self._watch_threads = self._detail_threads
            self.watchSideChanged.emit()
            return
        ext_id = key.split(":", 1)[1]
        self._watch_busy = "comments"
        self.watchSideChanged.emit()
        self._watch_detail = DetailFetcher(self._db, self._cfg, key, ext_id,
                                           ids.watch_url("youtube", ext_id),
                                           self._watch_threads, parent=self)
        self._watch_detail.comments.connect(self._on_watch_comments)
        self._watch_detail.failed.connect(self._on_watch_detail_failed)
        if not self._launch(self._watch_detail):
            self._watch_detail = None
            self._watch_busy = ""
            self.watchSideChanged.emit()

    def _on_watch_comments(self, key: str, threads: list, extra: dict) -> None:
        if extra:
            self._keep_extra(key, extra)
        if self._stale(self._watch_detail) or key != self._watch_key():
            return
        self._watch_detail = None
        self._watch_busy = ""
        self._watch_comments = threads
        self.watchSideChanged.emit()

    def _on_watch_detail_failed(self, what: str, message: str) -> None:
        if self._stale(self._watch_detail) or what != "comments":
            return
        self._watch_detail = None
        self._watch_busy = ""
        self.watchSideChanged.emit()
        self._set_status(f"{what}, {message}")

    @Slot()
    def loadMoreWatchComments(self) -> None:
        if self._watch_busy or not self._watch_comments:
            return
        self._watch_threads += 10
        key = self._watch_key()
        if self._panel_reads_it(key) and not self._detail_loading:
            # The panel reads ten more for both of them.
            self._watch_busy = "comments"
            self.watchSideChanged.emit()
            self.loadMoreComments()
            return
        self.readWatchComments()

    def _get_watch_comments_more(self) -> bool:
        return bool(self._watch_comments) and len(self._watch_comments) >= self._watch_threads

    def _get_watch_comments(self) -> list:
        # A time in one goes to that point in the video playing.
        length = self._video.length if self._video is not None else 0
        return self._marked(self._watch_comments, times=True, within_s=length or None)

    watchComments = Property("QVariantList", _get_watch_comments, notify=Signals.watchSideChanged)
    watchCommentsMore = Property(bool, _get_watch_comments_more, notify=Signals.watchSideChanged)
    watchBusy = Property(str, lambda self: self._watch_busy, notify=Signals.watchSideChanged)

    def _video_queued(self) -> set:
        entries = self._video.queue if self._video is not None else []
        return {str(entry.get("key") or "").split(":", 1)[-1] for entry in entries}

    def _get_watch_recommended_note(self) -> str:
        if not self._watch_video_id():
            return "Recommendations come from YouTube, and this is not a YouTube video."
        return self._refusal_note()

    watchRecommended = Property(
        "QVariantList",
        lambda self: self._tiles(self._watch_video_id(), watching=True),
        notify=Signals.companionChanged)
    watchQueued = Property("QVariantList",
                           lambda self: self._queued_keys(self._video_queued()),
                           notify=Signals.tilesQueuedChanged)
    watchRecommendedChips = Property(
        "QVariantList", lambda self: self._chips(self._watch_video_id(), watching=True),
        notify=Signals.companionChanged)
    watchRecommendedNote = Property(str, _get_watch_recommended_note, notify=Signals.companionChanged)

    def _watch_recommended_item(self, index: int) -> dict | None:
        """A tile of the video page's Recommended tab, as its queue takes a
        video."""
        shown = self._companion_shown(self._watch_video_id(), watching=True)
        if not 0 <= index < len(shown):
            return None
        card = shown[index]
        # Built outside the entry, as every video entry of the window is.
        address = ids.watch_url("youtube", card["video_id"])
        channel = card["channel_id"] or ""
        return {"key": f"yt:{card['video_id']}", "title": card["title"],
                "channel": card["channel"], "channelId": channel,
                "channelKey": f"yt:{channel}" if channel else "",
                "thumbnail": qml_source(card["picture"]), "url": address,
                "live": False, "login": "", "duration_s": self._seconds(card["duration"]),
                "videoId": card["video_id"]}

    @Slot(int)
    def playWatchRecommended(self, index: int) -> None:
        """A tile pressed: straight after the video playing, and then at once,
        the way a card pressed while a video plays goes."""
        item = self._watch_recommended_item(index)
        if item is None or self._video is None:
            return
        self._video.play_now(item)

    @Slot(int, bool)
    def queueWatchRecommended(self, index: int, play_next: bool) -> None:
        item = self._watch_recommended_item(index)
        if item is None or self._video is None:
            return
        self._video.add_item(item, play_next)
        self._set_notice("Playing it next" if play_next else "Added to the video queue",
                         clear_after_s=3)

    def _on_video_watched(self, key: str, progress: float) -> None:
        self._db.set_watched(key, progress, "weave")
        self.reload()

    def _on_video_place(self, key: str, seconds: float, length: float) -> None:
        """How far the video in the window is, for the bar on its card."""
        self._model.note_progress(key, min(1.0, seconds / length))

    def _on_video_failed(self, said: str) -> None:
        self._set_status(said)
        self._set_notice(said, clear_after_s=8)

    def _on_video_gone(self, key: str) -> None:
        self._set_notice("That video is no longer on YouTube", clear_after_s=6)

    def _may_have_begun(self, key: str) -> bool:
        """Whether an announced stream's start has passed, or nothing says
        when it is."""
        found = self._db.video(key) if self._db is not None else None
        starts = (found or {}).get("scheduled_at")
        return not starts or int(starts) <= int(time.time())

    def _ask_whether_it_is_still_live(self, key: str, url: str, title: str,
                                      announced: bool = False) -> bool:
        """Make sure a stream is still on air before mpv is given it.

        A card says live because something said so when it was last asked, and
        a broadcast that ended hours ago goes on saying it until the next round
        reaches that video. mpv handed the address of a finished stream has
        nothing to play, so the press looks like nothing happened at all.

        Answers whether the press has been taken over. One at a time, since
        pressing twice while the first is in flight would ask the same
        question twice and play it twice when both come back.

        `announced` is a press on a card that says the stream has not begun,
        asked because its time has passed. One that has begun or ended plays,
        and one that still has not opens the panel, as such a press always did.
        """
        if self._at_it(self._stream_check):
            return True
        ext_id = key.split(":", 1)[1] if ":" in key else ""
        if not ext_id:
            return False
        self._pending_play = (key, url, title, announced)
        self._stream_check = StreamCheck(self._db, self._cfg, key, ext_id, self)
        self._stream_check.answered.connect(self._on_stream_checked)
        self._stream_check.failed.connect(self._on_stream_check_failed)
        if not self._launch(self._stream_check):
            self._pending_play = None
            return False
        # The card says the press landed while the question is out, which is
        # the same thing it says while mpv is starting.
        self._set_starting(key)
        self._set_status(f"checking whether {title} is still live")
        return True

    def _on_stream_checked(self, key: str, still_live: bool, upcoming: bool) -> None:
        pending = self._pending_play
        self._pending_play = None
        if pending is None or pending[0] != key:
            return
        _, url, title, announced = pending
        if still_live:
            if announced:
                self.reload()
                self.liveChanged.emit()
            self._hand_over(key, url, title, None, True)
            return
        self._set_starting("")
        if upcoming:
            # Nothing to play yet rather than nothing to play any more, and the
            # row is left saying what it says, since it is still true.
            if announced and self._sit_down_for(key):
                return
            self._elsewhere_key = ""
            self._set_notice("That stream has not started yet.", clear_after_s=6)
            self._set_status(f"{title} has not started yet")
            if announced:
                self.openDetail(key)
            return
        if announced:
            # It ran while the card still said it would. What is there now is
            # an ordinary video, and the press was a press to watch it.
            self.reload()
            self._hand_over(key, url, title, None, False)
            return
        # The worker has already written what it found, so the card only has to
        # be read again to stop saying live.
        self._set_notice("That stream has ended. Press it again to watch the "
                         "recording, if there is one.", clear_after_s=8)
        self._set_status(f"{title} has ended")
        self.reload()
        self.liveChanged.emit()

    def _on_stream_check_failed(self, key: str, why: str) -> None:
        """The question could not be asked. Play it anyway.

        The check is a safety net rather than a gate, and refusing to play
        something because a check about it did not answer would make a network
        hiccup look like a broken press.
        """
        pending = self._pending_play
        self._pending_play = None
        if pending is None or pending[0] != key:
            return
        _, url, title, announced = pending
        if announced:
            # Handing mpv an announcement it cannot open crashes it, so this
            # one is not played on a guess. The panel opens, as it always did.
            self._set_starting("")
            self._set_status(f"could not tell whether {title} has started, {why}")
            self.openDetail(key)
            return
        self._set_status(f"could not tell whether {title} is still live, {why}")
        self._hand_over(key, url, title, None, True)

    def _ask_about_the_membership(self, key: str, then: str) -> None:
        """Find out whether a card marked for members still is, then do what
        the press asked for or say why not. One at a time: a second press while
        the first is being answered is the same question."""
        if self._at_it(self._members_check):
            return
        row = self._card(key) or {}
        ext_id = key.split(":", 1)[1] if key.startswith("yt:") else ""
        if not ext_id:
            self._set_notice(MEMBERS_NOTICE, 6)
            return
        self._pending_members = (key, then)
        self._members_check = MembersCheck(self._db, self._cfg, key, ext_id,
                                           str(row.get("channelKey") or ""), self)
        self._members_check.answered.connect(self._on_membership_checked)
        self._members_check.failed.connect(self._on_membership_check_failed)
        if not self._launch(self._members_check):
            self._pending_members = None
            self._set_notice(MEMBERS_NOTICE, 6)
            return
        # A bound on the words, in case the answer never comes.
        self._set_card_note(key, CHECKING_MEMBERS_NOTE, clear_after_s=90, busy=True)
        self._set_status(f"checking whether {row.get('title') or 'that one'} "
                         "is still for members")

    def _on_membership_checked(self, key: str, verdict: str) -> None:
        pending = self._pending_members
        self._pending_members = None
        if self._card_note_key == key:
            self._set_card_note("", "")
        if pending is None or pending[0] != key:
            return
        if verdict == MembersCheck.STILL_LOCKED:
            self._set_notice(MEMBERS_NOTICE, 6)
            self._set_status("still for members of the channel")
            return
        # The worker has written what it found. A search is held here rather
        # than read back from the database, so its rows are told as well.
        row = next((one for one in self._web_results if one.get("key") == key), None)
        if verdict == MembersCheck.OPEN:
            if row is not None:
                row["members_only"] = 0
            self._set_status("open to everybody now")
        elif row is not None:
            for one in self._web_results:
                if one.get("channel_key") == row.get("channel_key"):
                    one["member_of"] = 1
        self.reload()
        # Carried out now it is known to be fine, past the mark once, which
        # the reload has usually taken off anyway.
        self._members_cleared = key
        try:
            if pending[1] == LISTEN:
                self.playAudio(key)
            else:
                self.play(key)
        finally:
            self._members_cleared = ""

    def _on_membership_check_failed(self, key: str, why: str) -> None:
        """The question could not be asked, so the mark is taken at its word."""
        pending = self._pending_members
        self._pending_members = None
        if self._card_note_key == key:
            self._set_card_note("", "")
        if pending is None or pending[0] != key:
            return
        self._set_notice(MEMBERS_NOTICE, 6)
        self._set_status(f"could not tell whether it is still for members, {why}")

    def _get_press_is_music(self) -> bool:
        """Whether a plain press in the open view already means listening.

        The headphone on a card reads as an offer of something else, so where
        it would do exactly what the press does it is not drawn at all.
        """
        if self._view_kind == HISTORY:
            return self._history_music
        return self._view_kind == PLAYLIST and self._playing_is_music()

    pressIsMusic = Property(bool, _get_press_is_music, notify=Signals.viewChanged)

    def _playing_is_music(self) -> bool:
        """Whether the open playlist is one that was marked as music."""
        if not self._view_playlist:
            return False
        found = self._db.playlist(self._view_playlist)
        return bool(found and found.get("is_music"))

    def _on_now_playing(self, key: str, title: str) -> None:
        """The panel follows mpv, so whatever starts playing is what it shows,
        including a track mpv moved to on its own."""
        # mpv reports the file before its window is up, so the chip stays a
        # while longer rather than going while the screen is still empty. Six
        # seconds, which is what watching it happen settled on.
        if self._starting_key:
            self._set_starting(self._starting_key, clear_after_s=6)
        self._mpv_key = key
        self.openDetail(key)
        self._companion_heard(key, title)
        following = self._queue_on_start
        if following and following[0] == key:
            self._queue_on_start = None
            if time.monotonic() - following[2] < SEEK_ON_START_LIMIT_S:
                self._player.queue_after(following[1], following[3], following[4])

    def _on_mpv_moving(self, key: str) -> None:
        """What mpv opened is loaded and about to play. The first moment it
        takes a time to go to: one sent as soon as it named the video, which
        can be seconds earlier, was lost."""
        pending = self._seek_on_start
        if pending and pending[0] == key:
            self._seek_on_start = None
            if time.monotonic() - pending[2] < SEEK_ON_START_LIMIT_S:
                self._player.seek(pending[1])
