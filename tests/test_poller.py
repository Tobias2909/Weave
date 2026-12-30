"""Background workers. No network, the sources are stubbed.

These exist because a missing attribute inside a worker is invisible until it
runs, and a worker only runs against the network. One such mistake stopped the
whole live check and took the results that had already been gathered with it.
"""

import contextlib
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PySide6.QtCore import QCoreApplication

from weave import poller
from weave.budget import FEEDS, Budget
from weave.config import Config
from weave.db import Database, FeedTiers, VideoRow
from weave.ids import ChannelRef
from weave.net import HttpError
from weave.sources import rss
from weave.sources.livecheck import LiveState
from weave.sources.sweep import SweptVideo

_app = QCoreApplication.instance() or QCoreApplication([])


class WorkerConstruction(unittest.TestCase):
    """Every worker has to survive being built and cancelled, which is what
    the shutdown path does to all of them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_each_worker_builds_and_cancels(self):
        workers = [
            poller.FeedPoller(self.db, self.cfg),
            poller.ChannelAdder(self.db, self.cfg,
                                ChannelRef("youtube", "id", "UCabcdefghijklmnopqrstuv")),
            poller.SubsImporter(self.db, self.cfg),
            poller.ChannelDetailsFetcher(self.db, self.cfg, "yt:UC1", "UC1"),
            poller.LiveWatcher(self.db, self.cfg),
            poller.TwitchLogin(self.db, self.cfg),
            poller.DetailFetcher(self.db, self.cfg, "yt:aaaaaaaaaaa", "aaaaaaaaaaa",
                                 "https://www.youtube.com/watch?v=aaaaaaaaaaa"),
        ]
        for worker in workers:
            with self.subTest(worker=type(worker).__name__):
                worker.cancel()
                self.assertFalse(worker.isRunning())


class YoutubeLiveCheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Still going", live_status="is_live"),
            VideoRow("youtube", "bbbbbbbbbbb", "yt:UC1", "Finished", live_status="is_live"),
        ])
        self.watcher = poller.LiveWatcher(self.db, self.cfg)
        self._real = poller.livecheck.check
        answers = {
            "aaaaaaaaaaa": LiveState("aaaaaaaaaaa", 3707, True),
            "bbbbbbbbbbb": LiveState("bbbbbbbbbbb", None, False),
        }
        poller.livecheck.check = lambda cfg, ext_id, *a, **k: answers[ext_id]

    def tearDown(self):
        poller.livecheck.check = self._real
        self.db.close()
        self._tmp.cleanup()

    def test_a_running_stream_gets_its_viewer_count(self):
        self.watcher._check_youtube()
        row = self.db.video("yt:aaaaaaaaaaa")
        self.assertEqual((row["live_viewers"], row["live_status"]), (3707, "is_live"))

    def test_a_finished_stream_leaves_the_bar_but_stays_in_the_feed(self):
        self.watcher._check_youtube()
        row = self.db.video("yt:bbbbbbbbbbb")
        self.assertEqual((row["live_viewers"], row["live_status"]), (None, "was_live"))
        self.assertIn("bbbbbbbbbbb", [r["ext_id"] for r in self.db.feed(hide_watched=False)])

    def test_it_reports_how_many_are_still_live(self):
        self.assertEqual(self.watcher._check_youtube(), 1)

    def test_a_counted_stream_orders_against_twitch(self):
        self.db.add_channel("twitch:alpha", "twitch", "alpha", "Alpha")
        self.db.replace_live("twitch", [{"channel_key": "twitch:alpha", "login": "alpha",
                                         "display_name": "Alpha", "viewers": 100}])
        self.watcher._check_youtube()
        # The whole point. Before it had a count, the busy YouTube stream was
        # always sorted behind every Twitch one.
        self.assertEqual([r["platform"] for r in self.db.live_now()][0], "youtube")


    def test_it_is_asked_without_twitch_as_well(self):
        """No login, or Twitch being down, and no YouTube stream was ever
        counted, settled or found to have ended."""
        def down(*_a, **_k):
            raise poller.twitch.TwitchError("503")

        for stored, client, connected, said in (
                (None, None, [False], []),
                (object(), down, [], ["Twitch, 503"])):
            with (self.subTest(said=said),
                  mock.patch.object(poller.tokens, "load", lambda stored=stored: stored),
                  mock.patch.object(poller.twitch, "Client", client)):
                told, trouble, found = [], [], []
                self.watcher.twitchLogin.connect(told.append)
                self.watcher.failed.connect(trouble.append)
                self.watcher.updated.connect(found.append)
                self.watcher.run()
                self.assertEqual((told, trouble, found), (connected, said, [1]))
                self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["live_viewers"], 3707)
            self.watcher = poller.LiveWatcher(self.db, self.cfg)


class FeedJobs(unittest.TestCase):
    """Which feeds a round asks for."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.db.add_channel("yt:UC2", "youtube", "UC2", "Two")
        self.poller = poller.FeedPoller(self.db, self.cfg)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def rows(self):
        return self.db.channels_due(self.cfg.feed_tiers)

    def test_a_channel_nobody_has_looked_at_gets_both_feeds(self):
        # Streams live in their own tab, so a channel not asked for it shows a
        # stream only once it has ended. Nothing else reveals that a channel
        # streams unless it is subscribed, so the first round asks and the
        # answer is remembered.
        jobs = self.poller._feed_jobs(self.rows())
        self.assertEqual({kind for _, _, kind in jobs}, {rss.VIDEOS, rss.LIVE})
        self.assertIn(("yt:UC1", "UC1", rss.LIVE), jobs)

    def test_one_without_a_streams_tab_gets_only_its_videos(self):
        self.db.set_channel_streams("yt:UC1", False)
        self.db.set_channel_streams("yt:UC2", True)
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC2", "UC2", rss.LIVE), jobs)
        self.assertNotIn(("yt:UC1", "UC1", rss.LIVE), jobs)
        self.assertEqual(len(jobs), 3)

    def test_the_ones_nobody_has_looked_at_are_asked_a_few_at_a_time(self):
        # Asking all of them at once would double a round and press against
        # the request ceiling, and the answer is kept for good, so there is no
        # hurry. Known streamers are not part of that limit.
        for index in range(3, 9):
            self.db.add_channel(f"yt:UC{index}", "youtube", f"UC{index}", f"C{index}")
        self.db.set_channel_streams("yt:UC1", True)
        jobs = self.poller._feed_jobs(self.rows())
        live = [key for key, _, kind in jobs if kind == rss.LIVE]
        self.assertIn("yt:UC1", live)
        self.assertEqual(len(live), 1 + poller.LIVE_PROBES_PER_TICK)

    def test_a_channel_seen_streaming_keeps_its_live_feed(self):
        self.db.set_channel_streams("yt:UC2", False)
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC2", "Stream",
                                        live_status="was_live")])
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC2", "UC2", rss.LIVE), jobs)

    def test_a_remembered_variant_is_used(self):
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        # Stamped, so this round is not one of the weekly re-tests, which
        # would ask for the long form tab instead and is its own test below.
        self.db.stamp_variant_checked("yt:UC1")
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC1", "UC1", rss.CHANNEL), jobs)

    def test_a_channel_on_the_mixed_feed_has_its_shorts_tab_read_too(self):
        # The mixed feed says nothing about the kind of what it carries, so
        # without this its Shorts arrive looking like ordinary videos and go
        # straight into the feed.
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        self.db.stamp_variant_checked("yt:UC1")
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC1", "UC1", rss.SHORTS), jobs)
        self.assertNotIn(("yt:UC2", "UC2", rss.SHORTS), jobs)

    def test_every_channel_on_the_mixed_feed_is_swept_in_its_own_round(self):
        # This was capped at two a tick, and the cap was the bug. A round is
        # ordered by how far past due a channel is, so the two slots went to
        # the most dormant channels while the ones actually posting Shorts
        # waited hours with their rows unsorted. It is not extra volume: a
        # channel qualifies once per its own interval either way.
        for index in range(3, 9):
            self.db.add_channel(f"yt:UC{index}", "youtube", f"UC{index}", f"C{index}")
            self.db.set_feed_variant(f"yt:UC{index}", rss.CHANNEL)
            self.db.stamp_variant_checked(f"yt:UC{index}")
        jobs = self.poller._feed_jobs(self.rows())
        shorts = [key for key, _, kind in jobs if kind == rss.SHORTS]
        self.assertEqual(len(shorts), 6)

    def test_a_channel_on_the_mixed_feed_is_offered_the_long_form_tab_again(self):
        # A fallback is a guess about a tab that may appear later, and one
        # taken during a refusal is simply wrong, so it is re-tested.
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        self.db.stamp_shorts_sweep("yt:UC1")
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC1", "UC1", rss.VIDEOS), jobs)
        self.assertNotIn(("yt:UC1", "UC1", rss.CHANNEL), jobs)

    def test_the_re_test_waits_for_the_rows_of_unknown_kind_to_be_settled(self):
        # Being on the mixed feed is the only record that those rows could be
        # Shorts. Clearing the fallback first would leave a Short in the feed
        # for good, so they are settled and the channel leaves afterwards.
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Unknown")])
        unsorted = self.db.channels_with_unsorted_rows()
        self.assertEqual(unsorted, {"yt:UC1"})
        jobs = self.poller._feed_jobs(self.rows(), unsorted)
        self.assertIn(("yt:UC1", "UC1", rss.CHANNEL), jobs)
        self.assertNotIn(("yt:UC1", "UC1", rss.VIDEOS), jobs)

    def test_the_re_test_no_longer_waits_for_a_sweep_it_may_never_get(self):
        # The deadlock. It used to wait for the channel's Shorts tab to have
        # been read, and MEASURED on a real library 14 of the 44 channels on
        # the mixed feed never had been, because the sweep was capped and the
        # cap went to dormant channels. Those 14 could never leave the mixed
        # feed, so they kept pouring rows of unknown kind into the feed.
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        self.assertFalse(self.db.channels()[0]["shorts_sweep_at"])
        jobs = self.poller._feed_jobs(self.rows(), self.db.channels_with_unsorted_rows())
        self.assertIn(("yt:UC1", "UC1", rss.VIDEOS), jobs)

    def test_a_re_tested_channel_is_not_asked_again_for_a_week(self):
        self.db.set_feed_variant("yt:UC1", rss.CHANNEL)
        self.db.stamp_shorts_sweep("yt:UC1")
        self.db.stamp_variant_checked("yt:UC1")
        jobs = self.poller._feed_jobs(self.rows())
        self.assertIn(("yt:UC1", "UC1", rss.CHANNEL), jobs)


