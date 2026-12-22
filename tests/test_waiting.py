"""mpv waiting for a stream that has not begun.

mpv is played by a server on a socket of its own, which writes down what it is
told and says what a real one says back. What a real one does with it was
measured against one, and is what the answers here are copied from.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication, QObject
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QLocalServer

from weave.player import waiting
from weave.player.waiting import Box, Waiting, address, box_events, clock_events, clock_text

_app = QCoreApplication.instance() or QCoreApplication([])

URL = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
KEY = "yt:aaaaaaaaaaa"
SIZE = {"w": 1920, "h": 1080, "mt": 0, "mb": 0, "ml": 0, "mr": 0}


def until(answer, seconds=5):
    ends = time.monotonic() + seconds
    while not answer() and time.monotonic() < ends:
        _app.processEvents()
        time.sleep(0.002)
    return bool(answer())


class Mpv(QObject):
    """As much of mpv as is talked to."""

    def __init__(self, where: Path):
        super().__init__()
        self.told, self.line = [], None
        self.server = QLocalServer(self)
        self.server.newConnection.connect(self._arrived)
        assert self.server.listen(str(where))

    def _arrived(self):
        self.line = self.server.nextPendingConnection()
        self.line.readyRead.connect(self._read)

    def _read(self):
        while self.line.canReadLine():
            self.told.append(json.loads(bytes(self.line.readLine().data()))["command"])

    def says(self, **message):
        self.line.write(json.dumps(message).encode() + b"\n")
        self.line.flush()

    def prop(self, name, data):
        self.says(event="property-change", name=name, data=data)

    def words(self, *start):
        return [one for one in self.told if isinstance(one, list) and one[:len(start)] == [*start]]

    def drawn(self, number):
        found = [one for one in self.told if isinstance(one, dict) and one.get("id") == number]
        return found[-1] if found else None

    def close(self):
        if self.line is not None:
            self.line.disconnectFromServer()
        self.server.close()


class Player:
    def __init__(self, where):
        self.socket_path, self.played, self.hints = where, [], []

    def play(self, url, twitch_login=None, live=False):
        self.played.append((url, live))
        return True

    def expect(self, live):
        self.hints.append(live)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="weave-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp.name})
        patch.start()
        self.addCleanup(patch.stop)
        self.mpv = Mpv(self.root / "mpv.sock")
        self.addCleanup(self.mpv.close)
        self.player = Player(self.root / "mpv.sock")


class TheWait(Case):
    def setUp(self):
        super().setUp()
        # Words cannot be drawn without an application that has a screen, which
        # the tests share a process without, so the picture is left blank here
        # and looked at in a process of its own further down.
        blank = QImage(16, 9, QImage.Format.Format_RGB32)
        for patch in (mock.patch.object(waiting.PictureMaker, "_fetch", lambda _self: None),
                      mock.patch.object(waiting, "compose", lambda *_a: blank)):
            patch.start()
            self.addCleanup(patch.stop)
        self.makers = []
        self.wait = Waiting(self.player, self.launch)
        self.addCleanup(self.wait.stop)
        self.over, self.shown = [], []
        self.wait.over.connect(lambda *said: self.over.append(said))
        self.wait.shown.connect(self.shown.append)

    def launch(self, worker):
        self.makers.append(worker)
        worker.work()
        return True

    def clock(self):
        return (self.mpv.drawn(waiting.CLOCK_ID) or {}).get("data", "")

    def begin(self, starts_in=600, show=True):
        self.assertTrue(self.wait.begin(KEY, "aaaaaaaaaaa", URL, "Launch window", "Orbital",
                                        None if starts_in is None
                                        else int(time.time()) + starts_in))
        self.assertTrue(until(lambda: len(self.mpv.words("observe_property")) == 3))
        if show:
            self.mpv.prop("osd-dimensions", SIZE)
            self.mpv.prop("path", self.player.played[0][0])
            self.assertTrue(until(lambda: self.shown))

    def test_the_picture_is_handed_over_and_held_with_the_time_on_it(self):
        self.begin()
        url, live = self.player.played[0]
        self.assertTrue(url.startswith("edl://!no_chapters;%") and url.endswith(",0,86400"))
        # Told as something live, so it never counts as a video watched.
        self.assertTrue(live)
        self.assertTrue(until(lambda: self.mpv.drawn(waiting.CLOCK_ID)))
        self.assertTrue(self.mpv.words("set_property", "pause", True))
        self.assertTrue(self.mpv.words(
            "set_property", "file-local-options/save-position-on-quit", False))
        self.assertRegex(self.mpv.drawn(waiting.CLOCK_ID)["data"], r"\}(10:00|9:5\d)$")

    def test_let_run_by_the_hand_over_it_is_held_again(self):
        self.begin()
        self.mpv.told.clear()
        self.mpv.prop("pause", False)
        self.assertTrue(until(lambda: self.mpv.words("set_property", "pause", True)))

    def test_what_played_before_is_not_taken_for_another_video(self):
        self.begin(show=False)
        self.mpv.prop("path", "https://www.youtube.com/watch?v=zzzzzzzzzzz")
        until(lambda: self.over, 0.1)
        self.assertEqual(self.over, [])

    def test_once_it_is_on_the_stream_takes_the_pictures_place(self):
        self.begin()
        picture = self.wait._picture
        self.assertTrue(picture.exists())
        self.wait.go()
        self.wait.go()
        self.assertTrue(until(lambda: self.mpv.words("loadfile")))
        self.assertEqual(self.mpv.words("loadfile"), [
            ["loadfile", URL, "replace"], ["loadfile", self.player.played[0][0], "append"]])
        self.assertTrue(self.mpv.words("set_property", "pause", False))
        self.mpv.prop("path", URL)
        self.mpv.says(event="playback-restart")
        self.assertTrue(until(lambda: self.over))
        self.assertEqual(self.over, [(KEY, "on")])
        self.assertTrue(until(lambda: self.mpv.words("playlist-remove", 1)))
        self.assertEqual((self.wait.key, picture.exists(), self.player.hints), ("", False, [True]))

    def test_one_that_will_not_open_is_tried_again_and_not_for_ever(self):
        self.wait._again.setInterval(10)
        self.begin()
        picture = self.player.played[0][0]
        self.wait.go()
        for tries in range(1, waiting.TRIES + 1):
            self.assertTrue(until(
                lambda n=tries: len(self.mpv.words("loadfile", URL, "replace")) == n))
            self.mpv.prop("path", URL)
            self.mpv.prop("path", picture)
            self.assertTrue(until(lambda: not self.wait._swapping))
        until(lambda: False, 0.1)
        self.wait.go()
        self.assertEqual(len(self.mpv.words("loadfile", URL, "replace")), waiting.TRIES)
        self.assertTrue(until(lambda: "would not open" in self.clock()))
        self.assertEqual(self.over, [])

    def test_another_video_ends_it_and_is_not_left_standing(self):
        self.begin()
        self.mpv.told.clear()
        self.mpv.prop("path", "https://www.youtube.com/watch?v=zzzzzzzzzzz")
        self.assertTrue(until(lambda: self.over))
        self.assertEqual(self.over, [(KEY, "other")])
        self.assertTrue(until(lambda: self.mpv.words("set_property", "pause", False)))

    def test_closing_mpv_ends_it(self):
        self.begin()
        self.mpv.close()
        self.assertTrue(until(lambda: self.over))
        self.assertEqual(self.over, [(KEY, "closed")])

    def test_an_mpv_that_never_comes_is_given_up_on(self):
        self.mpv.close()
        with mock.patch.object(waiting, "PATIENCE_S", 0.3):
            self.wait.begin(KEY, "aaaaaaaaaaa", URL, "Launch window", "Orbital", None)
            self.assertTrue(until(lambda: self.over))
        self.assertEqual(self.over, [(KEY, "failed")])

    def test_a_start_that_moves_moves_the_clock_and_one_called_off_says_so(self):
        self.begin()
        self.wait.set_start(int(time.time()) + 7300)
        self.assertTrue(until(lambda: "2:0" in self.clock()))
        self.wait.say("The stream was called off")
        self.assertTrue(until(lambda: self.clock().endswith("called off")))

    def test_weave_closing_says_that_nothing_will_come(self):
        self.begin()
        self.wait.leave()
        self.assertTrue(until(lambda: len(self.mpv.words("show-text")) == 2))
        self.assertIn("Weave was closed", self.mpv.words("show-text")[-1][1])
        self.assertEqual(self.over, [])

    def test_a_second_one_takes_the_first_ones_place(self):
        self.begin()
        first = self.wait._picture
        self.wait.begin("yt:bbbbbbbbbbb", "bbbbbbbbbbb", "u", "Second", "", None)
        self.assertEqual((self.wait.key, first.exists(), self.over),
                         ("yt:bbbbbbbbbbb", False, []))


class TheBox(Case):
    def setUp(self):
        super().setUp()
        self.box = Box(self.player.socket_path)
        self.addCleanup(self.box.hide)
        self.box.show("Starts in 5 minutes", "Workshop {\\b1} stream", "#32e0cd")
        self.assertTrue(until(lambda: self.mpv.words("observe_property", 2)))
        self.mpv.prop("osd-dimensions", SIZE)
        self.assertTrue(until(lambda: self.mpv.drawn(waiting.BOX_ID)))

    def test_it_takes_the_button_only_under_the_pointer(self):
        self.mpv.prop("mouse-pos", {"x": 1000, "y": 700, "hover": True})
        until(lambda: False, 0.05)
        self.assertEqual(self.mpv.words("enable-section"), [])
        self.mpv.prop("mouse-pos", {"x": 300, "y": 100, "hover": True})
        self.assertTrue(until(lambda: self.mpv.words("enable-section", "weave-box")))
        self.mpv.prop("mouse-pos", {"x": 300, "y": 400, "hover": True})
        self.assertTrue(until(lambda: self.mpv.words("disable-section", "weave-box")))

    def test_a_click_on_it_takes_it_away(self):
        self.mpv.says(event="client-message", args=["weave-box"])
        self.assertTrue(until(lambda: self.box._line is None))
        self.assertTrue(until(lambda: self.mpv.drawn(waiting.BOX_ID)["format"] == "none"))

    def test_it_goes_by_itself(self):
        self.assertLessEqual(self.box._gone.interval(), 10_000)
        self.box._gone.start(10)
        self.assertTrue(until(lambda: self.box._line is None))

    def test_a_title_cannot_write_in_the_language_it_is_drawn_in(self):
        said = self.mpv.drawn(waiting.BOX_ID)["data"].split("\n")[-1]
        self.assertTrue(said.endswith("Workshop \\{\\\u2060b1\\} stream"), said)


PICTURES = """
import json
from PySide6.QtGui import QColor, QGuiApplication, QImage
app = QGuiApplication([])
from weave.player.waiting import compose
green = QImage(1280, 720, QImage.Format.Format_RGB32)
green.fill(QColor(0, 200, 0))
sheet = compose(green, "A title " * 60, "Somebody")
at = lambda x, y, of=sheet: of.pixelColor(x, y).green()
brightest = max(sheet.pixelColor(x, y).red() for x in range(700, 1200) for y in range(620, 665))
print(json.dumps([[sheet.width(), sheet.height()], at(960, 350), at(561, 131), brightest,
                  at(960, 350, compose(None, "t", "c"))]))
