"""The playlists of the account, and the page one of them is shown on."""

from __future__ import annotations

import time

from PySide6.QtCore import Property, Slot

from ... import format as fmt
from ...poller import PlaylistItemsFetcher, PlaylistsFetcher
from ..names import ALL, PLAYLIST
from .signals import Signals

PLAYLIST_TRUST_S = 6 * 3600


class PlaylistsArea(Signals):
    """The playlists of the account."""

    def _set_up_playlists(self) -> None:
        self._playlists: PlaylistsFetcher | None = None
        self._playlist_items: dict[str, PlaylistItemsFetcher] = {}

    def _get_playlists(self) -> list:
        return self._db.playlists()

    def _get_kept_playlists(self) -> list:
        """The ones kept off a channel page, which are somebody else's and are
        listed apart from your own for that reason."""
        return self._db.playlists(origin="channel")

    def _get_playlist_view(self) -> dict:
        """What the bar above a playlist has to say, when one is showing that
        came off a channel page.

        Empty for your own playlists, which were not opened from anywhere and
        need no way back."""
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return {}
        found = self._db.playlist_source(self._view_playlist)
        if not found:
            return {}
        return {
            "ext_id": found["ext_id"],
            "title": found["title"],
            "kept": found["origin"] == "channel",
            "reversed": self._db.playlist_reversed(found["ext_id"]),
            "channel_key": found["channel_key"],
            "channel_title": found["channel_title"],
        }

    def _get_all_playlists(self) -> list:
        """Every playlist including the hidden ones, for the chooser. Hiding
        is not forgetting, so the chooser has to show what is hidden too."""
        return self._db.playlists(include_hidden=True)

    def _get_playlist_skipped_text(self) -> str:
        """A private or a deleted entry is left off the grid rather than shown
        as a broken card, since there is nothing behind either one to play.
        Said once here instead, for the foot of the list, pre-formatted since
        the QML side never builds sentences of its own."""
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return ""
        count = int((self._db.playlist(self._view_playlist) or {}).get("skipped") or 0)
        if count <= 0:
            return ""
        if count == 1:
            return "1 video in this playlist is private or has been deleted, and is left out."
        return (f"{count} videos in this playlist are private or have been deleted, "
                "and are left out.")

    playlistSkippedText = Property(str, _get_playlist_skipped_text,
                                   notify=Signals.playlistSkippedChanged)

    def _playlist_read_line(self) -> str:
        """When the open playlist was last read, and when opening it reads it
        again by itself, for the bar while it is not being read.

        Opening one reads it again only once what is stored is older than
        PLAYLIST_TRUST_S, so most presses read nothing, and nothing said so:
        there was no telling a read that was about to bring new videos from
        one that was never going to happen.
        """
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return ""
        stamp = (self._db.playlist(self._view_playlist) or {}).get("items_at")
        if not stamp:
            return ""
        now = int(time.time())
        said = f"Read {fmt.age_text(int(stamp), now)}"
        left = PLAYLIST_TRUST_S - (now - int(stamp))
        # Past it, opening the playlist is what reads it, so there is nothing
        # to wait for and the age alone is the news.
        return f"{said} · again in {fmt.span_text(left)}" if left > 0 else said

    playlistReadText = Property(str, _playlist_read_line, notify=Signals.pageReadingChanged)
    playlists = Property("QVariantList", _get_playlists, notify=Signals.playlistsChanged)
    keptPlaylists = Property("QVariantList", _get_kept_playlists, notify=Signals.playlistsChanged)
    playlistView = Property("QVariantMap", _get_playlist_view, notify=Signals.playlistViewChanged)
    allPlaylists = Property("QVariantList", _get_all_playlists, notify=Signals.playlistsChanged)

    @Slot(str)
    def selectPlaylist(self, playlist_id: str) -> None:
        if playlist_id:
            self._set_view(PLAYLIST, -1, "", playlist_id)

    @Slot(str, str)
    def movePlaylistTo(self, playlist_id: str, target_id: str) -> None:
        """Put a playlist where the one it was dropped on is."""
        if self._db.move_playlist_to(playlist_id, target_id):
            self.playlistsChanged.emit()

    @Slot(str, bool)
    def setPlaylistReversed(self, playlist_id: str, reversed_: bool) -> None:
        """Draw and play a playlist from its end, or from its start again."""
        self._db.set_playlist_reversed(playlist_id, reversed_)
        self.playlistsChanged.emit()
        self.playlistViewChanged.emit()
        if self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self.reload()

    @Slot(str, bool)
    def setPlaylistMusic(self, playlist_id: str, music: bool) -> None:
        """Say that a playlist holds music, or stop saying it.

        The list itself does not change. All it decides is that a press on one
        of its videos reaches the music player instead of mpv.
        """
        self._db.set_playlist_music(playlist_id, music)
        self.playlistsChanged.emit()

    @Slot(str, bool)
    def setPlaylistHidden(self, playlist_id: str, hidden: bool) -> None:
        self._db.set_playlist_hidden(playlist_id, hidden)
        if hidden and self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self._set_view(ALL, -1)
        self.playlistsChanged.emit()

    @Slot()
    def refreshPlaylists(self) -> None:
        if self._at_it(self._playlists):
            return
        self._set_status("reading your playlists")
        self._set_notice("Reading your playlists", clear_after_s=120)
        self._playlists = PlaylistsFetcher(self._db, self._cfg, self)
        self._playlists.ready.connect(self._on_playlists)
        self._playlists.failed.connect(
            lambda message: self._set_status(f"playlists, {message}"))
        self._launch(self._playlists)

    def _on_playlists(self, count: int) -> None:
        self._set_notice("")
        self._set_status(f"{count} playlists")
        # A playlist opened off a channel page a day ago and never kept has
        # been read once and is not coming back. Its row exists only so its
        # videos had somewhere to live, and this is the moment to sweep those
        # up, since the list of playlists is being rebuilt anyway.
        self._db.sweep_temporary_playlists()
        self.playlistsChanged.emit()

    @Slot()
    def refreshPlaylist(self) -> None:
        """Read the open playlist again. Its contents change without the list
        of playlists changing at all."""
        if self._view_kind == PLAYLIST:
            self._fetch_playlist_items(self._view_playlist, force=True)

    def _fetch_playlist_items(self, playlist_id: str, force: bool = False) -> None:
        if not playlist_id:
            return
        found = self._db.playlist(playlist_id)
        stamp = (found or {}).get("items_at")
        if not force and stamp and int(time.time()) - int(stamp) < PLAYLIST_TRUST_S:
            return
        self._set_status("reading the playlist")
        self._set_page_reading(PLAYLIST, playlist_id, "Reading the playlist")
        self._read_playlist(playlist_id)

    def _read_playlist(self, playlist_id: str) -> bool:
        """Read what is in one, beside any other being read: each keeps its
        own, and one of them may be on its way into a box."""
        running = self._playlist_items.get(playlist_id)
        if self._at_it(running):
            return True
        worker = PlaylistItemsFetcher(self._db, self._cfg, playlist_id, self)
        worker.ready.connect(self._on_playlist_items)
        worker.failed.connect(self._on_playlist_items_failed)
        self._playlist_items[playlist_id] = worker
        if self._launch(worker):
            return True
        del self._playlist_items[playlist_id]
        return False

    def _on_playlist_items_failed(self, playlist_id: str, message: str) -> None:
        self._stop_page_reading(PLAYLIST, playlist_id)
        self._set_status(f"playlist, {message}")
        if self._box_after_read and self._box_after_read == playlist_id:
            self._box_after_read = ""
            self._set_notice(f"The playlist could not be read, {message}", clear_after_s=8)

    def _on_playlist_items(self, playlist_id: str, count: int) -> None:
        self._stop_page_reading(PLAYLIST, playlist_id)
        self._set_status(f"{count} videos in this playlist")
        self.playlistsChanged.emit()
        if self._box_after_read and self._box_after_read == playlist_id:
            self._box_after_read = ""
            self._copy_playlist_into_box(playlist_id)
        if self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self.reload()
