"""Watched detection, driven by synthetic IPC messages.

This tests the decision rule without needing mpv, which keeps it fast and
deterministic. A separate live check exercises the socket plumbing against a
real mpv, because these two can fail independently.
"""

import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from weave.player.mpv import _IpcWatcher

YT = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
YT_OTHER = "https://www.youtube.com/watch?v=bbbbbbbbbbb"

_app = QCoreApplication.instance() or QCoreApplication([])


class Rule(unittest.TestCase):
    def setUp(self):
        self.watcher = _IpcWatcher(Path("/nonexistent.sock"), threshold=0.7)
        self.marked: list[tuple[str, float]] = []
        self.playing: list[tuple[str, str]] = []
        self.watcher.watched.connect(lambda k, p: self.marked.append((k, p)))
        self.watcher.nowPlaying.connect(lambda k, t: self.playing.append((k, t)))

    def feed(self, name, data):
        self.watcher._handle({"event": "property-change", "name": name, "data": data})

    def start(self):
        """A file begins at its beginning.

        Nothing is decided in the first seconds of a file, since that is the
        window a growing duration is measured in, so a test that expects a
        mark has to have played from somewhere.
        """
        self.feed("time-pos", 0.0)

    def load(self, path, duration=100.0):
        # A real session sets this when it connects.
        self.watcher._had_session = True
        self.feed("path", path)
        self.feed("duration", duration)

    def test_reports_at_the_threshold(self):
        self.load(YT)
        for pos in range(0, 70):
            self.feed("time-pos", float(pos))
        self.assertEqual(self.marked, [])
        self.feed("time-pos", 70.0)
        self.assertEqual(len(self.marked), 1)
        key, progress = self.marked[0]
        self.assertEqual(key, "yt:aaaaaaaaaaa")
        self.assertAlmostEqual(progress, 0.7, places=3)

    def test_reports_only_once(self):
        self.load(YT)
        for pos in (70.0, 80.0, 90.0, 99.0):
            self.feed("time-pos", pos)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual(len(self.marked), 1)

    def test_opened_afresh_it_can_be_marked_again(self):
        """Put back as not watched and played once more, it stayed unwatched
        for as long as Weave was open."""
        for _again in range(2):
            self.load(YT)
            self.start()
            self.feed("time-pos", 95.0)
            self.watcher._handle({"event": "end-file", "reason": "quit"})
            self.feed("path", None)
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"] * 2)

    def test_end_of_file_counts_even_below_the_threshold(self):
        # A video played to the end still counts, whatever fraction
        # mpv managed to report before it stopped.
        self.load(YT)
        self.feed("time-pos", 5.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_quitting_early_does_not_count(self):
        self.load(YT)
        self.feed("time-pos", 30.0)
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.assertEqual(self.marked, [])

    def test_switching_video_flushes_then_resets(self):
        self.load(YT)
        self.start()
        self.feed("time-pos", 95.0)          # over the threshold, reported
        self.load(YT_OTHER)                  # handoff to another video
        self.start()
        self.feed("time-pos", 10.0)          # only 10 percent of the new one
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_position_does_not_leak_across_videos(self):
        # A new path must clear both, otherwise the next video inherits the
        # previous one's progress and gets marked watched immediately.
        self.load(YT)
        self.feed("time-pos", 95.0)
        self.feed("path", YT_OTHER)
        self.assertEqual(self.watcher._max_pos, 0.0)
        self.assertIsNone(self.watcher._duration)

    def left(self):
        found = []
        self.watcher.left.connect(lambda k, s, d: found.append((k, s, d)))
        return found

    def test_going_on_to_the_next_says_where_the_last_one_was(self):
        # mpv writes a place down only when it quits, so without this a video
        # moved on from inside its playlist was left nowhere at all.
        left = self.left()
        self.load(YT)
        self.feed("time-pos", 0.0)
        self.feed("time-pos", 60.0)
        self.watcher._handle({"event": "end-file", "reason": "stop"})
        self.load(YT_OTHER)
        self.assertEqual(left, [("yt:aaaaaaaaaaa", 60.0, 100.0)])

    def test_it_is_where_it_was_and_not_how_far_it_ever_got(self):
        left = self.left()
        self.load(YT)
        self.feed("time-pos", 60.0)
        self.feed("time-pos", 20.0)
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.watcher._handle({"event": "shutdown"})
        self.assertEqual(left, [("yt:aaaaaaaaaaa", 20.0, 100.0)])

    def test_a_player_that_was_killed_left_it_somewhere_too(self):
        left = self.left()
        self.load(YT)
        self.feed("time-pos", 40.0)
        self.watcher._announce_gone()
        self.assertEqual(left, [("yt:aaaaaaaaaaa", 40.0, 100.0)])

    def test_one_played_to_its_end_was_left_there(self):
        left = self.left()
        self.load(YT)
        self.feed("time-pos", 97.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual(left, [("yt:aaaaaaaaaaa", 100.0, 100.0)])

    def test_a_broadcast_is_left_nowhere(self):
        left = self.left()
        self.load(YT)
        self.feed("seekable", False)
        self.feed("time-pos", 60.0)
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.assertEqual(left, [])

    def test_a_live_stream_is_never_marked(self):
        # The trap this guards. mpv reports a duration for a live stream, but
        # it is the length of the sliding window rather than of the stream,
        # measured at about fifteen seconds, so a few seconds of watching
        # already looks like most of the video.
        self.feed("path", YT)
        self.feed("seekable", False)
        self.feed("duration", 15.0)
        for pos in range(0, 600, 5):
            self.feed("time-pos", float(pos))
        self.assertEqual(self.marked, [])

    def test_sitting_through_the_end_of_a_stream_is_finishing_it(self):
        # Where playback stopped is what decides a stream, and this stopped at
        # the end. When it started and how long it ran say nothing.
        self.feed("path", YT)
        self.feed("seekable", False)
        self.feed("duration", 15.0)
        self.feed("time-pos", 14.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_and_so_it_is_for_one_weave_knows_is_live(self):
        self.watcher.set_live_hint(True)
        self.load(YT)
        self.feed("time-pos", 99.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_and_for_an_mpv_that_stays_open_at_the_end(self):
        """It holds the last picture of the last entry and never ends the
        file, so a stream watched to its end was marked by nothing."""
        self.watcher.set_live_hint(True)
        self.load(YT)
        self.feed("eof-reached", False)
        self.feed("time-pos", 99.0)
        self.assertEqual(self.marked, [])
        self.feed("eof-reached", True)
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_but_closing_the_window_partway_is_not(self):
        self.watcher.set_live_hint(True)
        self.load(YT)
        self.feed("time-pos", 99.0)
        self.watcher._handle({"event": "end-file", "reason": "quit"})
        self.assertEqual(self.marked, [])

    def test_and_a_twitch_channel_is_never_marked_at_all(self):
        # A Twitch entry is the channel, not one broadcast, so a mark on it
        # would answer for every stream that channel ever makes.
        m3u8 = "https://video-weaver.ham02.hls.ttvnw.net/v1/playlist/blob.m3u8"
        self.watcher.set_twitch_hint("examplechannel")
        self.watcher.set_live_hint(True)
        self.load(m3u8)
        self.feed("time-pos", 99.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual(self.marked, [])

    def test_mpv_saying_it_is_not_seekable_is_enough_on_its_own(self):
        # Covers a stream started from somewhere other than Weave.
        self.load(YT)
        self.feed("seekable", False)
        self.feed("time-pos", 99.0)
        self.assertEqual(self.marked, [])

    def test_an_ordinary_seekable_video_is_still_marked(self):
        self.load(YT)
        self.feed("seekable", True)
        self.start()
        self.feed("time-pos", 71.0)
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_weaves_live_flag_applies_to_the_file_it_started(self):
        # The flag is set before the handoff, so it has to survive until the
        # path arrives and then be consumed by it.
        self.watcher.set_live_hint(True)
        self.load(YT)
        self.feed("time-pos", 99.0)
        self.assertEqual(self.marked, [])

    def test_a_stream_on_its_way_says_nothing_about_the_video_still_playing(self):
        """The press on a stream comes seconds before mpv opens it, and the
        video it replaces was taken for the stream: no place kept, no mark."""
        left = self.left()
        self.load(YT)
        self.start()
        self.feed("time-pos", 60.0)
        self.watcher.set_live_hint(True, "yt:bbbbbbbbbbb")
        self.watcher._handle({"event": "end-file", "reason": "stop"})
        self.assertEqual(left, [("yt:aaaaaaaaaaa", 60.0, 100.0)])

    def test_nor_about_another_that_opens_before_it(self):
        self.watcher.set_live_hint(True, "yt:bbbbbbbbbbb")
        self.load(YT)
        self.assertFalse(self.watcher._is_live())
        self.load(YT_OTHER)
        self.assertTrue(self.watcher._is_live())

    def test_the_wrapper_names_the_twitch_channel_whoever_pressed_it(self):
        m3u8 = "https://video-weaver.ham02.hls.ttvnw.net/v1/playlist/blob.m3u8"
        self.watcher.set_twitch_hint("examplechannel")
        self.watcher._handle({"event": "client-message", "args": ["twitch-channel", "another"]})
        self.load(m3u8)
        self.assertEqual(self.watcher._key, "twitch:another")
        self.watcher._handle({"event": "client-message", "args": ["something-else", "x"]})
        # And the next player is told again rather than guessed at.
        self.watcher._announce_gone()
        self.load(m3u8)
        self.assertIsNone(self.watcher._key)

    def test_weaves_live_flag_does_not_carry_to_a_later_track(self):
        # mpv moving on by itself must start from a clean slate, otherwise a
        # normal video after a stream could never be marked.
        self.watcher.set_live_hint(True)
        self.load(YT)
        self.feed("time-pos", 99.0)
        self.load(YT_OTHER)
        self.feed("seekable", True)
        self.start()
        self.feed("time-pos", 95.0)
        self.assertEqual([k for k, _ in self.marked], ["yt:bbbbbbbbbbb"])

    def test_the_live_flag_does_not_leak_to_the_next_video(self):
        self.feed("path", YT)
        self.feed("seekable", False)
        self.feed("duration", 15.0)
        self.feed("time-pos", 14.0)
        self.load(YT_OTHER)
        self.feed("seekable", True)
        self.start()
        self.feed("time-pos", 90.0)
        self.assertEqual([k for k, _ in self.marked], ["yt:bbbbbbbbbbb"])

    def test_a_live_stream_is_told_by_its_growing_length(self):
        # The one that bites. YouTube gives a live stream a rewind window, so
        # mpv reports it as seekable, and a stream that went live since the
        # last poll is pressed as an ordinary video, so neither of the other
        # two guards fires. Its length grows while it plays, and a recording's
        # never does. Measured on a real collection, where five streams of one
        # to four hours were every one marked at 99 or 100 percent.
        self.load(YT, duration=3600.0)
        self.feed("seekable", True)
        self.feed("time-pos", 3599.0)
        for second in range(1, 40):
            self.feed("duration", 3600.0 + second)
            self.feed("time-pos", 3599.0 + second)
        self.assertEqual(self.marked, [])

    def test_and_a_recording_of_the_same_length_is_not(self):
        self.load(YT, duration=3600.0)
        self.feed("seekable", True)
        self.feed("time-pos", 3000.0)
        self.feed("time-pos", 3200.0)
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_nothing_is_decided_in_the_first_seconds_of_a_file(self):
        # The window the growing length is measured in. A live stream reads as
        # finished within a second or two of the live edge, so a mark that
        # early would land before there is anything to compare.
        self.load(YT)
        self.feed("time-pos", 90.0)
        self.feed("time-pos", 95.0)
        self.assertEqual(self.marked, [])

    def test_but_a_file_short_enough_to_end_in_them_is_still_marked(self):
        self.load(YT, duration=8.0)
        self.feed("time-pos", 0.0)
        self.feed("time-pos", 8.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual([k for k, _ in self.marked], ["yt:aaaaaaaaaaa"])

    def test_growth_does_not_leak_into_the_next_file(self):
        self.load(YT, duration=100.0)
        self.feed("duration", 400.0)
        self.load(YT_OTHER, duration=100.0)
        self.start()
        self.feed("time-pos", 95.0)
        self.assertEqual([k for k, _ in self.marked], ["yt:bbbbbbbbbbb"])

    def test_unidentifiable_path_is_ignored(self):
        self.load("/home/user/holiday.mkv")
        self.feed("time-pos", 99.0)
        self.watcher._handle({"event": "end-file", "reason": "eof"})
        self.assertEqual(self.marked, [])

    def test_twitch_needs_the_hint(self):
        m3u8 = "https://video-weaver.ham02.hls.ttvnw.net/v1/playlist/blob.m3u8"
        self.load(m3u8)
        self.start()
        self.feed("time-pos", 99.0)
        self.assertEqual(self.marked, [])
        self.watcher.set_twitch_hint("examplechannel")
        self.load(m3u8)
        self.start()
        self.feed("time-pos", 99.0)
        self.assertEqual([k for k, _ in self.marked], ["twitch:examplechannel"])

    def test_a_clean_exit_is_announced(self):
        # The panel mirrors what is playing, so it needs to know when there is
        # nothing playing any more.
        gone = []
        self.watcher.stopped.connect(lambda: gone.append(True))
        self.load(YT)
        self.watcher._handle({"event": "shutdown"})
        self.assertEqual(len(gone), 1)

    def test_an_exit_is_only_announced_once(self):
        gone = []
        self.watcher.stopped.connect(lambda: gone.append(True))
        self.load(YT)
        self.watcher._handle({"event": "shutdown"})
        self.watcher._handle({"event": "shutdown"})
        self.assertEqual(len(gone), 1)

    def test_nothing_is_announced_before_anything_connected(self):
        gone = []
        self.watcher.stopped.connect(lambda: gone.append(True))
        self.watcher._announce_gone()
        self.assertEqual(gone, [])

    def test_now_playing_is_announced(self):
        self.load(YT)
        self.assertEqual([k for k, _ in self.playing], ["yt:aaaaaaaaaaa"])

    def test_seeking_backwards_keeps_the_highest_position(self):
        self.load(YT)
        self.feed("time-pos", 80.0)
        self.feed("time-pos", 5.0)
        self.assertEqual(self.watcher._max_pos, 80.0)


class TheChildrenHandedAVideo(unittest.TestCase):
    """mpv is started detached and outlives the window on purpose, so nothing
    waits on it. A child nobody ever polls is a zombie in the process table
    from the moment it exits until this program does, one per video watched
    in an evening, so the ones that have gone are collected on each handoff."""

    def player(self):
        import sys

        from weave.config import Config
        from weave.player.mpv import Player

        cfg = Config(raw={"player": {"command": f"{sys.executable} -c pass"}})
        return Player(cfg)

    def test_an_address_that_reads_as_an_option_is_not_handed_over(self):
        # On the command line mpv would take it as an option of its own, and
        # the wrapper in front of mpv need not know the marker that ends them.
        player = self.player()
        said = []
        player.failed.connect(said.append)
        self.assertFalse(player.play("--script=elsewhere.lua"))
        self.assertEqual(player._children, [])
        self.assertTrue(said)

    def test_a_started_player_is_kept_until_it_has_exited(self):
        import time

        player = self.player()
        self.assertTrue(player.play("https://example/one"))
        self.assertEqual(len(player._children), 1)
        child = player._children[0]
        deadline = time.monotonic() + 5
        while child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(child.poll(), "the stand in never exited")
        # The next handoff sweeps it, so the list never grows with the evening.
        self.assertTrue(player.play("https://example/two"))
        self.assertEqual(len(player._children), 1)
        player._sweep_children()
        player.stop()

    def test_a_player_that_cannot_start_leaves_nothing_behind(self):
        player = self.player()
        player._command = ["/nonexistent/binary"]
        said = []
        player.failed.connect(said.append)
        self.assertFalse(player.play("https://example/one"))
        self.assertEqual(player._children, [])
        self.assertTrue(said and "could not start" in said[0])


class GoingOnToTheNext(unittest.TestCase):
    """An ending skipped by going on to the next video is still a video
    watched, from three quarters of it."""

    def setUp(self):
        self.watcher = _IpcWatcher(Path("/nonexistent.sock"), threshold=0.85)
        self.seen: list[tuple[str, float]] = []
        self.watcher.watched.connect(lambda key, share: self.seen.append((key, share)))
        self.places: list[tuple[str, float, float]] = []
        self.watcher.left.connect(lambda *place: self.places.append(place))
        self.watcher._had_session = True

    def feed(self, name, data):
        self.watcher._handle({"event": "property-change", "name": name, "data": data})

    def leave(self, at, then, reason="stop", seekable=True, watcher_saw=(1, 2, 3)):
        """The second of three left at this second of its hundred."""
        self.feed("playlist", [{"filename": f"u{n}", "id": n} for n in watcher_saw])
        self.feed("path", YT)
        self.feed("duration", 100.0)
        self.feed("seekable", seekable)
        for second in range(at + 1):
            self.feed("time-pos", float(second))
        self.watcher._handle({"event": "end-file", "reason": reason, "playlist_entry_id": 2})
        if then is not None:
            self.watcher._handle({"event": "start-file", "playlist_entry_id": then})
            self.feed("path", YT_OTHER)

    def test_near_its_end_it_was_watched(self):
        self.leave(78, then=3)
        self.assertEqual(self.seen, [("yt:aaaaaaaaaaa", 0.78)])

    def test_earlier_than_that_only_its_place_is_kept(self):
        self.leave(50, then=3)
        self.assertEqual((self.seen, self.places), ([], [("yt:aaaaaaaaaaa", 50.0, 100.0)]))

    def test_going_back_is_not_going_on(self):
        self.leave(78, then=1)
        self.assertEqual((self.seen, self.places), ([], [("yt:aaaaaaaaaaa", 78.0, 100.0)]))

    def test_nor_is_something_else_altogether(self):
        self.leave(78, then=9)
        self.assertEqual(self.seen, [])

    def test_nor_is_closing_mpv(self):
        self.leave(78, then=None, reason="quit")
        self.watcher._handle({"event": "shutdown"})
        self.assertEqual((self.seen, self.places), ([], [("yt:aaaaaaaaaaa", 78.0, 100.0)]))

    def test_a_broadcast_is_never_watched(self):
        self.leave(78, then=3, seekable=False)
        self.assertEqual((self.seen, self.places), ([], []))

    def test_a_lower_threshold_of_ones_own_is_not_raised_by_it(self):
        self.assertEqual(_IpcWatcher(Path("/x"), threshold=0.5)._moving_on, 0.5)


class TheVideoReallyPlaying(unittest.TestCase):
    """The music gives way when the picture moves, not when mpv is handed an
    address. mpv names the file seconds before it has resolved anything, and
    the music used to stop at that moment and leave the room silent."""

    def setUp(self):
        self.watcher = _IpcWatcher(Path("/nonexistent.sock"), threshold=0.85)
        self.moving: list[str] = []
        self.watcher.moving.connect(self.moving.append)
        self.watcher._had_session = True

    def feed(self, name, data):
        self.watcher._handle({"event": "property-change", "name": name, "data": data})

    def test_naming_the_file_is_not_enough(self):
        self.feed("path", YT)
        self.assertEqual(self.moving, [])

    def test_the_first_position_is_not_enough_either(self):
        """mpv reports where it starts before it plays, and a file opened
        paused reports one position and stays there."""
        self.feed("path", YT)
        self.feed("time-pos", 0.0)
        self.feed("time-pos", 0.0)
        self.assertEqual(self.moving, [])

    def test_a_position_that_moves_is(self):
        self.feed("path", YT)
        for pos in (0.0, 0.1, 0.2, 0.3):
            self.feed("time-pos", pos)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_said_once_per_file(self):
        self.feed("path", YT)
        for pos in (0.0, 0.5, 1.0, 5.0):
            self.feed("time-pos", pos)
        self.feed("path", YT_OTHER)
        for pos in (10.0, 10.5):
            self.feed("time-pos", pos)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa", "yt:bbbbbbbbbbb"])

    def test_resuming_partway_counts_from_where_it_resumed(self):
        self.feed("path", YT)
        self.feed("time-pos", 1200.0)
        self.feed("time-pos", 1200.4)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_something_it_cannot_name_still_counts(self):
        """Two things playing at once is never what anybody wanted, whatever
        the second one is."""
        self.feed("path", "/tmp/some file.mkv")
        self.feed("time-pos", 0.0)
        self.feed("time-pos", 0.5)
        self.assertEqual(self.moving, [""])


class TheVideoAboutToPlay(unittest.TestCase):
    """mpv says it has opened what it was given a moment before the sound
    starts, which is the earliest the music can be told to give way. Waiting
    for the picture to move as well started the fade after the video's own
    sound had already covered it."""

    def setUp(self):
        self.watcher = _IpcWatcher(Path("/nonexistent.sock"), threshold=0.85)
        self.moving: list[str] = []
        self.watcher.moving.connect(self.moving.append)
        self.watcher._had_session = True

    def feed(self, name, data):
        self.watcher._handle({"event": "property-change", "name": name, "data": data})

    def test_the_file_opened_is_enough(self):
        self.feed("path", YT)
        self.watcher._handle({"event": "file-loaded"})
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_and_said_once_however_it_goes_on(self):
        self.feed("path", YT)
        self.watcher._handle({"event": "file-loaded"})
        for pos in (0.0, 0.5, 1.0):
            self.feed("time-pos", pos)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_opened_before_it_is_named_is_said_with_the_name(self):
        """A player that only just came up can say the two the other way
        round."""
        self.feed("path", None)
        self.watcher._handle({"event": "file-loaded"})
        self.assertEqual(self.moving, [])
        self.feed("path", YT)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])
        # And only for that one file.
        self.feed("path", YT_OTHER)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_the_name_of_the_player_before_is_not_taken_for_this_one(self):
        """One that was killed never took back what it had open."""
        import socket
        import tempfile
        import threading

        self.feed("path", YT)
        with tempfile.TemporaryDirectory() as folder:
            self.watcher._socket_path = Path(folder) / "mpv.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(str(self.watcher._socket_path))
                server.listen(1)

                def another_player():
                    one, _ = server.accept()
                    one.recv(4096)
                    one.sendall(b'{"event": "file-loaded"}\n')
                    one.shutdown(socket.SHUT_WR)
                    while one.recv(4096):
                        pass
                    one.close()

                other = threading.Thread(target=another_player)
                other.start()
                self.watcher._session()
                other.join(5)
        self.assertEqual(self.moving, [])

    def test_nor_is_the_picture_when_it_is_named_late(self):
        self.watcher._handle({"event": "file-loaded"})
        self.feed("path", "edl://!no_chapters;%38%/run/user/0/weave-waiting-ccccccccccc.png,0,86400")
        for pos in (0.0, 0.5):
            self.feed("time-pos", pos)
        self.assertEqual(self.moving, [])

    def test_the_picture_a_stream_is_waited_for_in_is_not_a_video(self):
        """mpv plays it for a moment before it is held. The music goes on
        until the stream itself has taken its place."""
        self.feed("path", "edl://!no_chapters;%38%/run/user/0/weave-waiting-ccccccccccc.png,0,86400")
        self.watcher._handle({"event": "file-loaded"})
        for pos in (0.0, 0.5):
            self.feed("time-pos", pos)
        self.assertEqual(self.moving, [])
        self.feed("path", YT)
        self.watcher._handle({"event": "file-loaded"})
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])

    def test_one_already_playing_when_the_watcher_arrives_is_still_seen(self):
        """Connecting to a player that is well into a file sees no opening,
        only the position moving."""
        self.feed("path", YT)
        self.feed("time-pos", 300.0)
        self.feed("time-pos", 300.4)
        self.assertEqual(self.moving, ["yt:aaaaaaaaaaa"])


class AHandOverWakesTheWatcher(unittest.TestCase):
    """With no mpv running the watcher looks for one every few seconds, which
    is up to five seconds of both playing at once once one has started."""

    def test_a_poke_ends_the_wait_at_once(self):
        import threading
        import time

        watcher = _IpcWatcher(Path("/nonexistent.sock"), threshold=0.85)
        thread = threading.Thread(target=watcher.run, daemon=True)
        thread.start()
        # Long enough for the wait between looks to have grown past a second,
        # so a look that comes at once can only be the poke's doing.
        time.sleep(1.5)
        looked = []
        real_exists = Path.exists

        def counting(path):
            if str(path) == "/nonexistent.sock":
                looked.append(time.monotonic())
            return real_exists(path)

        Path.exists = counting
        try:
            time.sleep(0.05)
            before = len(looked)
            poked_at = time.monotonic()
            watcher.poke()
            deadline = poked_at + 1.0
            while len(looked) == before and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertGreater(len(looked), before)
            self.assertLess(looked[before] - poked_at, 0.2)
        finally:
            Path.exists = real_exists
            watcher.stop()
            thread.join(2)


if __name__ == "__main__":
    unittest.main()
