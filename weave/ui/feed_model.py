"""The feed, as a QML list model.

Rows are plain dicts built once per reload rather than queried per role call,
because a GridView asks for every role of every visible delegate on each
repaint.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, Qt

from .. import format as fmt
from .. import ids
from ..db import Database
from ..imagecache import qml_source
from ..sources import progress as mpv_progress

ROLES = (
    "key", "title", "channelKey", "channelTitle", "channelAvatar", "thumbnail", "ageText",
    "durationText", "viewsText", "likesText", "watched", "url", "isLive",
    "isUpcoming", "scheduledText", "startsText", "progress", "wasLive", "isMembers",
    "isLocked",
)


def _gone(known: list[str], keys: list[str]) -> list[int] | None:
    """Which of the rows shown are missing from the keys, when the keys are
    the rows shown with only some taken out, in the same order; None when
    they are anything else."""
    gone: list[int] = []
    at = 0
    for index, key in enumerate(known):
        if at < len(keys) and keys[at] == key:
            at += 1
        else:
            gone.append(index)
    return gone if at == len(keys) else None


def _runs(indices: list[int]) -> list[tuple[int, int]]:
    """Neighbouring numbers gathered into ranges, so a change to a stretch of
    rows is announced once rather than row by row."""
    runs: list[tuple[int, int]] = []
    for index in indices:
        if runs and index == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], index)
        else:
            runs.append((index, index))
    return runs


class FeedModel(QAbstractListModel):
    def __init__(self, db: Database, watch_later_dir=None, parent=None) -> None:
        super().__init__(parent)
        self._db = db
        self._watch_later_dir = watch_later_dir
        self._rows: list[dict] = []
        self._role_ids = {
            Qt.ItemDataRole.UserRole + index: name for index, name in enumerate(ROLES)
        }

    def roleNames(self) -> dict[int, QByteArray]:
        return {rid: QByteArray(name.encode()) for rid, name in self._role_ids.items()}

    def rowCount(self, parent=QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        name = self._role_ids.get(role)
        return self._rows[index.row()].get(name) if name else None

    @property
    def watch_later_dir(self):
        """Where mpv keeps its resume files. Held here because this is what
        reads them for the bar under a card, and lent out so the one sweep
        that has to judge a finished stream reads the same directory."""
        return self._watch_later_dir

    def reload(self, hide_watched: bool = True, group_id: int | None = None,
               channel_key: str | None = None, box_id: int | None = None,
               query: str | None = None, watched_only: bool = False,
               streams: bool | None = None, members: bool = False,
               in_place: bool = False) -> None:
        self.show(self._db.feed(hide_watched=hide_watched, group_id=group_id,
                                channel_key=channel_key, box_id=box_id,
                                query=query, watched_only=watched_only,
                                streams=streams, members=members), in_place=in_place)

    def show(self, rows, in_place: bool = False) -> None:
        """Draw these rows, whatever produced them.

        Recommendations come from their own table rather than from the feed,
        and are shaped the same on purpose so one grid draws both.

        A list that begins with what is already shown is treated as an
        addition rather than as a new list. Resetting a model sends the view
        back to the top, and being thrown to the top is exactly what loading
        more at the bottom must not do.
        """
        built = [self._build(row) for row in rows]

        # How far each one got, from mpv's own resume files and from what was
        # seen here, whichever was written down later. Looked up in one pass
        # for the rows actually on screen.
        files = mpv_progress.places_for([r["url"] for r in built], self._watch_later_dir)
        places = self._db.video_places([r["key"] for r in built])
        for item, row in zip(built, rows):
            seconds, written = files.get(item["url"], (0.0, 0.0))
            duration = row["duration_s"] or 0
            own = places.get(item["key"])
            if own and own[2] >= int(written):
                seconds, duration = own[0], own[1] or duration
            item["progress"] = min(1.0, seconds / duration) if duration > 0 else 0.0

        keys = [row["key"] for row in built]
        known = [row["key"] for row in self._rows]

        # The same videos with fresher numbers, which is what a poll usually
        # comes back with. Resetting the model for that sent the grid to the
        # top, so a refresh landing while somebody was reading threw them back
        # to the first row every time, at no fixed interval and for no visible
        # reason. Only the rows that really changed are announced, or three
        # hundred delegates would rebind once a minute for nothing.
        if keys == known:
            changed = [index for index, (fresh, old) in enumerate(zip(built, self._rows))
                       if fresh != old]
            self._rows = built
            for first, last in _runs(changed):
                self.dataChanged.emit(self.index(first), self.index(last))
            return

        # Loading more at the bottom. Being thrown to the top is exactly what
        # that must not do.
        if self._rows and len(built) > len(self._rows) and keys[:len(known)] == known:
            old = self._rows
            self.beginInsertRows(QModelIndex(), len(old), len(built) - 1)
            self._rows = built
            self.endInsertRows()
            self._say_changed(old, 0)
            return

        # New videos arriving at the front, which is where a feed puts them.
        # An insertion keeps the view where it is; a reset would not.
        if known and len(built) > len(known) and keys[len(built) - len(known):] == known:
            old = self._rows
            added = len(built) - len(known)
            self.beginInsertRows(QModelIndex(), 0, added - 1)
            self._rows = built
            self.endInsertRows()
            self._say_changed(old, added)
            return

        # Some rows gone and the rest as they were, in their order, when the
        # caller says this is the same list read again: a video taken out of
        # the box being looked at. Removing them keeps the view where it is.
        # Only when asked, because a group's list is a part of the feed's too,
        # and going from one to the other is a new list that starts at the top.
        gone = _gone(known, keys) if in_place and known and len(keys) < len(known) else None
        if gone is not None:
            for first, last in reversed(_runs(gone)):
                self.beginRemoveRows(QModelIndex(), first, last)
                del self._rows[first:last + 1]
                self.endRemoveRows()
            changed = [index for index, (fresh, old) in enumerate(zip(built, self._rows))
                       if fresh != old]
            self._rows = built
            for first, last in _runs(changed):
                self.dataChanged.emit(self.index(first), self.index(last))
            return

        self.beginResetModel()
        self._rows = built
        self.endResetModel()

    def _say_changed(self, old: list[dict], offset: int) -> None:
        """Announce the rows that were already shown and came back different,
        now that they stand `offset` further down.

        An insertion only tells the view about the rows it adds. A card that
        was already there keeps what it was drawn with until its own row is
        said to have changed, so a playlist read again that gained a video
        went on badging an older one as for members after it had opened to
        everybody, until a restart drew every card afresh.
        """
        changed = [offset + index for index, previous in enumerate(old)
                   if self._rows[offset + index] != previous]
        for first, last in _runs(changed):
            self.dataChanged.emit(self.index(first), self.index(last))

    @staticmethod
    def _build(row) -> dict:
        # The feed, the suggestions, the history and a search all carry a
        # scheduled time now. A playlist entry does not, so the column is asked
        # for rather than assumed, instead of raising on one a source never
        # selected. `in row` alone would not do here: a sqlite3.Row tests
        # membership against its values, not its column names, unlike the plain
        # dict a few callers still hand in.
        scheduled_at = row["scheduled_at"] if "scheduled_at" in row.keys() else None  # noqa: SIM118
        # Asked for the same way, and for the same reason: a search result and
        # a playlist entry are built from a listing that has no such column.
        members_only = row["members_only"] if "members_only" in row.keys() else 0  # noqa: SIM118
        # Whether the membership behind it is one you hold. The mark and the
        # refusal are two different things: a member sees the mark and the
        # video plays, everybody else sees the mark and the press is refused.
        member_of = row["member_of"] if "member_of" in row.keys() else 0  # noqa: SIM118
        is_upcoming = row["live_status"] == "is_upcoming"
        return {
            "key": row["key"],
            "title": row["title"],
            "channelKey": row["channel_key"],
            "channelTitle": row["channel_title"] or "",
            "channelAvatar": qml_source(row["avatar_url"]),
            "thumbnail": qml_source(row["thumbnail_url"]),
            "ageText": fmt.age_text(row["published_at"]),
            "durationText": fmt.duration_text(row["duration_s"]),
            # Nobody has watched what has not been shown yet. A listing
            # counts an announcement at nothing, or at the people waiting,
            # and either read as views on the card. Its recording counts
            # again once it has one.
            "viewsText": "" if is_upcoming else fmt.count_text(row["views"]),
            "likesText": fmt.count_text(row["likes"]),
            "watched": bool(row["watched"]),
            "url": ids.watch_url(row["platform"], row["ext_id"]),
            "isLive": row["live_status"] == "is_live",
            # A recording of a stream. It plays like any video, but it is
            # hours long and was not made the way a video was, so the card
            # says which it is looking at.
            "wasLive": row["live_status"] == "was_live",
            # An announced stream behaves like a normal video everywhere
            # except that mpv cannot open it yet, so the card says when it
            # starts instead of a duration and the play path refuses it.
            "isUpcoming": is_upcoming,
            "scheduledText": fmt.upcoming_text(scheduled_at) if is_upcoming else "",
            # An announced stream has no age worth showing, since when it was
            # announced says nothing about when to turn up. The card puts this
            # where the age of an ordinary video goes.
            "startsText": fmt.start_time_text(scheduled_at) if is_upcoming else "",
            # Behind the channel's membership. The card says so on the picture
            # the way a stream does, and the play path refuses it, because what
            # mpv would be handed is a sentence about joining the channel.
            "isMembers": bool(members_only),
            "isLocked": bool(members_only) and not member_of,
            "progress": 0.0,
        }

    def note_progress(self, key: str, share: float) -> None:
        """How far one of the rows shown got, without reading the rest again."""
        for index, row in enumerate(self._rows):
            if row["key"] == key and row["progress"] != share:
                row["progress"] = share
                self.dataChanged.emit(self.index(index), self.index(index))

    def renew(self, row) -> None:
        """One of the rows shown, drawn from what is stored of it now. The
        rest are left alone, since this comes from a check in the background
        and the page may be under somebody's hand."""
        for index, known in enumerate(self._rows):
            if known["key"] == row["key"]:
                fresh = dict(self._build(row), progress=known["progress"])
                if fresh != known:
                    self._rows[index] = fresh
                    self.dataChanged.emit(self.index(index), self.index(index))

    def shaped(self, row) -> dict:
        """A stored row as a card has it, for a video that is not among the
        cards shown."""
        return self._build(row)

    def row_at(self, row: int) -> dict | None:
        """The whole row, for the places that need more than its key."""
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def key_at(self, row: int) -> str | None:
        return self._rows[row]["key"] if 0 <= row < len(self._rows) else None

    def row_for_key(self, key: str) -> dict | None:
        return next((row for row in self._rows if row["key"] == key), None)
