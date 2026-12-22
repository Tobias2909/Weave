"""The list model behind the grid.

The one behaviour worth pinning down here is what happens when more rows
arrive. Resetting a model sends the view back to the top, and being thrown to
the top is exactly what loading more at the bottom of a long list must not do.
"""

import os
import tempfile
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from weave.db import Database
from weave.ids import watch_url
from weave.sources.progress import filename_for
from weave.ui.feed_model import FeedModel

_app = QCoreApplication.instance() or QCoreApplication([])


def row(ext_id, title="A video"):
    return {
        "key": f"yt:{ext_id}", "platform": "youtube", "ext_id": ext_id,
        "channel_key": "yt:UC1", "title": title, "published_at": None,
        "thumbnail_url": None, "duration_s": 60, "views": 10, "likes": None,
        "live_status": None, "channel_title": "One", "avatar_url": None,
        "watched": False,
    }


class Showing(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.model = FeedModel(self.db)
        self.events = []
        self.model.modelReset.connect(lambda: self.events.append("reset"))
        self.model.rowsInserted.connect(lambda *_a: self.events.append("inserted"))
        self.changes = []
        self.model.dataChanged.connect(
            lambda first, last, *_a: self.changes.append((first.row(), last.row())))

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def progress(self):
        return self.model.row_at(0)["progress"]

    def with_a_resume_file(self, seconds, written):
        """mpv's own word on the first video, written down at that time."""
        folder = Path(self._tmp.name) / "watch_later"
        folder.mkdir(exist_ok=True)
        held = folder / filename_for(watch_url("youtube", "aaaaaaaaaaa"))
        held.write_text(f"start={seconds}\n")
        os.utime(held, (written, written))
        self.model = FeedModel(self.db, folder)

    def test_a_place_kept_here_is_the_bar(self):
        self.db.set_video_position("yt:aaaaaaaaaaa", 30.0, 60.0)
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual(self.progress(), 0.5)

    def test_the_length_kept_with_it_does_when_the_row_has_none(self):
        self.db.set_video_position("yt:aaaaaaaaaaa", 30.0, 120.0)
        self.model.show([dict(row("aaaaaaaaaaa"), duration_s=None)])
        self.assertEqual(self.progress(), 0.25)

    def test_of_two_places_the_later_one_counts(self):
        self.db.set_video_position("yt:aaaaaaaaaaa", 30.0, 60.0)
        self.with_a_resume_file(15.0, time.time() - 3600)
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual(self.progress(), 0.5)
        self.with_a_resume_file(15.0, time.time() + 3600)
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual(self.progress(), 0.25)

    def test_a_place_that_moves_is_said_on_its_card_alone(self):
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.changes.clear()
        self.model.note_progress("yt:bbbbbbbbbbb", 0.4)
        self.model.note_progress("yt:bbbbbbbbbbb", 0.4)
        self.model.note_progress("yt:zzzzzzzzzzz", 0.4)
        self.assertEqual(self.changes, [(1, 1)])
        self.assertEqual(self.model.row_at(1)["progress"], 0.4)

    def test_a_longer_list_that_starts_the_same_is_an_addition(self):
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.events.clear()
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb"), row("ccccccccccc")])
        self.assertEqual(self.events, ["inserted"])
        self.assertEqual(self.model.rowCount(), 3)

    def test_a_new_video_at_the_front_is_an_addition_too(self):
        # Where a feed puts what is new. This was a reset until a refresh
        # landing mid scroll was noticed throwing the reader to the top.
        self.model.show([row("aaaaaaaaaaa")])
        self.events.clear()
        self.model.show([row("zzzzzzzzzzz"), row("aaaaaaaaaaa")])
        self.assertEqual(self.events, ["inserted"])
        self.assertEqual([self.model.key_at(i) for i in range(2)],
                         ["yt:zzzzzzzzzzz", "yt:aaaaaaaaaaa"])

    def test_what_changed_on_the_rows_already_shown_is_said_with_an_addition(self):
        # A playlist read again that has gained a video at its end, the way a
        # series gains its next part, while an older part came out from behind
        # the membership. The card kept saying members until a restart drew
        # the list from nothing.
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.events.clear()
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb", title="Renamed"),
                         row("ccccccccccc")])
        self.assertEqual(self.events, ["inserted"])
        self.assertEqual(self.changes, [(1, 1)])
        self.assertEqual(self.model.row_at(1)["title"], "Renamed")

    def test_what_changed_behind_new_videos_at_the_front_is_said_where_it_now_is(self):
        # A feed that gained two videos at its top while the numbers on the
        # ones below moved. Those rows now stand two further down.
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.events.clear()
        self.model.show([row("yyyyyyyyyyy"), row("zzzzzzzzzzz"),
                         row("aaaaaaaaaaa", title="Renamed"), row("bbbbbbbbbbb")])
        self.assertEqual(self.events, ["inserted"])
        self.assertEqual(self.changes, [(2, 2)])

    def test_an_addition_with_nothing_else_changed_says_only_the_addition(self):
        self.model.show([row("aaaaaaaaaaa")])
        self.events.clear()
        self.model.show([row("zzzzzzzzzzz"), row("aaaaaaaaaaa")])
        self.model.show([row("zzzzzzzzzzz"), row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.assertEqual(self.events, ["inserted", "inserted"])
        self.assertEqual(self.changes, [])

    def test_a_list_in_another_order_is_a_reset(self):
        # Nothing to keep a place against, so the honest answer is a reset.
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.events.clear()
        self.model.show([row("bbbbbbbbbbb"), row("aaaaaaaaaaa")])
        self.assertEqual(self.events, ["reset"])

    def test_a_shorter_list_is_a_reset(self):
        # Going from the feed to a group is a shorter list of the same videos,
        # and a new list starts at the top.
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb")])
        self.events.clear()
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual(self.events, ["reset"])

    def test_rows_gone_from_the_same_list_are_removed_where_they_were(self):
        # A video taken out of the box being looked at. A reset threw the
        # reader back to the top of the box.
        removed = []
        self.model.rowsRemoved.connect(lambda _p, first, last: removed.append((first, last)))
        self.model.show([row(name * 11) for name in "abcde"])
        self.events.clear()
        self.model.show([row("a" * 11), row("c" * 11, title="Renamed"), row("e" * 11)],
                        in_place=True)
        self.assertEqual(self.events, [])
        self.assertEqual(removed, [(3, 3), (1, 1)])
        self.assertEqual([self.model.key_at(i) for i in range(3)],
                         ["yt:" + "a" * 11, "yt:" + "c" * 11, "yt:" + "e" * 11])
        self.assertEqual(self.changes, [(1, 1)], "and what changed on the rest is said")

    def test_a_list_read_again_in_another_order_is_still_a_reset(self):
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb"), row("ccccccccccc")])
        self.events.clear()
        self.model.show([row("ccccccccccc"), row("aaaaaaaaaaa")], in_place=True)
        self.assertEqual(self.events, ["reset"])

    def test_the_same_list_again_changes_rows_rather_than_resetting(self):
        # What a poll comes back with nearly every time: the same videos with
        # fresher numbers. A reset for that is what sent the grid to the top
        # once a minute, which is the whole reason for the check.
        self.model.show([row("aaaaaaaaaaa")])
        self.events.clear()
        self.model.show([row("aaaaaaaaaaa", title="Renamed")])
        self.assertEqual(self.events, [])
        self.assertEqual(self.changes, [(0, 0)])
        self.assertEqual(self.model.row_at(0)["title"], "Renamed")

    def test_only_the_rows_that_changed_are_announced(self):
        # Three hundred delegates rebinding once a minute for nothing is the
        # other way to get this wrong.
        first = [row(name * 11, title=name) for name in "abcde"]
        self.model.show(first)
        self.events.clear()
        second = [dict(one) for one in first]
        second[3]["title"] = "Renamed"
        self.model.show(second)
        self.assertEqual(self.events, [])
        self.assertEqual(self.changes, [(3, 3)])

    def test_neighbouring_changes_are_announced_as_one_stretch(self):
        first = [row(name * 11, title=name) for name in "abcde"]
        self.model.show(first)
        self.events.clear()
        second = [dict(one) for one in first]
        second[1]["title"] = "Renamed"
        second[2]["title"] = "Renamed too"
        self.model.show(second)
        self.assertEqual(self.changes, [(1, 2)])

    def test_the_same_list_with_nothing_changed_says_nothing(self):
        self.model.show([row("aaaaaaaaaaa")])
        self.events.clear()
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual((self.events, self.changes), ([], []))

    def test_the_first_list_of_all_is_a_reset(self):
        self.model.show([row("aaaaaaaaaaa")])
        self.assertEqual(self.events, ["reset"])

    def test_added_rows_keep_the_order_they_came_in(self):
        self.model.show([row("aaaaaaaaaaa")])
        self.model.show([row("aaaaaaaaaaa"), row("bbbbbbbbbbb"), row("ccccccccccc")])
        self.assertEqual([self.model.key_at(i) for i in range(3)],
                         ["yt:aaaaaaaaaaa", "yt:bbbbbbbbbbb", "yt:ccccccccccc"])

    def test_a_row_shaped_with_no_scheduled_at_column_is_never_upcoming(self):
        # Recommendations and playlist items never select scheduled_at at
        # all, so the row dict simply has no such key.
        self.model.show([row("aaaaaaaaaaa")])
        built = self.model.row_at(0)
        self.assertFalse(built["isUpcoming"])
        self.assertEqual(built["scheduledText"], "")

    def test_one_row_renewed_leaves_the_rest_and_its_progress_alone(self):
        waiting, other = row("aaaaaaaaaaa"), row("bbbbbbbbbbb")
        waiting["live_status"] = "is_upcoming"
        self.model.show([waiting, other])
        self.model.note_progress("yt:aaaaaaaaaaa", 0.4)
        said = []
        self.model.dataChanged.connect(lambda first, last, *_: said.append((first.row(), last.row())))
        self.model.renew(dict(waiting, live_status="is_live"))
        self.model.renew(dict(waiting, live_status="is_live"))
        self.model.renew(row("ccccccccccc"))
        found = self.model.row_for_key("yt:aaaaaaaaaaa")
        self.assertEqual((found["isLive"], found["isUpcoming"], found["progress"], said),
                         (True, False, 0.4, [(0, 0)]))

    def test_an_announced_video_is_marked_upcoming_with_its_start_time(self):
        one = row("aaaaaaaaaaa")
        one["live_status"] = "is_upcoming"
        one["scheduled_at"] = 1_900_000_000
        self.model.show([one])
        built = self.model.row_at(0)
        self.assertTrue(built["isUpcoming"])
        self.assertNotEqual(built["scheduledText"], "")
        # The card puts this where the age of an ordinary video goes, so an
        # announced stream that carries no clock time would leave a gap.
        self.assertIn(" at ", built["startsText"])

    def test_an_announcement_says_no_views_and_its_recording_does(self):
        # A listing counts an announcement at nothing, which read as "0
        # views" on every card waiting to start.
        waiting = row("aaaaaaaaaaa")
        waiting.update(live_status="is_upcoming", scheduled_at=1_900_000_000, views=0)
        recorded = row("bbbbbbbbbbb")
        recorded.update(live_status="was_live", views=0)
        self.model.show([waiting, recorded])
        self.assertEqual(self.model.row_at(0)["viewsText"], "")
        self.assertEqual(self.model.row_at(1)["viewsText"], "0")


if __name__ == "__main__":
    unittest.main()
