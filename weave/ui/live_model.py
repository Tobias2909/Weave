"""Who is live, as a QML list model.

The bar used to be handed a plain list, and every check made a new one: every
ninety seconds, and in practice always different, since a viewer count moves
in that time. A view handed a new list throws every card away and builds them
all again. MEASURED: every card, on every check, and a bar scrolled along to
find somebody was sent back to its start, 900 px to 0. A card being built
again also had nothing to show while its picture was asked for, which a frame
that changes every five minutes would have made a blink.

So rows are changed where they stand, the way the feed's grid has its rows
changed. A card lives as long as its stream does, a stream that starts is put
in, one that ends is taken out, and one overtaken in viewers is moved.
"""

from __future__ import annotations

from PySide6.QtCore import Property, Signal

from .rows_model import RowsModel

ROLES = (
    "id", "channelKey", "platform", "login", "name", "title", "game", "viewers",
    "viewersText", "thumbnail", "avatar", "isHidden",
)


class LiveModel(RowsModel):
    # Its own rather than the count's. A property here naming a signal of the
    # class above is given none at all, and says nothing about it: MEASURED,
    # the bar drew no card because its heading never heard of a change.
    seenChanged = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(ROLES, parent)
        self._hidden = 0

    def _get_seen(self) -> int:
        return sum(1 for row in self._rows if not row.get("isHidden"))

    def _get_hidden(self) -> int:
        return self._hidden

    # The ones of the cards drawn that are not hidden, and how many hidden
    # streams are live now, drawn or not.
    seenCount = Property(int, _get_seen, notify=seenChanged)
    hiddenCount = Property(int, _get_hidden, notify=seenChanged)

    def _tally(self) -> tuple:
        return (len(self._rows), self._get_seen(), self._hidden)

    def show(self, rows: list[dict], hidden: int = 0) -> None:
        """Make the rows these. `hidden` is how many hidden streams are live,
        whether or not they are among the rows."""
        before = self._tally()
        self._hidden = hidden
        self._change(rows)
        if self._tally() != before:
            self.countChanged.emit()
            self.seenChanged.emit()
