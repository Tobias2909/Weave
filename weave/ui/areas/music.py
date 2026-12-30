"""The music page: its shelves, its searches, and what plays from them."""

from __future__ import annotations

import json
import random
import time

from PySide6.QtCore import Property, Slot

from ... import ids
from ...imagecache import plain_source, qml_source, square_source
from ...poller import (
    ArtistMusic, FavouriteMakers, ListenReporter, MusicHome, MusicSearch, SourceDetails, TrackList,
)
from ..navigation import MusicList
from ..names import (
    FAVORITES, LISTEN, MUSIC, MUSIC_SEARCH, MUSIC_SETTINGS, MUSIC_SHELF, NOWPLAYING, PLAYLIST,
)
from .signals import Signals

# How long the shelves are trusted before being gathered again. They are a
# recommendation, not a fact, and they cost several seconds to fetch.
SHELF_LIFETIME_S = 6 * 3600
MUSIC_SEARCH_LABEL = "Search results"

# Where the switch for telling YouTube Music what was heard is kept. Off by
# default, since it is the one write Weave can make to an account.
REPORT_LISTENS_STATE = "music_report_listens"

# The lookup answered after somebody had already gone somewhere else.
CHANNEL_FOUND_LATE = "Found that channel. Press the name again to go there."


class MusicArea(Signals):
    """The music page."""

    def _set_up_music(self) -> None:
        self._home: MusicHome | None = None
        self._shelves_age = 0
        # Songs heard long enough to count, waiting to be told to the music
        # service, one at a time. Only filled while that is switched on.
        self._listen_reporter: ListenReporter | None = None
        self._heard_waiting: list[str] = []
        # The song a station was started from, already playing while the
        # rest of that station is still being fetched.
        self._station_seed = ""
        # Finding which channel an artist really is, before going there.
        self._artist_open: ArtistMusic | None = None
        # The order the kept songs are shown in, shuffled once so the tiles
        # stay where they are between reads.
        self._favorites_order: list[str] = []
        self._favourite_makers: FavouriteMakers | None = None

    def _get_results(self) -> list:
        return list(self._results)

    def _get_searching(self) -> bool:
        return self._searching

    def _hidden_shelves(self) -> set[str]:
        stored = self._db.get_state("music_shelves_hidden")
        try:
            names = json.loads(stored) if stored else []
        except ValueError:
            return set()
        return {str(name) for name in names} if isinstance(names, list) else set()

    def _get_shelves(self) -> list:
        """What the music page draws. A shelf put out of sight in the music
        settings is left out here and nowhere else, so every index the page
        hands back is an index into this and still finds the tile pressed."""
        hidden = self._hidden_shelves()
        return [shelf for shelf in self._arranged_shelves() if shelf["title"] not in hidden]

    def _arranged_shelves(self) -> list:
        """In the order they were arranged, with anything new on the end."""
        shelves = list(self._shelves)
        favorites = self._favorites_shelf()
        if favorites["items"]:
            shelves.insert(0, favorites)
        saved = self._saved_shelf()
        if saved["items"]:
            shelves.insert(0, saved)

        wanted = self._shelf_order()
        if not wanted:
            return shelves

        # Matched one at a time rather than through a map of title to section.
        # Two sections can arrive with the same name, and a map would keep one
        # of them and lose the other, which reads as a row vanishing.
        remaining = list(shelves)
        ordered = []
        for title in wanted:
            for index, shelf in enumerate(remaining):
                if shelf["title"] == title:
                    ordered.append(remaining.pop(index))
                    break
        ordered.extend(remaining)
        return ordered

    def _favorites_shelf(self) -> dict:
        """The songs kept on purpose, in a shuffled order.

        Shuffled once and remembered, not on every read. The section is read
        again whenever anything about music changes, so shuffling per read
        would make the tiles swap places under the pointer. The whole list is
        handed over and the window shows one row of it, so what is on that
        row is a sample of everything kept rather than the newest few.
        """
        rows = {row["ext_id"]: row for row in self._db.music_favorites()}
        if not rows:
            self._favorites_order = []
            return {"title": FAVORITES, "kind": "favorites", "items": []}
        kept = [ext_id for ext_id in self._favorites_order if ext_id in rows]
        fresh = [ext_id for ext_id in rows if ext_id not in set(kept)]
        if fresh:
            # Newly kept songs join the order rather than resettling all of
            # it, so keeping one does not rearrange what is on screen.
            random.shuffle(fresh)
            kept = fresh + kept
        self._favorites_order = kept
        return {"title": FAVORITES, "kind": "favorites", "items": [{
            "title": rows[ext_id]["title"],
            "subtitle": rows[ext_id]["channel_title"] or "",
            "videoId": ext_id,
            "playlistId": "",
            "artistId": rows[ext_id]["artist_id"] or "",
            "thumbnail": qml_source(rows[ext_id]["thumbnail_url"]),
        } for ext_id in kept]}

    def _saved_shelf(self) -> dict:
        """Saved addresses are a section like any other, so they can be moved
        around with the rest rather than being pinned to the top for ever."""
        return {"title": "Saved", "kind": "saved", "items": [{
            "title": row["label"], "subtitle": "live" if row["live"] else "",
            "videoId": "", "playlistId": "", "sourceId": row["id"],
            "thumbnail": qml_source(row["thumbnail"]),
        } for row in self._db.sources()]}

    def _shelf_order(self) -> list:
        stored = self._db.get_state("music_shelf_order")
        if not stored:
            return []
        try:
            order = json.loads(stored)
        except ValueError:
            return []
        return [str(title) for title in order] if isinstance(order, list) else []

    def _get_shelf_page(self) -> dict:
        """The shelf being shown in full, or an empty one when none is.

        Found by name rather than kept as a copy, so a shelf that was refreshed
        while it was open shows what arrived rather than what was pressed. Its
        place in the arranged list travels with it, since that is what a tile
        inside it is played by.
        """
        open_on = self._music_list
        if self._view_kind != MUSIC or open_on is None or open_on.what != MUSIC_SHELF:
            return {}
        for index, shelf in enumerate(self._get_shelves()):
            if shelf["title"] == open_on.ident:
                return {"title": shelf["title"], "kind": shelf.get("kind", ""),
                        "index": index, "items": shelf["items"]}
        return {}

    def _get_results_label(self) -> str:
        return self._results_label

    musicShelves = Property("QVariantList", _get_shelves, notify=Signals.musicChanged)
    musicShelfPage = Property("QVariantMap", _get_shelf_page, notify=Signals.musicChanged)
    musicLabel = Property(str, _get_results_label, notify=Signals.musicChanged)
    musicResults = Property("QVariantList", _get_results, notify=Signals.musicChanged)
    musicSearching = Property(bool, _get_searching, notify=Signals.musicChanged)

    @Slot()
    def showMusicSettings(self) -> None:
        self._set_view(MUSIC_SETTINGS, -1)

    # ---- telling the music service what was heard -------------------------

    def _get_report_listens(self) -> bool:
        """Whether a song heard for long enough is told to YouTube Music.

        The one write Weave can make to an account, so it is off until it is
        switched on, and a copy that has never been told otherwise writes
        nothing at all.
        """
        return self._db.get_state(REPORT_LISTENS_STATE, "0") == "1"

    reportListens = Property(bool, _get_report_listens, notify=Signals.reportListensChanged)

    @Slot(bool)
    def setReportListens(self, wanted: bool) -> None:
        self._db.set_state(REPORT_LISTENS_STATE, "1" if wanted else "0")
        if not wanted:
            self._heard_waiting = []
        self.reportListensChanged.emit()
        self._set_status("YouTube Music is told what you listen to" if wanted
                         else "YouTube Music is told nothing")

    def _on_song_heard(self, entry: dict) -> None:
        """A song reached the point where it counts as listened to."""
        if not self._get_report_listens():
            return
        key = str(entry.get("key") or "")
        if not key.startswith("yt:"):
            return
        self._heard_waiting.append(key.split(":", 1)[1])
        self._report_next_listen()

    def _report_next_listen(self) -> None:
        if self._at_it(self._listen_reporter):
            return
        if not self._heard_waiting:
            return
        ext_id = self._heard_waiting.pop(0)
        self._listen_reporter = ListenReporter(self._cfg, ext_id, self)
        self._listen_reporter.reported.connect(self._on_listen_reported)
        self._listen_reporter.failed.connect(self._on_listen_report_failed)
        self._listen_reporter.finished.connect(self._report_next_listen)
        self._launch(self._listen_reporter)

    def _on_listen_reported(self, _ext_id: str) -> None:
        self._set_status("told YouTube Music what you listened to")

    def _on_listen_report_failed(self, _ext_id: str, why: str) -> None:
        """Said once, in the status line. A missed note is harmless, since the
        song is still in the history here, and asking again would repeat a
        write rather than a read."""
        self._set_status(f"could not tell YouTube Music what you listened to, {why}")

    def attach_audio(self, audio) -> None:
        """Given after construction, since the player needs the config the
        bridge already holds."""
        self._audio = audio
        # This signal has to reach something. Unconnected, a track that will
        # not play emits into nowhere and the window says the same thing for
        # a dead cookie, a missing solver and a broken sound card, which is
        # nothing at all.
        audio.failed.connect(self._on_audio_failed)
        audio.gone.connect(self._on_song_gone)
        audio.heard.connect(self._on_song_heard)
        # The music gives way when the video has really started to play, not
        # when mpv is handed it. Resolving takes seconds, a broadcast longer,
        # and stopping at the hand over left the room silent for all of them.
        # A stream that never starts never stops the music either.
        self._player.moving.connect(lambda *_a: self._audio.pause_for_video())
        # And comes back when the video is over. For mpv that is its window
        # going away; for the window's own player, its stopping.
        self._player.stopped.connect(audio.resume_after_video)
        # Whether the heart is lit depends on the song playing as much as on
        # which songs are kept, so a new song has to say so too. Without this
        # the heart kept whatever it read for the song before.
        audio.trackChanged.connect(self.favoritesChanged.emit)
        # Stopping the music takes the bar away, and the page is about what the
        # bar is playing, so it cannot outlive it. Without this the page sat
        # there describing a track that had stopped, with no way back to it.
        audio.trackChanged.connect(self._close_now_playing_if_silent)
        audio.trackChanged.connect(self._forget_now)
        # A tile on the Recommended tab says whether it is in the queue.
        audio.queueChanged.connect(self._on_music_queue_changed)
        # The line being sung follows the song, a seek included.
        audio.progressChanged.connect(self._follow_words)
        # The facts arrive a few seconds after the press, with the address, so
        # the page has to be told that what it drew under the picture has
        # grown. Its own signal and not trackChanged, which would read as a
        # different song and ask for the words and the comments all over again.
        audio.factsChanged.connect(self.nowChanged.emit)

    def _close_now_playing_if_silent(self) -> None:
        if self._view_kind != NOWPLAYING:
            return
        if self._audio is not None and self._audio.hasQueue:
            return
        self.closeNowPlaying()

    def _on_song_gone(self, key: str) -> None:
        """A song that is no longer on YouTube, found by pressing it or,
        far more often, by looking ahead at what the queue will play next.

        A playlist read from YouTube already arrives without its private and
        deleted entries: the listing says which of its rows nobody can resolve,
        those are dropped, and the foot of the page says how many. What that
        cannot catch is a video that went private or was deleted since the list
        was read, and until now such a row sat there looking playable and gave
        a failure every time it was pressed. This is the same act, done at the
        moment it is discovered, so the two agree.

        It leaves the queue in the player, it leaves every playlist that held
        it, and it is marked gone in the videos table as well, which is where
        the feed and the boxes read from. Marked rather than deleted there,
        because a video can sit in a box somebody built by hand and can carry a
        watched mark, and both of those are worth more than the row.
        """
        ext_id = key.split(":", 1)[1] if ":" in key else ""
        if not ext_id:
            return
        lists = self._db.forget_playlist_item(ext_id)
        self._db.mark_unavailable(ext_id)
        # Which song is being talked about. A press is about the song in front
        # of you and "that one" is clear. The look-ahead is about a song that
        # has not been reached, while the one playing carries on happily,
        # and "that one" there points at the wrong song. Worked out here rather
        # than passed in, because the player has not taken it out of the queue
        # yet when it says so, so this is exact for both ways in.
        playing = (self._audio is not None
                   and (self._audio.track or {}).get("key") == key)
        which = "That one" if playing else "The next one"
        self._set_notice(f"{which} is private or has been deleted. "
                         "It is out of the list now.", clear_after_s=8)
        self._set_status(f"{key} is gone from YouTube, and out of "
                         f"{lists} {'list' if lists == 1 else 'lists'}")
        self.playlistSkippedChanged.emit()
        self.playlistsChanged.emit()
        self.reload()

    def _on_audio_failed(self, message: str) -> None:
        """A track that would not play. It goes to the banner and not only to
        the status line, because the line is gone in a few seconds and the
        thing it says is usually a package that has to be installed."""
        if message not in self._problems:
            self._problems.append(message)
            self.problemsChanged.emit()
        self._set_status(message)

    @Slot()
    def showMusic(self) -> None:
        # Nothing else. Whatever a view needs on entry belongs to entering it,
        # not to one of the ways in, or the ways drift apart.
        self._set_view(MUSIC, -1)

    def _remembered_shelves(self) -> list:
        """What was on the shelves last time, so the view has something the
        moment it opens instead of a blank page for several seconds."""
        stored = self._db.get_state("music_shelves")
        if not stored:
            return []
        try:
            shelves = json.loads(stored)
        except ValueError:
            return []
        if not isinstance(shelves, list):
            return []
        # Kept before songs carried the address of whoever made them. Shown as
        # they are, every name on them would be dead until the next refresh, so
        # such a set is treated as nothing and fetched again.
        #
        # Only a SONG is asked, which is an item with a video behind it. A
        # shelf of playlists never had an artist to name, and neither has the
        # one built from the ordinary suggestions, so asking those meant every
        # set Weave wrote was thrown away on the next launch and the page
        # opened blank for as long as a fetch takes. Measured on a real
        # database: 23 shelves, 79 KB, and two of them with no such key, which
        # is every set there will ever be.
        for shelf in shelves:
            for item in (shelf.get("items") or []) if isinstance(shelf, dict) else []:
                if (isinstance(item, dict) and item.get("videoId")
                        and "artistId" not in item):
                    return []
        return shelves

    @Slot()
    def loadHome(self, force: bool = False) -> None:
        """What YouTube Music opens on, which is what fills this view before
        anything has been searched for.

        What was there last time is shown at once, and a fresh copy is fetched
        behind it, since the whole set takes several seconds to gather and
        barely changes between one evening and the next.
        """
        if not self._shelves:
            remembered = self._remembered_shelves()
            if remembered:
                self._shelves = remembered
                self.musicChanged.emit()
                self._shelves_age = self._db.get_int("music_shelves_at", 0)
        # Asked of the ones in hand as well. Asked only of the ones just read
        # back, every visit to the page after the first gathered them anew.
        if (not force and self._shelves
                and time.time() - self._shelves_age < SHELF_LIFETIME_S):
            return
        if self._at_it(self._home):
            return
        self._home = MusicHome(self._db, self._cfg, self)
        self._home.shelves.connect(self._on_shelves)
        self._home.failed.connect(
            lambda message: self._music_trouble(f"could not load the shelves, {message}"))
        self._launch(self._home)

    @Slot()
    def resetShelfOrder(self) -> None:
        self._db.set_state("music_shelf_order", "")
        self.musicChanged.emit()

    @Slot(str, str)
    def moveShelfTo(self, title: str, target: str) -> None:
        """Put a shelf where another one is, by the one it was dropped on.
        Hidden ones keep their place in the order, so showing one again puts
        it back where it was."""
        titles = [shelf["title"] for shelf in self._arranged_shelves()]
        if title not in titles or target not in titles or title == target:
            return
        titles.insert(titles.index(target), titles.pop(titles.index(title)))
        self._db.set_state("music_shelf_order", json.dumps(titles))
        self.musicChanged.emit()

    @Slot(str, bool)
    def setShelfHidden(self, title: str, hidden: bool) -> None:
        names = self._hidden_shelves()
        if hidden:
            names.add(title)
        else:
            names.discard(title)
        self._db.set_state("music_shelves_hidden", json.dumps(sorted(names)))
        self.musicChanged.emit()

    def _get_shelf_settings(self) -> list:
        """Every shelf, hidden ones too, in their order, for the music settings."""
        hidden = self._hidden_shelves()
        return [{"title": shelf["title"], "kind": shelf.get("kind", ""),
                 "count": len(shelf.get("items") or []), "hidden": shelf["title"] in hidden}
                for shelf in self._arranged_shelves()]

    shelfSettings = Property("QVariantList", _get_shelf_settings, notify=Signals.musicChanged)

    @Slot()
    def clearResults(self) -> None:
        """Back to the shelves, which the music view shows when there are no
        results. A place of its own, so the list left behind is still there to
        walk back to."""
        self._set_view(MUSIC, -1, "", "", None)

    @Slot()
    def playLiked(self) -> None:
        """Liked videos come from YouTube rather than YouTube Music. The two
        lists are separate and this is the one with anything in it."""
        self._open_music_list(MusicList(TrackList.LIKED, "", "Liked"))

    @Slot(int)
    def openShelf(self, shelf_index: int) -> None:
        """A whole shelf, rather than the one row of it the view has room for.

        Kept by name, so walking back onto it after the shelves were gathered
        again lands on the same section and not on whatever took its place.
        """
        try:
            shelf = self._get_shelves()[shelf_index]
        except (IndexError, KeyError, TypeError):
            return
        self._open_music_list(MusicList(MUSIC_SHELF, shelf["title"], shelf["title"]))

    @Slot(str, result=bool)
    def isFavorite(self, key: str) -> bool:
        """Whether a song is one of the kept ones."""
        return key.startswith("yt:") and self._db.is_music_favorite(key.split(":", 1)[1])

    def _get_playing_favorite(self) -> bool:
        track = self._audio.track if self._audio else {}
        key = str((track or {}).get("key") or "")
        return self.isFavorite(key)

    playingIsFavorite = Property(bool, _get_playing_favorite, notify=Signals.favoritesChanged)

    def _mark_favorite(self, key: str, title: str, artist: str | None,
                       thumbnail: str | None, keep: bool | None = None,
                       artist_id: str | None = None) -> None:
        """Keep a song or stop keeping it, and say which just happened."""
        if not key.startswith("yt:"):
            return
        ext_id = key.split(":", 1)[1]
        wanted = (not self._db.is_music_favorite(ext_id)) if keep is None else keep
        # Stored plain. What comes from the window has been wrapped for the
        # cache already, and wrapping it again would leave nothing at all.
        self._db.set_music_favorite(ext_id, wanted, title or "", artist,
                                    plain_source(thumbnail), artist_id=artist_id)
        if wanted and not artist_id:
            # Nothing said who made it, so it is looked for the way the old
            # ones are, rather than left with a name that leads nowhere.
            self._name_favourite_makers()
        self._set_notice("Added to favorites" if wanted else "Removed from favorites",
                         clear_after_s=4)
        self._set_status("added to favorites" if wanted else "removed from favorites")
        self.favoritesChanged.emit()
        self.musicBoxesChanged.emit()
        self.musicTabChanged.emit()
        self.musicChanged.emit()
        # Giving back the last one empties the section, and the whole page of
        # it with that. The window falls back to the sections on its own, so
        # the record of where it is follows rather than pointing at a page
        # that no longer exists.
        open_on = self._music_list
        if (not wanted and open_on is not None and open_on.what == MUSIC_SHELF
                and open_on.ident == FAVORITES
                and not self._db.music_favorite_count()):
            self._set_view(MUSIC, -1, "", "", None)

    @Slot()
    def toggleFavorite(self) -> None:
        """The heart beside what is playing."""
        track = (self._audio.track if self._audio else {}) or {}
        key = str(track.get("key") or "")
        self._mark_favorite(key, str(track.get("title") or ""),
                            track.get("artist"), track.get("thumbnail"),
                            artist_id=str(track.get("artistId") or "") or None)

    def _queue_track(self, track: dict | None, play_next: bool) -> None:
        """Put one song in the queue, and say so."""
        if not self._audio or not track:
            return
        if not self._audio.add_item(track, play_next=play_next):
            return
        self._set_notice("Playing it next" if play_next else "Added to the queue",
                         clear_after_s=4)
        self._set_status(f"queued {track.get('title', '')}")

    def _behind_the_rest(self, tracks: list) -> bool:
        """Songs pressed while the bar says to add them: on the end of the
        queue, with what plays left alone. Answers whether that is what was
        done, and where it was not the press goes on to play them.

        Only what was pressed, without the station or the rest of the list a
        press otherwise brings along, since those are there to have something
        to follow and here something does already.
        """
        if not self._audio or not self._audio.press_waits():
            return False
        tracks = [track for track in tracks if track]
        if len(tracks) == 1:
            self._queue_track(tracks[0], False)
        elif self._audio.extend(tracks):
            self._set_notice(f"Added {len(tracks)} songs to the queue", clear_after_s=4)
        return True

    def _watch_song(self, key: str, title: str, live: bool = False,
                    song: dict | None = None) -> None:
        """Play a song as a video, the way pressing a card does, wherever
        videos play. The music gives way to it once the video is really
        playing."""
        if not key.startswith("yt:"):
            return
        if song is not None and self._plays_here(key):
            # What the song carries is better than what is stored about a
            # video that was never in a feed, which is usually nothing.
            self._play_items(self._songs_as_videos([song]))
            return
        address = ids.watch_url("youtube", key.split(":", 1)[1])
        self._hand_over(key, address, title, None, live)

    def _songs_as_videos(self, songs: list[dict]) -> list[dict]:
        """Songs as the window's queue takes videos: the artist named where a
        video names its channel."""
        out = []
        for song in songs:
            ext_id = str(song.get("key") or "").removeprefix("yt:")
            if not ext_id:
                continue
            # Built outside the entry, as the playlist's are: a video in the
            # window's queue names a channel rather than an artist.
            address = ids.watch_url("youtube", ext_id)
            out.append({
                "key": f"yt:{ext_id}", "title": str(song.get("title") or ""),
                "channel": str(song.get("artist") or ""), "channelId": "", "channelKey": "",
                "thumbnail": song.get("thumbnail") or "", "url": address,
                "live": bool(song.get("live")), "login": "",
                "duration_s": song.get("duration_s") or self._seconds(song.get("duration")),
                "videoId": ext_id,
            })
        return out

    def _name_favourite_makers(self) -> None:
        """Find who made the favourites that do not say. No request for those
        what is stored already names, one music call each for the rest."""
        if self._at_it(self._favourite_makers):
            return
        self._favourite_makers = FavouriteMakers(self._db, self._cfg, self)
        self._favourite_makers.ready.connect(self._on_favourite_makers)
        self._launch(self._favourite_makers)

    def _on_favourite_makers(self, named: int) -> None:
        if named:
            self.favoritesChanged.emit()
            self.musicChanged.emit()

    @Slot(str)
    def openArtistChannel(self, artist_id: str) -> None:
        """Open whoever made this, on their channel's videos.

        The id on a song is the artist as the music service files them, and that
        is frequently a generated channel carrying the songs and nothing else,
        with no videos, no pictures and no streams. Standing there is worse than
        standing on the channel itself, so the real one is found first.

        A name is a channel name, so it opens the channel the way any other
        channel name in the window does, on its videos. Its music is one tab
        away and reads itself when that tab is opened.

        Free where it is already known, and otherwise one call to the artist
        page, which is what says which channel to stand on.
        """
        if not artist_id or not ids.CHANNEL_ID.match(artist_id):
            return
        known = self._db.channel_for_artist(artist_id)
        if known:
            self.openChannel(known)
            return
        # The id may be the channel itself, which is what a favourite made
        # from a card carries: the channel its video is on. One Weave already
        # knows is opened straight away.
        channel = self._db.channel(ids.channel_key(artist_id))
        if channel:
            self.openChannel(channel["key"])
            return
        if self._asking("_artist_open", artist_id):
            return
        self._set_status("Looking for the channel")
        worker = ArtistMusic(self._cfg, "", artist_id, [], artist_id,
                             parent=self, identify_only=True)
        worker.identified.connect(
            self._while("_artist_open", worker, self._on_artist_identified))
        worker.failed.connect(self._while(
            "_artist_open", worker,
            lambda message: self._on_artist_open_failed(message, artist_id)))
        self._start_channel_looking()
        if not self._instead("_artist_open", worker, artist_id):
            self._stop_channel_looking()

    def _on_artist_identified(self, artist_id: str, channel_id: str, name: str) -> None:
        """The artist page answered, so there is somewhere to go.

        Only if the window is still where the name was pressed. Somebody who
        moved on in the meantime is left where they went, and the answer is
        kept, so pressing the name again goes there at once.
        """
        self._stop_channel_looking()
        target = channel_id if ids.CHANNEL_ID.match(channel_id) else artist_id
        if not ids.CHANNEL_ID.match(target):
            return
        key = ids.channel_key(target)
        if self._here() != self._looking_from:
            if not self._db.channel(key):
                self._db.remember_channel(key, "youtube", target)
            self._db.set_channel_music(key, artist_id, name)
            self._set_notice(CHANNEL_FOUND_LATE, clear_after_s=5)
            return
        self.openChannel(key)
        row = self._db.channel(key) or {}
        # Kept, so the music tab knows who this is without asking again, and
        # so the next press on the same name costs nothing.
        self._db.set_channel_music(key, artist_id, name or str(row.get("title") or ""))
        self._set_status("")

    def _on_artist_open_failed(self, message: str, asked: str = "") -> None:
        """The music service had no artist page for it. An ordinary channel
        is not an artist to the music service, and it is still a channel, so
        the name goes to that channel's own page rather than nowhere."""
        self._stop_channel_looking()
        self._set_status(message)
        if asked and ids.CHANNEL_ID.match(asked) and self._here() == self._looking_from:
            self.openChannel(ids.channel_key(asked))

    def _group_song(self, group_index: int, index: int) -> tuple[dict, dict] | None:
        """One song of one record, and the record it is on."""
        try:
            group = self._channel_music_groups[group_index]
            return group, group["songs"][index]
        except (IndexError, KeyError, TypeError):
            return None

    @Slot(int, int)
    def playChannelGroupSong(self, group_index: int, index: int) -> None:
        """A song off a record, and the rest of that record behind it.

        The record decides the order rather than the press: an album is heard
        the way it was put together, and a shelf of singles is a bag, so it is
        heard in no order at all. That rule travels with the group rather than
        living here, so the window and the player cannot disagree about it.
        """
        found = self._group_song(group_index, index)
        if not self._audio or found is None:
            return
        group, _song = found
        items = self._track_items(group["songs"])
        if not items:
            return
        index = max(0, min(index, len(items) - 1))
        if not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index, shuffle_rest=bool(group.get("shuffled")))

    def _start_tracks(self, worker: TrackList, target: MusicList) -> None:
        if self._asking("_tracks", target):
            return
        self._searching = True
        self.musicChanged.emit()
        # The list the rows belong to travels with the worker, since the view
        # can have moved on by the time they arrive.
        worker.tracks.connect(self._while(
            "_tracks", worker, lambda rows, label: self._on_tracks(rows, label, target)))
        worker.failed.connect(self._while("_tracks", worker, self._on_search_failed))
        self._instead("_tracks", worker, target)

    def _play_station(self, video_id: str, label: str,
                      pressed: dict | None = None) -> None:
        """The station built from one song, into the player and nowhere else.

        The rows are handed to the queue as they arrive and are not kept, since
        what is not showing does not have to be walked back to. The view stays
        exactly where the press found it.

        The song pressed starts immediately, before the station is asked for.
        Measured, that call takes two to three seconds, and waiting for it meant
        two to three seconds of a press having done nothing visible at all: no
        bar, no song, no sign it had been heard. The rest of the station joins
        the queue behind it when it lands.
        """
        if self._asking("_station", video_id):
            return
        if pressed and self._audio:
            self._station_seed = f"yt:{video_id}"
            self._audio.play_items([{
                "key": self._station_seed,
                "title": pressed.get("title", ""),
                "artist": pressed.get("subtitle", ""),
                "thumbnail": pressed.get("thumbnail", ""),
                "artistId": pressed.get("artistId", ""),
                "live": False, "url": ids.watch_url("youtube", video_id),
            }])
        self._searching = True
        self.musicChanged.emit()
        self._set_status(f"starting {label}" if label else "starting a station")
        worker = TrackList(self._cfg, TrackList.RADIO, video_id, label, self)
        worker.tracks.connect(self._while(
            "_station", worker, lambda rows, _label: self._on_station(rows)))
        worker.failed.connect(self._while("_station", worker, self._on_search_failed))
        self._instead("_station", worker, video_id)

    def _on_station(self, rows: list) -> None:
        self._searching = False
        self.musicChanged.emit()
        if not rows or not self._audio:
            return
        items = self._track_items(rows)
        # The song that was pressed is already playing, and the station opens
        # with that same song, so the rest goes behind it rather than the whole
        # list replacing a queue that is under way. Replacing it would restart
        # the song a second or two after it began.
        seed = getattr(self, "_station_seed", "")
        if seed and (self._audio.track or {}).get("key") == seed:
            self._station_seed = ""
            rest = [item for item in items if item["key"] != seed]
            if rest:
                self._audio.extend(rest)
            return
        self._station_seed = ""
        self._audio.play_items(items)

    def _start_music_search(self, target: MusicList) -> None:
        if self._asking("_search", target):
            return
        self._searching = True
        self.musicChanged.emit()
        worker = MusicSearch(self._cfg, target.ident, self)
        worker.results.connect(self._while(
            "_search", worker, lambda rows: self._on_results(rows, target)))
        worker.failed.connect(self._while("_search", worker, self._on_search_failed))
        self._instead("_search", worker, target)

    def _on_shelves(self, shelves: list) -> None:
        self._shelves = shelves
        self._shelves_age = int(time.time())
        self._db.set_state("music_shelves", json.dumps(shelves))
        self._db.set_state("music_shelves_at", str(self._shelves_age))
        self.musicChanged.emit()

    @Slot()
    def refreshMusic(self) -> None:
        self.loadHome(force=True)

    def _on_tracks(self, rows: list, label: str, target: MusicList | None = None) -> None:
        """Rows for one list. The heading they arrive with is the one kept,
        since a playlist with removed videos says how many are still
        playable."""
        if target is None:
            target = self._music_list
        if target is not None:
            self._music_cache.put(target, rows, label)
        self._searching = False
        if target is not None and target != self._music_list:
            # Walked away while this was in flight, so it is held for the walk
            # back rather than dropped onto a view that asked for something
            # else.
            self.musicChanged.emit()
            return
        self._results = rows
        self._results_label = label
        self.musicChanged.emit()

    @Slot(str)
    def musicSearch(self, query: str) -> None:
        """Results that replace what the view was showing, so a search is a
        place like a list is. Asked for by pressing search rather than by
        typing, so this is once per search and never once per letter."""
        query = (query or "").strip()
        if not query:
            return
        self._open_music_list(MusicList(MUSIC_SEARCH, query, MUSIC_SEARCH_LABEL))

    @Slot(int)
    def playResult(self, index: int) -> None:
        """Plays from here to the end of the results, which is what a list of
        songs is for."""
        if not self._audio or not self._results:
            return
        items = self._track_items(self._results)
        index = max(0, min(index, len(items) - 1))
        if not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index)

    @staticmethod
    def _track_items(rows: list) -> list:
        """Track rows as the player wants them. One place, so the picture a
        row arrived with reaches the queue whichever list it came from."""
        return [{"key": row["key"], "title": row["title"], "artist": row["artist"],
                 "thumbnail": row["thumbnail"], "live": False,
                 # Carried so the name beside what is playing can be pressed.
                 # Absent from the lists that never had one, which is why it is
                 # read rather than indexed.
                 "artistId": row.get("artistId", ""),
                 # As the list wrote it, for the queue to show.
                 "duration": str(row.get("duration") or ""),
                 "url": ids.watch_url("youtube", row["videoId"])}
                for row in rows]

    @Slot(int)
    def playSource(self, source_id: int) -> None:
        if not self._audio:
            return
        found = next((s for s in self._db.sources() if s["id"] == source_id), None)
        if not found:
            return
        track = {
            "key": f"source:{found['id']}", "title": found["label"], "artist": "",
            "thumbnail": "", "live": bool(found["live"]), "url": found["url"],
        }
        if not self._behind_the_rest([track]):
            self._audio.play_items([track])

    @Slot(str)
    def playAudio(self, video_key: str) -> None:
        """The headphone button on a video card.

        The same rule as a press on a song: on the end of the queue while the
        music bar says to add, and played at once otherwise. Played in a
        playlist, the whole list is queued, starting on the video that was
        clicked, so listening to a playlist behaves like a playlist. Anywhere
        else it is the one video, since queueing a feed of several hundred is
        not what a headphone on one card means.
        """
        row = self._model.row_for_key(video_key) or {}
        if not self._audio or not row:
            return
        if row.get("isLocked") and video_key != self._members_cleared:
            # The headphone reaches the same address the card does, so it is
            # asked about in the same way.
            self._ask_about_the_membership(video_key, LISTEN)
            return
        if self._behind_the_rest([self._as_track(row)]):
            return
        if self._view_kind == PLAYLIST:
            # A members video in the list is left out rather than reached and
            # failed on, which would stop the listening at the song before it.
            rows = [self._model.row_at(index) for index in range(self._model.rowCount())]
            queue = [self._as_track(one) for one in rows
                     if one and not one.get("isLocked")]
            queue = [track for track in queue if track]
            start = next((i for i, track in enumerate(queue)
                          if track["key"] == video_key), 0)
            if queue:
                self._audio.play_items(queue, start=start)
                self._set_status(f"listening to this playlist from {row['title']}")
                return
        self._audio.play_items([self._as_track(row)])
        self._set_status(f"listening to {row['title']}")

    @staticmethod
    def _as_track(row) -> dict | None:
        """A card, as the music player wants it.

        The picture is asked for again in a shape that suits a square box.
        Every picture the music draws is square, from the tile on a shelf to
        the cover on the Now playing page, while this row came from a playlist
        of ordinary videos, where the picture is the widescreen frame inside a
        four by three plate. Cropped square that plate keeps its black bands,
        which is what made a song of this kind read as a postcard beside the
        square covers YouTube Music hands over.
        """
        if not row:
            return None
        return {
            "key": row["key"], "title": row["title"], "artist": row["channelTitle"],
            "thumbnail": square_source(row["thumbnail"]), "live": bool(row["isLive"]),
            "url": row["url"],
        }

    @Slot(str, str, bool)
    def addSource(self, label: str, url: str, live: bool) -> None:
        if not url.strip():
            return
        self._db.add_source(label, url.strip(), live)
        self.musicChanged.emit()
        # A name and a picture, so the row is worth looking at.
        worker = SourceDetails(self._db, self._cfg, url.strip(), self)
        worker.done.connect(self.musicChanged)
        self._source_details.append(worker)
        self._launch(worker)

    @Slot(int)
    def removeSource(self, source_id: int) -> None:
        self._db.remove_source(source_id)
        self.musicChanged.emit()

    def _on_results(self, rows: list, target: MusicList | None = None) -> None:
        # A search comes back as a list of tracks like any other, so it is
        # held and shown by the one path rather than a second copy of it.
        self._on_tracks(rows, target.label if target else MUSIC_SEARCH_LABEL, target)

    def _on_search_failed(self, message: str) -> None:
        self._searching = False
        self.musicChanged.emit()
        self._music_trouble(f"could not search, {message}")

    def _music_trouble(self, message: str) -> None:
        """Say it, and keep saying it when it is something to install.

        The status line is gone in a few seconds, which is right for a
        search that found nothing and wrong for a machine that is missing a
        package. A press can arrive by several routes and any of them can
        carry that, so they all come through here.
        """
        self._set_status(message)
        if any(mark in message for mark in ("yt-dlp-ejs", "JavaScript runtime")):
            if message not in self._problems:
                self._problems.append(message)
                self.problemsChanged.emit()
