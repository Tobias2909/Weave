"""Following channels: adding one, and bringing in subscriptions."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Property, Slot

from ... import ids
from ...poller import ChannelAdder, SubsImporter
from .signals import Signals


class FollowingArea(Signals):
    """Following channels."""

    def _set_up_following(self) -> None:
        self._adder: ChannelAdder | None = None
        # References waiting to be resolved, as (ref, group id), and the group
        # the running one belongs to. Resolving is one at a time by design, and
        # before this a second reference typed while the first was in flight
        # was simply refused, which is felt as the window ignoring a paste.
        # A group id below zero is a plain follow, which goes into All.
        self._add_queue: list[tuple[Any, int]] = []
        self._adding = -1
        self._importer: SubsImporter | None = None
        # How the import is going. It is the step of the walk through that
        # fails, and the page has to be able to say why.
        self._import_state = ""
        self._import_message = ""
        # How the last attempt at adding a channel went. The status line says
        # so too, but it is one truncated line in a corner of the toolbar, and
        # the window that manages a group is modal over it, so what happened
        # to something typed in there was invisible.
        self._add_state = ""
        self._add_message = ""

    # "" before anything was asked, then working, done or failed.
    importState = Property(str, lambda self: self._import_state, notify=Signals.importChanged)
    # "" before anything was asked, then working, added or failed.
    addState = Property(str, lambda self: self._add_state, notify=Signals.addChanged)
    addMessage = Property(str, lambda self: self._add_message, notify=Signals.addChanged)
    importMessage = Property(str, lambda self: self._import_message, notify=Signals.importChanged)

    @Slot()
    def importSubscriptions(self) -> None:
        if self._at_it(self._importer):
            return
        self._set_import("working", "reading the subscription list from YouTube")
        self._set_status("importing the subscription list")
        self._importer = SubsImporter(self._db, self._cfg, self)
        self._importer.imported.connect(self._on_imported)
        self._importer.failed.connect(self._on_import_failed)
        self._launch(self._importer)

    @Slot(str, result=bool)
    def addChannel(self, text: str) -> bool:
        """Accepts a channel id, an @handle, a legacy channel URL or a Twitch
        link. Returns whether the reference was understood at all. Resolving a
        handle then happens in the background.

        This is following a channel by name, so it goes into All, and it says
        so for a channel that was until now kept for one group alone."""
        return self._queue_channel(text, -1)

    @Slot(int, str, result=bool)
    def addChannelToGroupByRef(self, group_id: int, text: str) -> bool:
        """The same reference, wanted in one group and not in All.

        Reached from the window that manages a group. A channel already
        followed keeps its place in All, since being asked for by a group
        never takes one out.
        """
        # A negative id is All, where a reference means the same thing the
        # toolbar box means: follow it, and show it in All.
        return self._queue_channel(text, group_id)

    def _set_add(self, state: str, message: str) -> None:
        self._add_state = state
        self._add_message = message
        self.addChanged.emit()

    @Slot()
    def clearAddState(self) -> None:
        """Forget the last attempt. Called as a box is opened or typed into,
        so an answer about the last reference is not read as one about this."""
        if self._add_state or self._add_message:
            self._set_add("", "")

    def _queue_channel(self, text: str, group_id: int) -> bool:
        ref = ids.parse_channel_ref(text)
        if not ref:
            self._set_add("failed", "That is not a channel id, a handle, a channel address "
                                    "or a twitch.tv link")
            self._set_status("could not read that as a channel")
            return False
        self._set_add("working", f"Looking for {ref.value}")
        self._add_queue.append((ref, group_id))
        if self._at_it(self._adder):
            waiting = len(self._add_queue)
            self._set_status(f"{ref.value} is waiting, "
                             f"{waiting} to resolve after the one in flight"
                             if waiting > 1 else f"{ref.value} is waiting its turn")
            return True
        self._start_next_add()
        return True

    def _start_next_add(self) -> None:
        """Resolve the next queued reference, if any.

        A new worker is started from inside the previous one's own signal, by
        which point that one has finished resolving even though Qt may not
        have marked the thread done yet. The old one stays in `_threads` until
        it is reaped, so nothing is lost by pointing `_adder` at the new one.
        """
        if not self._add_queue:
            return
        ref, group_id = self._add_queue.pop(0)
        self._adding = group_id
        self._set_status(f"resolving {ref.value}")
        self._adder = ChannelAdder(self._db, self._cfg, ref, self)
        self._adder.added.connect(self._on_channel_added)
        self._adder.failed.connect(self._on_channel_failed)
        if not self._launch(self._adder):
            self._add_queue.clear()

    def _on_channel_added(self, key: str, platform: str, ext_id: str, title: str) -> None:
        group_id = self._adding
        self._adding = -1
        # A reference typed into a group's own window is followed for that
        # group only, so it is added with in_all off. One typed into the
        # toolbar is a plain follow and goes into All, which also brings a
        # channel back that a group had been keeping on its own.
        self._db.add_channel(key, platform, ext_id, title or None, in_all=group_id < 0)
        if group_id < 0:
            # Following by name is the one thing that undoes having taken a
            # channel out of All, and it should, since it is the same person
            # asking for it back in the same words they first used.
            self._db.restore_to_all(key)
        label = title or ext_id
        self._set_add("added", f"Added {label}")
        # Whichever list it went into, the window that manages that list is
        # listening for this. Following into All only ever said so through the
        # feed, so a channel added in All's own window did not appear until the
        # window was closed and opened again.
        self.groupsChanged.emit()
        if group_id >= 0:
            self._db.add_to_group(group_id, key)
            self.groupsChanged.emit()
            self._set_status(f"added {label} to {self._group_name(group_id)}, "
                             f"which is the only place it shows")
            self.refresh()
        elif platform == "twitch":
            # Said plainly. A Twitch channel adding no rows to the feed looks
            # broken otherwise.
            self._set_status(f"added {label}, which will show in the live bar rather than the feed")
            self.reload()
        else:
            self._set_status(f"added {label}, fetching videos")
            self.refresh()
        self._start_next_add()

    def _on_channel_failed(self, message: str) -> None:
        self._adding = -1
        self._set_add("failed", f"Nothing came back for that one. {message}")
        self._set_status(f"could not add that channel, {message}")
        self._start_next_add()

    def _group_name(self, group_id: int) -> str:
        for row in self._db.groups():
            if int(row["id"]) == group_id:
                return str(row["name"])
        return "the group"

    def _set_import(self, state: str, message: str) -> None:
        self._import_state = state
        self._import_message = message
        self.importChanged.emit()

    def _on_imported(self, found: int, added: int) -> None:
        self._set_import("done", f"{found} subscriptions found, {added} newly tracked")
        self._set_status(f"{found} subscriptions found, {added} newly tracked")
        self.reload()
        if added:
            self.refresh()

    def _on_import_failed(self, message: str) -> None:
        self._set_import("failed", message)
        self._problems.append(f"subscription import, {message}")
        self.problemsChanged.emit()
        self._set_status(f"could not import the subscriptions, {message}")
