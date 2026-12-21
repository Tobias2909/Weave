"""Videos behind a channel's membership.

Nothing cheap says a video is members only. It is absent from the channel
feeds entirely, and the subscriptions feed reports availability as NA for
every entry, measured over a thousand of them. The one place the word arrives
is the live check, which is already made for the viewer count, so learning it
costs no request of its own.

Once it is known, three things follow: the card says so on the picture, a
press is refused rather than handing mpv an address that answers with a
sentence about joining the channel, and nothing asks about that video again,
because without a membership the answer cannot change.
"""

import tempfile
import unittest
from pathlib import Path

from weave.db import Database, VideoRow
from weave.sources import livecheck
from weave.ui.feed_model import FeedModel

CHANNEL = "yt:UCaaaaaaaaaaaaaaaaaaaaaa"


class ReadingTheAnswer(unittest.TestCase):
    def test_the_call_asks_for_it(self):
        from weave.config import Config

        printed = _command(Config(raw={}))
        self.assertTrue(printed, "the live check printed no template at all")
        self.assertIn("%(availability)s", printed[0])

    def test_a_members_only_video_says_so(self):
        state = livecheck.parse_line("aaaaaaaaaaa", "NA|NA|NA|subscriber_only")
        self.assertTrue(state.members_only)

    def test_an_ordinary_one_does_not(self):
        state = livecheck.parse_line("aaaaaaaaaaa", "12|is_live|NA|public")
        self.assertFalse(state.members_only)
        self.assertTrue(state.still_live)
        self.assertEqual(state.viewers, 12)

    def test_an_answer_from_before_this_was_asked_for_still_reads(self):
        # Three fields, which is what the older command printed. It must yield
        # the viewer count rather than being thrown away for being short.
        state = livecheck.parse_line("aaaaaaaaaaa", "31|is_live|NA")
        self.assertEqual(state.viewers, 31)
        self.assertFalse(state.members_only)


def _command(cfg):
    """The print template the live check sends, without making the call."""
    seen = {}

    def fake_run(command, *_a, **_k):
        seen["command"] = command
        raise livecheck.LiveCheckError("not run")

    real = livecheck.ytdlp.run
    livecheck.ytdlp.run = fake_run
    try:
        livecheck.check(cfg, "aaaaaaaaaaa")
    except livecheck.LiveCheckError:
        pass
    finally:
        livecheck.ytdlp.run = real
    command = seen["command"]
    return [one for one in command if one.startswith("%(")]


class StoringIt(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Theirs",
                                        published_at=1_700_000_000)])

    def test_a_video_is_not_members_only_to_begin_with(self):
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 0)

    def test_marking_it_sticks(self):
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 1)

    def test_and_can_be_taken_back(self):
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.db.set_members_only("yt:aaaaaaaaaaa", False)
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 0)

    def test_a_marked_one_leaves_the_ordinary_lists(self):
        # For almost every channel these cannot be opened, so rows nobody can
        # act on are noise in the feed, in a group and in the videos half.
        self.assertEqual([r["key"] for r in self.db.feed()], ["yt:aaaaaaaaaaa"])
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual(self.db.feed(), [])
        self.assertEqual(self.db.feed(channel_key=CHANNEL), [])

    def test_and_is_found_in_its_own_half(self):
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual([r["key"] for r in self.db.feed(channel_key=CHANNEL, members=True)],
                         ["yt:aaaaaaaaaaa"])

    def test_which_is_what_decides_the_button(self):
        self.assertEqual(self.db.channel_members_count(CHANNEL), 0)
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual(self.db.channel_members_count(CHANNEL), 1)

    def test_a_marked_stream_is_never_settled_again(self):
        self.db.mark_streams_pending(["yt:aaaaaaaaaaa"])
        self.assertEqual([row["key"] for row in self.db.streams_to_settle()],
                         ["yt:aaaaaaaaaaa"])
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual(self.db.streams_to_settle(), [],
                         "a members only stream was asked about again")

    def test_and_is_never_asked_when_it_starts(self):
        self.db.set_upcoming("yt:aaaaaaaaaaa", None)
        self.assertEqual([row["key"] for row in self.db.announcements_to_ask()],
                         ["yt:aaaaaaaaaaa"])
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertEqual(self.db.announcements_to_ask(), [],
                         "a members only announcement was asked about again")


