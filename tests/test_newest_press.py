"""The newest press is the one that is wanted.

A worker used to be refused while another of its kind was running. That was
meant to keep one press from asking twice, and it also threw away the press
after it: a second song pressed within the three seconds a station takes did
nothing at all, and a list, a search or a channel opened while another was
being read was never read and showed what was there before.
"""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from weave.config import Config
from weave.db import Database
from weave.sources import search as search_source
from weave.ui.areas import music
from weave.ui.bridge import Bridge
from weave.ui.names import CHANNEL, PLAYLIST, SEARCH
from weave.ui.navigation import MusicList

_app = QCoreApplication.instance() or QCoreApplication([])


class Wire:
    def __init__(self):
        self.slots = []

    def connect(self, slot, *_how):
        self.slots.append(slot)

    def emit(self, *said):
        for slot in list(self.slots):
            slot(*said)


class Asked:
    """A worker that never starts, with a wire for whatever is listened to."""

    LIKED, RADIO, SAMPLE = "liked", "radio", 5
    made: list = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.running = False
        self.cancelled = False
        self.wires = {}
        self.about = None
        Asked.made.append(self)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return self.wires.setdefault(name, Wire())

    def isRunning(self):
        return self.running

    def cancel(self):
        # Told to stop, and still at it for a while, as a real one is.
        self.cancelled = True

    def wait(self, *_a):
        raise AssertionError("the window stood still for a worker")


class Player:
    def __init__(self):
        self.track = {}
        self.played = []
        self.behind = []

    def play_items(self, items, start=0, **_how):
        self.track = items[start]
        self.played.append([item["key"] for item in items])

    def extend(self, items):
        self.behind += [item["key"] for item in items]
        return True


class Base(unittest.TestCase):
    KINDS = ("TrackList", "MusicSearch", "SearchFetcher", "PlaylistItemsFetcher", "LinkTarget",
             "ChannelMembersFetcher", "ArtistMusic", "ChannelPlaylistsFetcher",
             "ChannelFeedFetcher", "DetailFetcher")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="weave-test-")
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name) / "weave.db")
        self.addCleanup(self.db.close)
        Asked.made = []
        # A worker is replaced in every part of the bridge that starts it.
        parts = {sys.modules[part.__module__] for part in Bridge.__mro__
                 if part.__module__.startswith("weave.ui")}
        for kind in self.KINDS:
            starting = [part for part in parts if hasattr(part, kind)]
            self.assertTrue(starting, f"nothing starts a {kind}")
            for part in starting:
                patched = mock.patch.object(part, kind, Asked)
                patched.start()
                self.addCleanup(patched.stop)
        # Without what it sets off a few seconds after it is made.
        with mock.patch("weave.ui.bridge.QTimer.singleShot"):
            self.bridge = Bridge(self.db, Config(raw={}), mock.Mock(), mock.Mock())
        self.addCleanup(self.bridge.shutdown)
        # Whatever it starts by itself is not what is looked at here.
        self.bridge._launch = self.launch
        self.bridge.reload = lambda: None
        self.bridge._audio = None

    def launch(self, worker):
        worker.running = True
        return True

    def asked(self):
        return [one for one in Asked.made if one.running]


class Music(Base):
    def test_a_second_song_starts_while_the_first_ones_station_is_still_read(self):
        player = self.bridge._audio = Player()
        self.addCleanup(setattr, self.bridge, "_audio", None)
        self.bridge._play_station("aaaaaaaaaaa", "One", {"title": "One"})
        self.bridge._play_station("bbbbbbbbbbb", "Two", {"title": "Two"})
        self.assertEqual(player.played, [["yt:aaaaaaaaaaa"], ["yt:bbbbbbbbbbb"]])
        first, second = self.asked()
        self.assertTrue(first.cancelled)
        rows = [{"key": f"yt:{n * 11}", "videoId": n * 11, "title": n, "artist": "",
                 "thumbnail": ""} for n in "bc"]
        first.tracks.emit([dict(rows[0], key="yt:zzzzzzzzzzz", videoId="zzzzzzzzzzz")], "One")
        self.assertEqual(player.behind, [], "the first song's station came in behind the second")
        second.tracks.emit(rows, "Two")
        self.assertEqual(player.behind, ["yt:ccccccccccc"])

    def test_the_same_one_pressed_twice_is_asked_for_once(self):
        self.bridge._audio = None
        self.bridge._play_station("aaaaaaaaaaa", "One")
        self.bridge._play_station("aaaaaaaaaaa", "One")
        self.assertEqual(len(self.asked()), 1)

    def test_a_second_list_is_read_and_shown(self):
        first = MusicList("playlist", "PL1", "First")
        second = MusicList("playlist", "PL2", "Second")
        self.bridge._music_list = first
        self.bridge._fetch_music_list(first)
        self.bridge._music_list = second
        self.bridge._fetch_music_list(second)
        one, two = self.asked()
        one.tracks.emit([{"key": "yt:a"}], "First")
        self.assertTrue(self.bridge._searching, "the second is still on its way")
        two.tracks.emit([{"key": "yt:b"}], "Second")
        self.assertEqual(self.bridge._results, [{"key": "yt:b"}])
        self.assertFalse(self.bridge._searching)

    def test_the_shelves_in_hand_are_not_gathered_on_every_visit(self):
        self.bridge._shelves = [{"title": "One", "items": []}]
        self.bridge._shelves_age = int(time.time()) - 60
        with mock.patch.object(music, "MusicHome", Asked):
            self.bridge.loadHome()
            self.assertEqual(self.asked(), [])
            self.bridge.loadHome(force=True)
            self.assertEqual(len(self.asked()), 1)


