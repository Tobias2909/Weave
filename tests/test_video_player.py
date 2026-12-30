"""Videos played in the window rather than in mpv.

The player's own logic, against an engine that records what it was told and
lets a test say what mpv reported back, the way the music's tests do it. What
the picture really does was measured in a real window before this was written.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEventLoop, QObject, QTimer, Signal

from tests.support import scratch_db
from tests import test_audio as music
from weave.config import Config
from weave.engine_libmpv import CURRENT
from weave.sources.sponsorblock import Segment
from weave.video import (CAPTION_LANGUAGE_STATE, CAPTIONS_STATE, CORNER_WIDTH_DEFAULT,
                         CORNER_WIDTH_LEAST, QUALITY_STATE, RESUME_FROM_S, SPONSOR_STATE,
                         WATCH_SORT, VideoPlayer, ceiling_for, choose_caption, parse_extras,
                         resolve_watch, watch_format)

_app = QCoreApplication.instance() or QCoreApplication([])


def video(name, live=False):
    return {"key": f"yt:{name}", "title": name, "channel": "somebody",
            "url": f"https://www.youtube.com/watch?v={name}", "live": live,
            "thumbnail": "", "channelId": "", "channelKey": ""}


class FakeEngine(QObject):
    positionChanged = Signal(float)
    durationChanged = Signal(float)
    pausedChanged = Signal(bool)
    idleChanged = Signal(bool)
    bufferingChanged = Signal(bool)
    started = Signal(str)
    ended = Signal(str)
    gone = Signal(str)
    videoChanged = Signal(bool)
    eofChanged = Signal(bool)
    surfaceWanted = Signal()

    def __init__(self):
        super().__init__()
        self.calls = []

    def only(self, kind):
        return [call for call in self.calls if call[0] == kind]

    def ensure(self):
        self.calls.append(("ready",))
        return True

    def set_volume(self, volume):
        self.calls.append(("volume", volume))

    def set_video(self, wanted):
        self.calls.append(("video", wanted))

    def load(self, url, start=None, video=None, subtitle=""):
        self.calls.append(("load", url, start, video))
        if subtitle:
            self.calls.append(("caption", subtitle))

    def show_subtitle(self, url, title="", lang=""):
        self.calls.append(("caption", url))

    def set_subtitle_place(self, percent):
        self.calls.append(("caption place", percent))

    def set_pause(self, paused):
        self.calls.append(("pause", paused))

    def set_speed(self, speed):
        self.calls.append(("speed", speed))

    def seek(self, seconds):
        self.calls.append(("seek", seconds))

    def cached_ranges(self):
        return list(self.spans)

    spans = ()

    def stop(self):
        self.calls.append(("stop",))

    def quit(self):
        self.calls.append(("quit",))


class _Base(unittest.TestCase):
    def setUp(self):
        self.db = scratch_db(self)
        self.engine = FakeEngine()
        self.player = VideoPlayer(Config(raw={}), self.db, engine=self.engine)
        self.finding = []
        # Finding a video is a subprocess. Every test here answers for it, by
        # putting what it would have found where a second look finds it.
        original = self.player._start_current

        def start(again=False):
            entry = self.player._current()
            self.finding.append(entry.get("key"))
            # Everything up to the finder, which is not started.
            self.player._addresses.put(f"{entry.get('key')}@{self.player._height()}",
                                       f"https://picture.example/{entry.get('key')} "
                                       f"https://sound.example/{entry.get('key')}")
            original(again)
        self.player._start_current = start
        self.watched = []
        self.player.watched.connect(lambda key, progress: self.watched.append((key, progress)))
        self.stops = []
        self.player.stopped.connect(lambda: self.stops.append(True))

    def keys(self):
        return [entry["key"] for entry in self.player.queue]

    def playing(self):
        return self.player.track.get("key")


class WaitingForAStream(_Base):
    """An announced stream holds the queue's place with nothing loaded, and is
    played there once it is on."""

    def setUp(self):
        super().setUp()
        self.starts, self.overs = [], []
        self.player.started.connect(self.starts.append)
        self.player.waitOver.connect(lambda key, why: self.overs.append((key, why)))

    def wait(self, name="s", starts_at=5_000):
        self.player.wait_for(video(name), starts_at)

    def begins(self):
        """mpv begins on the address, and has a first frame."""
        self.engine.started.emit(CURRENT)
        self.engine.idleChanged.emit(False)
        self.assertEqual(self.starts, [], "an address begun on may still fail")
        self.engine.videoChanged.emit(True)

    def test_nothing_is_loaded_and_the_time_is_known(self):
        self.wait()
        self.assertEqual((self.keys(), self.engine.only("load"), self.finding[1:]),
                         (["yt:s"], [], []))
        player = self.player
        self.assertEqual((player.waiting, player.waitingKey, player.waitingStart),
                         (True, "yt:s", 5_000))
        self.assertEqual((player.playing, player.isLive, player.loading, self.starts, self.stops),
                         (False, False, False, [], []))
        player.set_start(6_000)
        self.assertEqual(player.waitingStart, 6_000)
        player.say("The stream was called off")
        self.assertEqual((player.waitingStart, player.waitingWords),
                         (0, "The stream was called off"))

    def test_once_it_is_on_it_plays_and_the_picture_stays_until_then(self):
        self.wait()
        self.player.go()
        self.assertEqual(self.engine.only("load")[-1][1], "https://sound.example/yt:s")
        self.assertEqual((self.player.waiting, self.player.waitingWords, self.player.isLive),
                         (True, "Opening the stream", True))
        self.begins()
        self.assertEqual((self.starts, self.overs), (["yt:s"], [("yt:s", "on")]))
        self.assertEqual((self.player.waiting, self.player.playing, self.player.isLive),
                         (False, True, True))
        self.assertNotIn("waiting", self.player.track)
        # Heard again, as every look at the database says it.
        self.player.go()
        self.assertEqual(len(self.engine.only("load")), 1)

    def test_the_picture_stays_until_the_first_frame(self):
        """The sound is there a moment sooner, and what the picture gave way
        to then was the small one of the card."""
        for ends in (lambda: self.engine.videoChanged.emit(True),
                     lambda: self.engine.positionChanged.emit(7106.0),
                     lambda: self.player.play_now(video("a")),
                     self.player.stop):
            self.engine.videoChanged.emit(False)
            self.wait()
            self.assertTrue(self.player.waitingPicture)
            self.player.go()
            self.engine.started.emit(CURRENT)
            # A broadcast's own clock, which does not begin at nothing.
            self.engine.positionChanged.emit(7100.0)
            self.assertEqual(
                (self.player.waiting, self.player.waitingPicture, self.player.waitingWords),
                (False, True, "Opening the stream"))
            self.engine.positionChanged.emit(7101.0)
            self.assertTrue(self.player.waitingPicture)
            ends()
            self.assertFalse(self.player.waitingPicture)
            self.player.stop()

    def test_one_already_over_is_played_as_a_video(self):
        self.wait()
        self.player.go(live=False)
        self.begins()
        self.assertFalse(self.player.isLive)

    def test_a_player_made_just_now_saying_it_was_idle_ends_nothing(self):
        """Said about the time before it was given the stream, and said late."""
        self.wait()
        self.player.go()
        self.engine.started.emit(CURRENT)
        for idle in (True, False):
            self.engine.idleChanged.emit(idle)
        # Nor does the end of what was there before it.
        self.engine.ended.emit("stop")
        self.assertEqual((self.player.waitingWords, self.player._again.isActive()),
                         ("Opening the stream", False))
        self.engine.positionChanged.emit(0.2)
        self.assertEqual((self.player.waiting, self.starts), (False, ["yt:s"]))

    def test_the_player_is_made_ready_before_there_is_anything_to_play(self):
        """What the first video is drawn through takes a while to build."""
        self.wait()
        self.assertTrue(self.player._ready.isActive())
        self.player._ready.timeout.emit()
        self.assertEqual((self.engine.only("ready"), self.engine.only("load")), ([("ready",)], []))
        # Not once the window is closing, which would make a second one.
        self.player.shutdown()
        self.assertFalse(self.player._ready.isActive())

    def test_one_that_will_not_open_is_tried_again_and_not_for_ever(self):
        self.wait()
        ways = (lambda: self.player._on_failed("yt:s", "This live event will begin shortly"),
                lambda: self.player._on_gone("yt:s"),
                lambda: (self.engine.started.emit(CURRENT), self.engine.ended.emit("error")),
                lambda: self.engine.gone.emit("no player"))
        for number, fail in enumerate(ways, 1):
            self.player.go()
            self.assertEqual(self.player._tries, number)
            fail()
            self.assertEqual((self.player.waiting, self.player.isLive, self.player.loading),
                             (True, False, False), number)
            # Asked for again meanwhile, the next try still waits its turn.
            self.player.go()
            self.assertEqual(self.player._tries, number)
            self.player._again.stop()
        self.player.go()
        self.assertEqual((self.player._tries, self.player.waitingWords),
                         (4, "The stream would not open"))
        self.assertEqual((self.starts, self.overs), ([], []))

    def test_another_video_ends_it_and_it_leaves_the_queue(self):
        self.player.add_item(video("a"))
        self.wait()
        self.player.add_item(video("b"))
        self.player.play_list([video("c"), video("d")])
        self.assertEqual(self.keys(), ["yt:a", "yt:c", "yt:d", "yt:b"])
        self.assertEqual((self.playing(), self.overs), ("yt:c", [("yt:s", "other")]))
        self.assertFalse(self.player.waiting)

    def test_a_second_stream_takes_the_first_ones_place(self):
        self.wait("s")
        self.wait("t")
        self.assertEqual((self.keys(), self.player.waitingKey, self.overs),
                         (["yt:t"], "yt:t", [("yt:s", "other")]))
        self.wait("t")
        self.assertEqual(self.keys(), ["yt:t"])

    def test_the_same_stream_pressed_once_it_is_on_is_that_stream(self):
        self.wait()
        self.player.play_now(video("s", live=True))
        self.assertEqual((self.keys(), self.overs), (["yt:s"], [("yt:s", "on")]))

    def test_taken_away_it_is_over(self):
        self.wait()
        self.player.stop()
        self.assertEqual((self.keys(), self.overs), ([], [("yt:s", "closed")]))
        self.wait("t")
        self.player.add_item(video("a"))
        self.player.removeFromQueue(0)
        self.assertEqual((self.playing(), self.overs[1:]), ("yt:a", [("yt:t", "closed")]))
        self.assertEqual(self.stops, [], "nothing had played, so no music comes back for it")

    def test_the_video_before_it_stops_and_its_last_words_are_not_the_streams(self):
        self.player.play_now(video("a"))
        self.engine.started.emit(CURRENT)
        self.wait()
        self.assertEqual((self.engine.calls[-1], len(self.stops)), (("stop",), 1))
        for _ in range(2):
            self.engine.positionChanged.emit(77.0)
            self.engine.eofChanged.emit(True)
            self.assertEqual((self.player.waiting, self.player.seconds), (True, 0.0))
            self.player.go()
        self.assertEqual(self.starts, ["yt:a"])

    def test_the_controls_have_nothing_to_move(self):
        self.wait()
        before = list(self.engine.calls)
        self.player.toggle()
        self.player.setPaused(False)
        self.player.nudgeSeek(1)
        self.player.setQuality(720)
        self.assertFalse(self.player.holdFast(True))
        self.assertEqual((self.engine.calls, self.player.seconds), (before, 0.0))


class TheQueue(_Base):
    def test_the_first_press_plays_it(self):
        self.player.play_now(video("a"))
        self.assertEqual(self.keys(), ["yt:a"])
        self.assertEqual(self.playing(), "yt:a")
        self.assertEqual(self.engine.only("load")[-1][1:],
                         ("https://sound.example/yt:a", None, "https://picture.example/yt:a"))

    def test_a_press_while_one_plays_goes_in_straight_after_it_and_plays(self):
        """What was playing stays above it as played, and is not played again
        once the new one ends."""
        self.player.play_now(video("a"))
        self.player.add_item(video("c"))
        self.player.play_now(video("b"))
        self.assertEqual(self.keys(), ["yt:a", "yt:b", "yt:c"])
        self.assertEqual(self.playing(), "yt:b")
        self.assertEqual(self.player.queueIndex, 1)

    def test_a_playlist_is_played_from_the_one_pressed_with_the_rest_after_it(self):
        self.player.play_now(video("x"))
        self.player.play_list([video("a"), video("b"), video("c")])
        self.assertEqual(self.keys(), ["yt:x", "yt:a", "yt:b", "yt:c"])
        self.assertEqual(self.playing(), "yt:a")

    def test_play_next_and_add_to_queue(self):
        self.player.play_now(video("a"))
        self.player.add_item(video("z"))
        self.player.add_item(video("b"), play_next=True)
        self.assertEqual(self.keys(), ["yt:a", "yt:b", "yt:z"])
        self.assertEqual(self.playing(), "yt:a")

    def test_adding_to_nothing_plays_it(self):
        self.player.add_item(video("a"))
        self.assertEqual(self.playing(), "yt:a")

    def test_moving_and_taking_out_keep_the_one_playing(self):
        self.player.play_list([video("a"), video("b"), video("c"), video("d")])
        self.player.jumpTo(2)
        self.player.moveInQueue(3, 0)
        self.assertEqual(self.keys(), ["yt:d", "yt:a", "yt:b", "yt:c"])
        self.assertEqual(self.playing(), "yt:c")
        self.player.removeFromQueue(0)
        self.assertEqual(self.playing(), "yt:c")
        self.assertEqual(self.player.queueIndex, 2)

    def test_a_row_dropped_on_another_takes_its_place(self):
        """Dragging a row down landed it one short of where it was let go,
        and by a single row it did not move at all."""
        self.player.play_list([video("a"), video("b"), video("c"), video("d")])
        self.player.moveInQueue(0, 1)
        self.assertEqual(self.keys(), ["yt:b", "yt:a", "yt:c", "yt:d"])
        self.player.moveInQueue(0, 3)
        self.assertEqual(self.keys(), ["yt:a", "yt:c", "yt:d", "yt:b"])
        self.assertEqual(self.playing(), "yt:a")
        self.player.moveInQueue(0, 4)
        self.assertEqual(self.keys(), ["yt:a", "yt:c", "yt:d", "yt:b"])

    def test_the_one_playing_taken_out_keeps_where_it_was(self):
        self.player.play_list([video("a"), video("b")])
        self.engine.durationChanged.emit(1000.0)
        self.engine.positionChanged.emit(300.0)
        self.player.removeFromQueue(0)
        self.assertEqual(self.playing(), "yt:b")
        self.assertEqual(self.db.video_position("yt:a")[0], 300.0)

    def test_the_length_of_the_queue_is_said_with_it(self):
        said = []
        self.player.queueChanged.connect(lambda: said.append(self.player.queueLength))
        self.player.play_now(video("a"))
        self.player.add_item(video("b"))
        self.assertEqual(said[-1], 2)

    def test_the_place_is_said_ten_times_a_second_at_most(self):
        """mpv reports every frame, and each report had the whole bar worked
        out again."""
        self.player.play_now(video("a"))
        self.engine.durationChanged.emit(1000.0)
        said = []
        self.player.progressChanged.connect(lambda: said.append(self.player.seconds))
        for frame in range(120):
            self.engine.positionChanged.emit(10.0 + frame / 60)
        self.assertLessEqual(len(said), 21)
        self.assertAlmostEqual(self.player.seconds, 10.0 + 119 / 60)

    def test_the_chapters_are_not_said_again_as_it_plays(self):
        self.player.play_now(video("a"))
        self.player._chapters["yt:a"] = ({"title": "One", "start": 0.0, "end": 9.0},)
        said = []
        self.player.chaptersChanged.connect(lambda: said.append(len(self.player.chapters)))
        self.engine.durationChanged.emit(100.0)
        self.assertEqual(said, [1])
        self.engine.positionChanged.emit(5.0)
        self.assertEqual(said, [1])

    def test_clear_keeps_only_the_one_playing(self):
        self.player.play_list([video("a"), video("b"), video("c")])
        self.player.next()
        self.player.clearQueue()
        self.assertEqual(self.keys(), ["yt:b"])
        self.assertEqual(self.playing(), "yt:b")

    def test_stop_empties_it_and_says_so(self):
        self.player.play_now(video("a"))
        self.player.stop()
        self.assertEqual(self.keys(), [])
        self.assertEqual(self.stops, [True])
        self.assertIn(("stop",), self.engine.calls)


class TheEnd(_Base):
    def test_the_end_of_one_plays_the_next(self):
        self.player.play_list([video("a"), video("b")])
        self.player._dur = 100.0
        self.engine.eofChanged.emit(True)
        self.assertEqual(self.playing(), "yt:b")
        self.assertEqual(self.stops, [])
        self.assertIn(("yt:a", 1.0), self.watched)

    def test_the_end_of_the_last_holds_its_frame_and_says_it_has_stopped(self):
        """The music comes back here, and nothing else plays."""
        self.player.play_now(video("a"))
        self.player._dur = 100.0
        self.engine.eofChanged.emit(True)
        self.assertTrue(self.player.ended)
        self.assertEqual(self.stops, [True])
        self.assertEqual(self.keys(), ["yt:a"], "the queue is kept to look at")

    def test_play_again_starts_it_over(self):
        self.player.play_now(video("a"))
        self.engine.eofChanged.emit(True)
        self.player.replay()
        self.assertFalse(self.player.ended)
        self.assertEqual(self.engine.only("seek")[-1], ("seek", 0.0))


class Watched(_Base):
    def test_watched_at_the_share_mpv_uses_and_only_once(self):
        self.player.play_now(video("a"))
        self.engine.durationChanged.emit(100.0)
        self.engine.positionChanged.emit(84.0)
        self.assertEqual(self.watched, [])
        self.engine.positionChanged.emit(85.0)
        self.engine.positionChanged.emit(90.0)
        self.assertEqual(self.watched, [("yt:a", 0.85)])

    def test_a_broadcast_is_never_watched(self):
        self.player.play_now(video("live", live=True))
        self.engine.durationChanged.emit(100.0)
        self.engine.positionChanged.emit(99.0)
        self.engine.eofChanged.emit(True)
        self.assertEqual(self.watched, [])


class WhereItWasLeft(_Base):
    def test_it_starts_again_where_it_was_left(self):
        self.db.set_video_position("yt:a", 300.0, 1200.0)
        self.player.play_now(video("a"))
        self.assertEqual(self.engine.only("load")[-1][2], 300.0)

    def test_a_look_is_not_a_watch(self):
        self.db.set_video_position("yt:a", RESUME_FROM_S - 1, 1200.0)
        self.player.play_now(video("a"))
        self.assertIsNone(self.engine.only("load")[-1][2])

    def test_one_nearly_finished_starts_from_the_top(self):
        self.db.set_video_position("yt:a", 1100.0, 1200.0)
        self.player.play_now(video("a"))
        self.assertIsNone(self.engine.only("load")[-1][2])

    def test_where_it_is_is_kept_when_another_is_pressed(self):
        self.player.play_now(video("a"))
        self.player._dur = 1200.0
        self.player._pos = 400.0
        self.player.play_now(video("b"))
        self.assertEqual(self.db.video_position("yt:a"), (400.0, 1200.0))

    def left(self, at, how):
        """The second of three, left at this second of its hundred."""
        places = []
        self.player.placeKept.connect(lambda *place: places.append(place))
        self.player.play_list([video("a"), video("b"), video("c")])
        self.player.next()
        self.player._dur = 100.0
        self.player._pos = float(at)
        how()
        return self.watched, places, self.db.video_position("yt:b")

    def test_going_on_halfway_keeps_its_place_and_says_so(self):
        self.assertEqual(self.left(50, self.player.next),
                         ([], [("yt:b", 50.0, 100.0)], (50.0, 100.0)))

    def test_going_on_near_the_end_counts_as_watched(self):
        self.db.set_video_position("yt:b", 40.0, 100.0)
        self.assertEqual(self.left(78, self.player.next), ([("yt:b", 0.78)], [], None))

    def test_so_does_picking_a_later_one_from_the_queue(self):
        self.assertEqual(self.left(78, lambda: self.player.jumpTo(2))[0], [("yt:b", 0.78)])

    def test_going_back_does_not(self):
        for how in (self.player.previous, lambda: self.player.jumpTo(0)):
            self.player.stop()
            self.assertEqual(self.left(78, how)[::2], ([], (78.0, 100.0)))

    def test_nor_does_closing_it(self):
        self.assertEqual(self.left(78, self.player.stop)[::2], ([], (78.0, 100.0)))

    def test_watching_it_through_forgets_where_it_was(self):
        self.db.set_video_position("yt:a", 300.0, 100.0)
        self.player.play_now(video("a"))
        self.player._dur = 100.0
        self.engine.eofChanged.emit(True)
        self.assertIsNone(self.db.video_position("yt:a"))

    def test_a_time_asked_for_wins(self):
        """A link's own time, or the second the page was left at."""
        self.db.set_video_position("yt:a", 300.0, 1200.0)
        self.player.play_now(video("a"), at_s=42.0)
        self.assertEqual(self.engine.only("load")[-1][2], 42.0)


