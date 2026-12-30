"""Boxes and groups: making, renaming, filling and ordering them."""

from __future__ import annotations

from PySide6.QtCore import Property, Slot

from ... import format as fmt
from ...imagecache import qml_source
from ..names import ALL, BOX, GROUP
from .signals import Signals


class BoxesArea(Signals):
    """The boxes and the groups of channels."""

    def _set_up_boxes(self) -> None:
        # The groups with their counts, until something about them changes.
        self._groups_read: list | None = None

    def _get_groups(self) -> list:
        """All first, under the name the window has for it, then the configured
        groups. One list, since a channel is put into any of them alike."""
        # Kept until they change. The window reads the list again for every
        # row it takes out of it, 12 times for one page opened, and each time
        # counted every video there is, 126 of the 180 ms that took, MEASURED.
        if self._groups_read is None:
            # Counted over the channels in All rather than every channel
            # followed. One kept for a group alone is followed, and is counted
            # as such on the settings page, but it is not part of this row.
            self._groups_read = [{"id": -1, "name": "Feed",
                                  "members": len(self._db.channels(in_all_only=True)),
                                  "unwatched": self._db.unwatched_total()},
                                 *self._db.groups()]
        return self._groups_read

    def _forget_groups(self) -> None:
        self._groups_read = None

    def _count_groups_again(self) -> None:
        """Say so when a count or a name among the groups is another one now,
        and nothing otherwise, since every row and every menu entry of them is
        made again for it."""
        before, self._groups_read = self._groups_read, None
        if self._get_groups() != before:
            self.groupsChanged.emit()

    def _get_boxes(self) -> list:
        return self._db.boxes()

    groups = Property("QVariantList", _get_groups, notify=Signals.groupsChanged)
    boxes = Property("QVariantList", _get_boxes, notify=Signals.boxesChanged)

    # ---- boxes -----------------------------------------------------------

    @Slot(str, result=int)
    def createBox(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            return -1
        box_id = self._db.create_box(name)
        self.boxesChanged.emit()
        self._set_status(f"box {name} is ready")
        return box_id

    @Slot(int, str)
    def renameBox(self, box_id: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        if not self._db.rename_box(box_id, name):
            self._set_notice(f"A box called {name} already exists", clear_after_s=5)
            return
        self.boxesChanged.emit()
        self.viewChanged.emit()

    @Slot(int)
    def deleteBox(self, box_id: int) -> None:
        self._db.delete_box(box_id)
        if self._view_kind == BOX and self._view_id == box_id:
            self._set_view(ALL, -1)
        self.boxesChanged.emit()

    @Slot(int, str)
    def addToBox(self, box_id: int, video_key: str) -> None:
        """Put a video in a box, storing it first if it was only ever borrowed.

        A suggestion, a history entry and a search result are all snapshots
        that get replaced, so putting one in a box keeps it for good. The
        channel it brings along is kept as well, for its name and its picture,
        and is not followed by this.
        """
        if not self._db.add_to_box(box_id, video_key, self._loose_row(video_key)):
            self._set_status("that video could not be stored")
            return
        self.boxesChanged.emit()
        self._set_notice(f"Put in {self._video_box_name(box_id)}", clear_after_s=4)
        if self._view_kind == BOX:
            self.reload()

    def _loose_row(self, video_key: str) -> dict | None:
        """The row behind a video that is only held in memory.

        Results from YouTube are the one list with nowhere to be read back
        from, so the row goes to the database with the request to store it.
        Everything else is already in a table and is found there.
        """
        found = next((row for row in self._web_results if row["key"] == video_key), None)
        if found is not None:
            return found
        # A tile of the companion page is the other list held only in memory.
        card = self._companion_card(video_key)
        if card is None:
            return None
        return {"ext_id": card["video_id"], "title": card["title"],
                "channel_name": card["channel"] or None,
                "channel_ext_id": card["channel_id"] or None,
                "duration_s": self._seconds(card["duration"]),
                "thumbnail_url": card["picture"] or None}

    @Slot(int, str)
    def removeFromBox(self, box_id: int, video_key: str) -> None:
        self._db.remove_from_box(box_id, video_key)
        self.boxesChanged.emit()
        self._set_notice(f"Taken out of {self._video_box_name(box_id)}", clear_after_s=4)
        if self._view_kind == BOX:
            # Where the reader was in the box, not its top.
            self.reload(in_place=True)

    def _video_box_name(self, box_id: int) -> str:
        return next((box["name"] for box in self._db.boxes() if box["id"] == box_id), "the box")

    @Slot(str, result="QVariantList")
    def boxesHolding(self, video_key: str) -> list:
        return self._db.boxes_holding(video_key)

    # ---- groups ----------------------------------------------------------
    # A group is the channel level twin of a box. Everything below mirrors the
    # box slots above, because from the interface the two are the same idea
    # applied to different things.

    @Slot(str, result=int)
    def createGroup(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            return -1
        group_id = self._db.create_group(name)
        self.groupsChanged.emit()
        self._set_status(f"group {name} is ready")
        return group_id

    @Slot(int, str)
    def renameGroup(self, group_id: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        if not self._db.rename_group(group_id, name):
            self._set_notice(f"A group called {name} already exists", clear_after_s=5)
            return
        self.groupsChanged.emit()
        self.viewChanged.emit()

    @Slot(int)
    def deleteGroup(self, group_id: int) -> None:
        self._db.delete_group(group_id)
        # Deleting a group keeps its channels, so falling back to All shows
        # everything that was in it rather than an empty page.
        if self._view_kind == GROUP and self._view_id == group_id:
            self._set_view(ALL, -1)
        self.groupsChanged.emit()

    @Slot(int, int)
    def moveGroup(self, group_id: int, delta: int) -> None:
        if self._db.move_group(group_id, delta):
            self.groupsChanged.emit()

    @Slot(int, int)
    def moveBox(self, box_id: int, delta: int) -> None:
        if self._db.move_box(box_id, delta):
            self.boxesChanged.emit()

    @Slot(int, result="QVariantList")
    def boxVideos(self, box_id: int) -> list:
        """What one box holds, by title, for the window that asks before it is
        deleted. The videos themselves are kept, so this is a reminder of what
        the box was rather than a warning about losing anything."""
        return [{"key": row["key"], "title": row["title"] or row["key"]}
                for row in self._db.feed(limit=200, hide_watched=False, box_id=box_id)]

    @Slot(int, str)
    def addChannelToGroup(self, group_id: int, channel_key: str) -> None:
        if not channel_key:
            return
        # All is one of the lists a channel can be put into. There is no
        # reason a channel followed here should not sit beside a subscribed
        # one, and putting it in All is exactly what following it means.
        if group_id < 0:
            self._db.restore_to_all(channel_key)
        else:
            self._db.add_to_group(group_id, channel_key)
        self.groupsChanged.emit()
        if self._view_kind in (GROUP, ALL):
            self.reload()

    @Slot(int, str)
    def removeChannelFromGroup(self, group_id: int, channel_key: str) -> None:
        if not channel_key:
            return
        found = self._db.channel(channel_key)
        # All is managed the same way a group is, and taking a channel out of
        # it is remembered, so the next subscription import cannot put it back.
        dropped = (self._db.remove_from_all(channel_key) if group_id < 0
                   else self._db.remove_from_group(group_id, channel_key))
        if dropped:
            # Worth saying. The channel was only ever followed because a group
            # asked for it, so taking it out of the last one stops it being
            # polled, and nothing on screen would otherwise show that.
            name = (found or {}).get("title") or channel_key.split(":", 1)[-1]
            self._set_status(f"{name} is no longer followed, nothing was left to show it in")
        self.groupsChanged.emit()
        if self._view_kind in (GROUP, ALL):
            self.reload()

    def _members_of(self, group_id: int) -> list:
        """Who is in a group, or in All, which is managed the same way.

        All is not a row in the groups table and never will be: it is every
        channel followed on its own account, which is a query rather than a
        list somebody keeps.
        """
        if group_id < 0:
            return self._db.channels(platform="youtube", in_all_only=True)
        return self._db.group_channels(group_id)

    @Slot(int, result="QVariantList")
    def groupChannels(self, group_id: int) -> list:
        """The channels in one group, for the window that manages it.

        A follower count is only there once the channel's own page has been
        fetched, so it is handed over pre-formatted and empty when it is not
        known yet rather than shown as a confident zero.
        """
        rows = []
        for row in self._members_of(group_id):
            found = dict(row)
            followers = found.get("follower_count")
            rows.append({
                "key": found.get("key", ""),
                "title": found.get("title") or found.get("ext_id", ""),
                "avatar": qml_source(found.get("avatar_url")),
                "followersText": fmt.count_text(followers) if followers else "",
                "platform": found.get("platform", "youtube"),
                "inAll": bool(found.get("in_all")),
            })
        return rows

    @Slot(int)
    def fillGroupDetails(self, group_id: int) -> None:
        """Ask for whatever this group's channels have not told us yet.

        A channel put in a group off a video card is known by id and by
        whatever name that card carried, which is often none and never a
        picture or a follower count. One page fetch each fills that in, queued
        so they go one at a time.
        """
        if group_id < 0:
            # All is every channel followed, which here is several hundred of
            # them, each already named and pictured by the subscription
            # import. The only thing a page fetch would add is a follower
            # count, and it is not worth one request per channel.
            return
        for row in self._members_of(group_id):
            found = dict(row)
            if found.get("platform") != "youtube":
                continue
            if found.get("title") and found.get("avatar_url") and found.get("follower_count"):
                continue
            if not self._db.channel_details_are_stale(found["key"]):
                continue
            self._fetch_channel_details(found["key"], found["ext_id"])

    @Slot(str, result="QVariantList")
    def groupsHolding(self, channel_key: str) -> list:
        return self._db.groups_holding(channel_key)