"""


class WhichMpvCanWait(Case):
    def player_with(self, command, ipc="auto"):
        from weave.config import Config
        from weave.player import mpv

        with mock.patch.object(mpv, "resolve_command", lambda _cfg: command):
            return mpv.Player(Config(raw={"player": {"command": "auto", "ipc_socket": ipc}}))

    def test_one_with_a_socket_to_talk_to(self):
        self.assertTrue(self.player_with(["/home/user/.local/bin/mpv-ff2mpv-single.sh"]).can_wait)
        self.assertTrue(self.player_with(["/usr/bin/mpv"], "/run/mpv.sock").can_wait)
        self.assertFalse(self.player_with(["/usr/bin/mpv"]).can_wait)
        self.assertFalse(self.player_with(None).can_wait)

    def test_a_queueing_mpv_is_told_by_the_wrappers_flag(self):
        player = self.player_with(["/home/user/.local/bin/mpv-ff2mpv-single.sh"])
        self.assertFalse(player.adds_instead())
        (self.root / "mpv-ff2mpv.queue").touch()
        self.assertTrue(player.adds_instead())


class NoMpv(unittest.TestCase):
    def test_a_box_with_nobody_there_is_no_error(self):
        box = Box(Path("/nowhere/at/all.sock"))
        box.show("Live now", "x")
        self.assertTrue(until(lambda: box._line is None))


class Drawing(unittest.TestCase):
    def test_the_clock(self):
        self.assertEqual([clock_text(left) for left in (0, 9, 252, 3600, 7384)],
                         ["0:00", "0:09", "4:12", "1:00:00", "2:03:04"])

    def test_it_stands_on_the_picture_wherever_the_window_puts_it(self):
        self.assertIn("\\pos(960,840)\\fs210", clock_events(60, SIZE))
        # A window twice as wide as the picture needs, with bands at its sides.
        wide = {"w": 2560, "h": 720, "ml": 640, "mr": 640, "mt": 0, "mb": 0}
        self.assertIn("\\pos(1280,560)\\fs140", clock_events(60, wide))

    def test_the_box_grows_with_the_window(self):
        self.assertIn("l 760 0 760 132", box_events("a", "b", SIZE))
        self.assertIn("l 1520 0 1520 264", box_events("a", "b", {"w": 3840, "h": 2160}))

    def test_the_accent_is_written_the_other_way_round(self):
        self.assertIn("&HCDE032&", box_events("a", "b", SIZE, "#32e0cd"))

    def test_the_address_counts_bytes(self):
        self.assertEqual(address(Path("/tmp/ü.png")), "edl://!no_chapters;%11%/tmp/ü.png,0,86400")

    def test_the_picture_is_made_with_and_without_one(self):
        said = subprocess.run([sys.executable, "-c", PICTURES], capture_output=True, text=True,
                              cwd=Path(__file__).resolve().parent.parent, timeout=60,
                              env={**os.environ, "QT_QPA_PLATFORM": "offscreen"}, check=False)
        self.assertEqual(said.returncode, 0, said.stderr)
        size, card, corner, title, without = json.loads(said.stdout)
        self.assertEqual(size, [1920, 1080])
        self.assertGreater(card, 190)
        # Its corners are round, so what is there is the dark ground.
        self.assertLess(corner, 150)
        self.assertGreater(title, 250)
        self.assertLess(without, 40)


if __name__ == "__main__":
    unittest.main()