class TheControls(_Base):
    def test_the_volume_is_its_own_and_is_kept(self):
        self.player.setVolume(35)
        self.assertEqual(self.db.get_int("video_volume", 0), 35)
        again = VideoPlayer(Config(raw={}), self.db, engine=FakeEngine())
        self.assertEqual(again.volume, 35)

    def test_the_size_of_the_corner_is_kept(self):
        self.assertEqual(self.player.cornerWidth, CORNER_WIDTH_DEFAULT)
        self.player.setCornerWidth(520)
        self.player.setCornerWidth(20)
        self.assertEqual(self.player.cornerWidth, CORNER_WIDTH_LEAST, "never a speck")
        self.player.setCornerWidth(520)
        again = VideoPlayer(Config(raw={}), self.db, engine=FakeEngine())
        self.assertEqual(again.cornerWidth, 520)

    def test_mute_gives_the_level_back(self):
        self.player.setVolume(40)
        self.player.toggleMute()
        self.assertEqual(self.player.volume, 0)
        self.player.toggleMute()
        self.assertEqual(self.player.volume, 40)

    def test_a_started_report_says_which(self):
        heard = []
        self.player.started.connect(heard.append)
        self.player.play_now(video("a"))
        self.engine.started.emit(CURRENT)
        self.assertEqual(heard, ["yt:a"])


