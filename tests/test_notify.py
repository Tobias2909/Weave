"""What is sent to the desktop, and which sound is played with it."""

import tempfile
import unittest
from unittest import mock
from pathlib import Path

from weave import notify


class TheCall(unittest.TestCase):
    def words(self, *args, **kwargs):
        return notify.command(*args, **kwargs)[-8:]

    def test_an_alarm_stays_and_has_its_button(self):
        app, number, _icon, heading, body, actions, hints, runs_out = self.words(
            "Starts in 5 minutes", "Launch window", button=("gotit", "Got it"), stays=True)
        self.assertEqual((app, number, heading, body), ("'Weave'", "uint32 0",
                                                        "'Starts in 5 minutes'", "'Launch window'"))
        self.assertEqual((actions, runs_out), ("['gotit', 'Got it']", "int32 0"))
        self.assertIn("<byte 2>", hints)

    def test_a_quiet_one_goes_by_itself(self):
        *_rest, actions, hints, runs_out = self.words("Live now", "Launch window")
        self.assertEqual((actions, runs_out), ("@as []", "int32 -1"))
        self.assertIn("<byte 1>", hints)

    def test_a_title_cannot_reach_out_of_its_quotes_or_bring_a_picture(self):
        body = self.words("x", "It's <img src='http://a/b'> \\ & more\nthan a line")[4]
        self.assertEqual(body, "'It\\'s &lt;img src=\\'http://a/b\\'&gt; \\\\ &amp; more than a line'")

    def test_the_number_is_read_out_of_the_answer(self):
        self.assertEqual(notify.number_in("(uint32 41,)\n"), 41)
        self.assertEqual(notify.number_in("Error: nobody there"), 0)


class Asked:
    """The gdbus process, which answers only once it is waited for."""

    def __init__(self, _parent):
        self.finished = self
        self._then = None

    def connect(self, then):
        self._then = then

    def start(self, *_call):
        pass

    def waitForFinished(self, _ms):
        self._then()

    def readAllStandardOutput(self):
        return b"(uint32 7,)"

    def deleteLater(self):
        pass


class OnTheWayOut(unittest.TestCase):
    def test_one_whose_number_has_not_come_back_is_still_taken_down(self):
        closed = []
        with mock.patch.object(notify.Notifier, "_listen", return_value=True), \
                mock.patch.object(notify, "QProcess", Asked), \
                mock.patch.object(notify, "QDBusInterface"), \
                mock.patch.object(notify, "Q_ARG", side_effect=lambda _kind, value: value), \
                mock.patch.object(notify.QMetaObject, "invokeMethod",
                                  side_effect=lambda *args: closed.append(args[-1])):
            one = notify.Notifier()
            one._able = True
            one.show("alarm", "Title", "Body")
            one.shutdown()
        self.assertEqual(closed, [7])


class TheSound(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="weave-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def theme(self, name):
        path = self.root / "data/sounds" / name / "stereo" / "alarm-clock-elapsed.oga"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"")
        return path

    def found(self):
        return notify.alarm_file([self.root / "data"], self.root / "config")

    def test_the_theme_chosen_comes_first(self):
        self.theme("ocean")
        chosen = self.theme("mine")
        (self.root / "config").mkdir()
        (self.root / "config/kdeglobals").write_text("[Sounds]\nTheme=mine\n")
        self.assertEqual(self.found(), chosen)

    def test_any_theme_will_do_and_none_is_no_error(self):
        self.assertIsNone(self.found())
        only = self.theme("something")
        self.assertEqual(self.found(), only)


if __name__ == "__main__":
    unittest.main()
