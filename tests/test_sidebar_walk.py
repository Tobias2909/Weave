"""Turning the wheel over the sidebar, and what a page change reads.

Every notch used to open its page. Turned quickly that was a page a notch,
each built, read and asked for, and the window ran seconds behind the hand.
"""
import time
import unittest

from PySide6.QtCore import QCoreApplication, QObject, QTimer

from weave.config import Config
from weave.ui.bridge import (ALL, BOX, HISTORY, MUSIC, PLAYLIST, RECOMMENDED, SETTINGS,
                             WALK_REST_MS, Bridge)

from .support import scratch_db

_app = QCoreApplication.instance() or QCoreApplication([])


def make(test):
    bridge = Bridge.__new__(Bridge)
    QObject.__init__(bridge)
    bridge._db = scratch_db(test)
    bridge._cfg = Config(raw={})
    bridge._video = None
    bridge._get_videos_in_weave = lambda: True
    bridge._view_kind, bridge._view_id = ALL, -1
    bridge._view_channel = bridge._view_playlist = ""
    bridge._music_list = None
    bridge._groups_read = None
    bridge.groupsChanged.connect(bridge._forget_groups)
    bridge._walk_to = None
    bridge._walk_timer = QTimer(bridge)
    bridge._walk_timer.setSingleShot(True)
    bridge._walk_timer.setInterval(WALK_REST_MS)
    bridge._walk_timer.timeout.connect(bridge._open_walked_to)
    bridge.viewChanged.connect(bridge.sidebarChanged)
    bridge.opened = []

    def opened(kind, view_id=-1, channel_key="", playlist_id="", music=None):
        # What `_set_view` does first and what it leaves behind, without the
        # reading that opening a page is.
        bridge._walk_to = None
        bridge._view_kind, bridge._view_id = kind, view_id
        bridge._view_playlist = playlist_id
        bridge.opened.append((kind, view_id, playlist_id))
        bridge.viewChanged.emit()
    bridge._set_view = opened
    return bridge


def wait(ready, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not ready():
        _app.processEvents()
        time.sleep(0.005)
    return ready()


class TurningTheWheel(unittest.TestCase):
    def test_only_the_page_it_rests_on_is_opened(self):
        bridge = make(self)
        for _ in range(3):
            bridge.stepSelection(1)
        self.assertEqual(bridge.opened, [])
        self.assertTrue(wait(lambda: bridge.opened))
        self.assertEqual(bridge.opened, [(MUSIC, -1, "")])

    def test_the_mark_goes_along_at_once(self):
        bridge = make(self)
        said = []
        bridge.sidebarChanged.connect(lambda: said.append(bridge.sidebarKind))
        for _ in range(3):
            bridge.stepSelection(1)
        self.assertEqual(said, [RECOMMENDED, HISTORY, MUSIC])
        # The window itself is still where it was.
        self.assertEqual(bridge.viewKind, ALL)

    def test_there_and_back_opens_nothing_else(self):
        bridge = make(self)
        bridge.stepSelection(1)
        bridge.stepSelection(-1)
        self.assertTrue(wait(lambda: bridge.opened))
        self.assertEqual(bridge.opened, [(ALL, -1, "")])

    def test_it_walks_boxes_and_playlists_by_what_they_are(self):
        bridge = make(self)
        box = bridge._db.create_box("Later")
        bridge._db.replace_playlists([{"ext_id": "PLone", "title": "One"},
                                      {"ext_id": "PLtwo", "title": "Two"}])
        seen = []
        bridge.sidebarChanged.connect(lambda: seen.append(
            (bridge.sidebarKind, bridge.sidebarId, bridge.sidebarPlaylist)))
        for _ in range(6):
            bridge.stepSelection(1)
        self.assertEqual(seen[3:], [(BOX, box, ""), (PLAYLIST, -1, "PLone"),
                                    (PLAYLIST, -1, "PLtwo")])
        self.assertTrue(wait(lambda: bridge.opened))
        self.assertEqual(bridge.opened, [(PLAYLIST, -1, "PLtwo")])

    def test_turning_on_at_the_end_does_not_put_off_the_last_page(self):
        bridge = make(self)
        for _ in range(len(bridge._selectable())):
            bridge.stepSelection(1)
        self.assertEqual(bridge.sidebarKind, SETTINGS)
        bridge._walk_timer.stop()
        bridge.stepSelection(1)
        self.assertFalse(bridge._walk_timer.isActive())

    def test_a_page_opened_meanwhile_is_not_left_again(self):
        # A press on a row, or a key, while the wheel was still on its way.
        bridge = make(self)
        del bridge._set_view
        bridge.stepSelection(1)
        said = []
        bridge.sidebarChanged.connect(lambda: said.append(bridge.sidebarKind))
        # The page showing, which there is nothing to do for but the mark.
        bridge._set_view(ALL, -1)
        self.assertEqual(said, [ALL])
        self.assertFalse(wait(lambda: bridge.viewKind != ALL, WALK_REST_MS * 3 / 1000))


class WhatAPageChangeReads(unittest.TestCase):
    def test_the_groups_are_counted_once_however_often_they_are_read(self):
        bridge = make(self)
        counted = []
        real = bridge._db.unwatched_total
        bridge._db.unwatched_total = lambda: counted.append(1) or real()
        for _ in range(12):
            bridge._get_groups()
        self.assertEqual(len(counted), 1)
        bridge.groupsChanged.emit()
        bridge._get_groups()
        self.assertEqual(len(counted), 2)

    def test_they_are_said_to_have_changed_only_when_they_have(self):
        bridge = make(self)
        bridge._get_groups()
        said = []
        bridge.groupsChanged.connect(lambda: said.append(1))
        bridge._count_groups_again()
        self.assertEqual(said, [])
        bridge._db.create_group("New")
        bridge._count_groups_again()
        self.assertEqual(said, [1])
        self.assertEqual([row["name"] for row in bridge._get_groups()], ["Feed", "New"])


if __name__ == "__main__":
    unittest.main()
