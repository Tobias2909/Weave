"""The threads work is done on, and who keeps them until they end."""

import contextlib
import io
import threading
import time
import unittest

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread, Signal

from weave.worker import Crew, Worker

_app = QCoreApplication.instance() or QCoreApplication([])


class Waits(Worker):
    """At it until it is let go or told to stop."""

    done = Signal(str)

    def __init__(self, key="yt:a", parent=None):
        super().__init__(parent)
        self.key = key
        self.go = threading.Event()

    def work(self):
        while not self.go.wait(0.005):
            if self.cancelled:
                return
        self.done.emit(self.key)


class TheCrew(unittest.TestCase):
    def setUp(self):
        self.owner = QObject()
        self.crew = Crew(self.owner)
        self.addCleanup(self.crew.shutdown)

    def until(self, true, seconds=3.0):
        limit = time.monotonic() + seconds
        while not true() and time.monotonic() < limit:
            _app.processEvents()
            _app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            time.sleep(0.002)
        return true()

    def test_one_that_has_ended_is_handed_back_to_qt(self):
        """Kept for as long as the window, every song and every video left a
        thread behind it."""
        for turn in range(5):
            one = Waits(f"yt:{turn}", self.owner)
            self.crew.start("song", one)
            one.go.set()
        self.assertTrue(self.until(lambda: not self.owner.findChildren(QThread)))
        self.assertEqual(self.crew.on("song"), [])

    def test_its_answer_is_heard_before_it_goes(self):
        said = []
        one = Waits(parent=self.owner)
        one.done.connect(said.append)
        self.crew.start("song", one)
        one.go.set()
        self.assertTrue(self.until(lambda: not self.owner.findChildren(QThread)))
        self.assertEqual(said, ["yt:a"])

    def test_it_knows_what_is_being_asked_already(self):
        self.crew.start("next", Waits("yt:b", self.owner))
        self.assertTrue(self.crew.asking("next", "yt:b"))
        self.assertFalse(self.crew.asking("next", "yt:c"))
        self.assertFalse(self.crew.asking("song", "yt:b"))

    def test_one_told_to_stop_is_off_the_job_and_still_waited_for(self):
        one = Waits(parent=self.owner)
        self.crew.start("song", one)
        self.crew.cancel("song")
        self.assertEqual(self.crew.on("song"), [])
        self.crew.shutdown()
        self.assertTrue(one.isFinished())

    def test_nothing_starts_once_it_is_shut_down(self):
        self.crew.shutdown()
        one = Waits(parent=self.owner)
        self.assertFalse(self.crew.start("song", one))
        self.assertFalse(one.isRunning())


class AnExceptionNobodyExpected(unittest.TestCase):
    def test_a_look_up_that_breaks_says_so_as_a_failure(self):
        """Left to end quietly, the song stayed at "Loading" for good."""
        from unittest import mock

        from weave import audio, video
        from weave.config import Config

        cfg = Config(raw={})
        for made, asked in (
                (audio._Resolver(cfg, "yt:a", "u", False), "weave.audio.resolve_address"),
                (audio._VideoResolver(cfg, "yt:a", "u"), "weave.audio.resolve_video"),
                (video._Finder(cfg, "yt:a", "u", 1080, False), "weave.video.resolve_watch")):
            with self.subTest(asked=asked):
                said = []
                made.failed.connect(lambda key, why, said=said: said.append((key, why)))
                with mock.patch(asked, side_effect=ValueError("odd")), \
                        contextlib.redirect_stderr(io.StringIO()):
                    made.run()
                self.assertEqual(said, [("yt:a", "ValueError: odd")])


if __name__ == "__main__":
    unittest.main()