def caption(code, auto=False, name=None):
    return {"code": code, "name": name or code, "auto": auto,
            "url": f"https://captions.example/{code}{'-auto' if auto else ''}.vtt"}


# The tagged lines of one resolve, shaped as yt-dlp prints them for a video
# offered up to 1440p with a storyboard, two uploaded captions and YouTube's
# own in English, translated into another language too.
RESOLVED = "\n".join([
    "https://picture.example/a", "https://sound.example/a", "NA", "{}",
    "weave-height:1080",
    'weave-formats:[{"format_id": "sb1", "height": 90, "vcodec": "none", "width": 160,'
    ' "rows": 5, "columns": 5, "fps": 0.2, "fragments": [{"url": "https://sb.example/L2/M0"}]},'
    ' {"format_id": "sb0", "height": 180, "vcodec": "none", "width": 320, "rows": 3,'
    ' "columns": 3, "fps": 0.2, "fragments": [{"url": "https://sb.example/L3/M0"},'
    ' {"url": "https://sb.example/L3/M1"}]},'
    ' {"format_id": "251", "vcodec": "none"},'
    ' {"format_id": "247", "height": 720, "vcodec": "vp9", "width": 1280},'
    ' {"format_id": "136", "height": 720, "vcodec": "avc1", "width": 1280},'
    ' {"format_id": "271", "height": 1440, "vcodec": "vp9", "width": 2560}]',
    'weave-captions:[{"ext": "vtt", "name": "German",'
    ' "url": "https://www.youtube.com/api/timedtext?v=a&lang=de&fmt=vtt"},'
    ' {"ext": "vtt", "name": "English (United Kingdom)",'
    ' "url": "https://www.youtube.com/api/timedtext?v=a&lang=en-GB&fmt=vtt"}]',
    'weave-auto:[{"ext": "vtt", "name": "English (Original)",'
    ' "url": "https://www.youtube.com/api/timedtext?v=a&kind=asr&lang=en&fmt=vtt"},'
    ' {"ext": "vtt", "name": "English",'
    ' "url": "https://www.youtube.com/api/timedtext?v=a&kind=asr&lang=en&fmt=vtt"},'
    ' {"ext": "vtt", "name": "French",'
    ' "url": "https://www.youtube.com/api/timedtext?v=a&kind=asr&lang=en&tlang=fr&fmt=vtt"}]',
])


