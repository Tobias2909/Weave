"""The colours: choosing, making, sharing and deleting them."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Property, QUrl, Slot

from ... import palette, themes
from .signals import Signals


class ThemesArea(Signals):
    """The colours of the window."""

    def attach_theme(self, theme) -> None:
        """Given after construction, like the player, since the window's own
        theme object is built beside the bridge rather than by it."""
        self._theme = theme

    def _get_own_themes(self) -> list:
        """The themes that were made here, by the name they were given.

        These are the ones that can be thrown away. What ships with the
        application cannot be, and a file is read for its name rather than
        having the file name shown, since one is a name and the other is where
        it happens to live.
        """
        found = []
        for path in sorted(themes.user_dir().glob("*.toml")):
            loaded = themes.load_file(path)
            if loaded is not None:
                found.append(loaded.name)
        return found

    ownThemes = Property("QVariantList", _get_own_themes, notify=Signals.themesChanged)

    @Slot(str, str, str)
    def previewTheme(self, ground: str, accent: str, second: str) -> None:
        """Paint the window with the dots as they are being moved.

        Nothing is written. The file is only made when it is saved, so a theme
        can be tried for as long as it takes without leaving anything behind.
        """
        if self._theme is None:
            return
        self._theme.show_draft(palette.from_dots(ground, accent, second or None))

    @Slot()
    def stopPreview(self) -> None:
        """Put the draft down and go back to the theme that was chosen."""
        if self._theme is not None:
            self._theme.show_draft(None)

    @Slot(str, str, str, str, result=bool)
    def saveTheme(self, name: str, ground: str, accent: str, second: str) -> bool:
        """Write the dots out as a theme of its own, and wear it.

        It lands in the same folder a hand written theme goes in and is read
        the same way, so there is nothing special about one made here.
        """
        name = name.strip()
        if not name or self._theme is None:
            self._set_notice("A theme needs a name", clear_after_s=4)
            return False
        made = palette.from_dots(ground, accent, second or None)
        target = themes.user_dir() / f"{themes.file_name(name)}.toml"
        try:
            themes.user_dir().mkdir(parents=True, exist_ok=True)
            target.write_text(palette.as_toml(name, made), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not save the theme, {exc}", clear_after_s=6)
            return False
        self._theme.show_draft(None)
        self._theme.reload()
        self._theme.select(name)
        self.themesChanged.emit()
        self._set_notice(f"Saved {name}", clear_after_s=4)
        return True

    @Slot(str, str, result=bool)
    def exportTheme(self, name: str, where: str) -> bool:
        """Copy a theme out, so it can be handed to somebody.

        A theme is a file with nothing in it but colours, so sharing one is
        copying it. Nothing is rewritten on the way out.
        """
        source = self._theme_file(name)
        if source is None:
            self._set_notice(f"Could not find {name}", clear_after_s=5)
            return False
        target = Path(self._local_path(where))
        if target.is_dir():
            # Named after the theme rather than after the file it happens to
            # live in, since what ships is not named after itself and nobody
            # receiving dark.toml would know it is called Weave Dark.
            target = target / f"{themes.file_name(name)}.toml"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not write it, {exc}", clear_after_s=6)
            return False
        self._set_notice(f"Copied {name} to {target}", clear_after_s=6)
        return True

    @staticmethod
    def _theme_file(name: str) -> Path | None:
        """The file a theme is written in, found by the name it goes by.

        Searched rather than worked out from the name. What ships is not named
        after itself on disk, Weave Dark being dark.toml, so building the file
        name from the theme name finds nothing for half the list.
        """
        for folder in (themes.user_dir(), themes.builtin_dir()):
            for path in sorted(folder.glob("*.toml")):
                loaded = themes.load_file(path)
                if loaded is not None and loaded.name == name:
                    return path
        return None

    @Slot(str, result=bool)
    def importTheme(self, where: str) -> bool:
        """Take a theme somebody else made and keep it with your own.

        It is read before it is kept, so a file that is not a theme is refused
        with what was wrong with it rather than landing in the folder and
        turning up broken in the list.
        """
        source = Path(self._local_path(where))
        loaded = themes.load_file(source) if source.is_file() else None
        if loaded is None:
            self._set_notice("That is not a theme file", clear_after_s=5)
            return False
        if loaded.problems:
            # A file that cannot be read at all comes back looking like a
            # theme, with every role filled in from the fallback, and only the
            # list of problems says otherwise. So anything with a problem is
            # refused rather than kept and shown as a theme that is mostly not
            # the one it claims to be.
            self._set_notice(f"That is not a theme file, {loaded.problems[0]}",
                             clear_after_s=6)
            return False
        target = themes.user_dir() / f"{themes.file_name(loaded.name)}.toml"
        try:
            themes.user_dir().mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not keep it, {exc}", clear_after_s=6)
            return False
        if self._theme is not None:
            self._theme.reload()
        self.themesChanged.emit()
        self._set_notice(f"Took in {loaded.name}", clear_after_s=5)
        return True

    @staticmethod
    def _local_path(where: str) -> str:
        """A path as typed, or as a file address dropped in from elsewhere."""
        where = (where or "").strip()
        if where.startswith("file://"):
            return QUrl(where).toLocalFile()
        return str(Path(where).expanduser())

    @Slot(str, result=bool)
    def deleteTheme(self, name: str) -> bool:
        """Throw away a theme that was made here. What ships is left alone."""
        target = themes.user_dir() / f"{themes.file_name(name)}.toml"
        if not target.exists():
            self._set_notice("That theme is not one of yours", clear_after_s=4)
            return False
        target.unlink()
        if self._theme is not None:
            self._theme.reload()
        self.themesChanged.emit()
        self._set_notice(f"Threw away {name}", clear_after_s=4)
        return True
