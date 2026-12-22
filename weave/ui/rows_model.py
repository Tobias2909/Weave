"""Rows handed to QML that change where they stand.

A view handed a new list throws every card away and builds them all again,
its pictures with them. Changed row by row, a card lives as long as what it
shows does: a new one is put in, one that is over is taken out, and one whose
place changed is moved.
"""

from __future__ import annotations

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, Property, Qt, Signal


class RowsModel(QAbstractListModel):
    """Plain dicts under the role names given, told apart by their id."""

    countChanged = Signal()

    def __init__(self, roles: tuple[str, ...], parent=None) -> None:
        super().__init__(parent)
        self._rows: list[dict] = []
        self._role_ids = {
            Qt.ItemDataRole.UserRole + index: name for index, name in enumerate(roles)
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

    def _get_count(self) -> int:
        return len(self._rows)

    count = Property(int, _get_count, notify=countChanged)

    def rows(self) -> list[dict]:
        return list(self._rows)

    def _tally(self) -> tuple:
        """What `countChanged` stands for, compared before and after."""
        return (len(self._rows),)

    def show(self, rows: list[dict]) -> None:
        """Make the rows these, in this order, by changing as little as there
        is to change."""
        before = self._tally()
        self._change(rows)
        if self._tally() != before:
            self.countChanged.emit()

    def _change(self, rows: list[dict]) -> None:
        wanted = {row["id"] for row in rows}
        for index in reversed(range(len(self._rows))):
            if self._rows[index]["id"] not in wanted:
                self.beginRemoveRows(QModelIndex(), index, index)
                del self._rows[index]
                self.endRemoveRows()

        for index, row in enumerate(rows):
            if not (index < len(self._rows) and self._rows[index]["id"] == row["id"]):
                held = next((at for at in range(index + 1, len(self._rows))
                             if self._rows[at]["id"] == row["id"]), None)
                if held is None:
                    self.beginInsertRows(QModelIndex(), index, index)
                    self._rows.insert(index, row)
                    self.endInsertRows()
                    continue
                self.beginMoveRows(QModelIndex(), held, held, QModelIndex(), index)
                self._rows.insert(index, self._rows.pop(held))
                self.endMoveRows()
            if self._rows[index] != row:
                self._rows[index] = row
                self.dataChanged.emit(self.index(index), self.index(index))

        # Only reachable when the same id was handed over twice, which would
        # otherwise leave the copy hanging off the end.
        if len(self._rows) > len(rows):
            self.beginRemoveRows(QModelIndex(), len(rows), len(self._rows) - 1)
            del self._rows[len(rows):]
            self.endRemoveRows()
