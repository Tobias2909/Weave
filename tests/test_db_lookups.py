"""The lists are read by key, and count what they show.

A join on a column with no index reads the whole table for every row of the
list. MEASURED on a real library: a playlist of three hundred took 139 ms, on
the thread that paints, and 1 ms once its channel was looked up by its key.
"""

import unittest

from tests.support import scratch_db
from weave.db import VideoRow


def channel_id(n: int) -> str:
    return f"UC{n:022d}"


class ReadByKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = scratch_db(self)
        self.asked: list[str] = []

    def plans(self, ask) -> list[str]:
        """What SQLite does for every query made while asking."""
        conn = self.db.conn
        conn.set_trace_callback(self.asked.append)
        try:
            ask()
        finally:
            conn.set_trace_callback(None)
        return [row["detail"] for said in self.asked if said.lstrip().startswith("SELECT")
                for row in conn.execute("EXPLAIN QUERY PLAN " + said)]

    def test_no_list_reads_a_whole_table_for_each_of_its_rows(self) -> None:
        for name, ask in {
            "a playlist": lambda: self.db.playlist_items("PLx"),
            "the suggestions": lambda: self.db.cached("recommended"),
            "videos nobody is known for": lambda: self.db.videos_without_an_owner("history"),
            "one in no feed": lambda: self.db.video("yt:aaaaaaaaaaa"),
            "names for a queue": lambda: self.db.known_videos(["aaaaaaaaaaa"]),
            "the gone ones": self.db.gone_videos,
        }.items():
            with self.subTest(name):
                self.asked.clear()
                plans = self.plans(ask)
                self.assertTrue(plans)
                # The list itself may be walked. What is joined to it may not,
                # and SQLite says so by building an index of its own as well.
                walked = [plan for plan in plans if plan.startswith("SCAN")
                          and plan.split()[1] not in ("g", "r", "i")]
                self.assertEqual(walked, [])
                self.assertFalse([plan for plan in plans if "AUTOMATIC" in plan])

    def test_the_index_that_was_replaced_goes(self) -> None:
        from weave.db import Database
        with self.db.conn as conn:
            conn.execute("CREATE INDEX videos_by_channel ON videos (channel_key)")
            conn.execute("UPDATE meta SET value='55' WHERE key='schema_version'")
        self.db.close()
        again = Database(self.db.path)
        self.addCleanup(again.close)
        names = {row["name"] for row in again.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'")}
        self.assertNotIn("videos_by_channel", names)
        self.assertIn("videos_by_channel_and_date", names)


class OneCardEachTests(unittest.TestCase):
    def test_two_channels_of_one_name_do_not_make_two_cards(self) -> None:
        db = scratch_db(self)
        db.remember_channel(f"yt:{channel_id(1)}", "youtube", channel_id(1), "Same name")
        db.add_channel(f"yt:{channel_id(2)}", "youtube", channel_id(2), "Same name")
        db.replace_cached("history", [{"ext_id": "aaaaaaaaaaa", "title": "One"}])
        db.remember_owner("aaaaaaaaaaa", "Same name")
        rows = db.cached("history")
        self.assertEqual([row["key"] for row in rows], ["yt:aaaaaaaaaaa"])
        self.assertEqual(rows[0]["channel_key"], f"yt:{channel_id(2)}",
                         "the one followed answers")


class CountsMatchTheListsTests(unittest.TestCase):
    """The number beside a row of the sidebar is how many cards are behind it."""

    def setUp(self) -> None:
        self.db = scratch_db(self)
        self.key = f"yt:{channel_id(1)}"
        self.db.add_channel(self.key, "youtube", channel_id(1), "One")
        self.db.upsert_videos([
            VideoRow("youtube", ext_id, self.key, ext_id, published_at=1_700_000_000,
                     is_short=False, members_only=members)
            for ext_id, members in (("openopenope", False), ("gonegonegon", False),
                                    ("membersonly", True))])
        self.db.mark_unavailable("gonegonegon")
        self.group = self.db.create_group("Mine")
        self.db.add_to_group(self.group, self.key)

    def counted(self) -> int:
        return next(g["unwatched"] for g in self.db.groups() if g["id"] == self.group)

    def test_the_feed(self) -> None:
        self.assertEqual(len(self.db.feed()), 1)
        self.assertEqual(self.db.unwatched_total(), 1)

    def test_a_group(self) -> None:
        self.assertEqual(self.counted(), len(self.db.feed(group_id=self.group)))
        self.assertEqual(self.counted(), 1)

    def test_a_group_with_the_members_videos_wanted(self) -> None:
        self.db.conn.execute("UPDATE channels SET members_wanted=1")
        self.assertEqual(self.counted(), len(self.db.feed(group_id=self.group)))
        self.assertEqual(self.counted(), 2)


if __name__ == "__main__":
    unittest.main()