class WhatRidesAlong(unittest.TestCase):
    def test_heights_storyboard_and_captions_come_out_of_the_one_call(self):
        found = parse_extras(RESOLVED)
        self.assertEqual(found["height"], 1080)
        self.assertEqual(found["heights"], [1440, 720])
        board = found["storyboard"]
        self.assertEqual((board["width"], board["columns"], board["rows"]), (320, 3, 3))
        self.assertEqual(board["sheets"], ["https://sb.example/L3/M0", "https://sb.example/L3/M1"])
        self.assertEqual([(one["code"], one["name"], one["auto"]) for one in found["captions"]],
                         [("en-GB", "English (United Kingdom)", False), ("de", "German", False),
                          ("en", "English", True)])

    def test_premium_quality_fetched_and_offered(self):
        found = parse_extras(
            "weave-height:1080\nweave-note:1080p60 Premium\n"
            'weave-formats:[{"format_id": "303", "format_note": "1080p60", "height": 1080,'
            ' "vcodec": "vp9"}, {"format_id": "721", "format_note": "1080p60 Premium",'
            ' "height": 1080, "vcodec": "av01.0.09M.08"}, {"format_id": "302",'
            ' "format_note": "720p60", "height": 720, "vcodec": "vp9"}]')
        self.assertIs(found["premium"], True)
        self.assertEqual((found["heights"], found["premium_heights"]), ([1080, 720], [1080]))
        plain = parse_extras(RESOLVED)
        self.assertNotIn("premium", plain)
        self.assertNotIn("premium_heights", plain)

    def test_a_video_with_none_of_it_plays_without_it(self):
        found = parse_extras("https://picture.example/a\nNA\n{}\nweave-height:NA\n"
                             "weave-formats:NA\nweave-captions:NA\nweave-auto:NA")
        self.assertEqual(found, {"heights": [], "captions": []})

    def test_a_past_broadcast_whose_chat_was_kept(self):
        found = parse_extras('weave-captions:[{"url": "https://www.youtube.com/watch?v=a",'
                             ' "video_id": "a", "ext": "json",'
                             ' "protocol": "youtube_live_chat_replay"}]')
        self.assertIs(found.get("chat_replay"), True)
        self.assertEqual(found["captions"], [], "and it is no caption")
        self.assertNotIn("chat_replay", parse_extras(RESOLVED))

    def test_the_tagged_lines_are_not_taken_for_chapters_or_facts(self):
        from weave import chapters
        from weave.audio import parse_facts
        self.assertEqual(chapters.parse(RESOLVED), ())
        self.assertEqual(parse_facts(RESOLVED), {})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ABroadcastsPresent(_Base):
    """How far behind its present a paused broadcast is, and the way back."""

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        patcher = mock.patch("weave.video.time.monotonic", self.clock)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.player.setSpeed(1.5)
        self.player.play_now(video("live", live=True))
        self.engine.idleChanged.emit(False)
        self.engine.started.emit(CURRENT)
        self.engine.pausedChanged.emit(False)
        self.engine.positionChanged.emit(10.0)

    def look(self, seconds, at=None):
        self.clock.now += seconds
        if at is not None:
            self.engine.positionChanged.emit(at)
        self.player._look_at_live()

    def test_it_plays_at_its_own_pace_whatever_the_last_one_did(self):
        self.assertEqual(self.engine.only("speed")[-1], ("speed", 1.0))
        self.assertEqual(self.player.speed, 1.5, "kept for the next video")

    def test_paused_it_falls_behind_by_the_time_paused(self):
        self.look(1, at=11.0)
        self.assertEqual(self.player.behindLive, 0)
        self.player.setPaused(True)
        self.look(3)
        self.assertEqual(self.player.behindLive, 0, "a moment is not worth saying")
        self.look(27)
        self.assertEqual(self.player.behindLive, 30)
        self.player.setPaused(False)
        self.look(10, at=21.0)
        self.assertEqual(self.player.behindLive, 30, "playing on keeps the distance")

    def test_a_jump_of_its_own_clock_while_playing_is_no_time_lost(self):
        self.player.setPaused(True)
        self.look(20)
        self.player.setPaused(False)
        self.look(1, at=11.0)
        self.assertEqual(self.player.behindLive, 20)
        self.look(1, at=400.0)
        self.assertEqual(self.player.behindLive, 20)
        self.look(1, at=4.0)
        self.assertEqual(self.player.behindLive, 20)
        self.look(1, at=5.0)
        self.assertEqual(self.player.behindLive, 20)

    def test_back_to_live_seeks_when_what_was_fetched_reaches_it(self):
        self.player.setPaused(True)
        self.look(30)
        self.engine.spans = [(0.0, 42.5)]
        self.player.goLive()
        self.assertEqual(self.engine.only("seek")[-1], ("seek", 41.5))
        self.assertEqual(self.engine.only("pause")[-1], ("pause", False))
        self.assertEqual(self.player.behindLive, 0)
        self.assertEqual(self.finding, ["yt:live"], "nothing fetched again")
        self.look(5, at=41.6)
        self.look(1, at=42.6)
        self.assertEqual(self.player.behindLive, 0)

    def test_otherwise_it_is_opened_afresh_and_plays(self):
        self.player.setPaused(True)
        self.look(400)
        self.engine.spans = [(0.0, 160.0)]
        self.player.goLive()
        self.assertEqual(self.finding, ["yt:live", "yt:live"])
        self.assertEqual(self.engine.only("seek"), [])
        self.assertEqual(self.engine.only("load")[-1][2], None, "from its present")
        self.assertEqual(self.engine.only("pause")[-1], ("pause", False))
        self.assertEqual(self.player.behindLive, 0)

    def test_a_video_has_no_present(self):
        self.player.play_now(video("a"))
        self.engine.started.emit(CURRENT)
        self.engine.positionChanged.emit(10.0)
        self.look(60)
        self.player.goLive()
        self.assertEqual((self.player.behindLive, self.engine.only("seek")), (0, []))


class TheFetchedPart(_Base):
    def test_the_bar_shows_what_is_fetched_as_shares_of_the_video(self):
        self.player.play_now(video("a"))
        self.engine.idleChanged.emit(False)
        self.engine.durationChanged.emit(400.0)
        self.engine.spans = [(56.0, 486.0), (0.0, 10.0)]
        self.player._look_at_buffer()
        self.assertEqual(self.player.buffered, [{"at": 0.14, "to": 1.0},
                                                {"at": 0.0, "to": 0.025}])
        self.player.stop()
        self.assertEqual(self.player.buffered, [])

    def test_a_broadcast_has_no_bar_to_show_it_on(self):
        self.player.play_now(video("live", live=True))
        self.engine.idleChanged.emit(False)
        self.engine.durationChanged.emit(60.0)
        self.engine.spans = [(0.0, 60.0)]
        self.player._look_at_buffer()
        self.assertEqual(self.player.buffered, [])


class WhichCaption(unittest.TestCase):
    TRACKS = [caption("de"), caption("en-GB"), caption("en", auto=True)]

    def test_the_language_picked_last_and_the_uploaders_first(self):
        self.assertEqual(choose_caption(self.TRACKS, "de")["code"], "de")
        self.assertEqual(choose_caption(self.TRACKS, "en")["code"], "en-GB")
        self.assertEqual(choose_caption([caption("en", auto=True), caption("en-GB")], "en")["code"],
                         "en-GB", "the uploader's before YouTube's, even an exact one")

    def test_otherwise_the_videos_own_language(self):
        self.assertEqual(choose_caption(self.TRACKS, "")["code"], "en-GB")
        self.assertEqual(choose_caption(self.TRACKS, "ja")["code"], "en-GB")
        self.assertEqual(choose_caption([caption("en", auto=True)], "de")["auto"], True)

    def test_never_a_strangers_language(self):
        self.assertIsNone(choose_caption([caption("es")], "de"))
        self.assertIsNone(choose_caption([], "de"))