class WhereTheyShow(unittest.TestCase):
    """Their own half always, a group while the button is on, nowhere else."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Behind the membership",
                     published_at=1_700_000_001, members_only=True),
            VideoRow("youtube", "bbbbbbbbbbb", CHANNEL, "An ordinary one",
                     published_at=1_700_000_000),
        ])
        self.group = self.db.create_group("A group")
        self.db.add_to_group(self.group, CHANNEL)
        self.db.set_members_wanted(CHANNEL, True)

    def in_group(self):
        return {row["ext_id"] for row in self.db.feed(group_id=self.group)}

    def test_a_group_holds_them_while_the_button_is_on(self):
        # A group is a list built by hand, so a channel in one is a channel
        # somebody wants to watch and what they asked for belongs there.
        self.assertEqual(self.in_group(), {"aaaaaaaaaaa", "bbbbbbbbbbb"})

    def test_and_stops_once_it_is_off(self):
        self.db.set_members_wanted(CHANNEL, False)
        self.assertEqual(self.in_group(), {"bbbbbbbbbbb"})

    def test_but_they_are_kept_and_still_in_their_own_half(self):
        self.db.set_members_wanted(CHANNEL, False)
        self.assertEqual({row["ext_id"] for row in
                          self.db.feed(channel_key=CHANNEL, members=True)},
                         {"aaaaaaaaaaa"})

    def test_the_feed_never_holds_them_either_way(self):
        self.assertEqual({row["ext_id"] for row in self.db.feed()}, {"bbbbbbbbbbb"})
        self.db.set_members_wanted(CHANNEL, False)
        self.assertEqual({row["ext_id"] for row in self.db.feed()}, {"bbbbbbbbbbb"})

    def test_and_neither_does_the_videos_half(self):
        self.assertEqual({row["ext_id"] for row in self.db.feed(channel_key=CHANNEL)},
                         {"bbbbbbbbbbb"})


class OnTheCard(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Theirs",
                                        published_at=1_700_000_000)])

    def row(self, members=False):
        rows = self.db.feed(channel_key=CHANNEL, members=members)
        return FeedModel._build(rows[0])

    def test_the_card_is_told_it_is_not_one(self):
        self.assertFalse(self.row()["isMembers"])

    def test_and_told_when_it_is(self):
        self.db.set_members_only("yt:aaaaaaaaaaa")
        self.assertTrue(self.row(members=True)["isMembers"])

    def test_a_listing_with_no_such_column_is_not_a_crash(self):
        # A search result and a playlist entry are built from a listing that
        # has no column for this, the way they have none for a start time.
        plain = {"key": "yt:bbbbbbbbbbb", "title": "From a listing", "channel_key": CHANNEL,
                 "channel_title": "One", "avatar_url": None, "thumbnail_url": None,
                 "published_at": 1, "duration_s": 60, "views": None, "likes": None,
                 "watched": 0, "platform": "youtube", "ext_id": "bbbbbbbbbbb",
                 "live_status": None}
        self.assertFalse(FeedModel._build(plain)["isMembers"])


class TheWatcherRecordsIt(unittest.TestCase):
    """Each of the three questions the watcher asks can come back this way,
    and each one has somewhere different to go afterwards."""

    def setUp(self):
        import tempfile as tmpmod

        from weave import poller
        from weave.config import Config

        self._tmp = tmpmod.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")
        self.poller = poller
        self.watcher = poller.LiveWatcher(self.db, Config(raw={}))
        self._real = poller.livecheck.check
        self.addCleanup(lambda: setattr(poller.livecheck, "check", self._real))
        poller.livecheck.check = lambda cfg, ext_id, *a, **k: livecheck.LiveState(
            ext_id, None, False, None, False, True)

    def video(self, live_status=None):
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Theirs",
                                        published_at=1_700_000_000,
                                        live_status=live_status)])
        return "yt:aaaaaaaaaaa"

    def test_a_freshly_published_one_is_marked_and_settled(self):
        key = self.video()
        self.db.mark_streams_pending([key])
        self.watcher._settle_streams(self.poller.Budget(self.db, {}, 900))
        self.assertEqual(self.db.video(key)["members_only"], 1)
        self.assertEqual(self.db.streams_to_settle(), [])

    def test_and_is_not_called_finished(self):
        # It was never seen running, so saying it has ended would be inventing
        # a state nothing here can see.
        key = self.video()
        self.db.mark_streams_pending([key])
        self.watcher._settle_streams(self.poller.Budget(self.db, {}, 900))
        self.assertIsNone(self.db.video(key)["live_status"])

    def test_an_announced_one_stops_being_asked_when_it_starts(self):
        key = self.video()
        self.db.set_upcoming(key, None)
        self.watcher._check_upcoming(self.poller.Budget(self.db, {}, 900))
        self.assertEqual(self.db.video(key)["members_only"], 1)
        self.assertEqual(self.db.announcements_to_ask(), [])

    def test_one_already_in_the_bar_leaves_it(self):
        key = self.video(live_status="is_live")
        self.watcher._check_youtube()
        row = self.db.video(key)
        self.assertEqual(row["members_only"], 1)
        self.assertEqual((row["live_status"], row["live_viewers"]), ("was_live", None))


class TheMembersFeed(unittest.TestCase):
    """The fourth per channel tab. It is the only address that carries this at
    all, so without it a members video is simply absent, which is how Weave
    behaved until now."""

    def test_it_has_an_address_of_its_own(self):
        from weave.sources import rss

        channel_id = "UCaaaaaaaaaaaaaaaaaaaaaa"
        self.assertEqual(rss.playlist_id(channel_id, rss.MEMBERS),
                         "UUMO" + channel_id[2:])
        self.assertIn("playlist_id=UUMO", rss.feed_url(channel_id, rss.MEMBERS))
        # The four tabs address four disjoint lists, so no two may share one.
        made = {rss.playlist_id(channel_id, kind)
                for kind in (rss.VIDEOS, rss.SHORTS, rss.LIVE, rss.MEMBERS)}
        self.assertEqual(len(made), 4)

    def test_everything_in_it_is_marked_on_arrival(self):
        from weave.sources import rss

        parsed = rss.parse(_FEED, rss.MEMBERS)
        self.assertTrue(parsed.videos)
        self.assertTrue(all(row.members_only for row in parsed.videos))

    def test_and_nothing_from_any_other_tab_is(self):
        from weave.sources import rss

        for kind in (rss.VIDEOS, rss.SHORTS, rss.LIVE, rss.CHANNEL):
            parsed = rss.parse(_FEED, kind)
            self.assertFalse(any(row.members_only for row in parsed.videos), kind)


class KeepingTheMark(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")

    def row(self, members_only):
        return VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Theirs",
                        published_at=1_700_000_000, members_only=members_only)

    def test_a_row_from_the_members_tab_is_stored_marked(self):
        self.db.upsert_videos([self.row(True)])
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 1)

    def test_and_a_source_that_cannot_tell_does_not_unmark_it(self):
        # Most sources are silent about this rather than saying no, so nothing
        # from one of them is an answer. Getting this wrong would unmark a
        # video the moment anything else listed it.
        self.db.upsert_videos([self.row(True)])
        self.db.upsert_videos([self.row(None)])
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 1)

    def test_a_tab_that_says_it_is_public_does(self):
        """Made for members first and opened to everybody later: the same
        video, turning up in the long form tab, which never carries one that
        is still behind the membership."""
        self.db.upsert_videos([self.row(True)])
        self.db.upsert_videos([self.row(False)])
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 0)

    def test_a_new_row_from_a_silent_source_is_not_marked(self):
        self.db.upsert_videos([self.row(None)])
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 0)


class WhichTabsSaySo(unittest.TestCase):
    def test_each_tab_says_what_it_knows(self):
        from weave.sources import rss

        self.assertIs(rss.members_mark(rss.MEMBERS), True)
        self.assertIs(rss.members_mark(rss.VIDEOS), False)
        self.assertIs(rss.members_mark(rss.LIVE), False)
        # Never measured for it, so neither is taken as an answer.
        self.assertIsNone(rss.members_mark(rss.SHORTS))
        self.assertIsNone(rss.members_mark(rss.CHANNEL))


class InAListing(unittest.TestCase):
    """A playlist, a search, the suggestions and the history all come from a
    flat listing, and the listing carries the members badge for nothing."""

    LINE = ("aaaaaaaaaaa\tTheirs\tOne\tUCaaaaaaaaaaaaaaaaaaaaaa\t600\tNA\t12\tNA"
            "\tNA\tNA\t{}")

    def test_the_badge_is_read(self):
        from weave.sources import flatlist

        marked = flatlist.parse(self.LINE.format("subscriber_only"))[0]
        public = flatlist.parse(self.LINE.format("NA"))[0]
        self.assertTrue(marked.members_only)
        self.assertFalse(public.members_only)
        self.assertTrue(flatlist.as_row(marked)["members_only"])

    def test_a_line_from_before_the_field_existed_is_not_marked(self):
        from weave.sources import flatlist

        old = "\t".join(self.LINE.split("\t")[:10])
        self.assertFalse(flatlist.parse(old)[0].members_only)

    def test_a_playlist_keeps_it_and_the_card_is_locked(self):
        from weave.ui.feed_model import FeedModel

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name) / "t.db")
        self.addCleanup(db.close)
        db.conn.execute("INSERT INTO playlists(ext_id, title, position, seen_at) "
                        "VALUES('PL1', 'A list', 0, 1)")
        db.conn.commit()
        db.replace_playlist_items("PL1", [
            {"ext_id": "aaaaaaaaaaa", "title": "Theirs", "members_only": True},
            {"ext_id": "bbbbbbbbbbb", "title": "Open", "members_only": False}])
        built = {row["key"]: FeedModel._build(row) for row in db.playlist_items("PL1")}
        self.assertTrue(built["yt:aaaaaaaaaaa"]["isMembers"])
        self.assertTrue(built["yt:aaaaaaaaaaa"]["isLocked"])
        self.assertFalse(built["yt:bbbbbbbbbbb"]["isMembers"])

    def test_a_suggestion_and_a_search_result_keep_it_too(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Database(Path(tmp.name) / "t.db")
        self.addCleanup(db.close)
        db.replace_cached(db.RECOMMENDED, [
            {"ext_id": "aaaaaaaaaaa", "title": "Theirs", "members_only": True}])
        self.assertEqual(db.cached(db.RECOMMENDED)[0]["members_only"], 1)
        flat = db.cached_flat(db.RECOMMENDED)
        self.assertEqual(db.decorate(flat)[0]["members_only"], 1)
        self.assertEqual(db.decorate(flat)[0]["member_of"], 0)


class AskingForTheMembersTab(unittest.TestCase):
    """Whether the tab is asked for at all, and what a 404 on it means."""

    def setUp(self):
        from weave import poller
        from weave.budget import Budget
        from weave.net import HttpError
        from weave.sources import rss

        self.poller_mod, self.Budget, self.rss = poller, Budget, rss
        self.HttpError = HttpError
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self._real = poller.rss.fetch
        self.addCleanup(setattr, poller.rss, "fetch", self._real)

    def make(self, on: bool):
        from weave.config import Config

        self.db.set_members_wanted("yt:UC1", on)
        cfg = Config(raw={"poll": {"poll_live_feeds": False}})
        return self.poller_mod.FeedPoller(self.db, cfg), cfg

    def answer(self, table):
        def fake(fetcher, ext_id, kind=self.rss.VIDEOS):
            found = table[kind]
            if isinstance(found, Exception):
                raise found
            return found
        self.poller_mod.rss.fetch = fake

    def kinds_asked(self, on: bool):
        made, _ = self.make(on)
        rows = self.db.channels_due(made._cfg.feed_tiers, limit=5, force=True)
        return {kind for _key, _ext, kind in made._feed_jobs(rows)}

    def test_no_channel_is_asked_unless_somebody_asked_for_it(self):
        # There is deliberately no discovery. Looking for the channels that
        # sell a membership would spend a request per channel in the library
        # to be told 404 by almost all of them.
        self.assertNotIn(self.rss.MEMBERS, self.kinds_asked(False))

    def test_and_one_that_was_asked_for_is(self):
        self.assertIn(self.rss.MEMBERS, self.kinds_asked(True))

    def run_round(self, on=True):
        made, cfg = self.make(on)
        budget = self.Budget(self.db, cfg.budget_limits, cfg.budget_window_s)
        return made._phase_rss(None, budget)

    def members_column(self):
        return self.db.channels()[0]["members"]

    def test_a_channel_that_sells_nothing_is_remembered_as_such(self):
        self.answer({self.rss.VIDEOS: self.rss.FeedResult("UC1", "One", [], self.rss.VIDEOS),
                     self.rss.MEMBERS: self.HttpError(404, "u")})
        _, _, failures = self.run_round()
        self.assertEqual(failures, 0)
        self.assertEqual(self.members_column(), 0)

    def test_a_refusal_leaves_the_question_open(self):
        # The endpoint answers a burst with a 404 as well, so a round where
        # the channel answered nothing at all decides nothing.
        self.answer({self.rss.VIDEOS: self.HttpError(404, "u"),
                     self.rss.CHANNEL: self.HttpError(404, "u"),
                     self.rss.MEMBERS: self.HttpError(404, "u")})
        self.run_round()
        self.assertIsNone(self.members_column())

    def test_one_that_answers_is_remembered_and_its_rows_are_marked(self):
        made = VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Theirs",
                        published_at=1_700_000_000, members_only=True)
        self.answer({self.rss.VIDEOS: self.rss.FeedResult("UC1", "One", [], self.rss.VIDEOS),
                     self.rss.MEMBERS: self.rss.FeedResult("UC1", "One", [made],
                                                           self.rss.MEMBERS)})
        self.run_round()
        self.assertEqual(self.members_column(), 1)
        self.assertIn("yt:UC1", self.db.channels_wanting_members())
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 1)

    def test_turning_it_off_stops_the_asking_and_keeps_the_rows(self):
        made = VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Theirs",
                        published_at=1_700_000_000, members_only=True)
        self.answer({self.rss.VIDEOS: self.rss.FeedResult("UC1", "One", [], self.rss.VIDEOS),
                     self.rss.MEMBERS: self.rss.FeedResult("UC1", "One", [made],
                                                           self.rss.MEMBERS)})
        self.run_round()
        self.db.set_members_wanted("yt:UC1", False)
        self.assertNotIn(self.rss.MEMBERS, self.kinds_asked(False))
        # Paid for once. They are still what that channel published, and
        # asking for them again later would cost the same requests over.
        self.assertEqual(self.db.channel_members_count("yt:UC1"), 1)


_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015"
      xmlns:media="http://search.yahoo.com/mrss/"
      xmlns="http://www.w3.org/2005/Atom">
 <yt:channelId>UCaaaaaaaaaaaaaaaaaaaaaa</yt:channelId>
 <title>Members-only videos</title>
 <author><name>One</name>
  <uri>https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa</uri></author>
 <entry>
  <id>yt:video:aaaaaaaaaaa</id>
  <yt:videoId>aaaaaaaaaaa</yt:videoId>
  <yt:channelId>UCaaaaaaaaaaaaaaaaaaaaaa</yt:channelId>
  <title>Behind the membership</title>
  <author><name>One</name>
   <uri>https://www.youtube.com/channel/UCaaaaaaaaaaaaaaaaaaaaaa</uri></author>
  <published>2026-09-07T12:00:00+00:00</published>
  <media:group>
   <media:thumbnail url="https://i.ytimg.com/vi/aaaaaaaaaaa/hqdefault.jpg"/>
   <media:community>
    <media:starRating count="200"/>
    <media:statistics views="0"/>
   </media:community>
  </media:group>
 </entry>
</feed>
"""


