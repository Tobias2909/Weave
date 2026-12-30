"""Boxes of songs, the favourites among them, and queueing one song."""

from __future__ import annotations

import random
import time

from PySide6.QtCore import Property, Slot

from ... import format as fmt, ids
from ...imagecache import plain_source, qml_source
from ...poller import PlaylistMaker, TrackList
from ...sources import flatlist
from ..navigation import MusicList
from ..names import FAVORITES, MUSIC, MUSIC_SEARCH, MUSIC_SHELF
from .signals import Signals

# The box the favourites are, which has no row of its own since everything
# about a favourite is in the history.
FAVORITES_BOX = 0


class SongBoxesArea(Signals):
    """Boxes of songs."""

    def _set_up_songboxes(self) -> None:
        # A box of songs being made into a playlist on the account, the box's
        # name while it is, and the songs it is being made of, which become
        # the new playlist's contents here without reading it back.
        self._playlist_maker: PlaylistMaker | None = None
        self._making_playlist = ""
        self._making_rows: list[dict] = []
        # Which tab the music page shows: the shelves, or one box by its id.
        self._music_tab = -1

    # Songs thrown together by hand. The favourites are the first box and
    # cannot be thrown away; their songs live in the listening history where
    # everything else about a favourite is, so box 0 is answered from there.

    def _get_music_boxes(self) -> list:
        boxes = [{"id": FAVORITES_BOX, "name": FAVORITES,
                  "count": self._db.music_favorite_count(), "fixed": True}]
        boxes.extend({"id": int(row["id"]), "name": row["name"], "count": int(row["count"]),
                      "fixed": False}
                     for row in self._db.music_boxes())
        return boxes

    musicBoxes = Property("QVariantList", _get_music_boxes, notify=Signals.musicBoxesChanged)

    def _get_music_tab(self) -> int:
        return self._music_tab

    # The tab the music page is on: -1 for the shelves, otherwise a box.
    musicTab = Property(int, _get_music_tab, notify=Signals.musicTabChanged)

    def _get_music_tab_songs(self) -> list:
        """The box the music page is on, as tiles."""
        if self._music_tab < 0:
            return []
        return [{"title": row["title"], "subtitle": row["artist"], "thumbnail": row["thumbnail"],
                 "artistId": row["artistId"], "videoId": row["videoId"]}
                for row in self._box_rows(self._music_tab)]

    musicTabSongs = Property("QVariantList", _get_music_tab_songs, notify=Signals.musicTabChanged)

    @Slot(int)
    def showMusicTab(self, box_id: int) -> None:
        """The shelves, or one box. A tab of one page rather than a place,
        the way a channel's tabs are, so walking back does not step through
        them."""
        if box_id >= 0 and not self._box_name(box_id):
            box_id = -1
        if box_id != self._music_tab:
            self._music_tab = box_id
            self.musicTabChanged.emit()

    def _box_name(self, box_id: int) -> str:
        if box_id == FAVORITES_BOX:
            return FAVORITES
        found = self._db.music_box(box_id)
        return found["name"] if found else ""

    def _box_rows(self, box_id: int) -> list:
        """A box as the rows of an opened list, in the box's own order."""
        if box_id == FAVORITES_BOX:
            songs = [{"ext_id": row["ext_id"], "title": row["title"],
                      "artist": row["channel_title"], "artist_id": row["artist_id"],
                      "thumbnail_url": row["thumbnail_url"], "duration_s": row["duration_s"]}
                     for row in self._db.music_favorites()]
        else:
            songs = self._db.music_box_songs(box_id)
        return [{"key": f"yt:{song['ext_id']}", "videoId": song["ext_id"],
                 "title": song["title"], "artist": song["artist"] or "",
                 "artistId": song["artist_id"] or "", "album": "",
                 "thumbnail": qml_source(song["thumbnail_url"]),
                 "duration": fmt.duration_text(song["duration_s"])}
                for song in songs]

    @staticmethod
    def _seconds(text) -> int | None:
        """A duration as a list writes it, 3:25 or 1:02:03, in seconds."""
        try:
            total = 0
            for part in str(text or "").split(":"):
                total = total * 60 + int(part)
            return total or None
        except ValueError:
            return None

    def _song_from(self, where: str, first: int, second: int = -1) -> dict | None:
        """One song as a box keeps it, from wherever it was pressed: a tile on
        a shelf, a row in an opened list, a record on an artist's page, or the
        song playing."""
        try:
            if where == "shelf":
                item = self._get_shelves()[first]["items"][second]
                if not item.get("videoId"):
                    return None
                row = {"key": f"yt:{item['videoId']}", "title": item.get("title"),
                       "artist": item.get("subtitle"), "artistId": item.get("artistId"),
                       "thumbnail": item.get("thumbnail")}
            elif where == "result":
                row = self._results[first]
            elif where == "group":
                found = self._group_song(first, second)
                row = found[1] if found else None
            elif where == "playing":
                row = self._audio.track if self._audio else None
            elif where == "tab":
                row = self._box_rows(self._music_tab)[first] if self._music_tab >= 0 else None
            else:
                return None
        except (IndexError, KeyError, TypeError):
            return None
        key = str((row or {}).get("key") or "")
        if not key.startswith("yt:"):
            return None
        return {"key": key, "ext_id": key.split(":", 1)[1],
                "title": str(row.get("title") or ""),
                "artist": str(row.get("artist") or "") or None,
                "artist_id": str(row.get("artistId") or "") or None,
                "thumbnail_url": plain_source(row.get("thumbnail")) or None,
                "duration_s": self._seconds(row.get("duration"))}

    @Slot(int, result="QVariantList")
    def musicBoxSongs(self, box_id: int) -> list:
        """What is in a box, by title, for the question before it goes."""
        return [{"title": row["title"]} for row in self._box_rows(box_id)]

    @Slot(int, bool)
    def playMusicBox(self, box_id: int, shuffle: bool = False) -> None:
        """A whole box, from its first song or in no order at all."""
        if not self._audio:
            return
        items = self._track_items(self._box_rows(box_id))
        if not items:
            self._set_notice("There is nothing in that box yet", clear_after_s=4)
            return
        if self._audio.press_waits():
            # The box as a whole was asked for, so the whole of it is added.
            self._behind_the_rest(random.sample(items, len(items)) if shuffle else items)
            return
        start = random.randrange(len(items)) if shuffle else 0
        self._audio.play_items(items, start, shuffle_rest=shuffle)

    @Slot(int)
    def playMusicTabSong(self, index: int) -> None:
        """A tile of the box the page is on: the box from there, in its order."""
        if not self._audio or self._music_tab < 0:
            return
        items = self._track_items(self._box_rows(self._music_tab))
        index = max(0, min(index, len(items) - 1))
        if items and not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index)

    def _song_track(self, where: str, first: int, second: int) -> dict | None:
        """A song as the player wants it, from wherever it was pressed."""
        song = self._song_from(where, first, second)
        if song is None:
            return None
        return {"key": song["key"], "title": song["title"], "artist": song["artist"] or "",
                "thumbnail": qml_source(song["thumbnail_url"]), "live": False,
                "artistId": song["artist_id"] or "",
                "duration": fmt.duration_text(song["duration_s"]) or "",
                "url": ids.watch_url("youtube", song["ext_id"])}

    def _only_a_song(self, done: str) -> None:
        self._set_notice(f"Only a song can {done}, not a whole list", clear_after_s=4)

    @Slot(str, int, int, bool)
    def queueSong(self, where: str, first: int, second: int, play_next: bool = False) -> None:
        track = self._song_track(where, first, second)
        if track is None:
            self._only_a_song("be queued")
            return
        self._queue_track(track, play_next)

    @Slot(str, int, int)
    def watchSong(self, where: str, first: int, second: int) -> None:
        """A song as the video it is. From a box's tab, the whole box goes, as
        a playlist in the box's order starting on the one pressed: mpv is
        handed that one alone and the rest are put around it once it reports
        it, the way a turned round playlist is. In the window the box fills
        its queue from the one pressed on, as a playlist pressed in the middle
        does there."""
        song = self._song_from(where, first, second)
        if song is None:
            self._only_a_song("be watched")
            return
        self._queue_on_start = None
        if where == "tab" and self._music_tab >= 0:
            rows = self._box_rows(self._music_tab)
            if self._plays_here(song["key"]):
                if 0 <= first < len(rows):
                    self._play_items(self._songs_as_videos(rows[first:]))
                return
            urls = [ids.watch_url("youtube", row["videoId"]) for row in rows]
            if 0 <= first < len(urls):
                titles = {url: str(row.get("title") or "") for url, row in zip(urls, rows)}
                self._queue_on_start = (song["key"], urls[first + 1:], time.monotonic(),
                                        urls[:first], titles)
        picture = qml_source(song["thumbnail_url"]) if song["thumbnail_url"] else ""
        self._watch_song(song["key"], song["title"], song={**song, "thumbnail": picture})

    @Slot(str, result=int)
    def createMusicBox(self, name: str) -> int:
        made = self._db.create_music_box(name)
        if made is None:
            if (name or "").strip():
                self._set_notice("There is a box of that name already", clear_after_s=4)
            return -1
        self.musicBoxesChanged.emit()
        return made

    @Slot(int, str, result=bool)
    def renameMusicBox(self, box_id: int, name: str) -> bool:
        if box_id == FAVORITES_BOX:
            return False
        if not self._db.rename_music_box(box_id, name):
            if (name or "").strip():
                self._set_notice("There is a box of that name already", clear_after_s=4)
            return False
        self.musicBoxesChanged.emit()
        return True

    @Slot(int)
    def deleteMusicBox(self, box_id: int) -> None:
        if box_id == FAVORITES_BOX or not self._db.delete_music_box(box_id):
            return
        if self._music_tab == box_id:
            self._music_tab = -1
            self.musicTabChanged.emit()
        self.musicBoxesChanged.emit()

    @Slot(int, int)
    def moveMusicBoxTo(self, box_id: int, target_id: int) -> None:
        if self._db.move_music_box_to(box_id, target_id):
            self.musicBoxesChanged.emit()

    @Slot(str, int, int, result="QVariantList")
    def songBoxes(self, where: str, first: int, second: int) -> list:
        """Which boxes hold a song, for the ticks in the menu that files it."""
        return self._boxes_holding(self._song_from(where, first, second))

    @Slot(str, result="QVariantList")
    def cardSongBoxes(self, key: str) -> list:
        """The same ticks for a video card, whose video is taken as a song."""
        return self._boxes_holding(self._card_song(key))

    def _boxes_holding(self, song: dict | None) -> list:
        if song is None:
            return []
        held = self._db.music_boxes_holding(song["ext_id"])
        if self._db.is_music_favorite(song["ext_id"]):
            held.insert(0, FAVORITES_BOX)
        return held

    def _card_song(self, key: str) -> dict | None:
        """A video card as a box keeps a song. The channel it is on stands for
        whoever made it, which is all a card knows about that."""
        row = self._card(key) if key.startswith("yt:") else None
        if not row:
            return self._companion_song(key)
        channel = str(row.get("channelKey") or "")
        maker = channel.split(":", 1)[1] if channel.startswith("yt:") else ""
        return {"key": key, "ext_id": key.split(":", 1)[1],
                "title": str(row.get("title") or ""),
                "artist": str(row.get("channelTitle") or "") or None,
                "artist_id": maker if ids.CHANNEL_ID.match(maker) else None,
                "thumbnail_url": plain_source(row.get("thumbnail")) or None,
                "duration_s": self._seconds(row.get("durationText"))}

    @Slot(str, int, int, int)
    def putSongInBox(self, where: str, first: int, second: int, box_id: int) -> None:
        """Into a box, or out of it again when it is in there already, the way
        the ticks in the menu say."""
        self._put_song_in_box(self._song_from(where, first, second), box_id)

    @Slot(str, int)
    def putCardInMusicBox(self, key: str, box_id: int) -> None:
        """A video card's own way into a box of songs."""
        self._put_song_in_box(self._card_song(key), box_id)

    def _put_song_in_box(self, song: dict | None, box_id: int) -> None:
        if song is None:
            self._only_a_song("go in a box")
            return
        if box_id == FAVORITES_BOX:
            self._mark_favorite(song["key"], song["title"], song["artist"],
                                song["thumbnail_url"], artist_id=song["artist_id"])
            return
        name = self._box_name(box_id)
        if not name:
            return
        if box_id in self._db.music_boxes_holding(song["ext_id"]):
            self._db.remove_from_music_box(box_id, song["ext_id"])
            self._set_notice(f"Taken out of {name}", clear_after_s=4)
        else:
            self._db.put_in_music_box(box_id, song)
            self._set_notice(f"Put in {name}", clear_after_s=4)
        self.musicBoxesChanged.emit()
        if self._music_tab == box_id:
            self.musicTabChanged.emit()

    @Slot(int, int)
    def moveMusicTabSong(self, index: int, before: int) -> None:
        """A tile dragged to another place on the tab of a box, favourites
        included. `before` is the tile it was put down in front of, the
        number of tiles when it went on the end."""
        if self._music_tab < 0:
            return
        order = [row["videoId"] for row in self._box_rows(self._music_tab)]
        if not (0 <= index < len(order)) or not (0 <= before <= len(order)):
            return
        if before in (index, index + 1):
            return
        moved = order.pop(index)
        order.insert(before - 1 if before > index else before, moved)
        if self._music_tab == FAVORITES_BOX:
            self._db.set_favourite_order(order)
        else:
            self._db.set_music_box_order(self._music_tab, order)
        self.musicTabChanged.emit()

    @Slot(int)
    def takeOutOfMusicTab(self, index: int) -> None:
        """A tile out of the box the page is on, favourites included."""
        if self._music_tab >= 0:
            self.putSongInBox("tab", index, -1, self._music_tab)

    # ---- boxes and playlists ---------------------------------------------
    #
    # A box can become a playlist on the account and a playlist can become a
    # box. Either way the one it came from stays as it was. Making a playlist
    # is a write to the account, done only on a press that asked for it.

    def _get_making_playlist(self) -> str:
        return self._making_playlist

    makingPlaylist = Property(str, _get_making_playlist, notify=Signals.musicBoxesChanged)

    @Slot(int, str, str)
    def makePlaylistFromBox(self, box_id: int, title: str, privacy: str) -> None:
        """Make a playlist on the account out of a box, in the box's order."""
        if self._at_it(self._playlist_maker):
            self._set_notice("A playlist is already being made", clear_after_s=4)
            return
        title = (title or "").strip()
        rows = self._box_rows(box_id)
        if not title or not rows:
            self._set_notice("There are no songs to make a playlist of" if title
                             else "A playlist needs a name", clear_after_s=4)
            return
        self._making_rows = [{
            "ext_id": row["videoId"], "title": row["title"], "channel_name": row["artist"] or None,
            "channel_ext_id": row["artistId"] if ids.CHANNEL_ID.match(row["artistId"]) else None,
            "duration_s": self._seconds(row["duration"]),
            "thumbnail_url": plain_source(row["thumbnail"]) or None,
        } for row in rows]
        self._making_playlist = self._box_name(box_id)
        self._playlist_maker = PlaylistMaker(self._cfg, title, privacy,
                                             [row["videoId"] for row in rows], self)
        self._playlist_maker.made.connect(self._on_playlist_made)
        self._playlist_maker.failed.connect(self._on_playlist_make_failed)
        if not self._launch(self._playlist_maker):
            self._making_playlist = ""
            return
        # Cleared by the answer, or by the timer should none come.
        self._set_notice(f"Making the playlist {title}", clear_after_s=120)
        self.musicBoxesChanged.emit()

    def _on_playlist_made(self, ext_id: str, title: str, count: int) -> None:
        self._db.add_made_playlist(ext_id, title, self._making_rows)
        self._making_playlist = ""
        self._making_rows = []
        self._set_notice(f"Made the playlist {title}, {count} "
                         + ("song" if count == 1 else "songs"), clear_after_s=6)
        self._set_status(f"made the playlist {title}")
        self.musicBoxesChanged.emit()
        self.playlistsChanged.emit()

    def _on_playlist_make_failed(self, why: str) -> None:
        self._making_playlist = ""
        self._making_rows = []
        self._set_notice(f"The playlist was not made, {why}", clear_after_s=8)
        self._set_status(f"the playlist was not made, {why}")
        self.musicBoxesChanged.emit()

    @Slot(result="QVariantList")
    def playlistsForBoxes(self) -> list:
        """Your playlists and the kept ones, for picking one to copy into a
        box. Asked when the chooser opens, so it holds still while it is open."""
        out = []
        for origin, linked in (("mine", False), ("channel", True)):
            for row in self._db.playlists(include_hidden=True, origin=origin):
                out.append({"id": row["ext_id"], "title": row["title"],
                            "count": int(row["items"] or 0), "read": bool(row["items_at"]),
                            "linked": linked, "music": bool(row["is_music"])})
        return out

    @Slot(str)
    def boxFromPlaylist(self, playlist_id: str) -> None:
        """Copy a playlist into a new box of the same name. One never read
        is read first, which is a single request."""
        found = self._db.playlist(playlist_id)
        if found is None:
            return
        if found["items_at"]:
            self._copy_playlist_into_box(playlist_id)
            return
        self._boxes_after_read.add(playlist_id)
        if not self._read_playlist(playlist_id):
            self._boxes_after_read.discard(playlist_id)
            return
        self._set_notice(f"Reading {found['title']} first", clear_after_s=120)

    def _copy_playlist_into_box(self, playlist_id: str) -> None:
        found = self._db.playlist(playlist_id)
        if found is None:
            return
        songs = []
        for row in self._db.playlist_items(playlist_id, limit=100000):
            if (row["members_only"] and not row["member_of"]) \
                    or row["title"] in flatlist.UNAVAILABLE_TITLES:
                continue
            channel = str(row["channel_key"] or "")
            maker = channel.split(":", 1)[1] if channel.startswith("yt:") else ""
            songs.append({"ext_id": row["ext_id"], "title": row["title"],
                          "artist": row["channel_title"] or None,
                          "artist_id": maker if ids.CHANNEL_ID.match(maker) else None,
                          "thumbnail_url": row["thumbnail_url"], "duration_s": row["duration_s"]})
        if not songs:
            self._set_notice(f"There is nothing in {found['title']} to copy", clear_after_s=6)
            return
        base = str(found["title"] or "Playlist").strip() or "Playlist"
        made, name, number = None, base, 1
        while made is None and number < 1000:
            made = self._db.create_music_box(name)
            if made is None:
                number += 1
                name = f"{base} {number}"
        if made is None:
            return
        count = self._db.put_many_in_music_box(made, songs)
        self._set_notice(f"Copied into the box {name}, {count} "
                         + ("song" if count == 1 else "songs"), clear_after_s=6)
        self._set_status(f"copied {base} into a box")
        self.musicBoxesChanged.emit()

    @Slot(str, result=int)
    def saveQueueAsBox(self, name: str) -> int:
        """Everything in the queue into a new box, in the order it plays."""
        if self._audio is None:
            return -1
        songs = [entry for entry in self._audio.queue_entries()
                 if str(entry.get("key") or "").startswith("yt:")]
        if not songs:
            self._set_notice("Nothing in the queue to keep", clear_after_s=4)
            return -1
        made = self.createMusicBox(name)
        if made < 0:
            return -1
        self._db.put_many_in_music_box(made, [{
            "ext_id": str(entry["key"]).split(":", 1)[1], "title": entry.get("title"),
            "artist": entry.get("artist") or None,
            "artist_id": entry.get("artistId") or None,
            "thumbnail_url": plain_source(entry.get("thumbnail")) or None,
            "duration_s": entry.get("duration_s") or self._seconds(entry.get("duration")),
        } for entry in songs])
        self._set_notice(f"The queue is kept as {name.strip()}", clear_after_s=4)
        self.musicBoxesChanged.emit()
        return made

    def _play_favorites(self, video_id: str) -> None:
        """Start on the song that was pressed and shuffle the rest behind it.

        The queue is built here rather than left to the player's own shuffle,
        so the one pressed is heard first and the order is decided once. It
        goes straight into the queue and opens nothing, like a station.
        """
        rows = self._db.music_favorites()
        if not rows:
            return
        tracks = [{
            "key": row["key"], "title": row["title"],
            "artist": row["channel_title"] or "",
            "thumbnail": qml_source(row["thumbnail_url"]),
            "artistId": row["artist_id"] or "",
            "duration_s": row["duration_s"],
            "live": False,
            "url": ids.watch_url("youtube", row["ext_id"]),
        } for row in rows]
        rest = [track for track in tracks if track["key"] != f"yt:{video_id}"]
        random.shuffle(rest)
        chosen = [track for track in tracks if track["key"] == f"yt:{video_id}"]
        queue = chosen + rest
        if not self._audio or not queue:
            return
        self._audio.play_items(queue, start=0)
        self._set_status(f"listening to your favorites from {queue[0]['title']}")

    @Slot(int, int)
    def playShelfItem(self, shelf_index: int, item_index: int) -> None:
        # The index comes from what is on screen, which is the arranged list
        # with the saved section in it, not the raw one. Reading the raw list
        # here meant a tile acted on some other section's entry as soon as an
        # order was kept or an address was saved.
        try:
            shelf = self._get_shelves()[shelf_index]
            item = shelf["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return
        video = item.get("videoId")
        playlist = item.get("playlistId")

        if video and self._behind_the_rest([self._song_track("shelf", shelf_index, item_index)]):
            return

        # A kept song is heard among the others that were kept, in no
        # particular order, rather than starting a station of things like it.
        # That is the whole point of having kept them.
        if shelf.get("kind") == "favorites" and video:
            self._play_favorites(video)
            return

        # A song carries both its own id and the id of the station built from
        # it. Pressing it plays that song and then things like it, which is
        # what the music application does, so the station is what to fetch.
        # Into the queue and nowhere else. Pressing a song is asking to hear
        # it, not asking to read what follows, and the player already lists
        # what follows, so nothing is opened and nothing is walked onto.
        if video and playlist:
            self._play_station(video, item.get("title", ""), item)
            return
        # A playlist is opened to look at. Nothing starts until something in it
        # is chosen.
        if playlist:
            self._open_music_list(MusicList("playlist", playlist, item.get("title", "")))
            return
        if video and self._audio:
            self._audio.play_items([{
                "key": f"yt:{video}", "title": item.get("title", ""),
                "artist": item.get("subtitle", ""), "thumbnail": item.get("thumbnail", ""),
                "artistId": item.get("artistId", ""),
                "live": False, "url": ids.watch_url("youtube", video),
            }])

    def _open_music_list(self, target: MusicList) -> None:
        """A track list or a shelf was asked for. Landing on one is a step, so
        the back button returns to the shelves and forward opens it again."""
        if self._view_kind == MUSIC and self._music_list == target:
            # Already the place showing, so not a step. A list whose rows never
            # arrived is asked for again rather than sitting empty. A shelf has
            # no rows to ask for, since it is what the view already holds.
            if target.what != MUSIC_SHELF and target not in self._music_cache:
                self._fetch_music_list(target)
            return
        self._set_view(MUSIC, -1, "", "", target)

    def _show_music_list(self, target: MusicList | None) -> None:
        """Put the music view on one track list, or back on the shelves.

        Reached from _set_view alone, so pressing a tile, searching and
        walking back onto a list all arrive the same way.
        """
        if target is None or target.what == MUSIC_SHELF:
            # The shelves are what the view shows when there are no results,
            # so landing on them is emptying them. One shelf in full is the
            # same, with the shelf itself naming which of them to draw.
            self._results = []
            self._results_label = ""
            self.musicChanged.emit()
            return
        held = self._music_cache.get(target)
        if held is not None:
            self._results, self._results_label = held
            self._searching = False
            self.musicChanged.emit()
            return
        # Not held any more, so it has to be asked for again. What is on
        # screen stays there while that runs, which is what pressing a tile
        # has always looked like.
        self._fetch_music_list(target)

    def _fetch_music_list(self, target: MusicList) -> None:
        """Ask for a list that is not held in memory."""
        if target.what == MUSIC_SEARCH:
            self._start_music_search(target)
            return
        self._start_tracks(TrackList(self._cfg, target.what, target.ident,
                                     target.label, self), target)