class Searching(Base):
    def setUp(self):
        super().setUp()
        self.bridge._view_kind = SEARCH
        self.bridge._search_scope = "youtube"
        self.bridge._search_text = "cats"

    def rows(self, *names):
        return [{"ext_id": n * 11, "title": n, "channel_name": "", "channel_ext_id": "",
                 "duration_s": 60, "thumbnail_url": "", "views": 1, "published_at": None,
                 "live_status": None, "scheduled_at": None, "members_only": 0} for n in names]

    def test_a_filter_chosen_while_it_runs_is_asked_for_as_well(self):
        """And what comes back for the search without it is not kept as the
        answer to the one with it, which it was, for twenty hours."""
        self.bridge._fetch_results(1)
        plain = self.asked()[0]
        self.bridge._search_filters = search_source.Filters(length="long")
        self.bridge._fetch_results(1)
        self.assertEqual(len(self.asked()), 2)
        plain.results.emit("cats", 1, self.rows("a"))
        self.assertEqual(self.db.cached_flat(self.bridge._search_kind("cats")), [])
        self.assertTrue(self.bridge._loading_more)

    def test_other_words_are_asked_for_while_the_first_run(self):
        self.bridge._fetch_results(1)
        self.bridge._search_text = "dogs"
        self.bridge._fetch_results(1)
        self.assertEqual([one.args[2] for one in self.asked()], ["cats", "dogs"])

    def test_walking_back_onto_a_search_goes_on_where_it_was(self):
        """Scrolling down it asked for whatever page the last search had
        reached."""
        self.db.replace_cached(self.db.search_kind("cats"), self.rows("a", "b", "c"))
        self.bridge._search_next = 97
        self.bridge._restore_kept_search()
        self.assertEqual(self.bridge._search_next, 4)


class Reading(Base):
    def test_two_playlists_are_read_beside_one_another(self):
        self.db.replace_playlists([{"ext_id": "PL1", "title": "One"},
                                   {"ext_id": "PL2", "title": "Two"}])
        self.bridge._view_kind = PLAYLIST
        self.bridge._view_playlist = "PL1"
        self.bridge._fetch_playlist_items("PL1")
        self.bridge._view_playlist = "PL2"
        self.bridge._fetch_playlist_items("PL2")
        self.bridge._fetch_playlist_items("PL2")
        one, two = self.asked()
        self.assertFalse(one.cancelled)
        one.ready.emit("PL1", 3)
        self.assertEqual(self.bridge._page_reading[1], "PL2", "the open one is still being read")
        two.ready.emit("PL2", 3)
        self.assertEqual(self.bridge._page_reading, ("", "", ""))

    def test_a_channels_music_is_read_while_anothers_was(self):
        """The page showed the songs of the channel before, and its own were
        never asked for."""
        for name in "ab":
            self.db.add_channel(f"yt:UC{name * 22}", "youtube", f"UC{name * 22}", name)
        self.bridge._view_kind = CHANNEL
        self.bridge._view_channel = "yt:UC" + "a" * 22
        self.bridge._fetch_channel_music()
        self.bridge._view_channel = "yt:UC" + "b" * 22
        self.bridge._fetch_channel_music()
        one, two = self.asked()
        self.assertTrue(one.cancelled)
        one.failed.emit("too late")
        self.assertTrue(self.bridge._channel_music_busy)
        two.ready.emit("yt:UC" + "b" * 22,
                       {"artistId": "UCx", "artistName": "b", "songs": [{"key": "yt:s"}]})
        self.assertFalse(self.bridge._channel_music_busy)
        self.assertEqual(self.bridge._channel_music, [{"key": "yt:s"}])

    def test_a_second_artist_is_looked_up_instead_of_the_first(self):
        """The second name pressed did nothing until the first had answered,
        and then the window went to the first."""
        opened = []
        self.bridge.openChannel = opened.append
        for name in "abb":
            self.bridge.openArtistChannel("UC" + name * 22)
        one, two = self.asked()
        self.assertTrue(one.cancelled)
        one.identified.emit("UC" + "a" * 22, "UC" + "a" * 22, "a")
        self.assertEqual(opened, [])
        self.assertTrue(self.bridge._channel_looking, "the second is still looked up")
        two.identified.emit("UC" + "b" * 22, "UC" + "b" * 22, "b")
        self.assertEqual(opened, ["yt:UC" + "b" * 22])
        self.assertFalse(self.bridge._channel_looking)

    def test_a_second_link_is_followed_instead_of_the_first(self):
        opened = []
        self.bridge.openChannelPlaylist = lambda playlist, title: opened.append(playlist)
        for name in ("PL1", "PL2"):
            self.bridge._look_up_link(mock.Mock(kind="playlist", playlist_id=name))
        one, two = self.asked()
        one.playlist.emit("PL1", "One")
        two.playlist.emit("PL2", "Two")
        self.assertEqual(opened, ["PL2"])

    def test_the_panel_never_waits_for_the_one_before(self):
        self.bridge._detail_key = "yt:aaaaaaaaaaa"
        self.bridge._start_detail()
        self.bridge._detail_key = "yt:bbbbbbbbbbb"
        self.bridge._start_detail()
        one, two = self.asked()
        self.assertTrue(one.cancelled)
        one.failed.emit("comments", "late")
        self.assertTrue(self.bridge._detail_loading)
        two.comments.emit("yt:bbbbbbbbbbb", [{"text": "hello"}], {})
        self.assertEqual(self.bridge._detail_comments, [{"text": "hello"}])


if __name__ == "__main__":
    unittest.main()
