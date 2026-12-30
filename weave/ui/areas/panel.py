"""What is known about one thing: the detail panel and the Now playing page."""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime

from PySide6.QtCore import Property, QThread, Slot

from ... import format as fmt, ids
from ...imagecache import qml_source
from ...poller import DetailFetcher, SongSide
from ..names import ALL, HISTORY, NOWPLAYING, PLAYLIST, RECOMMENDED
from .signals import Signals

# What stands for the music where nobody sings: the music service's own mark
# for it, so a gap it marks and one it does not read the same.
REST = "\u266a"


def sung_at(lines: list, starts: list, seconds: float) -> dict:
    """The line being sung at this point of the song, and the one after it.

    `at` says which line that is, -1 before the first and one past the last
    once the last has ended, so a step to the next line can be told from a
    jump. A line with no words is music, said with the music service's mark.
    """
    at = bisect_right(starts, seconds) - 1
    if at >= 0 and at == len(lines) - 1 and seconds >= lines[at]["end"]:
        at = len(lines)
    now = lines[at]["text"] if 0 <= at < len(lines) else ""
    after = lines[at + 1]["text"] if at + 1 < len(lines) else ""
    return {"at": at, "now": now or REST, "next": after}


class PanelArea(Signals):
    """The detail panel and the Now playing page."""

    def _set_up_panel(self) -> None:
        self._detail: DetailFetcher | None = None
        # Dislikes for a video that is not in the videos table. Storing them
        # has nowhere to go there, and they are worth showing anyway.
        self._detail_dislikes: tuple[str, int] | None = None
        # What the comments call said about the videos it was made for, by key:
        # likes, the publish date and an exact view count, from the metadata
        # file that call already writes. The panel and the Now playing page
        # each make one, so a single slot let reading the song's comments wipe
        # the panel's. A few are kept, the newest last.
        self._detail_extra: dict[str, dict] = {}
        # The Now playing page. It reads the same facts about the song as the
        # panel does about a video, through the same builder, but keeps its own
        # workers so that opening a tab here cannot disturb what the panel is
        # following.
        self._now_side: SongSide | None = None
        self._now_detail: DetailFetcher | None = None
        self._now_words: dict = {}
        self._now_comments: list = []
        # Which tab the page is on, so a new song, or the page opened again,
        # asks for what that tab shows.
        self._now_tab = "video"
        self._now_threads = 5
        self._now_busy = ""
        # Which tabs have been answered for the song playing. Kept here rather
        # than in the window, because only this side knows whether a press
        # actually started anything. The window used to mark a tab as asked and
        # then call, and a call made while another tab was still loading was
        # refused, leaving that tab marked as asked and permanently empty.
        self._now_read: set = set()
        # Which song everything beside it is about.
        self._now_song = ""
        # Where the words are, from the station answer, kept per song so that
        # opening the tab again spends nothing looking it up. With it, whether
        # their timing fits what plays.
        self._now_ids: dict = {}
        # The words line by line with when each is sung, and the line the
        # song is at. Empty when the words have no timing.
        self._now_lines: list = []
        self._now_starts: list = []
        self._now_lyric: dict = {}
        # A broadcast mpv was handed from somewhere else, the browser most
        # often, as the panel's read described it. It is not stored.
        self._mpv_met: dict | None = None

    def _video_for_detail(self, key: str):
        """The video the panel is showing, from wherever it is known.

        Search results are held here and stored nowhere, on purpose, so they
        have to be looked up in memory or the panel comes up empty for exactly
        the videos that are hardest to find again.
        """
        if not key:
            return None
        found = self._db.video(key)
        if found:
            return found
        found = next((row for row in self._web_results if row["key"] == key), None)
        if found:
            return found
        met = self._mpv_met
        return met if met and met["key"] == key else None

    def _card(self, key: str) -> dict | None:
        """A video as its card has it, whether or not the page shows one. The
        menu of a card also opens on the picture of what is playing, which can
        be a video from anywhere."""
        shown = self._model.row_for_key(key)
        if shown is not None:
            return shown
        row = self._video_for_detail(key)
        return self._model.shaped(row) if row else None

    def _get_detail(self) -> dict:
        detail = self._detail_for(self._detail_key)
        row = self._video_for_detail(self._detail_key) if detail else None
        said = self._extra(row, "description") if row else None
        if said:
            # A time in it goes to that point, but only while mpv or the
            # window is playing this very video, which is the only one a time
            # can be about.
            playing = detail.get("key") in (self._mpv_key, self._watch_key())
            detail["descriptionText"] = fmt.linked(
                said, times=playing, within_s=self._extra(row, "duration_s"))
        return detail

    def _detail_for(self, key: str) -> dict:
        """What is known about one video, in the shape the window draws.

        Taken out of the panel's own reader because the Now playing page shows
        the same facts about a different video, and two builders for one shape
        would drift the moment either grew a field.
        """
        if key.startswith("twitch:"):
            return self._stream_detail(key)
        row = self._video_for_detail(key)
        if not row:
            return {}
        return {
            "key": row["key"],
            "title": row["title"],
            "channelKey": row["channel_key"],
            "channelTitle": row["channel_title"] or "",
            "channelAvatar": qml_source(row["avatar_url"]),
            "thumbnail": qml_source(row["thumbnail_url"]),
            "ageText": fmt.age_text(self._extra(row, "published_at")),
            "durationText": fmt.duration_text(self._extra(row, "duration_s")),
            # An announcement has no views yet, the same as on its card.
            "viewsText": "" if row["live_status"] == "is_upcoming"
                         else fmt.count_text(self._extra(row, "views")),
            "likesText": fmt.count_text(self._extra(row, "likes")),
            # An estimate rather than a count, and said so in the panel.
            "dislikesText": fmt.count_text(self._dislikes_for(row)),
            "watched": bool(row["watched"]),
            "isLive": row["live_status"] == "is_live",
            "isUpcoming": row["live_status"] == "is_upcoming",
            "watchingText": fmt.count_text(row.get("live_viewers"))
                            if row["live_status"] == "is_live" else "",
            "watchingCount": int(row.get("live_viewers") or 0)
                             if row["live_status"] == "is_live" else 0,
            # The panel is where somebody deciding whether to be there looks,
            # so it says the hour rather than how long there is to wait. Not
            # once it is on, since the time stays stored.
            "startsText": fmt.start_time_text(self._extra(row, "scheduled_at"))
                          if row["live_status"] == "is_upcoming" else "",
        }

    def _keep_extra(self, key: str, extra: dict) -> None:
        self._detail_extra.pop(key, None)
        self._detail_extra[key] = extra
        while len(self._detail_extra) > 4:
            self._detail_extra.pop(next(iter(self._detail_extra)))

    def _extra(self, row, name: str):
        """What is stored, or what the comments call brought back for a video
        that is not stored. Never the other way round, since a stored row is
        the more exact of the two."""
        stored = row.get(name)
        if stored is not None:
            return stored
        return (self._detail_extra.get(row["key"]) or {}).get(name)

    def _dislikes_for(self, row) -> int | None:
        if row.get("dislikes") is not None:
            return row["dislikes"]
        if self._detail_dislikes and self._detail_dislikes[0] == row["key"]:
            return self._detail_dislikes[1]
        return None

    def _stream_detail(self, key: str) -> dict:
        """A Twitch stream in the panel.

        It is not a video and has no row among them, so what it shows is what a
        stream has: who, what they are playing, how many are watching and how
        long it has been going. There are no comments and no likes to fetch.
        """
        row = self._db.live_stream(key)
        if not row:
            return {}
        started = row.get("started_at") or ""
        since = None
        if started:
            try:
                since = int(datetime.fromisoformat(
                    started.replace("Z", "+00:00")).timestamp())
            except ValueError:
                since = None
        return {
            "key": key,
            "title": row.get("title") or row.get("display_name") or "",
            "channelKey": key,
            "channelTitle": row.get("display_name") or row.get("channel_title") or "",
            "channelAvatar": qml_source(row.get("avatar_url")),
            "thumbnail": qml_source(row.get("thumbnail_url")),
            "ageText": f"live since {fmt.age_text(since)}" if since else "",
            "liveSince": since or 0,
            "durationText": "",
            "viewsText": "",
            "watchingText": fmt.count_text(row.get("viewers")),
            "watchingCount": int(row.get("viewers") or 0),
            "gameText": row.get("game") or "",
            "likesText": "",
            "dislikesText": "",
            "watched": False,
            "isLive": True,
            # For its menu, which offers to bring a hidden one back.
            "isHidden": key in self._db.hidden_streams(),
        }

    def _get_detail_open(self) -> bool:
        return bool(self._detail_key) and not self._detail_closed

    def _get_detail_comments(self) -> list:
        # A time in a comment goes to that point only while mpv or the window
        # is playing this very video, the same rule the description follows.
        key = self._detail_key
        row = self._video_for_detail(key) if key else None
        playing = bool(key) and key in (self._mpv_key, self._watch_key())
        return self._marked(self._detail_comments, times=playing,
                            within_s=self._extra(row, "duration_s") if row else None)

    @staticmethod
    def _marked(threads: list, times: bool, within_s: float | None = None) -> list:
        """Comments with their words as markup, so an address, a handle and a
        time in one can be pressed the way they can in a description."""
        def one(comment: dict) -> dict:
            out = dict(comment)
            out["markup"] = fmt.linked(str(comment.get("text") or ""), times=times,
                                       within_s=within_s)
            out["replies"] = [one(reply) for reply in comment.get("replies") or []]
            return out

        return [one(thread) for thread in threads]

    def _get_detail_loading(self) -> bool:
        return self._detail_loading

    def _get_panel_width(self) -> int:
        return self._panel_width

    detail = Property("QVariantMap", _get_detail, notify=Signals.detailChanged)
    detailOpen = Property(bool, _get_detail_open, notify=Signals.detailChanged)
    detailComments = Property("QVariantList", _get_detail_comments, notify=Signals.detailChanged)
    detailLoading = Property(bool, _get_detail_loading, notify=Signals.detailChanged)
    panelWidth = Property(int, _get_panel_width, notify=Signals.panelWidthChanged)

    def _now_key(self) -> str:
        track = (self._audio.track if self._audio else {}) or {}
        return str(track.get("key") or "")

    def _get_now_detail(self) -> dict:
        """What is known about the song playing, in the panel's shape.

        A song that came from YouTube Music alone has no row among the videos,
        so the stored half of this is empty for it. That is the normal case
        rather than a failure, and the resolve that found the address answers
        for the rest: it is a full extraction whatever is printed, so the
        views, the likes, the date and the album cost nothing.
        """
        detail = dict(self._detail_for(self._now_key()))
        return self._with_player_facts(detail)

    # What a fact from the player is called once it is drawn, and how it is
    # turned into words. A stored row is the more exact of the two sources and
    # is never overwritten here, the same rule `_extra` follows.
    _FACT_TEXT = (
        ("channel", "channelTitle", None),
        ("views", "viewsText", fmt.count_text),
        ("likes", "likesText", fmt.count_text),
        ("published_at", "ageText", fmt.age_text),
        ("comments", "commentsText", fmt.count_text),
        ("followers", "followersText", fmt.count_text),
        ("album", "albumText", None),
        ("artist", "artistText", None),
        ("category", "categoryText", None),
        # A time in it goes to that point in the song.
        ("description", "descriptionText", lambda text: fmt.linked(text, times=True)),
    )

    def _with_player_facts(self, detail: dict) -> dict:
        """Fill what the videos know nothing about from what the resolve said.

        Only where the stored row said nothing, so a song that is also a
        followed channel's video keeps the exact figures Weave already has
        and does not flicker between two accounts of the same number.
        """
        if self._audio is None:
            return detail
        return self._with_facts(detail, self._audio.trackFacts)

    def _with_facts(self, detail: dict, facts: dict) -> dict:
        """The same filling, from whichever player's resolve said it."""
        if not facts:
            return detail
        for name, into, shape in self._FACT_TEXT:
            if detail.get(into):
                continue
            value = facts.get(name)
            if value in (None, "", 0):
                continue
            detail[into] = shape(value) if shape else str(value)
        year = facts.get("year")
        if year and not detail.get("ageText"):
            detail["ageText"] = str(year)
        if not detail.get("channelAvatar"):
            detail["channelAvatar"] = self._avatar_for(facts.get("channel_id"))
        return detail

    def _avatar_for(self, channel_id: str | None) -> str:
        """The face of whoever made the song, if this is a channel Weave
        already knows.

        A song from the music service carries no row among the videos, so its
        picture has to be found by the channel the extraction named. One that
        is followed has an avatar stored already; one that is not has no
        picture anywhere short of a request, and gets none.
        """
        if not channel_id:
            return ""
        found = self._db.channel(ids.channel_key(str(channel_id)))
        return qml_source(found["avatar_url"]) if found else ""

    def _get_now_words(self) -> dict:
        return dict(self._now_words)

    def _get_now_lyric(self) -> dict:
        return dict(self._now_lyric)

    def _get_now_comments(self) -> list:
        # A time in one goes to that point in the song.
        return self._marked(self._now_comments, times=True)

    def _get_now_comments_more(self) -> bool:
        """Whether asking for more could bring more. An answer with fewer
        threads than were asked for is the whole of them."""
        return bool(self._now_comments) and len(self._now_comments) >= self._now_threads

    def _get_now_busy(self) -> str:
        return self._now_busy

    def _get_now_read(self) -> list:
        return sorted(self._now_read)

    nowDetail = Property("QVariantMap", _get_now_detail, notify=Signals.nowChanged)
    nowWords = Property("QVariantMap", _get_now_words, notify=Signals.nowChanged)
    # The line being sung and the one after it, and which line that is, so
    # the page can tell the next line coming up from a jump elsewhere.
    nowLyric = Property("QVariantMap", _get_now_lyric, notify=Signals.nowLyricChanged)
    nowComments = Property("QVariantList", _get_now_comments, notify=Signals.nowChanged)
    nowCommentsMore = Property(bool, _get_now_comments_more, notify=Signals.nowChanged)
    # Which tab is waiting on something, so only that one says so.
    nowBusy = Property(str, _get_now_busy, notify=Signals.nowChanged)
    # Which tabs have an answer, so an empty one can say so rather than looking
    # like a tab that was never asked.
    nowRead = Property("QVariantList", _get_now_read, notify=Signals.nowChanged)

    @Slot()
    def showNowPlaying(self) -> None:
        """The page about the track that is playing.

        A view like any other, so walking back from it lands wherever you were,
        and the back button describes that view rather than this one.
        """
        if self._audio is None or not self._audio.hasQueue:
            return
        self._set_view(NOWPLAYING, -1)

    @Slot()
    def closeNowPlaying(self) -> None:
        """Leave the page, keeping the music playing.

        Walking back is right when this page is what was landed on last.
        Anything else means it was left by another route already, and stepping
        back then would throw away a view nobody asked to leave.
        """
        if self._view_kind != NOWPLAYING:
            return
        if self._nav.previous() is not None:
            self.goBack()
        else:
            self._set_view(ALL, -1)

    @Slot()
    def toggleNowPlaying(self) -> None:
        if self._view_kind == NOWPLAYING:
            self.closeNowPlaying()
        else:
            self.showNowPlaying()

    # ---- the detail panel ------------------------------------------------

    @Slot(str)
    def openDetail(self, key: str) -> None:
        """Show one video. Reopens the panel if it was closed, since asking for
        a video is asking to see it."""
        if not key:
            return
        self._detail_closed = False
        if key == self._detail_key:
            self.detailChanged.emit()
            return
        self._detail_key = key
        self._detail_comments = []
        self._detail_threads = 5
        self.detailChanged.emit()
        self._start_detail()

    @Slot()
    def closeDetail(self) -> None:
        """Closed until the next video starts, rather than closed for good. It
        mirrors what is playing, so the next thing that plays brings it back."""
        self._detail_closed = True
        if self._at_it(self._detail):
            self._detail.cancel()
        self.detailChanged.emit()

    # ---- the Now playing page --------------------------------------------

    def _forget_now(self) -> None:
        """A different song means everything beside it is about the old one.

        Cleared rather than left to be overwritten, because a tab that was open
        would otherwise show the last song's answer until the new one landed,
        which reads as the page simply being wrong.

        Only when the song really did change. The player raises the same signal
        when a song is added to the queue, and reading that as a new song threw
        away whatever the song had just been added from.
        """
        song = self._now_key() or self._now_video_id()
        if song == self._now_song:
            return
        self._now_song = song
        self._now_words = {}
        self._set_now_lines([])
        self._now_comments = []
        self._now_threads = 5
        self._now_busy = ""
        self._now_read = set()
        for worker in (self._now_side, self._now_detail):
            if self._at_it(worker):
                worker.cancel()
        self.nowChanged.emit()
        self._read_now_tab()

    def _read_now_tab(self) -> None:
        """Ask for what the open tab shows, for the song playing now.

        Asked from here, after everything about the last song is gone, rather
        than by the page when it hears of the new song. The page heard first:
        it asked while the last song's words still counted as read, so nothing
        was asked, and then they were cleared, which left the tab empty on
        every other song until it was pressed again.

        Only while the page is open. Nothing is fetched for it while it is
        closed, and opening it asks then.
        """
        if self._view_kind != NOWPLAYING:
            return
        if self._now_tab == SongSide.WORDS:
            self.readNowSide(SongSide.WORDS)
        elif self._now_tab == "comments":
            # Pressing the tab asks again every time, but opening the page or
            # a new song only asks for what is not there yet.
            if not self._now_comments:
                self.readNowComments()
        elif self._now_tab == "recommended":
            self._companion_follow()

    def _now_video_id(self) -> str:
        """The id of the song playing, whichever list it was queued from.

        A queue entry is not obliged to carry one. The items the player is
        handed are built in several places and most of them keep only what the
        player itself needs, which is a title, a picture and an address. The
        address is the one field every one of them must have, because the
        player refuses an entry without it, so the id is read back out of that
        rather than from a field that is usually missing.
        """
        track = (self._audio.track if self._audio else {}) or {}
        named = str(track.get("videoId") or track.get("ext_id") or "")
        if named:
            return named
        return ids.youtube_video_id(str(track.get("url") or "")) or ""

    @Slot(str)
    def setNowTab(self, name: str) -> None:
        """Which tab the Now playing page is on. Only the Recommended tab is
        anything to this side: while it is open the song playing is followed
        the way the companion follows mpv."""
        self._now_tab = name
        self._now_rec_open = name == "recommended"
        if self._now_rec_open:
            self._companion_follow()

    @Slot(str)
    def readNowSide(self, what: str) -> None:
        """The words. Asked for when the tab is pressed and never before,
        since it is a request of its own."""
        video_id = self._now_video_id()
        if not video_id or what in self._now_read:
            return
        if self._now_busy:
            # One at a time, and nothing is remembered about a press that was
            # turned away, so pressing again once the other has landed works.
            return
        kept = self._now_ids.get(video_id) or {}
        self._now_busy = what
        self.nowChanged.emit()
        self._now_side = SongSide(self._cfg, what, video_id, kept.get("words", ""),
                                  kept.get("synced", True), parent=self)
        self._now_side.answered.connect(self._on_now_side)
        self._now_side.failed.connect(self._on_now_side_failed)
        if not self._launch(self._now_side):
            self._now_busy = ""

    def _on_now_side(self, answer: dict) -> None:
        if answer["videoId"] != self._now_video_id():
            # The words of a song skipped while they were on their way. Where
            # they are is still worth keeping, but they are not the words of
            # what plays, and taking them showed one song's words under the
            # next.
            self._now_ids[answer["videoId"]] = {"words": answer["wordsId"],
                                                "synced": answer["synced"]}
            return
        self._now_busy = ""
        # Answered, whatever the answer was. An empty one is a fact about the
        # song rather than a reason to ask again.
        self._now_read.add(answer["what"])
        self._now_ids[answer["videoId"]] = {"words": answer["wordsId"],
                                            "synced": answer["synced"]}
        lines = list(answer.get("lines") or [])
        # Timed words are followed under the picture. Words without timing
        # are read as one block, the way they always were.
        self._now_words = {"text": answer["text"], "source": answer["source"],
                           "read": True, "synced": bool(lines)}
        self.nowChanged.emit()
        self._set_now_lines(lines)

    def _stale(self, current) -> bool:
        """Whether the worker reporting is one that was replaced, a request
        for a song no longer playing, whose news is not about this one."""
        reporting = self.sender()
        return isinstance(reporting, QThread) and reporting is not current

    def _set_now_lines(self, lines: list) -> None:
        self._now_lines = lines
        self._now_starts = [line["at"] for line in lines]
        self._now_lyric = (sung_at(lines, self._now_starts, self._audio.seconds)
                           if lines and self._audio is not None else {})
        self.nowLyricChanged.emit()

    def _follow_words(self) -> None:
        """Move to the line the song is at, said only when that changes.

        Asked on every tenth of a second the player reports, so it does nothing
        at all for a song without timed words, and a lookup in a sorted list
        for one with them.
        """
        if not self._now_lines or self._audio is None:
            return
        sung = sung_at(self._now_lines, self._now_starts, self._audio.seconds)
        if sung != self._now_lyric:
            self._now_lyric = sung
            self.nowLyricChanged.emit()

    def _on_now_side_failed(self, message: str) -> None:
        if self._stale(self._now_side):
            return
        self._now_busy = ""
        self.nowChanged.emit()
        self._set_status(message)

    @Slot()
    def readNowComments(self) -> None:
        """Comments for the song, on the same call the panel uses. Its own
        worker, so that pressing the tab here never moves what the panel is
        following."""
        key = self._now_key()
        row = self._video_for_detail(key)
        if not row or self._now_busy == "comments":
            return
        self._now_busy = "comments"
        self.nowChanged.emit()
        worker = DetailFetcher(
            self._db, self._cfg, row["key"], row["ext_id"],
            ids.watch_url(row["platform"], row["ext_id"]),
            self._now_threads, parent=self)
        worker.comments.connect(self._while("_now_detail", worker, self._on_now_comments))
        worker.votes.connect(lambda *_a: self.nowChanged.emit())
        worker.failed.connect(self._while("_now_detail", worker, self._on_now_detail_failed))
        if not self._instead("_now_detail", worker):
            self._now_busy = ""

    def _on_now_comments(self, key: str, threads: list, extra: dict) -> None:
        # Likes, the exact view count and the date ride along with the comments
        # call, and the panel's own reader already knows how to find them.
        if extra:
            self._keep_extra(key, extra)
        if key != self._now_key():
            # A song skipped while its comments were on their way.
            return
        self._now_busy = ""
        self._now_comments = threads
        self.nowChanged.emit()

    def _on_now_detail_failed(self, what: str, message: str) -> None:
        self._now_busy = ""
        self.nowChanged.emit()
        self._set_status(f"{what}, {message}")

    # The Recommended tab: the companion's tiles for the song playing here,
    # pressed into Weave's own queue rather than mpv's.

    def _on_music_queue_changed(self) -> None:
        self.tilesQueuedChanged.emit()

    def _music_queued(self) -> set:
        entries = self._audio.queue_entries() if self._audio is not None else []
        return {str(entry.get("key") or "").split(":", 1)[-1] for entry in entries}

    def _get_now_recommended(self) -> list:
        return self._tiles(self._now_video_id())

    def _get_now_recommended_chips(self) -> list:
        return self._chips(self._now_video_id())

    def _get_now_recommended_note(self) -> str:
        if not self._now_video_id():
            return "Recommendations come from YouTube, and this is not a YouTube song."
        return self._refusal_note()

    # Notified with the companion's own signal: the answers, the asking and
    # the chip remembered are the same ones.
    nowRecommended = Property("QVariantList", _get_now_recommended, notify=Signals.companionChanged)
    nowQueued = Property("QVariantList", lambda self: self._queued_keys(self._music_queued()),
                         notify=Signals.tilesQueuedChanged)
    nowRecommendedChips = Property("QVariantList", _get_now_recommended_chips,
                                   notify=Signals.companionChanged)
    nowRecommendedNote = Property(str, _get_now_recommended_note, notify=Signals.companionChanged)

    def _recommended_song(self, index: int) -> dict | None:
        """A tile of the Recommended tab, as the player takes a song."""
        shown = self._companion_shown(self._now_video_id())
        if not 0 <= index < len(shown):
            return None
        card = shown[index]
        return {"key": f"yt:{card['video_id']}", "title": card["title"],
                "artist": card["channel"], "thumbnail": qml_source(card["picture"]),
                # A YouTube channel rather than an artist of the music service,
                # so the name on the row goes to the channel's page instead.
                "artistId": "", "channelId": card["channel_id"],
                "duration": card["duration"],
                "duration_s": self._seconds(card["duration"]), "live": False,
                "url": ids.watch_url("youtube", card["video_id"])}

    @Slot(int, bool)
    def queueNowRecommended(self, index: int, play_next: bool) -> None:
        """On the end of the queue, or straight after the song playing. Twice
        pressed is twice queued, like the companion."""
        song = self._recommended_song(index)
        if song is None or self._audio is None:
            return
        if self._audio.add_item(song, play_next=play_next):
            self._set_notice("Playing it next" if play_next else "Put on the end of the queue",
                             clear_after_s=3)

    @Slot(int)
    def pressNowRecommended(self, index: int) -> None:
        """A tile pressed: added while the music bar says to add, played now
        otherwise, like any other song."""
        song = self._recommended_song(index)
        if song is not None and not self._behind_the_rest([song]):
            self.playNowRecommended(index)

    @Slot(int)
    def playNowRecommended(self, index: int) -> None:
        """Straight after the song playing, and then at once."""
        song = self._recommended_song(index)
        if song is None or self._audio is None:
            return
        self._audio.play_item_now(song)

    @Slot()
    def loadMoreNowComments(self) -> None:
        if self._now_busy or not self._now_comments:
            return
        self._now_threads += 10
        self.readNowComments()

    @Slot()
    def loadMoreComments(self) -> None:
        if self._detail_loading or not self._detail_key:
            return
        self._detail_threads += 10
        self._start_detail()

    @Slot(int)
    def setPanelWidth(self, width: int) -> None:
        """Where the panel's edge was let go, kept for the next start.

        Said once at the end of a drag rather than at every step of it: the
        panel follows the pointer by itself, so a step costs no Python and no
        write, and nothing running beside the window can make it stutter.
        """
        width = max(300, min(560, int(width)))
        if width == self._panel_width:
            return
        self._panel_width = width
        self._db.set_state("panel_width", str(width))
        self.panelWidthChanged.emit()

    def _start_detail(self) -> None:
        # A stream has no comments and no likes to go and get, and the two
        # sources that would be asked are YouTube's.
        if self._detail_key.startswith("twitch:"):
            return
        # A video nothing here has met is read all the same, since the same
        # call says what it is. That is one handed to mpv from somewhere
        # else, the browser most often.
        key = self._detail_key
        ext_id = key.split(":", 1)[1] if key.startswith("yt:") else ""
        if not ids.VIDEO_ID.match(ext_id):
            return
        self._detail_loading = True
        self.detailChanged.emit()
        row = self._video_for_detail(key) or {}
        worker = DetailFetcher(self._db, self._cfg, key, ext_id,
                               ids.watch_url("youtube", ext_id),
                               self._detail_threads, self,
                               announced=row.get("live_status") == "is_upcoming")
        worker.votes.connect(self._while("_detail", worker, self._on_votes))
        worker.comments.connect(self._while("_detail", worker, self._on_comments))
        worker.failed.connect(self._while("_detail", worker, self._on_detail_failed))
        # Never waited for: the one it takes the place of can need seconds to
        # stop, and the window stood still for them.
        self._instead("_detail", worker)

    def _on_votes(self, key: str, count: int) -> None:
        self._detail_dislikes = (key, count)
        if key == self._detail_key:
            self.detailChanged.emit()

    def _on_comments(self, key: str, threads: list, details: dict | None = None) -> None:
        if details and details.get("title") and not self._video_for_detail(key):
            self._keep_met_video(key, details)
        if details:
            self._keep_extra(key, dict(details))
            self._keep_details(key, details)
        self._detail_loading = False
        if key == self._detail_key:
            self._detail_comments = threads
        self.detailChanged.emit()
        if key == self._watch_key() and self._watch_busy == "comments" \
                and self._watch_detail is None:
            # The video's page was waiting on these rather than asking twice.
            self._watch_comments = list(threads)
            self._watch_threads = self._detail_threads
            self._watch_busy = ""
            self.watchSideChanged.emit()

    def _keep_met_video(self, key: str, details: dict) -> None:
        """A video the panel read without knowing it, kept the way a link's
        card keeps one. A broadcast is not stored, having no length to keep,
        so the panel is lent what was read while mpv plays it."""
        video_id = key.split(":", 1)[1]
        self._keep_linked_video(video_id, details)
        if not details.get("live"):
            return
        channel = details.get("channel_id") or ""
        self._mpv_met = {
            "key": key, "platform": "youtube", "ext_id": video_id,
            "channel_key": ids.channel_key(channel) if ids.CHANNEL_ID.match(channel) else "",
            "title": details.get("title") or "", "channel_title": details.get("channel") or "",
            "avatar_url": None,
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "published_at": None, "duration_s": None, "views": None, "likes": None,
            "dislikes": None, "watched": False, "live_status": "is_live", "scheduled_at": None,
        }

    def _keep_details(self, key: str, details: dict) -> None:
        """Write what the panel learned back onto the stored row.

        A card in the suggestions, the history or a playlist is drawn from a
        listing that carries almost nothing, while opening the same video
        fetches its metadata anyway. Keeping it means the card catches up
        instead of staying the poorer view of the same thing, and it costs no
        request of its own.
        """
        if not key.startswith("yt:"):
            return
        touched = self._db.fill_in_details(
            key.split(":", 1)[1],
            views=details.get("views"),
            published_at=details.get("published_at"),
            duration_s=details.get("duration_s"))
        if touched and self._view_kind in (RECOMMENDED, HISTORY, PLAYLIST):
            self.reload()

    def _on_detail_failed(self, source: str, message: str) -> None:
        self._detail_loading = False
        self.detailChanged.emit()
        if source == "comments" and self._watch_busy == "comments" \
                and self._watch_detail is None:
            self._watch_busy = ""
            self.watchSideChanged.emit()
        self._set_status(f"could not load the {source}, {message}")

    def _on_player_stopped(self) -> None:
        """Nothing is playing any more, so there is nothing for the panel to
        mirror. The next video brings it back."""
        self._mpv_key = ""
        self._mpv_met = None
        self._drop_detail()

    def _drop_detail(self) -> None:
        self._detail_key = ""
        self._detail_comments = []
        self._detail_closed = False
        if self._at_it(self._detail):
            self._detail.cancel()
        self.detailChanged.emit()

    @Slot(int)
    def seekVideo(self, seconds: int) -> None:
        """A time pressed in the panel's description, handed to whichever is
        playing the video it belongs to, or the time would not be pressable."""
        if self._video is not None and self._detail_key \
                and self._watch_key() == self._detail_key:
            self._video.seekTo(seconds)
            return
        if not self._mpv_key or self._mpv_key != self._detail_key:
            return
        if not self._player.seek(seconds):
            self._set_status("mpv did not take the time")