class TheMenusOnThePicture(_Base):
    def playing_with(self, extras, name="a", height=1440):
        self.player.setScreenHeight(height)
        self.player._extras[f"yt:{name}"] = extras
        self.player.play_now(video(name))
        self.engine.idleChanged.emit(False)

    def test_a_height_picked_fetches_the_one_playing_again_where_it_is(self):
        heard = []
        self.player.started.connect(heard.append)
        tracks = []
        self.player.trackChanged.connect(lambda: tracks.append(True))
        self.playing_with({"heights": [1440, 1080, 720]})
        self.player._fetched["yt:a@1440"] = 1440
        self.engine.started.emit(CURRENT)
        self.player._dur = 600.0
        self.player._pos = 123.0
        self.player.setPaused(True)
        tracks.clear()
        self.player.setQuality(720)
        load = self.engine.only("load")[-1]
        self.assertEqual(load[2], 123.0)
        self.assertEqual(self.engine.only("pause")[-1], ("pause", True), "paused stays paused")
        self.assertEqual(self.finding[-2:], ["yt:a", "yt:a"])
        self.engine.started.emit(CURRENT)
        self.assertEqual(heard, ["yt:a"], "the second start is not news")
        self.assertEqual(tracks, [], "the page about it stays as it is")
        self.assertEqual(self.db.get_state(QUALITY_STATE), "720")
        self.assertEqual(self.player.qualityText, "720p")

    def test_a_height_that_would_come_back_the_same_is_not_fetched_again(self):
        self.playing_with({"heights": [720, 480]})
        self.player._fetched["yt:a@1440"] = 720
        loads = len(self.engine.only("load"))
        self.player.setQuality(1080)
        self.assertEqual(len(self.engine.only("load")), loads)
        self.assertEqual(self.player._height(), 1080, "but it holds for the next video")

    def test_a_pick_is_weighed_against_what_the_one_playing_was_fetched_under(self):
        self.playing_with({"heights": [1440, 1080, 720]})
        self.player._fetched["yt:a@1440"] = 1440
        self.player.setScreenHeight(1080)
        finds = len(self.finding)
        self.player.setQuality(1080)
        self.assertEqual(len(self.finding), finds + 1,
                         "the window moved to a smaller screen while it played at 1440p")
        self.assertEqual(self.player.qualityText, "1080p")

    def test_the_screen_makes_autos_ceiling_and_a_pick_is_kept(self):
        self.player.setScreenHeight(1600)
        self.assertEqual(self.player.autoHeight, 1440)
        self.assertEqual(self.player.qualityText, "Auto", "nothing playing yet to name")
        self.player.setQuality(1080)
        again = VideoPlayer(Config(raw={}), self.db, engine=FakeEngine())
        self.assertEqual(again.quality, 1080)
        self.player.setQuality(0)
        self.assertEqual(self.db.get_state(QUALITY_STATE), "auto")

    def held(self, live=False):
        self.playing_with({})
        self.player._current()["live"] = live
        self.player._finding = False
        self.player._showing = True
        self.player._paused = False

    def test_held_down_it_plays_twice_as_fast_and_the_speed_picked_after(self):
        self.held()
        self.player.setSpeed(1.5)
        self.assertTrue(self.player.holdFast(True))
        self.assertEqual(self.engine.only("speed")[-1], ("speed", 2.0))
        self.assertTrue(self.player.holdingFast)
        self.player.holdFast(False)
        self.assertEqual(self.engine.only("speed")[-1], ("speed", 1.5))
        self.assertEqual(self.player.speed, 1.5, "the speed picked is untouched")
        self.assertTrue(self.player.playing)

    def test_held_while_paused_it_plays_and_is_paused_again_after(self):
        self.held()
        self.player.setPaused(True)
        self.player.holdFast(True)
        self.assertEqual(self.engine.only("pause")[-1], ("pause", False))
        self.player.holdFast(False)
        self.assertEqual(self.engine.only("pause")[-1], ("pause", True))

    def test_a_broadcast_or_a_video_still_on_its_way_is_not_hurried(self):
        self.held(live=True)
        self.assertFalse(self.player.holdFast(True))
        self.held()
        self.player._finding = True
        self.assertFalse(self.player.holdFast(True))
        self.assertNotIn(("speed", 2.0), self.engine.only("speed"))

    def test_a_turn_of_the_wheel_over_the_bar_moves_five_seconds(self):
        self.playing_with({})
        self.player._dur, self.player._pos = 600.0, 100.0
        self.player.nudgeSeek(2)
        self.assertEqual(self.engine.only("seek")[-1], ("seek", 110.0))
        self.player.nudgeSeek(-30)
        self.assertEqual(self.engine.only("seek")[-1], ("seek", 0.0), "not before the start")

    def menu(self):
        return [(one["label"], one["chosen"], one["playing"]) for one in self.player.qualities]

    def test_the_menu_lists_the_videos_own_heights_and_auto_says_what_it_plays(self):
        self.playing_with({"heights": [1440, 720]})
        self.player._fetched["yt:a@1440"] = 1440
        self.assertEqual(self.menu(), [("Auto (1440p)", True, False), ("1440p", False, False),
                                       ("720p", False, False)])
        self.assertEqual(self.player.qualityText, "Auto (1440p)")

    def test_auto_under_a_taller_screen_names_the_height_the_video_tops_out_at(self):
        self.playing_with({"heights": [1080, 720]})
        self.player._fetched["yt:a@1440"] = 1080
        self.assertEqual(self.player.qualityText, "Auto (1080p)")
        self.assertEqual(self.menu()[0], ("Auto (1080p)", True, False))

    def test_premium_quality_is_named_on_the_button_and_its_row(self):
        self.playing_with({"heights": [1080, 720]})
        self.player._on_found("yt:a", "https://picture", "https://sound", [], {},
                              {"asked": 1440, "height": 1080, "premium": True,
                               "heights": [1080, 720], "premium_heights": [1080]})
        self.assertEqual(self.player.qualityText, "Auto (1080p Premium)")
        self.assertEqual(self.menu(), [("Auto (1080p Premium)", True, False),
                                       ("1080p Premium", False, False), ("720p", False, False)])
        self.player.setQuality(1080)
        self.assertEqual(self.player.qualityText, "1080p Premium")
        self.assertEqual(self.menu()[1], ("1080p Premium", True, False))

    def test_a_pick_the_video_does_not_have_keeps_its_tick_and_says_what_plays(self):
        self.playing_with({"heights": [1080, 720]})
        self.player._fetched["yt:a@1440"] = 1080
        self.player.setQuality(1440)
        self.assertEqual(self.player.qualityText, "1440p (1080p)")
        self.assertEqual(self.menu(), [("Auto", False, False), ("1440p", True, False),
                                       ("1080p", False, True), ("720p", False, False)])

    def test_a_caption_picked_shows_and_the_next_video_has_it_too(self):
        self.playing_with({"captions": [caption("en", auto=True), caption("de")]})
        self.assertEqual(self.engine.only("caption"), [], "off by default")
        self.player.setCaption(1)
        self.assertEqual(self.engine.only("caption")[-1], ("caption", caption("de")["url"]))
        self.assertTrue(self.player.captionShowing)
        self.assertEqual(self.db.get_state(CAPTIONS_STATE), "on")
        self.assertEqual(self.db.get_state(CAPTION_LANGUAGE_STATE), "de")
        self.player._extras["yt:b"] = {"captions": [caption("de-AT"), caption("fr")]}
        self.player.play_now(video("b"))
        self.assertEqual(self.engine.only("caption")[-1], ("caption", caption("de-AT")["url"]),
                         "handed over with the file")
        self.player.setCaption(-1)
        self.assertEqual(self.engine.only("caption")[-1], ("caption", ""))
        self.assertFalse(self.player.captionShowing)
        self.assertEqual(self.db.get_state(CAPTIONS_STATE), "off")
        self.assertEqual(self.db.get_state(CAPTION_LANGUAGE_STATE), "de", "the language stays")

    def test_captions_on_from_the_settings(self):
        self.playing_with({"captions": [caption("en", auto=True)]})
        self.player.setCaptionsOn(True)
        self.assertEqual(self.engine.only("caption")[-1], ("caption", caption("en", True)["url"]))
        self.assertEqual([one["chosen"] for one in self.player.captions], [True])

    def test_the_frame_under_the_pointer(self):
        self.playing_with({"storyboard": {"sheets": ["s0", "s1"], "width": 320, "height": 180,
                                          "columns": 3, "rows": 3, "fps": 0.2}})
        self.player._dur = 100.0
        # One frame every five seconds, nine to a sheet.
        self.assertEqual(self.player.previewAt(0.0), {"sheet": "s0", "column": 0, "row": 0})
        self.assertEqual(self.player.previewAt(0.24), {"sheet": "s0", "column": 1, "row": 1})
        self.assertEqual(self.player.previewAt(0.5), {"sheet": "s1", "column": 1, "row": 0})
        self.assertEqual(self.player.previewAt(1.0), {"sheet": "s1", "column": 2, "row": 2})


