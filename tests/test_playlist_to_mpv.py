"""A video pressed inside a playlist, handed to mpv with the rest around it.

mpv used to be handed the playlist's own address and read the list from
YouTube itself, so a private or a deleted entry the window had left out came
back there, and mpv stumbled on it when it got that far. Now the pressed video
goes over alone and the playable rest is put around it once mpv reports it,
named the way mpv names a list it read itself. Only where what is stored may
stop short of the list does the list's address still go.
"""

import unittest

from weave.player.mpv import _named_list
from weave.sources.playlists import ITEM_CAP

from . import support

LIST = "PLaround"


def entry(n, title=None, members=False):
    return {"ext_id": f"vid{n:02d}aaaaaa"[:11], "title": title or f"Video {n}",
            "channel_name": "Someone", "channel_ext_id": "UCsomeone", "duration_s": 60,
            "thumbnail_url": None, "views": 1, "published_at": None,
            "members_only": members}


def watch(n):
    return f"https://www.youtube.com/watch?v=vid{n:02d}aaaaaa"[:43]


def card(n):
    return {"key": f"yt:vid{n:02d}aaaaaa"[:14], "title": f"Video {n}", "url": watch(n),
            "isLive": False, "isUpcoming": False, "scheduledText": ""}


class APressInAPlaylist(unittest.TestCase):
    def setUp(self):
        from tests.test_play import make_bridge

        self.db = support.scratch_db(self)
        self.db.replace_playlists([{"ext_id": LIST, "title": "A list"}])
        self.db.replace_playlist_items(LIST, [
            entry(0), entry(1, title="[Private video]"), entry(2), entry(3, members=True),
            entry(4), entry(5, title="[Deleted video]"), entry(6)])
        self.bridge = make_bridge([card(n) for n in range(7)])
        self.bridge._db = self.db
        self.bridge._view_kind = "playlist"
        self.bridge._view_playlist = LIST
        self.bridge._queue_on_start = None

    def press(self, n):
        from weave.ui.bridge import Bridge

        Bridge.play(self.bridge, card(n)["key"])

    def test_the_pressed_video_goes_alone_and_not_the_lists_address(self):
        self.press(2)
        self.assertEqual([url for url, *_ in self.bridge._player.calls], [watch(2)])

    def test_only_what_can_be_played_is_put_around_it_in_the_order_shown(self):
        self.press(2)
        key, after, _at, before, titles = self.bridge._queue_on_start
        self.assertEqual(key, card(2)["key"])
        self.assertEqual(before, [watch(0)])
        self.assertEqual(after, [watch(4), watch(6)])
        self.assertEqual(titles, {watch(0): "Video 0", watch(4): "Video 4",
                                  watch(6): "Video 6"})

    def test_a_turned_round_list_has_the_rest_around_it_too(self):
        self.db.set_playlist_reversed(LIST, True)
        self.press(4)
        _key, after, _at, before, _titles = self.bridge._queue_on_start
        self.assertEqual(before, [watch(6)])
        self.assertEqual(after, [watch(2), watch(0)])

    def test_a_list_stored_only_as_far_as_a_reading_goes_goes_as_its_address(self):
        # Whatever lies past that depth is known only to YouTube, and the
        # list's own address is the one way mpv still reaches it.
        with self.db.conn as conn:
            conn.execute("UPDATE playlists SET skipped=? WHERE ext_id=?", (ITEM_CAP - 5, LIST))
        self.press(2)
        self.assertEqual([url for url, *_ in self.bridge._player.calls],
                         [f"{watch(2)}&list={LIST}"])
        self.assertIsNone(self.bridge._queue_on_start)

    def test_turned_round_it_still_goes_alone_however_long(self):
        # mpv plays the address of a list from its start, so turned round there
        # is nothing to fall back on but what is stored.
        with self.db.conn as conn:
            conn.execute("UPDATE playlists SET skipped=? WHERE ext_id=?", (ITEM_CAP, LIST))
        self.db.set_playlist_reversed(LIST, True)
        self.press(2)
        self.assertEqual([url for url, *_ in self.bridge._player.calls], [watch(2)])
        self.assertIsNotNone(self.bridge._queue_on_start)


class TheListMpvIsHanded(unittest.TestCase):
    def test_each_address_under_its_title(self):
        made = _named_list(["https://a/1", "https://a/2"], {"https://a/1": "One"})
        self.assertEqual(made, "memory://#EXTM3U\n#EXTINF:0,One\nhttps://a/1\nhttps://a/2\n")

    def test_a_title_cannot_start_an_entry_of_its_own(self):
        made = _named_list(["https://a/1"], {"https://a/1": "Two\nfile:///etc/passwd\r\n"})
        self.assertEqual(made.split("\n")[1:3],
                         ["#EXTINF:0,Two file:///etc/passwd", "https://a/1"])


if __name__ == "__main__":
    unittest.main()
