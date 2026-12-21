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