class SponsorBlock(_Base):
    SEGMENTS = (Segment("intro", 0.0, 10.0, "intro-1", 300.0),
                Segment("sponsor", 60.0, 90.0, "sponsor-1", 300.0),
                Segment("filler", 200.0, 220.0, "filler-1", 300.0))

    def playing(self, name="a", on=True, segments=SEGMENTS):
        if on:
            self.player._sponsor_on = True
        self.player._segments[f"yt:{name}"] = segments
        self.player.play_now(video(name))
        self.engine.idleChanged.emit(False)
        self.engine.durationChanged.emit(300.0)

    def at(self, seconds):
        self.engine.positionChanged.emit(float(seconds))

    def seeks(self):
        return [call[1] for call in self.engine.only("seek")]

    def test_off_until_switched_on_and_nothing_is_asked(self):
        with mock.patch("weave.video._SegmentFinder") as finder:
            self.player.play_now(video("a"))
        finder.assert_not_called()
        self.assertEqual(self.player.segments, [])

    def test_on_it_asks_once_per_video(self):
        self.player.setSponsorBlock(True)
        self.assertEqual(self.db.get_state(SPONSOR_STATE), "on")
        with mock.patch("weave.video._SegmentFinder") as finder:
            finder.return_value.isRunning.return_value = True
            finder.return_value.key = "yt:a"
            self.player.play_now(video("a"))
            self.player.play_now(video("a"))
            self.player.play_now(video("live", live=True))
        self.assertEqual([call.args[2] for call in finder.call_args_list], ["yt:a"])

    def test_a_sponsor_is_skipped_once_with_an_undo(self):
        self.playing()
        self.at(61.0)
        self.assertEqual(self.seeks(), [90.0])
        self.assertEqual(self.player.skipNotice, "Skipped sponsor")
        self.at(61.2)
        self.assertEqual(self.seeks(), [90.0], "a late report from inside is not a second skip")
        self.player.undoSkip()
        self.assertEqual(self.seeks()[-1], 60.0)
        self.assertEqual(self.player.skipNotice, "")
        self.at(61.0)
        self.assertEqual(self.seeks()[-1], 60.0, "let play after an undo")

    def test_the_others_are_offered_with_a_button(self):
        self.playing()
        self.at(2.0)
        self.assertEqual(self.seeks(), [], "an intro is only offered")
        self.assertEqual(self.player.segmentButton, "Skip intro")
        self.player.skipSegment()
        self.assertEqual(self.seeks(), [10.0])
        self.assertEqual(self.player.skipNotice, "", "a skip pressed for is not announced")
        self.at(12.0)
        self.assertEqual(self.player.segmentButton, "")

    def test_a_kind_left_alone_is_neither_marked_nor_offered(self):
        self.player.setSegmentAction("filler", "ignore")
        self.playing()
        self.at(205.0)
        self.assertEqual(self.player.segmentButton, "")
        self.assertEqual([one["label"] for one in self.player.segments], ["Intro", "Sponsor"])
        again = VideoPlayer(Config(raw={}), self.db, engine=FakeEngine())
        self.assertEqual({one["key"]: one["action"] for one in again.sponsorCategories}["filler"],
                         "ignore")

    def test_the_bar_marks_where_they_are(self):
        self.playing()
        marks = self.player.segments
        self.assertEqual([(one["at"], one["to"]) for one in marks][1], (0.2, 0.3))
        self.assertEqual(marks[1]["colour"], "#00d400")
        self.assertEqual((marks[1]["start"], marks[1]["end"]), (60.0, 90.0),
                         "in seconds too, for a right press to land on")
        self.assertEqual(self.player.segmentAt(0.25), "Sponsor")
        self.assertEqual(self.player.segmentAt(0.5), "")

    def test_marked_on_another_cut_it_is_left_out(self):
        self.playing(segments=(Segment("sponsor", 60.0, 90.0, "old", 340.0),))
        self.at(61.0)
        self.assertEqual(self.seeks(), [])
        self.assertEqual(self.player.segments, [])

    def test_a_new_video_starts_with_nothing_let_play(self):
        self.playing()
        self.at(61.0)
        self.player.undoSkip()
        self.player._segments["yt:b"] = self.SEGMENTS
        self.player.play_now(video("b"))
        self.engine.idleChanged.emit(False)
        self.engine.durationChanged.emit(300.0)
        self.player.jumpTo(0)
        self.engine.idleChanged.emit(False)
        self.engine.durationChanged.emit(300.0)
        self.at(61.0)
        self.assertEqual(self.seeks()[-1], 90.0)

    def test_switched_off_it_stops(self):
        self.playing()
        self.player.setSponsorBlock(False)
        self.at(61.0)
        self.assertEqual(self.seeks(), [])
        self.assertEqual(self.player.segments, [])


class HowBig(unittest.TestCase):
    def test_never_bigger_than_the_screen(self):
        self.assertEqual(ceiling_for(1440), 1440)
        self.assertEqual(ceiling_for(1600), 1440)
        self.assertEqual(ceiling_for(1080), 1080)
        self.assertEqual(ceiling_for(2160), 2160)
        self.assertEqual(ceiling_for(200), 360)

    def test_picture_and_sound_apart_under_the_cap(self):
        self.assertEqual(watch_format(1440, live=False),
                         "bestvideo[height<=1440]+bestaudio/best[height<=1440]/best")

    def test_height_then_premium_then_vp9(self):
        order = [field.split(":")[0] for field in WATCH_SORT.split(",")]
        self.assertEqual(order[0], "res")
        self.assertLess(order.index("source"), order.index("vcodec"),
                        "Premium is the better source, and wins over the codec")
        self.assertIn("vcodec:vp9", WATCH_SORT.split(","))

    def test_a_video_is_ranked_by_the_sort_and_a_broadcast_is_not(self):
        asked = []

        def run(command, cancel=None, timeout=None):
            asked.append(command)
            return SimpleNamespace(stdout="https://picture\nhttps://sound\n", stderr="")

        with mock.patch("weave.video.run_process", run):
            resolve_watch(Config(raw={}), "https://www.youtube.com/watch?v=a", 1440, False)
            resolve_watch(Config(raw={}), "https://www.youtube.com/watch?v=a", 1440, True)
        self.assertEqual([("-S" in one) for one in asked], [True, False])
        self.assertEqual(asked[0][asked[0].index("-S") + 1], WATCH_SORT)

    def test_a_broadcast_is_only_offered_joined(self):
        self.assertEqual(watch_format(1080, live=True), "best[height<=1080]/best")


class TheMusicComesBack(music._Base):
    """A video starting paused the music, and the music comes back when the
    video is over, unless anything was done to the music by hand between."""

    def setUp(self):
        super().setUp()
        self.player.setVolume(60)
        self.queue("aaa")
        self.cache("aaa")
        self.player._start_current()

    def finish_fade(self):
        loop = QEventLoop()
        self.player._fade.finished.connect(loop.quit)
        QTimer.singleShot(3000, loop.quit)
        loop.exec()
        self.player._fade.finished.disconnect(loop.quit)

    def test_music_the_video_paused_comes_back(self):
        self.player._auto_pause = True
        self.player.pause_for_video()
        self.finish_fade()
        self.assertTrue(self.player.paused_for_video)
        self.player.resume_after_video()
        self.assertEqual(self.engine.only("pause")[-1], ("pause", False))
        self.assertFalse(self.player.paused_for_video)

    def test_music_paused_by_hand_stays_paused(self):
        self.player.toggle()
        self.finish_fade()
        self.player._auto_pause = True
        self.player.pause_for_video()
        self.engine.calls.clear()
        self.player.resume_after_video()
        self.assertEqual(self.engine.only("pause"), [])

    def test_music_played_by_hand_during_the_video_is_not_given_back_twice(self):
        self.player._auto_pause = True
        self.player.pause_for_video()
        self.finish_fade()
        self.player.toggle()
        self.assertFalse(self.player.paused_for_video)
        self.engine.calls.clear()
        self.player.resume_after_video()
        self.assertEqual(self.engine.only("pause"), [])

    def test_with_the_button_off_nothing_is_owed(self):
        self.player._auto_pause = False
        self.player.pause_for_video()
        self.assertFalse(self.player.paused_for_video)


