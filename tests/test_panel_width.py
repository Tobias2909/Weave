"""Dragging the Now playing panel's edge, which used to stutter.

Every step of a drag set the width on the window, and the width was announced
with the same signal as everything shown in the panel. So each step read the
whole video again three dozen times over, the description marked up each time,
and wrote the width to the database, all on the thread that draws. With
anything else busy in the application, the edge fell behind the pointer.

The width now has a signal of its own and is said once, when the edge is let
go; while it is held the panel follows the pointer by itself.
"""

import re
import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject

from . import support

_app = QCoreApplication.instance() or QCoreApplication([])
PANEL = Path(__file__).resolve().parent.parent / "weave" / "qml" / "DetailPanel.qml"


def make_bridge(test):
    from weave.ui.bridge import Bridge

    bridge = Bridge.__new__(Bridge)
    QObject.__init__(bridge)
    bridge._db = support.scratch_db(test)
    bridge._panel_width = 380
    return bridge


class TheWidth(unittest.TestCase):
    def setUp(self):
        from weave.ui.bridge import Bridge

        self.bridge = make_bridge(self)
        self.set = lambda width: Bridge.setPanelWidth(self.bridge, width)
        self.said = []
        self.bridge.panelWidthChanged.connect(lambda: self.said.append("width"))
        self.bridge.detailChanged.connect(lambda: self.said.append("detail"))

    def test_is_said_on_its_own_signal_and_not_the_panels(self):
        self.set(450)
        self.assertEqual(self.said, ["width"])
        self.assertEqual(self.bridge.panelWidth, 450)

    def test_is_kept_for_the_next_start(self):
        self.set(450)
        self.assertEqual(self.bridge._db.get_int("panel_width", 0), 450)

    def test_the_same_width_again_says_and_writes_nothing(self):
        self.set(380)
        self.assertEqual(self.said, [])
        self.assertEqual(self.bridge._db.get_int("panel_width", 0), 0)

    def test_stays_within_what_the_panel_can_be(self):
        self.set(9000)
        self.assertEqual(self.bridge.panelWidth, 560)
        self.set(10)
        self.assertEqual(self.bridge.panelWidth, 300)


class TheEdge(unittest.TestCase):
    """Only a real pointer can drag it, and offscreen there is none, so this
    holds the edge to what was measured on a real window: a step of the drag
    asks the application for nothing."""

    def setUp(self):
        text = PANEL.read_text()
        at = text.index('objectName: "panelEdgeDrag"')
        start = text.rindex("DragHandler {", 0, at)
        depth, end = 0, start
        for end in range(start, len(text)):
            depth += {"{": 1, "}": -1}.get(text[end], 0)
            if depth == 0 and end > start + len("DragHandler"):
                break
        self.handler = text[start:end + 1]

    def test_a_step_follows_the_pointer_without_the_application(self):
        step = re.search(r"onCentroidChanged:(.*?)(?=\n            on|\Z)", self.handler, re.S)
        self.assertIsNotNone(step)
        self.assertNotIn("App.", step.group(1))
        self.assertNotIn("onTranslationChanged", self.handler)

    def test_the_width_is_handed_over_when_it_is_let_go(self):
        let_go = re.search(r"onActiveChanged:(.*?)(?=\n            on|\Z)", self.handler, re.S)
        self.assertIsNotNone(let_go)
        self.assertIn("App.setPanelWidth", let_go.group(1))


if __name__ == "__main__":
    unittest.main()