class FeedFallback(unittest.TestCase):
    """A 404 on a tab feed is ambiguous, and getting that wrong would rewrite
    every channel to the mixed feed the first time the endpoint pushed back."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch

    def tearDown(self):
        poller.rss.fetch = self._real
        self.db.close()
        self._tmp.cleanup()

    def answer(self, mapping):
        def fake(fetcher, ext_id, kind=rss.VIDEOS):
            outcome = mapping[kind]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        poller.rss.fetch = fake

    def test_a_tab_that_answers_costs_one_request(self):
        self.answer({rss.VIDEOS: rss.FeedResult("UC1", "One", [], rss.VIDEOS)})
        result, cost, variant = self.poller._fetch_one(None, "UC1", rss.VIDEOS)
        self.assertEqual((cost, variant), (1, None))
        self.assertEqual(result.kind, rss.VIDEOS)

    def test_a_missing_tab_decides_nothing_by_itself(self):
        # It used to buy the mixed feed there and then and remember it. The
        # endpoint refuses with a 404 as well, so that handed a hundred
        # healthy channels to the feed that carries Shorts.
        self.answer({rss.VIDEOS: HttpError(404, "u"),
                     rss.CHANNEL: rss.FeedResult("UC1", "One", [], rss.CHANNEL)})
        result, cost, note = self.poller._fetch_one(None, "UC1", rss.VIDEOS)
        self.assertIsNone(result)
        self.assertEqual((cost, note), (1, poller.MISSING_LONG_FORM))

    def test_a_missing_shorts_tab_answers_with_nothing_rather_than_raising(self):
        self.answer({rss.SHORTS: HttpError(404, "u")})
        result, cost, note = self.poller._fetch_one(None, "UC1", rss.SHORTS)
        self.assertIsNone(result)
        self.assertEqual((cost, note), (1, None))

    def test_a_missing_streams_tab_answers_with_nothing_rather_than_raising(self):
        # There is nothing to fall back to for this one. A channel that has
        # never streamed genuinely has no streams tab, so the caller is handed
        # no result and decides what it meant by whether the videos feed of
        # the same channel answered in the same round.
        self.answer({rss.LIVE: HttpError(404, "u")})
        result, cost, variant = self.poller._fetch_one(None, "UC1", rss.LIVE)
        self.assertIsNone(result)
        self.assertEqual((cost, variant), (1, None))

    def test_a_refusal_of_the_mixed_feed_itself_is_still_an_error(self):
        # Nothing to be ambiguous about: the mixed feed is the last address
        # there is, so a 404 on it is a failure like any other.
        self.answer({rss.CHANNEL: HttpError(404, "u")})
        with self.assertRaises(HttpError):
            self.poller._fetch_one(None, "UC1", rss.CHANNEL)


class SweepDetector(unittest.TestCase):
    """One call over every subscription, turned into a list of the channels
    worth asking. This is what makes a new video arrive in one sweep interval
    instead of in a full lap of several hundred feeds."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UCabcdefghijklmnopqrstuv", "youtube",
                            "UCabcdefghijklmnopqrstuv", "One")
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa",
                                        "yt:UCabcdefghijklmnopqrstuv", "Known")])
        self.db.mark_polled("yt:UCabcdefghijklmnopqrstuv")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.sweep.fetch
        self.budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)

    def tearDown(self):
        poller.sweep.fetch = self._real
        self.db.close()
        self._tmp.cleanup()

    def answer(self, videos):
        poller.sweep.fetch = lambda *a, **k: videos

    def test_a_new_video_promotes_its_channel(self):
        self.assertEqual(self.db.channels_due(self.cfg.feed_tiers), [])
        self.answer([SweptVideo("zzzzzzzzzzz", 300, None, "UCabcdefghijklmnopqrstuv")])
        self.poller._phase_sweep(self.budget)
        self.assertEqual([r["key"] for r in self.db.channels_due(self.cfg.feed_tiers)],
                         ["yt:UCabcdefghijklmnopqrstuv"])

    def test_nothing_new_promotes_nothing(self):
        self.answer([SweptVideo("aaaaaaaaaaa", 300, None, "UCabcdefghijklmnopqrstuv")])
        self.poller._phase_sweep(self.budget)
        self.assertEqual(self.db.channels_due(self.cfg.feed_tiers), [])

    def test_the_sweep_marks_the_channels_it_lists(self):
        # Something new or not. Coverage is about which channels the sweep
        # watches, and it watches every channel whose videos it lists.
        self.answer([SweptVideo("aaaaaaaaaaa", 300, None, "UCabcdefghijklmnopqrstuv")])
        self.poller._phase_sweep(self.budget)
        self.assertTrue(self.db.channels()[0]["sweep_seen_at"])
        self.assertEqual(self.db.sweep_coverage(30), (1, 1))

    def test_the_views_it_carries_are_applied(self):
        self.answer([SweptVideo("aaaaaaaaaaa", 300, None, "UCabcdefghijklmnopqrstuv",
                                views=4400)])
        self.poller._phase_sweep(self.budget)
        row = self.db.conn.execute("SELECT views FROM videos WHERE key='yt:aaaaaaaaaaa'").fetchone()
        self.assertEqual(row["views"], 4400)

    def test_a_covered_channel_is_left_alone_while_the_sweep_is_fresh(self):
        # Just polled, and the sweep has named it. Half an hour later it is
        # not due, where the hot tier alone would have asked it twice.
        self.answer([SweptVideo("aaaaaaaaaaa", 300, None, "UCabcdefghijklmnopqrstuv")])
        self.poller._phase_sweep(self.budget)
        now = int(time.time())
        self.db.conn.execute("UPDATE channels SET last_polled_at=?", (now - 1800,))
        self.db.conn.execute("UPDATE videos SET published_at=?", (now - 3600,))
        self.db.conn.commit()
        self.assertTrue(self.poller._sweep_fresh())
        self.assertEqual(self.db.channels_due(self.cfg.feed_tiers, sweep_fresh=True), [])
        # And back on its tier the moment the sweep is stale.
        self.db.set_state("sweep_at", str(now - self.cfg.sweep_stale_s - 1))
        self.assertFalse(self.poller._sweep_fresh())

    def test_a_recent_sweep_is_not_repeated(self):
        calls = []
        poller.sweep.fetch = lambda *a, **k: calls.append(1) or []
        self.poller._phase_sweep(self.budget)
        self.poller._phase_sweep(self.budget)
        self.assertEqual(len(calls), 1)

    def test_a_failed_sweep_is_retried_rather_than_waiting_out_the_interval(self):
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise poller.sweep.SweepError("nope")

        poller.sweep.fetch = boom
        self.poller._phase_sweep(self.budget)
        self.poller._phase_sweep(self.budget)
        self.assertEqual(len(calls), 2)


