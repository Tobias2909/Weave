"""What a card says once its video was watched, or left partway.

Both reach the window from mpv while a page is on screen, so the point here is
that the card hears about it and not only the database.
"""

import json
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import wave
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject

from tests.support import scratch_db
from weave.config import Config
from weave.player.mpv import Player
from weave.ui.bridge import Bridge
from weave.ui.names import SEARCH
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


@unittest.skipUnless(shutil.which("mpv"), "needs mpv")
class SkippingThroughAPlaylistInARealPlayer(unittest.TestCase):
    """Four videos one after another, each left at another point, the way a
    playlist is gone through in an evening. mpv keeps no place of its own for
    any but the one it is closed on."""

    LONG = 100

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        self.sock = home / "mpv.sock"
        sound = home / "sound.wav"
        with wave.open(str(sound), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(1)
            out.setframerate(8000)
            out.writeframes(b"\x80" * 8000 * self.LONG)
        # Every address opens the one file, and is still what mpv says it plays.
        script = home / "stand_in.lua"
        script.write_text('mp.add_hook("on_load", 5, function() '
                          f'mp.set_property("stream-open-filename", "{sound}") end)\n')
        self.urls = [f"https://www.youtube.com/watch?v={c * 11}" for c in "abcd"]
        mpv = subprocess.Popen(
            ["mpv", "--no-config", "--idle=yes", "--no-video", "--ao=null", "--ytdl=no",
             "--no-terminal", f"--script={script}", f"--input-ipc-server={self.sock}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(mpv.wait, 5)
        self.addCleanup(mpv.terminate)
        self.player = Player(Config(raw={"player": {"ipc_socket": str(self.sock)}}))
        self.watched, self.places = [], []
        self.player.watched.connect(lambda key, share: self.watched.append(
            (key[-1], round(share, 1))))
        self.player.left.connect(lambda key, at, length: self.places.append(
            (key[-1], round(at / length, 1))))
        self.wait(self.sock.exists, "mpv's socket")

    def wait(self, for_it, what):
        deadline = time.monotonic() + 15
        while not for_it():
            self.assertLess(time.monotonic(), deadline, f"waited too long for {what}")
            _app.processEvents()
            time.sleep(0.02)

    def say(self, *command):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.connect(str(self.sock))
            sock.sendall(json.dumps({"command": command, "request_id": 1}).encode() + b"\n")
            buffer = b""
            while True:
                buffer += sock.recv(65536)
                for line in buffer.split(b"\n"):
                    if line.strip() and json.loads(line).get("request_id") == 1:
                        return json.loads(line).get("data")

    def at(self, letter, second):
        """The video playing, moved to a second, and seen there by Weave."""
        watcher = self.player._watcher
        self.wait(lambda: str(watcher._key or "").endswith(letter)
                  and watcher._first_pos is not None and watcher._duration, letter)
        self.say("seek", second, "absolute+exact")
        self.wait(lambda: (watcher._last_pos or 0) >= second, f"{letter} at {second}")

    def test_each_is_kept_or_counted_by_how_far_it_got(self):
        self.player.start()
        self.addCleanup(self.player.stop)
        self.say("loadfile", self.urls[0], "replace")
        for url in self.urls[1:]:
            self.say("loadfile", url, "append")
        self.at("a", 50)
        self.say("playlist-next")
        self.at("b", 78)
        self.say("playlist-next")
        self.at("c", 78)
        self.say("playlist-prev")
        self.at("b", 5)
        self.say("set_property", "playlist-pos", 3)
        self.at("d", 80)
        self.say("quit")
        self.wait(lambda: self.places and self.places[-1][0] == "d", "the last one's place")
        self.assertEqual(self.watched, [("b", 0.8)])
        self.assertEqual(self.places, [("a", 0.5), ("b", 0.8), ("c", 0.8), ("b", 0.1),
                                       ("d", 0.8)])


if __name__ == "__main__":
    unittest.main()