class TheVideoPageTabs(unittest.TestCase):
    """Recommended and Comments beside the video playing in the window."""

    KEY = "yt:aaaaaaaaaaa"

    def make(self, key=KEY):
        from weave.ui.bridge import Bridge
        from weave.ui.names import WATCHING

        class Video:
            def __init__(self):
                self.track = {"key": key}
                self.queue = [{"key": key}]
                self.length = 300
                self.played = []

            def play_now(self, item, at_s=None):
                self.played.append(item)

        bridge = Bridge.__new__(Bridge)
        QObject.__init__(bridge)
        bridge._db = scratch_db(self)
        # Held by the worker and never read here.
        bridge._cfg = None
        bridge._video = Video()
        bridge._audio = None
        bridge._view_kind = WATCHING
        bridge._watch_tab = "video"
        bridge._watch_rec_open = False
        bridge._watch_on = key
        bridge._watch_comments = []
        bridge._watch_threads = 5
        bridge._watch_busy = ""
        bridge._watch_detail = None
        bridge._detail_key = ""
        bridge._detail_closed = False
        bridge._detail_loading = False
        bridge._detail_comments = []
        bridge._detail_threads = 5
        bridge._web_results = [{"key": key}]
        bridge._companion_cache = {}
        bridge.launched = []
        bridge._launch = lambda worker: bridge.launched.append(worker) or True
        bridge._set_status = lambda words: None
        return bridge

    def test_recommended_follows_the_video_playing_here(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        self.assertEqual(Bridge._rec_video(bridge), "", "not while the tab is shut")
        followed = []
        bridge._companion_follow = lambda: followed.append(Bridge._rec_video(bridge))
        Bridge.setWatchTab(bridge, "recommended")
        self.assertEqual(followed, ["aaaaaaaaaaa"])
        self.assertEqual(Bridge._rec_video(self.make("twitch:somebody")), "",
                         "YouTube recommends nothing beside a Twitch stream")

    def test_a_tile_pressed_plays_it_now(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._db.set_state("companion_chip", "Mix")
        bridge._companion_cache["aaaaaaaaaaa"] = {
            "chips": [{"label": "Mix", "token": ""}],
            "cards": {"Mix": [{"video_id": "bbbbbbbbbbb", "title": "B", "channel": "Chan",
                               "channel_id": "UC" + "c" * 22, "duration": "2:05",
                               "picture": ""}]}}
        Bridge.playWatchRecommended(bridge, 0)
        item = bridge._video.played[0]
        self.assertEqual((item["key"], item["channelKey"], item["duration_s"]),
                         ("yt:bbbbbbbbbbb", "yt:UC" + "c" * 22, 125))
        self.assertEqual(item["url"], "https://www.youtube.com/watch?v=bbbbbbbbbbb")

    def test_comments_the_panel_is_reading_are_waited_for_not_asked_twice(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._detail_key = self.KEY
        bridge._detail_loading = True
        Bridge.readWatchComments(bridge)
        self.assertEqual((bridge.launched, bridge._watch_busy), ([], "comments"))
        Bridge._on_comments(bridge, self.KEY, [{"text": "one"}])
        self.assertEqual((bridge._watch_comments, bridge._watch_busy), ([{"text": "one"}], ""))

    def test_comments_the_panel_has_read_are_taken(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._detail_key = self.KEY
        bridge._detail_comments = [{"text": "kept"}]
        Bridge.readWatchComments(bridge)
        self.assertEqual((bridge.launched, bridge._watch_comments), ([], [{"text": "kept"}]))

    def test_comments_are_read_here_when_the_panel_is_on_another_video(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._detail_key = "yt:ccccccccccc"
        with mock.patch("weave.ui.areas.watching.DetailFetcher") as fetcher:
            Bridge.readWatchComments(bridge)
        self.assertEqual(len(bridge.launched), 1)
        self.assertEqual(fetcher.call_args.args[2:5],
                         (self.KEY, "aaaaaaaaaaa",
                          "https://www.youtube.com/watch?v=aaaaaaaaaaa"))
        self.assertEqual(bridge._watch_busy, "comments")

    def test_a_new_video_starts_its_tabs_afresh(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._watch_comments = [{"text": "old"}]
        Bridge._on_watch_track(bridge)
        self.assertEqual(bridge._watch_comments, [{"text": "old"}], "the same video")
        bridge._video.track = {"key": "yt:ddddddddddd"}
        Bridge._on_watch_track(bridge)
        self.assertEqual(bridge._watch_comments, [])

    def test_times_in_its_comments_go_to_that_point(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._watch_comments = [{"text": "at 1:00 and 9:00", "replies": []}]
        markup = Bridge._get_watch_comments(bridge)[0]["markup"]
        self.assertIn("weave-seek:60", markup)
        self.assertNotIn("weave-seek:540", markup, "past the end of the video")

    def test_the_panel_follows_the_video_that_starts(self):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        opened = []
        bridge._set_starting = lambda key, clear_after_s=0: None
        bridge.openDetail = opened.append
        Bridge._on_video_started(bridge, self.KEY)
        self.assertEqual(opened, [self.KEY])

    def stopped(self, queued=False, handing=False, mpv_key=""):
        from weave.ui.bridge import Bridge

        bridge = self.make()
        bridge._video.hasQueue = queued
        bridge._handing_to_mpv = handing
        bridge._mpv_key = mpv_key
        bridge._detail = None
        bridge._detail_key = self.KEY
        bridge._detail_comments = [{"text": "one"}]
        Bridge._on_video_stopped(bridge)
        return bridge._detail_key

    def test_the_panel_goes_with_a_video_stopped_for_good(self):
        self.assertEqual(self.stopped(), "")

    def test_the_panel_stays_on_a_video_come_to_its_end(self):
        self.assertEqual(self.stopped(queued=True), self.KEY, "its page still holds it")

    def test_the_panel_stays_on_a_video_handed_to_mpv(self):
        self.assertEqual(self.stopped(handing=True), self.KEY)
        self.assertEqual(self.stopped(mpv_key=self.KEY), self.KEY, "and mpv playing it")


class AnUpgradedCopy(unittest.TestCase):
    """A copy from before the choice keeps mpv; a fresh one is asked."""

    def test_an_older_database_keeps_mpv(self):
        import tempfile
        from pathlib import Path

        from weave.db import Database

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            db = Database(path)
            self.assertIsNone(db.get_state("videos_in"), "a fresh copy has not chosen")
            with db.conn as conn:
                conn.execute("UPDATE meta SET value='51' WHERE key='schema_version'")
            db.close()
            again = Database(path)
            self.assertEqual(again.get_state("videos_in"), "mpv")
            again.close()

    def test_a_choice_already_made_is_kept(self):
        import tempfile
        from pathlib import Path

        from weave.db import Database

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "old.db"
            db = Database(path)
            db.set_state("videos_in", "weave")
            with db.conn as conn:
                conn.execute("UPDATE meta SET value='51' WHERE key='schema_version'")
            db.close()
            again = Database(path)
            self.assertEqual(again.get_state("videos_in"), "weave")
            again.close()


class Positions(unittest.TestCase):
    def test_kept_and_forgotten(self):
        db = scratch_db(self)
        self.assertIsNone(db.video_position("yt:a"))
        db.set_video_position("yt:a", 12.5, 300.0)
        db.set_video_position("yt:a", 20.0, 300.0)
        self.assertEqual(db.video_position("yt:a"), (20.0, 300.0))
        db.forget_video_position("yt:a")
        self.assertIsNone(db.video_position("yt:a"))


class WherePressesGo(unittest.TestCase):
    """The setting, and the card asked once to go the other way."""

    WRAPPER = ("/usr/local/bin/mpv-ff2mpv-single.sh",)

    def make(self, chosen, command=WRAPPER, configured="auto"):
        from weave.ui.bridge import Bridge

        class Player:
            pass

        class Settings:
            player_command = configured

        bridge = Bridge.__new__(Bridge)
        bridge._db = scratch_db(self)
        bridge._cfg = Settings()
        bridge._player = Player()
        bridge._player.command = list(command) if command else None
        bridge._video = object()
        bridge._elsewhere_key = ""
        if chosen:
            bridge._db.set_state("videos_in", chosen)
        return bridge

    def test_never_chosen_is_mpv_where_one_was_set_up_for_it(self):
        from weave.ui.bridge import Bridge

        self.assertFalse(Bridge._plays_here(self.make(None), "yt:a"), "the wrapper")
        self.assertFalse(Bridge._plays_here(
            self.make(None, command=("/usr/bin/mpv", "--fs"), configured="mpv --fs"), "yt:a"),
            "a player written into the config")
        self.assertTrue(Bridge._plays_here(self.make(None, command=("/usr/bin/mpv",)), "yt:a"),
                        "mpv only installed")
        self.assertTrue(Bridge._plays_here(self.make(None, command=None), "yt:a"), "no mpv")

    def test_with_no_mpv_at_all_it_is_the_window_whatever_was_chosen(self):
        from weave.ui.bridge import Bridge

        bridge = self.make("mpv", command=None)
        self.assertTrue(Bridge._plays_here(bridge, "yt:a"))
        self.assertFalse(Bridge.mpvFound.fget(bridge))
        self.assertTrue(Bridge.mpvFound.fget(self.make("mpv")))

    def test_chosen_is_chosen(self):
        from weave.ui.bridge import Bridge

        self.assertTrue(Bridge._plays_here(self.make("weave"), "yt:a"))
        self.assertFalse(Bridge._plays_here(self.make("mpv"), "yt:a"))

    def test_the_other_way_once(self):
        from weave.ui.bridge import Bridge

        bridge = self.make("weave")
        bridge._elsewhere_key = "yt:a"
        self.assertTrue(Bridge._plays_here(bridge, "yt:b"), "another card is not asked")
        self.assertFalse(Bridge._plays_here(bridge, "yt:a"))
        self.assertTrue(Bridge._plays_here(bridge, "yt:a"), "only once")


def card(name, **marks):
    ext_id = (name * 11)[:11]
    row = {"key": f"yt:{ext_id}", "url": f"https://www.youtube.com/watch?v={ext_id}",
           "title": name.upper(), "isLive": False, "isUpcoming": False, "isLocked": False}
    row.update(marks)
    return row


class QueuedFromTheWindow(unittest.TestCase):
    """The card menu's Play next and Add to queue, a box's Play all, and a
    song watched as a video, in either place videos play."""

    def make(self, chosen, rows=(), queued=False):
        from weave.ui.bridge import Bridge
        from weave.ui.names import BOX

        class Player:
            command = ["mpv"]

            def __init__(self):
                self.played = []

            def play(self, url, twitch_login=None, live=False):
                self.played.append(url)
                return True

        class Video:
            def __init__(self):
                self.hasQueue = queued
                self.calls = []

            def add_item(self, item, play_next=False):
                self.calls.append(("add", item["key"], play_next))

            def play_list(self, items, at_s=None):
                self.calls.append(("play", [item["key"] for item in items]))
                self.items = items
                self.hasQueue = True

        class Model:
            def __init__(self, rows):
                self.rows = list(rows)

            def row_for_key(self, key):
                return next((row for row in self.rows if row["key"] == key), None)

            def row_at(self, index):
                return self.rows[index] if 0 <= index < len(self.rows) else None

            def rowCount(self):
                return len(self.rows)

        bridge = Bridge.__new__(Bridge)
        bridge._db = scratch_db(self)
        bridge._db.set_state("videos_in", chosen)
        bridge._player = Player()
        bridge._video = Video()
        bridge._model = Model(rows)
        bridge._elsewhere_key = ""
        bridge._view_kind = BOX
        bridge._view_playlist = ""
        bridge._queue_on_start = None
        bridge.views, bridge.notices = [], []
        bridge._set_view = lambda kind, view_id=-1, *rest: bridge.views.append(kind)
        bridge._set_notice = lambda words, clear_after_s=0: bridge.notices.append(words)
        bridge._set_status = lambda words: None
        bridge._set_starting = lambda key, clear_after_s=0: None
        return bridge

    def test_into_an_empty_queue_it_plays_at_once(self):
        bridge = self.make("weave", [card("a")])
        bridge.queueVideo(card("a")["key"], False)
        self.assertEqual(bridge._video.calls, [("play", [card("a")["key"]])])
        self.assertEqual(bridge.views, ["watching"])

    def test_into_a_queue_it_waits_its_turn(self):
        bridge = self.make("weave", [card("a"), card("b")], queued=True)
        bridge.queueVideo(card("a")["key"], True)
        bridge.queueVideo(card("b")["key"], False)
        self.assertEqual(bridge._video.calls, [("add", card("a")["key"], True),
                                               ("add", card("b")["key"], False)])
        self.assertEqual(bridge.notices, ["Playing it next", "Added to the video queue"])
        self.assertEqual(bridge.views, [], "the page is not opened over what is open")

    def test_a_stream_not_on_air_is_not_queued(self):
        bridge = self.make("weave", [card("a", isUpcoming=True)], queued=True)
        bridge.queueVideo(card("a")["key"], False)
        self.assertEqual(bridge._video.calls, [])

    def test_play_all_fills_the_window_queue_in_order(self):
        rows = [card("a"), card("b", isUpcoming=True), card("c", isLocked=True), card("d"),
                {**card("e"), "key": "twitch:somebody"}, card("f")]
        bridge = self.make("weave", rows)
        bridge.playBox()
        self.assertEqual(bridge._video.calls,
                         [("play", [card("a")["key"], card("d")["key"], card("f")["key"]])])
        self.assertEqual(bridge._player.played, [])

    def test_play_all_hands_mpv_the_first_and_the_rest_after(self):
        bridge = self.make("mpv", [card("a"), card("b"), card("c")])
        bridge.playBox()
        self.assertEqual(bridge._player.played, [card("a")["url"]])
        self.assertEqual(bridge._queue_on_start[0], card("a")["key"])
        self.assertEqual(bridge._queue_on_start[1], [card("b")["url"], card("c")["url"]])
        self.assertEqual(bridge._video.calls, [])

    def test_play_all_is_only_a_box_s(self):
        from weave.ui.names import ALL

        bridge = self.make("weave", [card("a")])
        bridge._view_kind = ALL
        bridge.playBox()
        self.assertEqual(bridge._video.calls, [])

    def test_a_music_box_fills_the_window_queue_from_the_song_pressed(self):
        bridge = self.make("weave")
        songs = [{"key": f"yt:{(name * 11)[:11]}", "videoId": (name * 11)[:11],
                  "title": name.upper(), "artist": "Band", "artistId": "", "album": "",
                  "thumbnail": "", "duration": "3:05"} for name in "xyz"]
        bridge._music_tab = 7
        bridge._box_rows = lambda box_id: songs
        bridge.watchSong("tab", 1, -1)
        self.assertEqual(bridge._video.calls, [("play", [songs[1]["key"], songs[2]["key"]])])
        entry = bridge._video.items[0]
        self.assertEqual(entry["channel"], "Band", "the artist where a channel would be")
        self.assertEqual(entry["duration_s"], 185)
        self.assertEqual(entry["url"], "https://www.youtube.com/watch?v=yyyyyyyyyyy")
        self.assertEqual(bridge._player.played, [])

    def test_a_music_box_in_mpv_is_handed_over_as_before(self):
        bridge = self.make("mpv")
        songs = [{"key": f"yt:{(name * 11)[:11]}", "videoId": (name * 11)[:11],
                  "title": name.upper(), "artist": "Band", "artistId": "", "album": "",
                  "thumbnail": "", "duration": "3:05"} for name in "xyz"]
        bridge._music_tab = 7
        bridge._box_rows = lambda box_id: songs
        bridge._hand_over = lambda key, url, title, login, live: bridge._player.play(url)
        bridge.watchSong("tab", 1, -1)
        self.assertEqual(bridge._player.played, ["https://www.youtube.com/watch?v=yyyyyyyyyyy"])
        self.assertEqual(bridge._queue_on_start[1],
                         ["https://www.youtube.com/watch?v=zzzzzzzzzzz"])
        self.assertEqual(bridge._video.calls, [])

    def listening(self, chosen):
        """The music half of the history, where a press listens."""
        from weave.ui.names import HISTORY

        bridge = self.make(chosen, [card("a")])
        bridge._view_kind = HISTORY
        bridge._history_music = True
        bridge._stream_check = None
        bridge.listened = []
        bridge.playAudio = bridge.listened.append
        return bridge

    def test_a_press_on_the_listening_still_listens(self):
        bridge = self.listening("mpv")
        bridge.play(card("a")["key"])
        self.assertEqual(bridge.listened, [card("a")["key"]])
        self.assertEqual((bridge._player.played, bridge._video.calls), ([], []))

    def test_the_menu_plays_a_song_of_the_listening_as_a_video_in_mpv(self):
        bridge = self.listening("mpv")
        bridge.watchCard(card("a")["key"])
        self.assertEqual(bridge._player.played, [card("a")["url"]])
        self.assertEqual((bridge.listened, bridge._video.calls), ([], []))

    def test_and_in_the_window_where_videos_play_there(self):
        bridge = self.listening("weave")
        bridge.watchCard(card("a")["key"])
        self.assertEqual(bridge._video.calls, [("play", [card("a")["key"]])])
        self.assertEqual((bridge.listened, bridge._player.played), ([], []))

    def test_the_other_place_from_the_listening_is_a_video_too(self):
        bridge = self.listening("mpv")
        bridge.playElsewhere(card("a")["key"])
        self.assertEqual(bridge._video.calls, [("play", [card("a")["key"]])],
                         "Play in Weave listened to the song")
        self.assertEqual((bridge.listened, bridge._player.played), ([], []))


if __name__ == "__main__":
    unittest.main()
