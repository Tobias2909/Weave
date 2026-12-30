"""A press anywhere but the box being typed into takes the typing away from it.

A card, a row of the sidebar or a tab takes no focus of its own, so the search
box kept it through all of them and the space bar meant for the music typed
spaces into it. Two watches see every press, the window's over the page and
one over the bar above it, which is not inside the page. The walk calls what
they call; this holds both to calling it, since only a real pointer can show
that they do, and offscreen there is none.
"""

import re
import unittest
from pathlib import Path

QML = Path(__file__).resolve().parent.parent / "weave" / "qml"


def block_named(text: str, name: str) -> str:
    """The item carrying this objectName, from its opening brace to the
    brace that closes it."""
    at = text.index(f'objectName: "{name}"')
    start = text.rindex("{", 0, at)
    depth = 0
    for index in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start:index + 1]
    raise AssertionError(f"{name} never closes")


class BothWatchesLetGo(unittest.TestCase):
    def setUp(self):
        self.page = block_named((QML / "Main.qml").read_text(), "pressWatch")
        self.bar = block_named((QML / "TopBar.qml").read_text(), "barPressWatch")

    def test_the_watch_over_the_page(self):
        self.assertIn("root.letGoOfTyping(point.scenePosition)", self.page)

    def test_the_watch_over_the_bar(self):
        self.assertIn("host.letGoOfTyping(point.scenePosition)", self.bar)

    def test_neither_takes_the_press_for_itself(self):
        # A watch that grabbed the press would take it from the card under it.
        for name, block in (("pressWatch", self.page), ("barPressWatch", self.bar)):
            self.assertIn("PointHandler", block)
            self.assertIsNone(re.search(r"\bMouseArea\b|\bTapHandler\b|grabPermissions", block),
                              name)


if __name__ == "__main__":
    unittest.main()