class WhatThePressSays(unittest.TestCase):
    """The channel page answers a press, whatever the answer is.

    The button used to disappear when a channel sold nothing, which says
    nothing about why and looks like a button that broke. It stays, since a
    channel can open a membership later, and the page says what was found.
    """

    def setUp(self):
        from weave.ui.bridge import Bridge

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.addCleanup(self.db.close)
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "One")
        self.Bridge = Bridge
        bridge = Bridge.__new__(Bridge)
        bridge._db = self.db
        bridge._view_channel = CHANNEL
        bridge._view_kind = "channel"
        bridge._members_note = ""
        bridge._members_note_channel = ""
        bridge._members_note_at = 0
        bridge._set_notice = lambda *_a, **_k: None
        bridge._set_status = lambda *_a, **_k: None
        bridge.reload = lambda: None
        bridge.viewChanged = _Quiet()
        bridge.viewArrived = _Quiet()
        self.bridge = bridge

    def note(self):
        return self.Bridge._get_channel_info(self.bridge).get("membersNote", "")

    def stored(self, members_only=True):
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", CHANNEL, "Theirs",
                                        published_at=1, members_only=members_only)])

    def test_nothing_is_said_before_anything_is_pressed(self):
        self.assertEqual(self.note(), "")

    def test_a_channel_that_sells_nothing_says_so_and_offers_to_look_again(self):
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        self.assertIn("No membership videos", self.note())
        self.assertIn("again", self.note())

    def test_a_membership_you_hold_says_they_will_play(self):
        self.stored()
        self.db.set_member_of(CHANNEL, True)
        self.Bridge._on_channel_members(self.bridge, CHANNEL, 1)
        self.assertIn("holds", self.note())

    def test_and_one_you_do_not_says_they_cannot_be_opened(self):
        self.stored()
        self.Bridge._on_channel_members(self.bridge, CHANNEL, 1)
        self.assertIn("cannot be opened", self.note())

    def test_a_tab_that_answered_with_nothing_reads_the_same_as_none(self):
        self.Bridge._on_channel_members(self.bridge, CHANNEL, 0)
        self.assertIn("No membership videos", self.note())

    def test_it_is_only_about_the_channel_it_was_pressed_on(self):
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        self.bridge._view_channel = "yt:UCbbbbbbbbbbbbbbbbbbbbbb"
        self.assertEqual(self.note(), "")

    def test_a_failure_is_about_the_channel_that_failed(self):
        # The answer can come after the page has moved on to another channel.
        # Taken as being about the one on screen, it switched that channel's
        # button off and left the one pressed switched on with nothing in it.
        other = "yt:UCbbbbbbbbbbbbbbbbbbbbbb"
        self.db.add_channel(other, "youtube", "UCbbbbbbbbbbbbbbbbbbbbbb", "Two")
        self.db.set_members_wanted(CHANNEL, True)
        self.db.set_members_wanted(other, True)
        self.bridge._view_channel = other
        self.Bridge._on_members_failed(self.bridge, CHANNEL, "no answer")
        self.assertFalse(self.db.channel(CHANNEL)["members_wanted"])
        self.assertTrue(self.db.channel(other)["members_wanted"])
        self.assertEqual(self.note(), "")
        self.bridge._view_channel = CHANNEL
        self.assertIn("no answer", self.note())

    def test_the_same_answer_twice_is_still_a_fresh_one(self):
        # The words cannot say "asked again" on their own, and the card's
        # countdown restarts on this number rather than on the text, or a
        # second answer that reads like the first would run out its clock.
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        first = self.Bridge._get_channel_info(self.bridge)["membersNoteAt"]
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        second = self.Bridge._get_channel_info(self.bridge)
        self.assertEqual(second["membersNote"], self.note())
        self.assertGreater(second["membersNoteAt"], first)

    def test_the_answer_can_be_taken_away_when_its_time_is_up(self):
        # What the bar along its foot calls when it fills.
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        self.Bridge.clearMembersNote(self.bridge)
        self.assertEqual(self.note(), "")

    def test_and_pressing_again_clears_the_last_answer(self):
        self.Bridge._on_no_membership(self.bridge, CHANNEL)
        self.bridge._cfg = None
        self.bridge._channel_members = None
        self.Bridge.wantMembers(self.bridge, CHANNEL, False)
        self.assertEqual(self.note(), "")


