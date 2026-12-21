"""What pressing a song does while another is under way.

The music bar has a switch for it: the song plays at once, or it goes on the
end of the queue. Pressed with nothing playing it plays either way.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_queue_edits import playing  # noqa: E402

from tests.support import scratch_db  # noqa: E402
from weave.ui.bridge import Bridge  # noqa: E402


def song(letter):
    return {"title": f"Song {letter}", "subtitle": "Someone", "thumbnail": "",
            "videoId": letter * 11, "playlistId": f"RD{letter}", "artistId": ""}


def make(case, adds, titles="ab"):
    bridge = Bridge.__new__(Bridge)
    bridge._db = scratch_db(case)
    bridge._audio = playing(titles)
    bridge._audio.setPressAdds(adds)
    bridge._shelves = []
    bridge._get_shelves = lambda: [{"title": "Quick picks", "kind": "songs",
                                    "items": [song("x"), song("y")]}]
    bridge._results = [{"key": f"yt:{c * 11}", "videoId": c * 11, "title": f"Song {c}",
                        "artist": "Someone", "thumbnail": ""} for c in "xyz"]
    bridge.stations = []
    bridge._play_station = lambda video, *_a: bridge.stations.append(video)
    bridge.notices = []
    bridge._set_notice = lambda text, **_k: bridge.notices.append(text)
    bridge._set_status = lambda *_a: None
    return bridge


class PressingASong(unittest.TestCase):
    def queue(self, bridge):
        return [entry["title"] for entry in bridge._audio._queue]

    def test_it_plays_at_once_unless_told_otherwise(self):
        bridge = make(self, False)
        Bridge.playShelfItem(bridge, 0, 1)
        self.assertEqual(bridge.stations, ["y" * 11])
        Bridge.playResult(bridge, 1)
        self.assertEqual(self.queue(bridge), ["Song x", "Song y", "Song z"])
        self.assertEqual(bridge._audio.track["title"], "Song y")

    def test_told_to_add_it_goes_on_the_end_and_nothing_is_interrupted(self):
        bridge = make(self, True)
        Bridge.playShelfItem(bridge, 0, 1)
        Bridge.playResult(bridge, 1)
        self.assertEqual(self.queue(bridge), ["a", "b", "Song y", "Song y"])
        self.assertEqual(bridge._audio.track["title"], "a")
        self.assertEqual(bridge.notices, ["Added to the queue"] * 2)

    def test_only_the_song_goes_and_not_what_a_press_brings_along(self):
        # No station, and not the rest of the list.
        bridge = make(self, True)
        Bridge.playShelfItem(bridge, 0, 0)
        self.assertEqual(bridge.stations, [])
        self.assertEqual(len(self.queue(bridge)), 3)

    def test_with_nothing_playing_it_plays(self):
        bridge = make(self, True, titles="")
        Bridge.playShelfItem(bridge, 0, 0)
        self.assertEqual(bridge.stations, ["x" * 11])

    def test_a_queue_that_ran_out_is_not_something_playing(self):
        bridge = make(self, True)
        bridge._audio._idle = True
        Bridge.playResult(bridge, 2)
        self.assertEqual(bridge._audio.track["title"], "Song z")

    def test_a_box_asked_for_as_a_whole_is_added_as_a_whole(self):
        bridge = make(self, True)
        bridge._box_rows = lambda _box: bridge._results
        Bridge.playMusicBox(bridge, 1, False)
        self.assertEqual(self.queue(bridge), ["a", "b", "Song x", "Song y", "Song z"])
        Bridge.playMusicBox(bridge, 1, True)
        self.assertEqual(sorted(self.queue(bridge)[5:]), ["Song x", "Song y", "Song z"])
        self.assertEqual(bridge.notices, ["Added 3 songs to the queue"] * 2)
        self.assertEqual(bridge._audio.track["title"], "a")

    def test_a_list_is_still_opened_rather_than_added(self):
        bridge = make(self, True)
        opened = []
        bridge._open_music_list = opened.append
        bridge._get_shelves = lambda: [{"title": "Mixes", "items": [
            dict(song("x"), videoId="", title="A list")]}]
        Bridge.playShelfItem(bridge, 0, 0)
        self.assertEqual([one.label for one in opened], ["A list"])
        self.assertEqual(self.queue(bridge), ["a", "b"])


class PressingTheHeadphone(unittest.TestCase):
    """A video heard rather than watched, which goes by the same switch. It
    used to join the queue whatever the switch said."""

    ROWS = [{"key": f"yt:{c * 11}", "title": f"Video {c}", "channelTitle": "Someone",
             "thumbnail": "", "isLive": False, "isLocked": False,
             "url": f"https://example.invalid/{c}"} for c in "xyz"]

    def make(self, adds, kind="feed"):
        rows = self.ROWS

        class Model:
            def row_for_key(self, key):
                return next((row for row in rows if row["key"] == key), None)

            def row_at(self, index):
                return rows[index]

            def rowCount(self):
                return len(rows)

        bridge = make(self, adds)
        bridge._model = Model()
        bridge._view_kind = kind
        bridge._members_cleared = ""
        return bridge

    def queue(self, bridge):
        return [entry["title"] for entry in bridge._audio._queue]

    def test_told_to_add_it_goes_on_the_end(self):
        for kind in ("feed", "playlist"):
            bridge = self.make(True, kind)
            Bridge.playAudio(bridge, "yt:" + "y" * 11)
            self.assertEqual(self.queue(bridge), ["a", "b", "Video y"])
            self.assertEqual(bridge._audio.track["title"], "a")
            self.assertEqual(bridge.notices, ["Added to the queue"])

    def test_otherwise_it_plays_at_once_over_what_was_playing(self):
        bridge = self.make(False)
        Bridge.playAudio(bridge, "yt:" + "y" * 11)
        self.assertEqual(self.queue(bridge), ["Video y"])
        self.assertEqual(bridge._audio.track["title"], "Video y")

    def test_and_in_a_playlist_with_the_list_around_it(self):
        bridge = self.make(False, "playlist")
        Bridge.playAudio(bridge, "yt:" + "y" * 11)
        self.assertEqual(self.queue(bridge), ["Video x", "Video y", "Video z"])
        self.assertEqual(bridge._audio.track["title"], "Video y")


class PressingARecommendedTile(unittest.TestCase):
    def pressed(self, adds):
        bridge = make(self, adds)
        bridge._recommended_song = lambda index: {
            "key": "yt:" + "z" * 11, "title": "Song z", "artist": "", "live": False,
            "url": "https://example.invalid/z"} if index == 0 else None
        Bridge.pressNowRecommended(bridge, 0)
        Bridge.pressNowRecommended(bridge, 7)
        return [entry["title"] for entry in bridge._audio._queue], bridge._audio.track["title"]

    def test_it_goes_by_the_switch_too(self):
        queue, playing_now = self.pressed(True)
        self.assertEqual((queue, playing_now), (["a", "b", "Song z"], "a"))
        queue, playing_now = self.pressed(False)
        self.assertEqual((sorted(queue), playing_now), (["Song z", "a", "b"], "Song z"))


class TheSwitch(unittest.TestCase):
    def test_it_is_remembered(self):
        from test_audio import FakeEngine

        from weave.audio import AudioPlayer
        from weave.config import Config

        db = scratch_db(self)
        first = AudioPlayer(Config(raw={}), db=db, engine=FakeEngine())
        self.assertFalse(first.pressAdds)
        first.setPressAdds(True)
        self.assertTrue(AudioPlayer(Config(raw={}), db=db, engine=FakeEngine()).pressAdds)


if __name__ == "__main__":
    unittest.main()
