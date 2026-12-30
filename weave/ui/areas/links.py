"""A YouTube link that was pressed or pasted, and the card shown for one."""

from __future__ import annotations

import html
import time

from PySide6.QtCore import Property, QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication

from ... import format as fmt, ids
from ...imagecache import qml_source, square_source
from ...poller import LinkFacts, LinkTarget
from ..names import LOOKING_WORDS
from .signals import Signals

# How long the card says its address was copied.
COPIED_ON_CARD_S = 2.5

# Said beside the pointer while a playlist link is looked up.
OPENING_PLAYLIST = "Opening the playlist"


class LinksArea(Signals):
    """Links to YouTube."""

    def _set_up_links(self) -> None:
        # A video behind a pressed link, shown on a card beside the press
        # rather than opened, and the lookups behind the card and the other
        # links.
        self._preview: dict = {}
        self._link_facts: LinkFacts | None = None

    @Slot(str)
    def openLink(self, address: str) -> None:
        """Hand an address written in a description to the browser.

        Weave opens videos itself and everything else outside, and a
        description is somebody else's writing, so what arrives here is not
        trusted to be an address at all. Only http and https are passed on:
        the markup is built from http and https alone, and a scheme that
        slipped past that would be handed to the desktop to act on.
        """
        # What a description's markup had to escape comes back escaped, so an
        # address with a second parameter arrived as ...&amp;t=90s, which
        # hides the time and hands the browser a parameter nobody wrote.
        address = html.unescape(address or "")
        url = QUrl(address)
        if url.scheme().lower() not in ("http", "https") or not url.host():
            self._set_status("that link cannot be opened")
            return
        # Something on YouTube is answered here rather than in a browser.
        found = ids.youtube_link(address)
        if found is not None and self._open_youtube_link(found):
            return
        QDesktopServices.openUrl(url)
        self._set_status(f"opened {url.host()} in the browser")

    @Slot(str, result=str)
    def titleLinks(self, title: str) -> str:
        """A title as markup when a channel's handle in it can be pressed, and
        empty when nothing in it can, so the title stays plain text."""
        return fmt.title_linked(title or "")

    def _open_youtube_link(self, link) -> bool:
        """Answer a YouTube address inside the window. Says whether it did.

        A time in a link to the very video being played goes to that time. A
        video is shown on a card beside the press, since most of the time what
        is wanted is to know what it is before deciding to watch it. A channel
        opens on its videos and a playlist opens as one, the way both do when
        they are reached from inside the window.
        """
        if link.kind == "video":
            key = ids.video_key(link.video_id)
            if link.start_s is not None:
                if key == self._mpv_key and self._player.seek(link.start_s):
                    return True
                if self._audio is not None and \
                        str((self._audio.track or {}).get("key") or "") == key:
                    self._audio.seekTo(link.start_s)
                    return True
            self._show_preview(link)
            return True
        if link.kind == "channel":
            if link.channel.kind == "id":
                self.openChannel(ids.channel_key(link.channel.value))
                return True
            return self._look_up_link(link)
        if link.kind == "playlist":
            return self._look_up_link(link)
        return False

    def _look_up_link(self, link) -> bool:
        if self._asking("_link_target", link):
            return True
        worker = LinkTarget(self._db, self._cfg, link, self)
        worker.channel.connect(self._while("_link_target", worker, self._on_link_channel))
        worker.playlist.connect(self._while("_link_target", worker, self._on_link_playlist))
        worker.failed.connect(self._while("_link_target", worker, self._on_link_target_failed))
        self._start_channel_looking(OPENING_PLAYLIST if link.kind == "playlist"
                                    else LOOKING_WORDS)
        if not self._instead("_link_target", worker, link):
            self._stop_channel_looking()
            return False
        return True

    def _on_link_channel(self, key: str, _name: str) -> None:
        self._stop_channel_looking()
        if self._here() == self._looking_from:
            self.openChannel(key)

    def _on_link_playlist(self, playlist_id: str, title: str) -> None:
        self._stop_channel_looking()
        if self._here() == self._looking_from:
            self.openChannelPlaylist(playlist_id, title or "A linked playlist")

    def _on_link_target_failed(self, why: str) -> None:
        self._stop_channel_looking()
        self._set_status(f"could not open that link, {why}")

    def _show_preview(self, link) -> None:
        """Put the card up with what is already known, and ask for the rest.

        The picture comes from the id for nothing. The title, who made it and
        how long it is are known already for a video stored here, and asked of
        the music service otherwise, which answers in about a tenth of a
        second. How long it is decides where the mark for the link's time goes.
        """
        key = ids.video_key(link.video_id)
        row = self._video_for_detail(key) or {}
        # Built apart from the card. The card is a look at a video, not an
        # entry for the queue; the one the card hands the player carries who
        # made it, and is built in previewListen.
        address = ids.watch_url("youtube", link.video_id)
        self._preview = {
            "key": key, "ext_id": link.video_id,
            "title": str(row.get("title") or ""),
            "channel": str(row.get("channel_title") or ""),
            "channelKey": str(row.get("channel_key") or ""),
            "thumbnail_url": f"https://i.ytimg.com/vi/{link.video_id}/hqdefault.jpg",
            "duration_s": row.get("duration_s"),
            "views": row.get("views"),
            "start_s": link.start_s,
            "url": address,
            "loading": not (row.get("title") and row.get("duration_s")),
        }
        self.linkPreviewChanged.emit()
        if not self._preview["loading"]:
            return
        if self._at_it(self._link_facts):
            self._link_facts.cancel()
        self._link_facts = LinkFacts(self._cfg, link.video_id, self)
        self._link_facts.ready.connect(self._on_link_facts)
        self._link_facts.failed.connect(self._on_link_facts_failed)
        if not self._launch(self._link_facts):
            self._preview["loading"] = False

    def _on_link_facts(self, video_id: str, facts: dict) -> None:
        # Kept whether or not the card is still up, since the press it answers
        # is the one most likely to be made again.
        self._keep_linked_video(video_id, facts)
        if self._preview.get("ext_id") != video_id:
            return
        self._preview = self._filled_preview(self._preview, facts)
        self.linkPreviewChanged.emit()

    @staticmethod
    def _filled_preview(preview: dict, facts: dict) -> dict:
        """The card with what the music service said filled into its gaps."""
        preview = dict(preview, loading=False)
        for name, into in (("title", "title"), ("channel", "channel"),
                           ("duration_s", "duration_s"), ("views", "views")):
            if not preview.get(into) and facts.get(name):
                preview[into] = facts[name]
        if not preview.get("channelKey") and ids.CHANNEL_ID.match(facts.get("channel_id") or ""):
            preview["channelKey"] = ids.channel_key(facts["channel_id"])
        return preview

    def _keep_linked_video(self, video_id: str, facts: dict) -> None:
        """Store a video met behind a link, or met in mpv when something else
        handed it over, as any other video is stored.

        Pressing the same link again then finds it here and asks nothing, and
        a search of what is stored finds it too. It comes in the way a video
        put in a box does: its channel is kept without being followed, so it
        never reaches All or the feed. A video already here keeps what it has
        and only gains a length it lacked, which is what made the card ask.
        A broadcast has no length to keep and is left out.
        """
        if facts.get("live"):
            return
        key = ids.video_key(video_id)
        self._db.remember_video(key, {
            "ext_id": video_id,
            "title": facts.get("title") or "",
            "channel_ext_id": facts.get("channel_id") if ids.CHANNEL_ID.match(
                facts.get("channel_id") or "") else "",
            "channel_name": facts.get("channel") or "",
            "duration_s": facts.get("duration_s"),
            "views": facts.get("views"),
            "published_at": facts.get("published_at"),
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        })
        # Nothing for a row that has its length, and a stored row keeps the
        # rest of what it had whatever this says.
        self._db.fill_lengths([(key, facts.get("duration_s"), None)])

    def _on_link_facts_failed(self, video_id: str, why: str) -> None:
        if self._preview.get("ext_id") != video_id:
            return
        self._preview = dict(self._preview, loading=False)
        self.linkPreviewChanged.emit()
        self._set_status(f"could not say what that video is, {why}")

    def _get_link_preview(self) -> dict:
        """The card, in the shape the window draws."""
        found = self._preview
        if not found:
            return {}
        length = found.get("duration_s")
        start = found.get("start_s")
        return {
            "key": found["key"],
            "title": found.get("title") or "A video on YouTube",
            "channel": found.get("channel") or "",
            "channelKey": found.get("channelKey") or "",
            "thumbnail": qml_source(found["thumbnail_url"]),
            "durationText": fmt.duration_text(length),
            "viewsText": fmt.count_text(found.get("views")),
            "startText": fmt.duration_text(start) if start else "",
            # Where the link's time falls along the video, for the mark on the
            # picture. Unknown until the length is.
            "startAt": (min(1.0, start / length) if start and length else -1.0),
            "loading": bool(found.get("loading")),
            "copied": bool(found.get("copied")),
        }

    linkPreview = Property("QVariantMap", _get_link_preview, notify=Signals.linkPreviewChanged)

    @Slot()
    def closePreview(self) -> None:
        if self._preview:
            self._preview = {}
            self.linkPreviewChanged.emit()

    @Slot()
    def previewPlay(self) -> None:
        """Watch it in mpv, from the link's time if it gave one."""
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        if start:
            self._seek_on_start = (found["key"], int(start), time.monotonic())
        self._hand_over(found["key"], found["url"], found.get("title") or "", None, False)
        self.closePreview()

    @Slot()
    def previewListen(self) -> None:
        """Listen to it, from the link's time if it gave one."""
        found = self._preview
        if not found or self._audio is None:
            return
        track = {
            "key": found["key"], "title": found.get("title") or "",
            "artist": found.get("channel") or "",
            "thumbnail": square_source(qml_source(found["thumbnail_url"])),
            "artistId": (found.get("channelKey") or "").split(":", 1)[-1],
            "live": False, "url": found["url"],
        }
        if not self._behind_the_rest([track]):
            self._audio.play_items([track], at_s=float(found.get("start_s") or 0))
        self.closePreview()

    @Slot(int)
    def previewToBox(self, box_id: int) -> None:
        found = self._preview
        if not found:
            return
        channel = (found.get("channelKey") or "").split(":", 1)[-1]
        row = {"key": found["key"], "ext_id": found["ext_id"],
               "title": found.get("title") or "", "channel_name": found.get("channel"),
               "channel_ext_id": channel if ids.CHANNEL_ID.match(channel) else None,
               "duration_s": found.get("duration_s"), "views": found.get("views"),
               "thumbnail_url": found["thumbnail_url"], "published_at": None}
        if not self._db.add_to_box(box_id, found["key"], row):
            self._set_status("that video could not be stored")
            return
        self.boxesChanged.emit()
        self._set_status("put in the box")
        self.closePreview()

    @Slot()
    def previewShare(self) -> None:
        """Put the address on the clipboard, with the link's time if it had
        one, and say so on the card for a moment."""
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        QGuiApplication.clipboard().setText(
            found["url"] + (f"&t={int(start)}s" if start else ""))
        self._set_status("address copied")
        self._preview = dict(found, copied=True)
        self.linkPreviewChanged.emit()
        key = found["key"]
        QTimer.singleShot(int(COPIED_ON_CARD_S * 1000), lambda: self._uncopy_preview(key))

    def _uncopy_preview(self, key: str) -> None:
        if self._preview.get("key") == key and self._preview.get("copied"):
            self._preview = dict(self._preview, copied=False)
            self.linkPreviewChanged.emit()

    @Slot()
    def previewInBrowser(self) -> None:
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        QDesktopServices.openUrl(QUrl(found["url"] + (f"&t={int(start)}s" if start else "")))
        self.closePreview()