class _Quiet:
    def emit(self, *_a):
        pass


class PressingIt(unittest.TestCase):
    """A card marked for members is asked about before it is refused, in both
    places that reach the same address. One whose membership is held is not
    locked at all and is never asked about."""

    def bridge(self, members: bool):
        from tests.test_play import make_bridge

        # isLocked is the one the press reads: the mark says what a video is,
        # this says whether it can go anywhere. A membership you hold is
        # marked and still plays.
        row = {"key": "yt:aaaaaaaaaaa", "title": "Theirs", "channelKey": "yt:UC1",
               "url": "https://example/watch", "isLive": False, "isUpcoming": False,
               "scheduledText": "", "isMembers": members, "isLocked": members}
        made = make_bridge([row])
        # A real object underneath, since the question is a worker and a
        # worker needs something to belong to.
        from PySide6.QtCore import QObject

        from weave.config import Config

        QObject.__init__(made)
        made._cfg = Config(raw={})
        made.said = []
        made._set_notice = lambda text, *_a, **_k: made.said.append(text)
        return made

    def test_a_press_is_asked_about_rather_than_handed_to_mpv(self):
        from weave.poller import MembersCheck
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        self.assertEqual(made._player.calls, [])
        self.assertEqual([type(one) for one in made.launched], [MembersCheck])
        self.assertEqual(made.card_notes[-1][0], "yt:aaaaaaaaaaa",
                         "the card pressed does not say it is being asked about")

    def test_still_for_members_is_refused_and_says_why(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        Bridge._on_membership_checked(made, "yt:aaaaaaaaaaa", "locked")
        self.assertEqual(made._player.calls, [])
        self.assertEqual(made.said, ["that one is for members of the channel"])

    def test_open_to_everybody_now_plays(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        Bridge._on_membership_checked(made, "yt:aaaaaaaaaaa", "open")
        self.assertEqual(len(made._player.calls), 1)
        self.assertTrue(made.reloaded, "the card went on saying members")

    def test_a_membership_found_to_be_held_plays(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        Bridge._on_membership_checked(made, "yt:aaaaaaaaaaa", "member")
        self.assertEqual(len(made._player.calls), 1)

    def test_a_question_that_cannot_be_asked_takes_the_mark_at_its_word(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        Bridge._on_membership_check_failed(made, "yt:aaaaaaaaaaa", "offline")
        self.assertEqual(made._player.calls, [])
        self.assertEqual(made.said, ["that one is for members of the channel"])

    def test_an_ordinary_one_still_plays(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(False)
        Bridge.play(made, "yt:aaaaaaaaaaa")
        self.assertEqual(len(made._player.calls), 1)
        self.assertEqual(made.launched, [])

    def test_one_whose_membership_is_held_plays_with_nothing_asked(self):
        from weave.ui.bridge import Bridge

        made = self.bridge(True)
        made._model._rows["yt:aaaaaaaaaaa"]["isLocked"] = False
        Bridge.play(made, "yt:aaaaaaaaaaa")
        self.assertEqual(len(made._player.calls), 1,
                         "a membership that is held was refused anyway")
        self.assertEqual(made.launched, [], "a held membership was asked about")


class AQueueOfAPlaylist(unittest.TestCase):
    """Listening to a playlist queues the whole of it, and a members video in
    it would be reached and fail, which stops the listening at the song before
    it. So it is left out."""

    def test_a_locked_song_is_left_out(self):
        from weave.ui.bridge import Bridge

        rows = [
            {"key": "yt:aaaaaaaaaaa", "title": "One", "channelTitle": "", "thumbnail": "",
             "isLive": False, "url": "u1", "isLocked": False},
            {"key": "yt:bbbbbbbbbbb", "title": "Two", "channelTitle": "", "thumbnail": "",
             "isLive": False, "url": "u2", "isLocked": True},
            {"key": "yt:ccccccccccc", "title": "Three", "channelTitle": "", "thumbnail": "",
             "isLive": False, "url": "u3", "isLocked": False},
        ]

        class Model:
            def row_for_key(self, key):
                return next((row for row in rows if row["key"] == key), None)

            def row_at(self, index):
                return rows[index]

            def rowCount(self):
                return len(rows)

        class Audio:
            hasQueue = False

            def __init__(self):
                self.played = None

            def press_waits(self):
                return False

            def play_items(self, items, start=0):
                self.played = ([item["key"] for item in items], start)

        bridge = Bridge.__new__(Bridge)
        bridge._model = Model()
        bridge._audio = Audio()
        # The videos played in the window, which a hand-built bridge has none of.
        bridge._video = None
        bridge._view_kind = "playlist"
        bridge._set_status = lambda *a, **k: None
        bridge._set_notice = lambda *a, **k: None
        Bridge.playAudio(bridge, "yt:ccccccccccc")
        self.assertEqual(bridge._audio.played, (["yt:aaaaaaaaaaa", "yt:ccccccccccc"], 1))

        # While the music bar says to add, the one video joins the queue.
        added = []
        bridge._audio.press_waits = lambda: True
        bridge._queue_track = lambda track, play_next: added.append((track["key"], play_next))
        bridge._audio.played = None
        Bridge.playAudio(bridge, "yt:ccccccccccc")
        self.assertEqual((added, bridge._audio.played), ([("yt:ccccccccccc", False)], None))


if __name__ == "__main__":
    unittest.main()