class BudgetedRound(unittest.TestCase):
    """A round is trimmed to what the endpoint budget allows, and says so
    rather than quietly doing nothing.

    A round is work nobody is waiting for, so it stops at BACKGROUND_SHARE of
    the ceiling rather than at the ceiling, and the rest is there for whatever
    is pressed. Ten here so the share is a round number.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={"budget": {"feeds": 10}})
        for n in range(15):
            self.db.add_channel(f"yt:UC{n}", "youtube", f"UC{n}", f"Channel {n}")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch
        self.asked = []

        def fake(fetcher, ext_id, kind=rss.VIDEOS):
            self.asked.append(ext_id)
            return rss.FeedResult(ext_id, None, [], kind)

        poller.rss.fetch = fake

    def tearDown(self):
        poller.rss.fetch = self._real
        self.db.close()
        self._tmp.cleanup()

    def budget(self):
        return Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)

    def test_the_round_shrinks_to_what_is_left(self):
        self.poller._phase_rss(None, self.budget())
        self.assertEqual(len(self.asked), 8)

    def test_and_it_leaves_the_rest_for_whoever_presses_something(self):
        # The whole point of the share. A channel page opened right after a
        # round used to find the ceiling already spent.
        self.poller._phase_rss(None, self.budget())
        self.assertTrue(self.budget().allowance(FEEDS, 1).granted)
        self.assertFalse(self.budget().allowance(FEEDS, 1, background=True).granted)

    def test_a_spent_budget_stops_the_round_and_reports_it(self):
        said = []
        self.poller.failure.connect(lambda source, message: said.append(source))
        self.poller._phase_rss(None, self.budget())
        self.asked.clear()
        self.poller._phase_rss(None, self.budget())
        self.assertEqual(self.asked, [])
        self.assertIn("feeds", said)

    def test_what_was_left_out_is_still_due(self):
        self.poller._phase_rss(None, self.budget())
        self.assertEqual(len(self.db.channels_due(self.cfg.feed_tiers)), 7)


class TellingAnAnnouncementFromAVideo(unittest.TestCase):
    """A stream that has not begun looks like an ordinary video in a feed.

    Nothing in RSS says otherwise, and the subscriptions sweep only reaches
    the newest entries across a whole list, so one could sit in the grid as a
    card that looks playable and is not. In a channel's streams tab there is
    one thing an ordinary entry never looks like: nothing has watched it.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch
        self.addCleanup(setattr, poller.rss, "fetch", self._real)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def round_with(self, live_videos):
        def fake(fetcher, ext_id, kind=rss.VIDEOS):
            if kind == rss.LIVE:
                return rss.FeedResult("UC1", "One", live_videos, rss.LIVE)
            return rss.FeedResult("UC1", "One", [], rss.VIDEOS)
        poller.rss.fetch = fake
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.poller._phase_rss(None, budget)

    def pending(self):
        return [row["key"] for row in self.db.streams_to_settle(10)]

    def test_one_with_nothing_watching_it_is_asked_about(self):
        self.round_with([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Announced", views=0)])
        self.assertEqual(self.pending(), ["yt:aaaaaaaaaaa"])

    def test_a_stream_that_has_been_watched_is_not(self):
        self.round_with([VideoRow("youtube", "bbbbbbbbbbb", "yt:UC1", "Ended", views=120_000)])
        self.assertEqual(self.pending(), [])

    def test_nor_is_one_that_was_already_there(self):
        # Asked once. A stream that has sat unwatched for a week is not news.
        self.round_with([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Announced", views=0)])
        self.db.settle_stream("yt:aaaaaaaaaaa")
        self.round_with([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Announced", views=0)])
        self.assertEqual(self.pending(), [])

    def test_nor_is_one_the_sweep_has_already_settled(self):
        self.db.upsert_videos([VideoRow("youtube", "ccccccccccc", "yt:UC1", "Live",
                                        live_status="is_live")])
        self.db.mark_streams_pending(["yt:ccccccccccc"])
        self.assertEqual(self.pending(), [])


class SettlingAFreshlyPublishedStream(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Unknown yet")])
        self.db.mark_streams_pending(["yt:aaaaaaaaaaa"])
        self.watcher = poller.LiveWatcher(self.db, self.cfg)
        self._real = poller.livecheck.check
        self.addCleanup(setattr, poller.livecheck, "check", self._real)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def answer(self, state):
        poller.livecheck.check = lambda *a, **k: state
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.watcher._settle_streams(budget)

    def row(self):
        return self.db.conn.execute(
            "SELECT live_status, scheduled_at, stream_pending FROM videos "
            "WHERE key='yt:aaaaaaaaaaa'").fetchone()

    def test_an_announcement_is_marked_as_one_with_its_time(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, 1788825600, True))
        self.assertEqual(self.row()["live_status"], "is_upcoming")
        self.assertEqual(self.row()["scheduled_at"], 1788825600)

    def test_a_stream_that_is_on_is_marked_live(self):
        self.answer(LiveState("aaaaaaaaaaa", 3707, True, None, False))
        self.assertEqual(self.row()["live_status"], "is_live")

    def test_one_that_has_ended_becomes_an_ordinary_video(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, None, False))
        self.assertEqual(self.row()["live_status"], "was_live")

    def test_every_answer_ends_the_question(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, None, False))
        self.assertIsNone(self.row()["stream_pending"])
        self.assertEqual(self.db.streams_to_settle(10), [])

    def test_a_refusal_leaves_it_to_be_asked_again(self):
        def refuse(*_a, **_k):
            raise poller.livecheck.LiveCheckError("no")
        poller.livecheck.check = refuse
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.watcher._settle_streams(budget)
        self.assertEqual([row["key"] for row in self.db.streams_to_settle(10)],
                         ["yt:aaaaaaaaaaa"])

    def test_only_a_few_are_asked_in_one_round(self):
        self.db.upsert_videos([
            VideoRow("youtube", f"ddddddddd{n:02d}", "yt:UC1", f"Also {n}") for n in range(6)])
        self.db.mark_streams_pending([f"yt:ddddddddd{n:02d}" for n in range(6)])
        asked = []
        poller.livecheck.check = lambda cfg, ext_id, *a, **k: (
            asked.append(ext_id) or LiveState(ext_id, None, False, None, False))
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.watcher._settle_streams(budget)
        self.assertEqual(len(asked), poller.NEW_STREAMS_PER_CHECK)


# A start time still to come whenever the suite runs.
LATER = 4_000_000_000


class LearningWhenAnAnnouncedStreamIsDue(unittest.TestCase):
    """The sweep reports the time as NA for every one of them, so the card
    could say a stream was announced and never when."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Announced",
                     live_status="is_upcoming"),
        ])
        self.watcher = poller.LiveWatcher(self.db, self.cfg)
        self._real = poller.livecheck.check
        self.addCleanup(setattr, poller.livecheck, "check", self._real)
        self.asked = []

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def answer(self, state):
        def fake(cfg, ext_id, *a, **k):
            self.asked.append(ext_id)
            return state
        poller.livecheck.check = fake
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.watcher._check_upcoming(budget)

    def row(self):
        return self.db.conn.execute(
            "SELECT live_status, scheduled_at FROM videos WHERE key='yt:aaaaaaaaaaa'").fetchone()

    def test_the_time_is_stored(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, LATER, True))
        self.assertEqual(self.row()["scheduled_at"], LATER)

    def test_and_it_is_not_asked_about_again_before_then(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, LATER, True))
        self.assertEqual(self.db.announcements_to_ask(), [])

    def test_but_it_is_once_the_time_has_passed(self):
        # Nothing else says it began, so a premiere that ran stayed "Starting
        # soon" on its card for weeks.
        self.answer(LiveState("aaaaaaaaaaa", None, False, LATER, True))
        self.assertEqual([row["key"] for row in self.db.announcements_to_ask(now=LATER + 60)],
                         ["yt:aaaaaaaaaaa"])

    def test_a_premiere_that_ran_stops_being_an_announcement(self):
        # It still answers with the time it went up, and that answer was read
        # first, which kept it announced for good.
        self.db.set_scheduled_at("yt:aaaaaaaaaaa", 1_700_000_000)
        self.answer(LiveState("aaaaaaaaaaa", None, False, 1_700_000_009, False,
                              ordinary=True))
        self.assertEqual(self.db.announcements_to_ask(), [])
        # An ordinary video, not the recording of a stream, so it is among the
        # channel's videos again, which its start time had kept it out of.
        self.assertIsNone(self.row()["live_status"])
        self.assertIsNone(self.row()["scheduled_at"])
        self.assertEqual([row["key"] for row in self.db.feed(channel_key="yt:UC1",
                                                             hide_watched=False,
                                                             streams=False)],
                         ["yt:aaaaaaaaaaa"])

    def test_the_ones_due_today_are_asked_first(self):
        now = int(time.time())
        self.db.set_scheduled_at("yt:aaaaaaaaaaa", now - 600)
        self.db.upsert_videos([
            VideoRow("youtube", f"room{i:07d}", "yt:UC1", f"Waiting room {i}",
                     published_at=now, live_status="is_upcoming") for i in range(5)])
        asked = self.db.announcements_to_ask(limit=1, now=now)
        self.assertEqual([row["key"] for row in asked], ["yt:aaaaaaaaaaa"])

    def test_waiting_rooms_do_not_take_every_place(self):
        # A few that never get a time are asked about every round. Newest
        # first, they took all three places and nothing older was ever asked.
        now = int(time.time())
        self.db.set_scheduled_at("yt:aaaaaaaaaaa", now - 30 * 86400)
        self.db.upsert_videos([
            VideoRow("youtube", f"room{i:07d}", "yt:UC1", f"Waiting room {i}",
                     published_at=now, live_status="is_upcoming") for i in range(5)])
        reached = any("yt:aaaaaaaaaaa" in [row["key"] for row in
                                           self.db.announcements_to_ask(limit=3, now=now)]
                      for _ in range(60))
        self.assertTrue(reached, "an old announcement was never asked about")

    def test_one_that_has_begun_stops_being_an_announcement(self):
        # Otherwise it would be asked about on every check for ever, since it
        # never gains a start time.
        self.answer(LiveState("aaaaaaaaaaa", 12, True, None, False))
        self.assertEqual(self.row()["live_status"], "is_live")

    def test_one_that_was_called_off_becomes_an_ordinary_video(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, None, False))
        self.assertEqual(self.row()["live_status"], "was_live")

    def test_an_announcement_with_no_time_yet_is_left_alone(self):
        self.answer(LiveState("aaaaaaaaaaa", None, False, None, True))
        self.assertEqual(self.row()["live_status"], "is_upcoming")
        self.assertIsNone(self.row()["scheduled_at"])

    def test_only_a_few_are_asked_in_one_round(self):
        self.db.upsert_videos([
            VideoRow("youtube", f"bbbbbbbbb{n:02d}", "yt:UC1", f"Also {n}",
                     live_status="is_upcoming")
            for n in range(6)
        ])
        self.answer(LiveState("x", None, False, None, True))
        self.assertEqual(len(self.asked), poller.UPCOMING_PER_CHECK)


class AFeedThatNamesAStranger(unittest.TestCase):
    """A feed entry can belong to a channel Weave has never heard of.

    An artist channel's own live streams playlist carries the linked label
    channel's streams, and a video cannot be stored without its channel, so
    the write was refused by the foreign key. That exception escaped the
    thread, which left the interface waiting for a poll that was already dead
    and stopped every later refresh for the rest of the session.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch
        self.addCleanup(setattr, poller.rss, "fetch", self._real)
        borrowed = VideoRow("youtube", "eeeeeeeeeee", "yt:UCstranger", "A label stream",
                            channel_title="OneVEVO")
        mine = VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "My own video")
        poller.rss.fetch = lambda fetcher, ext_id, kind=rss.VIDEOS: (
            rss.FeedResult("UC1", "One", [mine], rss.VIDEOS) if kind != rss.LIVE
            else rss.FeedResult("UC1", "One", [borrowed], rss.LIVE))
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.polled, self.touched, self.failures = self.poller._phase_rss(None, budget)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_the_round_finishes(self):
        self.assertEqual(self.failures, 0)
        self.assertEqual(self.polled, 1)

    def test_both_videos_are_stored(self):
        keys = {row["key"] for row in self.db.feed(limit=50)}
        self.assertIn("yt:aaaaaaaaaaa", keys)
        stored = self.db.conn.execute(
            "SELECT channel_key FROM videos WHERE key='yt:eeeeeeeeeee'").fetchone()
        self.assertEqual(stored["channel_key"], "yt:UCstranger")

    def test_the_stranger_is_kept_but_not_followed(self):
        row = self.db.channel("yt:UCstranger")
        self.assertEqual(row["title"], "OneVEVO")
        self.assertEqual((row["tracked"], row["in_all"]), (0, 0))
        self.assertNotIn("yt:UCstranger", {c["key"] for c in self.db.channels()})

    def test_the_stranger_is_never_polled(self):
        due = {row["key"] for row in self.db.channels_due(FeedTiers(), force=True)}
        self.assertNotIn("yt:UCstranger", due)


class APollThatDiesStillReportsItself(unittest.TestCase):
    """finished_poll has to be emitted whatever happens.

    The interface raises a flag while a poll is in flight and lowers it there.
    An exception that escapes run leaves that flag raised, and then nothing
    refreshes again until the app is restarted, which is far worse than the
    fault that caused it.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "t.db"
        self.db = Database(self.path)
        self.cfg = Config(raw={})
        self.worker = poller.FeedPoller(self.db, self.cfg)
        self.worker._phase_sweep = lambda budget: 0
        def boom(fetcher, budget):
            raise RuntimeError("FOREIGN KEY constraint failed")
        self.worker._phase_rss = boom
        self.finished = []
        self.failures = []
        self.worker.finished_poll.connect(lambda *a: self.finished.append(a))
        self.worker.failure.connect(lambda *a: self.failures.append(a))
        # The traceback is printed on purpose, so a real fault is still
        # readable in the terminal. Swallowed here to keep the run tidy.
        with contextlib.redirect_stderr(io.StringIO()):
            self.worker.run()

    def tearDown(self):
        self._tmp.cleanup()

    def test_it_finishes(self):
        self.assertEqual(len(self.finished), 1)

    def test_it_says_what_went_wrong(self):
        self.assertEqual(len(self.failures), 1)
        self.assertIn("RuntimeError", self.failures[0][1])
        self.assertIn("FOREIGN KEY", self.failures[0][1])

    def test_the_failure_is_counted(self):
        self.assertEqual(self.finished[0][2], 1)


class TheSweepsFlagReachesAVideoStoredAfterIt(unittest.TestCase):
    """A stream that starts between two sweeps.

    The sweep runs before the feeds and is the only thing that knows a video
    is live, but it can only update rows that already exist. A stream the
    feeds store in the same round was not there when the sweep spoke, so
    without a second pass its live flag waited for the next sweep a quarter of
    an hour later, and the badge and the live bar waited with it.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "t.db"
        self.db = Database(self.path)
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.worker = poller.FeedPoller(self.db, self.cfg)
        self._real_sweep, self._real_rss = poller.sweep.fetch, poller.rss.fetch
        self.addCleanup(setattr, poller.sweep, "fetch", self._real_sweep)
        self.addCleanup(setattr, poller.rss, "fetch", self._real_rss)
        poller.sweep.fetch = lambda *a, **k: [
            SweptVideo("aaaaaaaaaaa", None, "is_live", "UC1")]
        fresh = VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "Starting now")
        poller.rss.fetch = lambda fetcher, ext_id, kind=rss.VIDEOS: rss.FeedResult(
            "UC1", "One", [fresh], kind)
        self.worker.run()
        self.after = Database(self.path)
        self.addCleanup(self.after.close)

    def tearDown(self):
        self._tmp.cleanup()

    def test_the_video_is_live(self):
        row = self.after.conn.execute(
            "SELECT live_status FROM videos WHERE key='yt:aaaaaaaaaaa'").fetchone()
        self.assertEqual(row["live_status"], "is_live")

    def test_it_reaches_the_live_bar(self):
        self.assertEqual([row["ext_id"] for row in self.after.live_youtube()],
                         ["aaaaaaaaaaa"])


class DecidingWhetherAChannelStreams(unittest.TestCase):
    """What a 404 on the streams tab is taken to mean.

    The endpoint answers a burst of requests with a 404 as well, so a round in
    which a channel answered nothing at all is not allowed to decide that the
    channel has no streams tab. Getting that wrong would quietly stop asking
    for the streams of every channel the first time the endpoint pushed back.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch
        self.addCleanup(setattr, poller.rss, "fetch", self._real)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def answer(self, table):
        def fake(fetcher, ext_id, kind=rss.VIDEOS):
            found = table[kind]
            if isinstance(found, Exception):
                raise found
            return found
        poller.rss.fetch = fake

    def run_round(self):
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        return self.poller._phase_rss(None, budget)

    def streams_column(self):
        return self.db.channels()[0]["streams"]

    def test_a_missing_streams_tab_is_remembered_and_not_asked_again(self):
        self.answer({rss.VIDEOS: rss.FeedResult("UC1", "One", [], rss.VIDEOS),
                     rss.LIVE: HttpError(404, "u")})
        _, _, failures = self.run_round()
        # Not an error either. A channel that has never streamed answering
        # that way is the ordinary case, not a fault to report.
        self.assertEqual(failures, 0)
        self.assertEqual(self.streams_column(), 0)
        self.assertNotIn("yt:UC1", self.db.channels_that_stream())

    def test_a_refusal_leaves_the_question_open(self):
        self.answer({rss.VIDEOS: HttpError(404, "u"), rss.CHANNEL: HttpError(404, "u"),
                     rss.LIVE: HttpError(404, "u")})
        self.run_round()
        self.assertIsNone(self.streams_column())
        self.assertIn("yt:UC1", self.db.channels_not_asked_for_streams())

    def test_a_streams_tab_that_answers_is_remembered_too(self):
        self.answer({rss.VIDEOS: rss.FeedResult("UC1", "One", [], rss.VIDEOS),
                     rss.LIVE: rss.FeedResult("UC1", "One", [], rss.LIVE)})
        self.run_round()
        self.assertEqual(self.streams_column(), 1)
        self.assertIn("yt:UC1", self.db.channels_that_stream())


class AGroupOnlyChannelStaysOutOfAll(unittest.TestCase):
    """A channel put in a group is wanted there and nowhere else.

    Every poll of a feed writes the name the feed gives back onto the channel,
    and doing that by following the channel again raised its place in All, so
    a channel added to a group showed up in All after its first poll.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={})
        self.group = self.db.create_group("Only here")
        self.db.add_to_group(self.group, "yt:UC1")
        self.poller = poller.FeedPoller(self.db, self.cfg)
        self._real = poller.rss.fetch
        self.addCleanup(setattr, poller.rss, "fetch", self._real)

    def tearDown(self):
        self.db.close()
        self._tmp.cleanup()

    def test_a_poll_leaves_it_out_of_all(self):
        def fake(fetcher, ext_id, kind=rss.VIDEOS):
            return rss.FeedResult("UC1", "One", [], kind)
        poller.rss.fetch = fake
        self.assertFalse(self.db.channel("yt:UC1")["in_all"])
        budget = Budget(self.db, self.cfg.budget_limits, self.cfg.budget_window_s)
        self.poller._phase_rss(None, budget)
        row = self.db.channel("yt:UC1")
        self.assertEqual(row["title"], "One")
        self.assertTrue(row["tracked"])
        self.assertFalse(row["in_all"])


if __name__ == "__main__":
    unittest.main()
