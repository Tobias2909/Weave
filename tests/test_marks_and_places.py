"""What a card says once its video was watched, or left partway.

Both reach the window from mpv while a page is on screen, so the point here is
that the card hears about it and not only the database.
"""

import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject

from tests.support import scratch_db
from weave.config import Config
from weave.ui.bridge import SEARCH, Bridge
from weave.ui.feed_model import FeedModel

_app = QCoreApplication.instance() or QCoreApplication([])

KEY = "yt:aaaaaaaaaaa"


def make(case):
    bridge = Bridge.__new__(Bridge)
    # Whole enough to have signals, which is how a card hears about any of it.
    QObject.__init__(bridge)
    bridge._db = scratch_db(case)
    bridge._cfg = Config(raw={})
    bridge._model = FeedModel(bridge._db, Path("/nonexistent"))
    bridge._view_kind = SEARCH
    bridge._search_scope = "youtube"
    bridge._detail_key = ""
    bridge._web_results = bridge._db.decorate([
        {"ext_id": ext_id, "title": "A result", "duration_s": 100}
        for ext_id in ("aaaaaaaaaaa", "bbbbbbbbbbb")])
    bridge._model.show(bridge._web_results)
    bridge._set_status = lambda *_a, **_k: None
    return bridge


class OnTheResultsOfASearch(unittest.TestCase):
    """These rows are held in memory, so nothing reads them again by itself."""

    def setUp(self):
        self.bridge = make(self)

    def watched(self):
        return [self.bridge._model.row_at(index)["watched"] for index in range(2)]

    def test_a_mark_made_by_hand_reaches_the_card_and_leaves_it_again(self):
        Bridge.markWatched(self.bridge, KEY)
        self.assertEqual(self.watched(), [True, False])
        Bridge.markUnwatched(self.bridge, KEY)
        self.assertEqual(self.watched(), [False, False])

    def test_and_so_does_one_from_mpv(self):
        Bridge._on_watched(self.bridge, KEY, 0.9)
        self.assertEqual(self.watched(), [True, False])

    def test_the_panel_hears_about_the_video_it_shows(self):
        heard = []
        self.bridge.detailChanged.connect(lambda: heard.append(True))
        Bridge.markWatched(self.bridge, KEY)
        self.assertEqual(heard, [])
        self.bridge._detail_key = KEY
        Bridge.markUnwatched(self.bridge, KEY)
        self.assertEqual(heard, [True])


class LeftPartway(unittest.TestCase):
    def setUp(self):
        self.bridge = make(self)

    def bar(self):
        return self.bridge._model.row_at(0)["progress"]

    def test_the_place_is_kept_and_the_card_says_so(self):
        Bridge._on_left(self.bridge, KEY, 40.0, 100.0)
        self.assertEqual(self.bridge._db.video_position(KEY), (40.0, 100.0))
        self.assertEqual(self.bar(), 0.4)
        self.bridge._model.show(self.bridge._web_results)
        self.assertEqual(self.bar(), 0.4)

    def test_a_look_is_not_a_place(self):
        Bridge._on_left(self.bridge, KEY, 12.0, 100.0)
        self.assertIsNone(self.bridge._db.video_position(KEY))
        self.assertEqual(self.bar(), 0.0)

    def test_one_that_was_as_good_as_finished_has_none_left(self):
        Bridge._on_left(self.bridge, KEY, 40.0, 100.0)
        Bridge._on_watched(self.bridge, KEY, 0.86)
        Bridge._on_left(self.bridge, KEY, 97.0, 100.0)
        self.assertIsNone(self.bridge._db.video_position(KEY))
        self.assertEqual(self.bar(), 0.0)


if __name__ == "__main__":
    unittest.main()
