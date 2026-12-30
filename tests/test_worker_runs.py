"""Every worker, actually run.

Building a worker and cancelling it proves almost nothing, which is the lesson
this module exists to hold on to. A worker that reads an attribute its
constructor never set raises nothing until the moment it runs, and it only runs
against the network, so the mistake reaches the person using the app rather
than the test suite. It has happened twice now, once with a throttle and once
with the configuration, and the second one silently stopped every channel page
from ever fetching its banner.

So each worker here is run for real with its source stubbed. What is asserted
is not the result, which belongs to the other modules, but that the run reached
its work and reported nothing that names a programming mistake.
"""

import tempfile
import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication

from weave import poller
from weave.config import Config
from weave.db import Database, VideoRow
from weave.ids import ChannelRef
from weave.sources import resolve as resolve_source
from weave.sources.channel import ChannelDetails
from weave.sources.livecheck import LiveState
from weave.sources.resolve import ResolvedChannel

_app = QCoreApplication.instance() or QCoreApplication([])

# Words that only appear when the code itself is wrong, as opposed to the
# network being unhappy, which is an ordinary thing for these to report.
MISTAKES = ("AttributeError", "NameError", "TypeError", "KeyError", "ImportError")


def live_checking(bridge) -> bool:
    return bridge._live_checking


class _Stream:
    key = "twitch:alpha"
    login = "alpha"
    display_name = "Alpha"
    title = "Live"
    game = "Chess"
    viewers = 10
    started_at = None
    thumbnail_url = None


class _TwitchClient:
    def __init__(self, *args, **kwargs):
        pass

    def account_id(self):
        return "1"

    def followed_streams(self, _account):
        return [_Stream()]

    def streams_for(self, _logins):
        return []

    def users(self, _logins):
        return []


class WorkerRuns(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "t.db")
        self.cfg = Config(raw={"twitch": {"client_id": "cid"}})
        self.db.add_channel("yt:UC1", "youtube", "UC1", "One")
        self.db.add_channel("twitch:alpha", "twitch", "alpha", "Alpha")
        self.db.upsert_videos([VideoRow("youtube", "aaaaaaaaaaa", "yt:UC1", "A stream",
                                        live_status="is_live")])
        self._patched = []

    def tearDown(self):
        for owner, name, original in reversed(self._patched):
            setattr(owner, name, original)
        self.db.close()
        self._tmp.cleanup()

    def patch(self, owner, name, value):
        self._patched.append((owner, name, getattr(owner, name)))
        setattr(owner, name, value)

    def run_worker(self, worker):
        """Run one worker in this thread and collect what it complained about.

        Not start(), because a run in another thread would let an exception
        escape into Qt rather than into the test.
        """
        said = []
        # crashed is the base's own report of an exception nobody expected,
        # which is exactly the kind of mistake this file exists to catch.
        for signal in ("failed", "failure", "crashed"):
            if hasattr(worker, signal):
                getattr(worker, signal).connect(
                    lambda *args: said.append(" ".join(str(a) for a in args)))
        worker.run()
        for line in said:
            for mistake in MISTAKES:
                self.assertNotIn(mistake, line, f"{type(worker).__name__} reported {line}")
        return said

    def test_the_music_shelves_can_be_stopped(self):
        """Its own yt-dlp is handed the cancel like every other one. Without
        it, the window closing waited out its turn and then destroyed the
        thread still running, which Qt answers by aborting."""
        from weave import cookies
        from weave.process import Result

        asked = []

        def run(command, cancel=None, timeout=0):
            asked.append(cancel)
            return Result(0, "", "")

        self.patch(poller, "run_process", run)
        self.patch(cookies, "args", lambda _cfg: [])
        worker = poller.MusicHome(self.db, self.cfg)
        worker._from_youtube()
        self.assertEqual(len(asked), 1)
        self.assertIs(asked[0], worker._cancel)
        # And counted like every other question that costs a request.
        self.assertEqual(self.db.requests_in_window("browse", 900)[0], 1)

    def test_companion_fetcher(self):
        from weave.sources import watchnext

        card = watchnext.Card("bbbbbbbbbbb", "A song", "Someone")
        self.patch(watchnext, "headers", lambda _profile: {"Cookie": "x"})
        self.patch(watchnext, "beside", lambda fetcher, video_id, sent: watchnext.Answer(
            chips=[watchnext.Chip("Mix"), watchnext.Chip("All", "t")],
            cards={"Mix": [card], "All": []}))
        self.patch(watchnext, "chip", lambda fetcher, token, sent: [card])
        worker = poller.CompanionFetcher(self.db, self.cfg, "aaaaaaaaaaa")
        beside = []
        worker.beside.connect(lambda *args: beside.append(args))
        self.assertEqual(self.run_worker(worker), [])
        self.assertEqual(beside[0][0], "aaaaaaaaaaa")
        self.assertEqual([chip["label"] for chip in beside[0][1]], ["Mix", "All"])
        self.assertEqual(beside[0][2]["Mix"][0]["title"], "A song")
        worker = poller.CompanionFetcher(self.db, self.cfg, "aaaaaaaaaaa", "Related", "tok")
        chipped = []
        worker.chipped.connect(lambda *args: chipped.append(args))
        self.assertEqual(self.run_worker(worker), [])
        self.assertEqual((chipped[0][1], chipped[0][2][0]["video_id"]), ("Related", "bbbbbbbbbbb"))

    def test_companion_fetcher_stops_at_its_ceiling(self):
        from weave.sources import watchnext

        asked = []
        self.patch(watchnext, "headers", lambda _profile: None)
        self.patch(watchnext, "beside", lambda *a: asked.append(a)
                   or watchnext.Answer(chips=[], cards={}))
        cfg = Config(raw={"budget": {"companion": 1}})
        refused = []
        for _ in range(2):
            worker = poller.CompanionFetcher(self.db, cfg, "aaaaaaaaaaa")
            worker.refused.connect(refused.append)
            worker.failed.connect(lambda *a: None)
            self.run_worker(worker)
        self.assertEqual((len(asked), refused), (1, ["aaaaaaaaaaa"]))

    def test_queue_namer(self):
        self.patch(poller.oembed, "fetch", lambda fetcher, ext_id: poller.oembed.Owner(
            "Someone", title=f"Title of {ext_id}"))
        worker = poller.QueueNamer(self.db, self.cfg, ["aaaaaaaaaaa"])
        named = []
        worker.named.connect(named.append)
        self.assertEqual(self.run_worker(worker), [])
        self.assertEqual(named, [{"aaaaaaaaaaa": {"title": "Title of aaaaaaaaaaa",
                                                  "channel": "Someone"}}])

    def test_playlist_maker(self):
        from weave.sources import ytmusic

        asked = []
        self.patch(ytmusic, "make_playlist",
                   lambda profile, title, privacy, ids: asked.append((title, privacy, ids))
                   or "PLmade")
        worker = poller.PlaylistMaker(self.cfg, "Road trip", "PRIVATE", ["aaaaaaaaaaa"])
        made = []
        worker.made.connect(lambda *args: made.append(args))
        self.assertEqual(self.run_worker(worker), [])
        self.assertEqual(made, [("PLmade", "Road trip", 1)])
        self.assertEqual(asked, [("Road trip", "PRIVATE", ["aaaaaaaaaaa"])])

    def test_feed_poller(self):
        self.patch(poller.rss, "fetch",
                   lambda fetcher, ext_id, kind=poller.rss.VIDEOS:
                   poller.rss.FeedResult(ext_id, "One", [], kind))
        self.patch(poller.sweep, "fetch", lambda *a, **k: [])
        self.run_worker(poller.FeedPoller(self.db, self.cfg))

    def test_channel_adder(self):
        self.patch(resolve_source, "resolve",
                   lambda *a, **k: ResolvedChannel("youtube", "UC1", "One"))
        self.run_worker(poller.ChannelAdder(self.db, self.cfg, ChannelRef("youtube", "UC1", "UC1")))

    def test_subs_importer(self):
        self.patch(poller.subs, "fetch", lambda *a, **k: [])
        self.run_worker(poller.SubsImporter(self.db, self.cfg))

    def test_channel_details_fetcher(self):
        # The one that broke. Its constructor took the configuration and threw
        # it away, so opening a channel page raised instead of fetching, and
        # the banner never arrived.
        self.patch(poller.channel_source, "fetch",
                   lambda *a, **k: ChannelDetails("One", "a.jpg", "b.jpg", 10))
        self.run_worker(poller.ChannelDetailsFetcher(self.db, self.cfg, "yt:UC1", "UC1"))
        self.assertEqual(self.db.channel("yt:UC1")["banner_url"], "b.jpg")

    def test_channel_feed_fetcher(self):
        # Opening a channel's page asks that one channel for its videos, since
        # the poller asks after the channels somebody follows in an order of
        # its own and a stranger is in no such order at all.
        self.db.remember_channel("yt:UC3", "youtube", "UC3", "A stranger")
        self.patch(poller.rss, "fetch", lambda fetcher, ext_id, kind=poller.rss.VIDEOS:
                   poller.rss.FeedResult(ext_id, "A stranger", [
                       VideoRow("youtube", "ccccccccccc", "yt:UC3", "Theirs")], kind))
        said = self.run_worker(poller.ChannelFeedFetcher(self.db, self.cfg, "yt:UC3", "UC3"))
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertTrue(self.db.channel_has_videos("yt:UC3"))
        # And it does not start following them. Opening a stranger's page is
        # not the same as asking for their videos in the feed.
        self.assertNotIn("yt:UC3", [row["key"] for row in self.db.channels()])

    def test_a_channel_page_reads_the_streams_tab_once(self):
        # The page offers a streams half only for a channel with a stream
        # stored, so a channel nobody has asked about would never grow one:
        # the poller asks after the channels somebody follows, a few unasked
        # ones a round, and a stranger is in neither list. Asked once in the
        # life of a channel, and the answer remembered either way.
        self.db.remember_channel("yt:UC4", "youtube", "UC4", "A streamer")
        asked = []

        def fetch(fetcher, ext_id, kind=poller.rss.VIDEOS):
            asked.append(kind)
            rows = [VideoRow("youtube", "ddddddddddd", "yt:UC4", "A stream",
                             live_status="was_live")] if kind == poller.rss.LIVE else []
            return poller.rss.FeedResult(ext_id, "A streamer", rows, kind)

        self.patch(poller.rss, "fetch", fetch)
        self.run_worker(poller.ChannelFeedFetcher(self.db, self.cfg, "yt:UC4", "UC4"))
        self.assertIn(poller.rss.LIVE, asked)
        self.assertEqual(self.db.channel_stream_count("yt:UC4"), 1)

        asked.clear()
        self.run_worker(poller.ChannelFeedFetcher(self.db, self.cfg, "yt:UC4", "UC4"))
        self.assertNotIn(poller.rss.LIVE, asked)

    def test_owner_fetcher(self):
        # Who made a video that nothing here knows the owner of. The history
        # is full of these: a row there carries an id, a title, a duration and
        # a picture and says nothing whatsoever about the channel.
        self.db.replace_cached(self.db.HISTORY, [{
            "ext_id": "eeeeeeeeeee", "title": "Something watched",
            "channel_name": None, "channel_ext_id": None, "duration_s": 60,
            "thumbnail_url": None, "views": None, "published_at": None,
            "live_status": None, "scheduled_at": None}])
        self.patch(poller.oembed, "fetch",
                   lambda fetcher, ext_id: poller.oembed.Owner("Someone", "someone"))
        self.run_worker(poller.OwnerFetcher(self.db, self.cfg, self.db.HISTORY))
        self.assertEqual(self.db.owner_of("eeeeeeeeeee")["channel_name"], "Someone")
        # And the card it was for now has a name on it.
        self.assertEqual(self.db.cached(self.db.HISTORY)[0]["channel_title"], "Someone")

    def test_an_owner_is_asked_after_once(self):
        self.db.replace_cached(self.db.HISTORY, [{
            "ext_id": "fffffffffff", "title": "Something else", "channel_name": None,
            "channel_ext_id": None, "duration_s": 60, "thumbnail_url": None,
            "views": None, "published_at": None, "live_status": None,
            "scheduled_at": None}])
        asked = []
        self.patch(poller.oembed, "fetch", lambda fetcher, ext_id: (
            asked.append(ext_id) or poller.oembed.Owner("Someone", "someone")))
        self.run_worker(poller.OwnerFetcher(self.db, self.cfg, self.db.HISTORY))
        self.run_worker(poller.OwnerFetcher(self.db, self.cfg, self.db.HISTORY))
        self.assertEqual(asked, ["fffffffffff"])

    def test_length_filler_fills_a_channels_gap(self):
        """The lengths RSS cannot carry, read off the channel's own tabs.

        One call answers a whole channel, and the streams tab says was_live
        outright, measured, so a stream that arrived through RSS with no live
        state stops being a video in the videos half of a group.
        """
        from weave.sources.lengths import Length

        self.db.add_channel("yt:UC7", "youtube", "UC7", "One")
        self.db.set_channel_streams("yt:UC7", True)
        self.db.upsert_videos([
            VideoRow("youtube", "gggggggggg1", "yt:UC7", "A video", is_short=False),
            VideoRow("youtube", "gggggggggg2", "yt:UC7", "A stream", is_short=False),
            VideoRow("youtube", "gggggggggg3", "yt:UC7", "Known", is_short=False,
                     duration_s=120),
        ])
        asked = []

        def listing(ext_id, kind, **_k):
            asked.append((ext_id, kind))
            if ext_id != "UC7":
                return []
            if kind == poller.rss.VIDEOS:
                return [Length("gggggggggg1", 1516, None)]
            return [Length("gggggggggg2", 3930, "was_live")]

        self.patch(poller.lengths, "fetch", listing)
        # Every channel with a gap, so the one under test is reached whatever
        # else the harness seeded.
        said = self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertEqual([kind for ext, kind in asked if ext == "UC7"],
                         [poller.rss.VIDEOS, poller.rss.LIVE])
        self.assertEqual(self.db.video("yt:gggggggggg1")["duration_s"], 1516)
        self.assertEqual(self.db.video("yt:gggggggggg2")["duration_s"], 3930)
        self.assertEqual(self.db.video("yt:gggggggggg2")["live_status"], "was_live")
        # The one that already had a length is untouched, and a listing is
        # never asked to answer for it.
        self.assertEqual(self.db.video("yt:gggggggggg3")["duration_s"], 120)

    def test_a_length_already_stored_is_never_overwritten(self):
        """Both writers COALESCE. Nothing here can lose a length, which is why
        the gap is an absence and not a loss."""
        from weave.sources.lengths import Length

        self.db.add_channel("yt:UC11", "youtube", "UC11", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "hhhhhhhhhh1", "yt:UC11", "Known", is_short=False,
                     duration_s=120, live_status="was_live")])
        self.db.fill_lengths([("yt:hhhhhhhhhh1", 999, "is_live")])
        self.assertEqual(self.db.video("yt:hhhhhhhhhh1")["duration_s"], 120)
        self.assertEqual(self.db.video("yt:hhhhhhhhhh1")["live_status"], "was_live")
        # And a listing saying nothing cannot blank one out either.
        self.db.fill_lengths([("yt:hhhhhhhhhh1", None, None)])
        self.assertEqual(self.db.video("yt:hhhhhhhhhh1")["duration_s"], 120)
        self.assertTrue(Length("x", None, None).ext_id)      # the shape is used above

    def test_a_channels_gap_is_looked_at_once(self):
        """Whatever is left after a read is private, deleted or members only,
        and asking every poll would spend a request a minute on nothing."""
        self.db.add_channel("yt:UC8", "youtube", "UC8", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "iiiiiiiiii1", "yt:UC8", "Gone", is_short=False)])
        rounds = []
        self.patch(poller.lengths, "fetch",
                   lambda ext_id, kind, **_k: rounds.append((ext_id, kind)) or [])
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        # Both tabs, since nothing has ever asked whether this one streams
        # and NULL there is a question rather than a no.
        self.assertEqual([r for r in rounds if r[0] == "UC8"],
                         [("UC8", poller.rss.VIDEOS), ("UC8", poller.rss.LIVE)])
        self.assertIsNone(self.db.video("yt:iiiiiiiiii1")["duration_s"])

    def test_a_library_with_every_length_filled_asks_nothing(self):
        """What the worker does once the backlog is paid off: nothing, at no
        cost, and it does not stamp or touch a channel either."""
        self.db.add_channel("yt:UC12", "youtube", "UC12", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "kkkkkkkkkk1", "yt:UC12", "Known", is_short=False,
                     duration_s=120),
            VideoRow("youtube", "kkkkkkkkkk2", "yt:UC12", "On air", is_short=False,
                     live_status="is_live"),
            VideoRow("youtube", "kkkkkkkkkk3", "yt:UC12", "A Short", is_short=True)])
        # Only this channel, so the harness's other seeds cannot be what is
        # asked about.
        self.db.conn.execute("UPDATE channels SET tracked=0 WHERE key <> 'yt:UC12'")
        self.db.conn.commit()
        asked = []
        self.patch(poller.lengths, "fetch",
                   lambda ext_id, kind, **_k: asked.append((ext_id, kind)) or [])
        before = self.db.request_totals(900)
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual(asked, [])
        self.assertEqual(self.db.request_totals(900), before)
        self.assertIsNone(self.db.channel("yt:UC12")["lengths_at"])

    def test_a_channel_that_never_streamed_costs_one_call(self):
        from weave.sources.lengths import Length

        self.db.add_channel("yt:UC9", "youtube", "UC9", "One")
        self.db.set_channel_streams("yt:UC9", False)
        self.db.upsert_videos([
            VideoRow("youtube", "jjjjjjjjjj1", "yt:UC9", "A video", is_short=False)])
        asked = []

        def listing(ext_id, kind, **_k):
            asked.append((ext_id, kind))
            return [Length("jjjjjjjjjj1", 600, None)] if kind == poller.rss.VIDEOS else []

        self.patch(poller.lengths, "fetch", listing)
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual([r for r in asked if r[0] == "UC9"],
                         [("UC9", poller.rss.VIDEOS)])
        self.assertEqual(self.db.video("yt:jjjjjjjjjj1")["duration_s"], 600)

    def test_a_no_to_streams_is_read_again_when_rows_are_left_owed(self):
        """The no comes from one 404 on the streams feed, and the feeds answer
        pushback with 404. Measured: a channel marked as not streaming owed
        fifteen old streams, and its streams tab held every one of them."""
        from weave.sources.lengths import Length

        self.db.add_channel("yt:UC15", "youtube", "UC15", "One")
        self.db.set_channel_streams("yt:UC15", False)
        self.db.upsert_videos([
            VideoRow("youtube", "ppppppppp11", "yt:UC15", "A video", is_short=False),
            VideoRow("youtube", "ppppppppp12", "yt:UC15", "LIVE: a stream", is_short=False)])
        asked = []

        def listing(ext_id, kind, **_k):
            asked.append((ext_id, kind))
            if kind == poller.rss.VIDEOS:
                return [Length("ppppppppp11", 600, None)]
            return [Length("ppppppppp12", 13369, "was_live")]

        self.patch(poller.lengths, "fetch", listing)
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual([r for r in asked if r[0] == "UC15"],
                         [("UC15", poller.rss.VIDEOS), ("UC15", poller.rss.LIVE)])
        self.assertEqual(self.db.video("yt:ppppppppp12")["duration_s"], 13369)
        self.assertEqual(self.db.video("yt:ppppppppp12")["live_status"], "was_live")
        # Taken back, so the poll reads its streams feed again.
        self.assertEqual(self.db.channel("yt:UC15")["streams"], 1)

    def test_a_no_the_streams_tab_agrees_with_stays_a_no(self):
        from weave.sources.lengths import NoSuchTab

        for ext_id, answer in (("UC16", NoSuchTab("no live tab")), ("UC17", [])):
            key = f"yt:{ext_id}"
            self.db.add_channel(key, "youtube", ext_id, "One")
            self.db.set_channel_streams(key, False)
            self.db.upsert_videos([
                VideoRow("youtube", f"q{ext_id}qqqqq1", key, "Gone", is_short=False)])

            def listing(_ext_id, kind, answer=answer, **_k):
                if kind == poller.rss.LIVE and isinstance(answer, Exception):
                    raise answer
                return [] if kind == poller.rss.VIDEOS else answer

            self.patch(poller.lengths, "fetch", listing)
            said = self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
            self.assertFalse(said)
            self.assertEqual(self.db.channel(key)["streams"], 0, ext_id)
            # Stamped, so it waits for the weekly recheck like any other gap.
            self.assertIsNotNone(self.db.channel(key)["lengths_at"], ext_id)

    def test_a_channel_never_asked_about_streams_is_asked_here(self):
        """channels.streams has three states and NULL is a question, not a no.

        Measured on a copy of a real library: skipping the NULL ones left
        exactly half of each of those channels' rows owed, because the half
        left over were the streams. The answer is kept while we are here.
        """
        from weave.sources.lengths import Length

        self.db.add_channel("yt:UC12", "youtube", "UC12", "One")
        self.assertIsNone(self.db.channel("yt:UC12")["streams"])
        self.db.upsert_videos([
            VideoRow("youtube", "mmmmmmmmmm1", "yt:UC12", "A stream", is_short=False)])
        self.patch(poller.lengths, "fetch",
                   lambda ext_id, kind, **_k: (
                       [Length("mmmmmmmmmm1", 3930, "was_live")]
                       if kind == poller.rss.LIVE and ext_id == "UC12" else []))
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual(self.db.video("yt:mmmmmmmmmm1")["duration_s"], 3930)
        self.assertEqual(self.db.channel("yt:UC12")["streams"], 1)

    def test_no_streams_tab_is_an_answer_and_not_a_refusal(self):
        """A channel with no such tab is settled for good and gets stamped. A
        refusal has to leave it alone so it comes round again, and treating
        the first as the second asked the same channel every poll for ever.
        """
        from weave.sources.lengths import NoSuchTab

        self.db.add_channel("yt:UC13", "youtube", "UC13", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "nnnnnnnnnn1", "yt:UC13", "A video", is_short=False)])
        rounds = []

        def listing(ext_id, kind, **_k):
            rounds.append((ext_id, kind))
            if kind == poller.rss.LIVE:
                raise NoSuchTab("no live tab")
            return []

        self.patch(poller.lengths, "fetch", listing)
        said = self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertFalse(said)
        self.assertEqual(self.db.channel("yt:UC13")["streams"], 0)
        # Stamped, so a second round leaves it alone.
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual([r for r in rounds if r[0] == "UC13"],
                         [("UC13", poller.rss.VIDEOS), ("UC13", poller.rss.LIVE)])

    def test_a_refusal_leaves_the_channel_to_come_round_again(self):
        self.db.add_channel("yt:UC14", "youtube", "UC14", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "ooooooooo11", "yt:UC14", "A video", is_short=False)])
        rounds = []

        def listing(ext_id, kind, **_k):
            rounds.append((ext_id, kind))
            raise RuntimeError("the endpoint said no")

        self.patch(poller.lengths, "fetch", listing)
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 1))
        self.assertIsNone(self.db.channel("yt:UC14")["lengths_at"])

    def test_shorts_are_not_worth_a_length(self):
        """They never reach a feed, and they were a fifth of the gap."""
        self.db.add_channel("yt:UC10", "youtube", "UC10", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "kkkkkkkkkk1", "yt:UC10", "A short", is_short=True)])
        asked = []
        self.patch(poller.lengths, "fetch",
                   lambda ext_id, kind, **_k: asked.append((ext_id, kind)) or [])
        self.run_worker(poller.LengthFiller(self.db, self.cfg, 5))
        self.assertEqual([r for r in asked if r[0] == "UC10"], [])

    def test_channel_playlists_fetcher(self):
        from weave.sources.playlists import Playlist

        self.db.add_channel("yt:UC4", "youtube", "UC4", "One")
        self.patch(poller.playlist_source, "fetch_channel_lists",
                   lambda *a, **k: [Playlist("PL" + "a" * 22, "Theirs")])
        said = self.run_worker(poller.ChannelPlaylistsFetcher(self.db, self.cfg, "yt:UC4", "UC4"))
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertEqual([row["title"] for row in self.db.channel_playlists("yt:UC4")], ["Theirs"])

    def test_channel_avatars_fetcher(self):
        self.db.remember_channel("yt:UC2", "youtube", "UC2", "A stranger")
        self.patch(poller.channel_source, "fetch",
                   lambda ext_id, *a, **k: ChannelDetails(None, f"{ext_id}.jpg", None, None))
        said = self.run_worker(
            poller.ChannelAvatarsFetcher(self.db, self.cfg, ["yt:UC2"]))
        self.assertEqual(self.db.channel("yt:UC2")["avatar_url"], "UC2.jpg")
        self.assertFalse(said)

    def test_history_importer(self):
        self.patch(poller.history_source, "fetch",
                   lambda *a, **k: [poller.flatlist.FlatVideo("aaaaaaaaaaa", "Watched"),
                                    poller.flatlist.FlatVideo("zzzzzzzzzzz", "Also watched")])
        self.run_worker(poller.HistoryImporter(self.db, self.cfg))
        # The whole history is kept, and the ones that are stored here are
        # marked watched as well, since that is what hide watched reads.
        self.assertEqual([r["title"] for r in self.db.cached(self.db.HISTORY)],
                         ["Watched", "Also watched"])
        self.assertTrue(self.db.is_watched("yt:aaaaaaaaaaa"))

    def test_recommendations_fetcher(self):
        self.patch(poller.recommended_source, "fetch",
                   lambda *a, **k: [poller.recommended_source.Recommendation(
                       "aaaaaaaaaaa", "A suggestion", "Someone", "UC9", 100, "t")])
        self.run_worker(poller.RecommendationsFetcher(self.db, self.cfg))
        self.assertEqual([r["title"] for r in self.db.recommended()], ["A suggestion"])

    def test_playlists_fetcher(self):
        self.patch(poller.playlist_source, "fetch_list",
                   lambda *a, **k: [poller.playlist_source.Playlist("PL1", "One")])
        self.run_worker(poller.PlaylistsFetcher(self.db, self.cfg))
        self.assertEqual([p["title"] for p in self.db.playlists()], ["One"])

    def test_playlist_items_fetcher(self):
        self.db.replace_playlists([{"ext_id": "PL1", "title": "One"}])
        self.patch(poller.playlist_source, "fetch_items",
                   lambda *a, **k: ([poller.playlist_source.PlaylistItem(
                       "aaaaaaaaaaa", "In a playlist", "Someone", "UC9", 60, "t")], 0))
        self.run_worker(poller.PlaylistItemsFetcher(self.db, self.cfg, "PL1"))
        self.assertEqual([i["title"] for i in self.db.playlist_items("PL1")],
                         ["In a playlist"])

    def test_playlist_items_fetcher_stores_the_skipped_count(self):
        self.db.replace_playlists([{"ext_id": "PL1", "title": "One"}])
        self.patch(poller.playlist_source, "fetch_items", lambda *a, **k: ([], 2))
        self.run_worker(poller.PlaylistItemsFetcher(self.db, self.cfg, "PL1"))
        self.assertEqual(self.db.playlist("PL1")["skipped"], 2)

    def test_search_fetcher(self):
        got = []
        self.patch(poller.search_source, "fetch",
                   lambda *a, **k: [poller.flatlist.FlatVideo(
                       "aaaaaaaaaaa", "A result", "Someone", "UC9", 60, "t", 10)])
        worker = poller.SearchFetcher(self.db, self.cfg, "anything")
        worker.results.connect(lambda q, start, rows: got.append((q, start, rows)))
        self.run_worker(worker)
        self.assertEqual(got[0][0], "anything")
        self.assertEqual(got[0][2][0]["title"], "A result")

    def test_suggester_for_the_search_box(self):
        got = []
        self.patch(poller.suggest_source, "youtube", lambda fetcher, words, headers=None:
                   [f"{words} one", f"{words} two"])
        worker = poller.Suggester(self.db, self.cfg, "youtube", "lofi", signed_in=False)
        worker.answered.connect(lambda *args: got.append(args))
        self.run_worker(worker)
        self.assertEqual(got, [("youtube", "lofi", ["lofi one", "lofi two"])])

    def test_suggester_for_the_music_box(self):
        got = []
        self.patch(poller.suggest_source, "music", lambda profile, words, signed_in:
                   [f"{words} song"])
        worker = poller.Suggester(self.db, self.cfg, "music", "lofi", signed_in=True)
        worker.answered.connect(lambda *args: got.append(args))
        self.run_worker(worker)
        self.assertEqual(got, [("music", "lofi", ["lofi song"])])

    def test_suggester_stops_at_its_ceiling(self):
        """The one request a person can make as fast as they can type."""
        got = []
        self.patch(poller.suggest_source, "youtube", lambda *a, **k: ["x"])
        cfg = Config(raw={"budget": {"suggest": 2}})
        for _ in range(3):
            worker = poller.Suggester(self.db, cfg, "youtube", "lofi", signed_in=False)
            worker.answered.connect(lambda *args: got.append(args))
            self.run_worker(worker)
        self.assertEqual(len(got), 2)

    def test_a_suggestion_that_fails_says_nothing(self):
        def broken(*_a, **_k):
            raise poller.suggest_source.SuggestError("no")
        got = []
        self.patch(poller.suggest_source, "youtube", broken)
        worker = poller.Suggester(self.db, self.cfg, "youtube", "lofi", signed_in=False)
        worker.answered.connect(lambda *args: got.append(args))
        self.assertEqual(self.run_worker(worker), [])
        self.assertEqual(got, [])

    def test_checkup(self):
        got = []
        worker = poller.Checkup(self.db, self.cfg, network=False)
        worker.ready.connect(got.append)
        self.run_worker(worker)
        # Every check answers something, and none of them raises.
        self.assertTrue(got and len(got[0]) > 5)
        self.assertTrue(all(c["state"] in ("ok", "warn", "fail") for c in got[0]))

    def test_live_watcher(self):
        self.patch(poller.tokens, "load", lambda: object())
        self.patch(poller.twitch, "Client", _TwitchClient)
        self.patch(poller.livecheck, "check",
                   lambda cfg, ext_id, *a, **k: LiveState(ext_id, 5, True))
        self.run_worker(poller.LiveWatcher(self.db, self.cfg))

    def test_detail_fetcher(self):
        self.patch(poller.dislike_source, "fetch",
                   lambda *a, **k: type("V", (), {"dislikes": 3})())
        self.patch(poller.comment_source, "fetch",
                   lambda *a, **k: ([], poller.comment_source.Details(views=1, likes=2)))
        self.run_worker(poller.DetailFetcher(
            self.db, self.cfg, "yt:aaaaaaaaaaa", "aaaaaaaaaaa",
            "https://www.youtube.com/watch?v=aaaaaaaaaaa"))

    def test_detail_fetcher_on_a_stream_that_has_not_begun(self):
        """It is asked for as one, and the no views it answers with are not
        handed on, since the panel would still say them once it is on."""
        asked = []

        def fetch(*_a, announced=False, **_k):
            asked.append(announced)
            return [], poller.comment_source.Details(views=0, likes=2)

        self.patch(poller.dislike_source, "fetch",
                   lambda *a, **k: type("V", (), {"dislikes": 3})())
        self.patch(poller.comment_source, "fetch", fetch)
        told = []
        for announced in (True, False):
            worker = poller.DetailFetcher(
                self.db, self.cfg, "yt:aaaaaaaaaaa", "aaaaaaaaaaa",
                "https://www.youtube.com/watch?v=aaaaaaaaaaa", announced=announced)
            worker.comments.connect(lambda _key, _threads, found: told.append(found["views"]))
            self.assertEqual(self.run_worker(worker), [])
        self.assertEqual((asked, told), ([True, False], [None, 0]))

    def test_link_target(self):
        """What a pressed link names, one counted question either way."""
        from weave import cookies
        from weave.sources import resolve, ytdlp

        self.patch(cookies, "args", lambda _cfg: [])
        self.patch(resolve, "resolve", lambda *a, **k: resolve.ResolvedChannel(
            "youtube", "UC1", "One"))
        self.patch(ytdlp, "run", lambda *a, **k: type("R", (), {"stdout": "Songs\n"})())
        link = type("Link", (), {"kind": "channel", "channel": None, "playlist_id": "PL1"})
        said = []
        for kind in ("channel", "playlist"):
            link.kind = kind
            worker = poller.LinkTarget(self.db, self.cfg, link)
            worker.channel.connect(lambda *args: said.append(args))
            worker.playlist.connect(lambda *args: said.append(args))
            self.assertEqual(self.run_worker(worker), [])
        self.assertEqual(said, [("yt:UC1", "One"), ("PL1", "Songs")])
        self.assertEqual(self.db.requests_in_window("browse", 900)[0], 2)

    def test_source_details(self):
        self.patch(poller, "run_process",
                   lambda *a, **k: type("R", (), {"stdout": "Title\thttps://a/b.jpg"})())
        self.run_worker(poller.SourceDetails(self.db, self.cfg, "https://a/stream"))

    def test_twitch_login_without_a_client_id_is_a_message_not_a_crash(self):
        # One is shipped, so this is somebody who deliberately emptied it.
        worker = poller.TwitchLogin(self.db, Config(raw={"twitch": {"client_id": ""}}))
        said = self.run_worker(worker)
        self.assertTrue(any("client id" in line for line in said))

    def test_shutdown_cancels_a_thread_that_has_not_begun_yet(self):
        """The race behind a crash on exit.

        A thread that has been started but whose run has not begun is not
        running yet, so filtering the shutdown list on that left it alive, and
        Qt aborts the process when it destroys a live QThread. Cancelling one
        that never started costs nothing, so every thread is cancelled.
        """
        from weave.ui.bridge import Bridge

        class Idle:
            def __init__(self):
                self.cancelled = False
                self.waited = False

            def isRunning(self):
                return False        # exactly the case that used to be skipped

            def cancel(self):
                self.cancelled = True

            def wait(self, _ms):
                self.waited = True

        idle = Idle()
        bridge = Bridge.__new__(Bridge)          # no Qt object needed for this
        bridge._stopping = False
        bridge._threads = {idle}
        bridge._audio = None
        # The videos played in the window, which a hand-built bridge has none of.
        bridge._video = None
        Bridge.shutdown(bridge, timeout_ms=10)
        self.assertTrue(idle.cancelled)
        self.assertTrue(idle.waited)

    def test_every_launched_worker_is_waited_for(self):
        """The shutdown list used to be found by inspecting attributes, which
        missed a worker held anywhere else. Now a worker is on the list from
        the moment it is launched until it is reaped, whatever holds it."""
        from weave.ui.bridge import Bridge

        class Launched:
            def __init__(self):
                self.cancelled = False
                self.started = False

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

            def wait(self, _ms):
                pass

            class _Finished:
                def connect(self, *_a):
                    pass

            finished = _Finished()

        worker = Launched()
        bridge = Bridge.__new__(Bridge)
        bridge._stopping = False
        bridge._threads = set()
        bridge._audio = None
        # The videos played in the window, which a hand-built bridge has none of.
        bridge._video = None
        self.assertTrue(Bridge._launch(bridge, worker))
        self.assertIn(worker, bridge._threads)
        Bridge.shutdown(bridge, timeout_ms=10)
        self.assertTrue(worker.cancelled)

    def test_a_finished_worker_is_let_go(self):
        """A poll a minute and a live check every ninety seconds, each kept
        for the life of the window, was a slow leak. A reaped worker leaves
        the list, the attribute that held it and, through Qt, memory."""
        from weave.ui.bridge import Bridge

        class Done:
            def __init__(self):
                self.deleted = False

            def isFinished(self):
                return True

            def deleteLater(self):
                self.deleted = True

        done = Done()
        bridge = Bridge.__new__(Bridge)
        bridge._threads = {done}
        bridge._poller = done
        bridge._source_details = [done]
        bridge.sender = lambda: None            # swept by finished state instead
        Bridge._reap(bridge)
        self.assertEqual(bridge._threads, set())
        self.assertIsNone(bridge._poller)
        self.assertEqual(bridge._source_details, [])
        self.assertTrue(done.deleted)

    def test_and_out_of_anything_holding_several_of_them(self):
        """The line that clears an attribute cannot see a worker kept in a
        dictionary, and the entry outlived the object Qt deleted a moment
        later. Asking a deleted C++ object whether it is still running raises,
        and that raise came out through whatever had set the song playing --
        a press in the queue among them -- and took the rest of that press
        with it, so the song was not kept and the page did not follow.
        """
        from weave.ui.bridge import Bridge

        class Done:
            def isFinished(self):
                return True

            def deleteLater(self):
                pass

        done = Done()
        other = Done()
        bridge = Bridge.__new__(Bridge)
        bridge._threads = {done}
        bridge._keepers = {"sound": done, 1080: other}
        bridge._source_details = []
        bridge.sender = lambda: None
        Bridge._reap(bridge)
        self.assertEqual(bridge._keepers, {1080: other})

    def test_and_a_dictionary_of_anything_else_is_left_alone(self):
        """Every dictionary on the window is looked through, so what is in
        one has to be identified by being the worker and nothing else."""
        from weave.ui.bridge import Bridge

        class Done:
            def isFinished(self):
                return True

            def deleteLater(self):
                pass

        done = Done()
        bridge = Bridge.__new__(Bridge)
        bridge._threads = {done}
        bridge._source_details = []
        bridge._settings = {"theme": "dark", "height": 1080}
        bridge.sender = lambda: None
        Bridge._reap(bridge)
        self.assertEqual(bridge._settings, {"theme": "dark", "height": 1080})

    def test_nothing_new_starts_once_shutdown_has_begun(self):
        """The other half of the same crash, and the half that actually caused
        it. A timer that was already due fired after shutdown had finished,
        started a fresh poll, and Qt aborted destroying the live thread.
        """
        from weave.ui.bridge import Bridge

        class Started:
            def __init__(self):
                self.started = False

            def start(self):
                self.started = True

            class _Finished:
                def connect(self, *_a):
                    pass

            finished = _Finished()

        bridge = Bridge.__new__(Bridge)
        bridge._stopping = False
        bridge._threads = set()
        first = Started()
        self.assertTrue(Bridge._launch(bridge, first))
        self.assertTrue(first.started)

        bridge._stopping = True
        second = Started()
        self.assertFalse(Bridge._launch(bridge, second))
        self.assertFalse(second.started)

    def test_no_class_defines_the_same_method_twice(self):
        """Two methods with one name leaves whichever came last, silently.

        It has happened twice on the bridge, which carries well over a hundred
        methods and a lot of underscore prefixed workers. Both times the loss
        was invisible until the thing ran, and once it meant a signal quietly
        went nowhere.
        """
        import ast
        import collections

        for path in sorted(Path("weave").rglob("*.py")):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                names = [child.name for child in node.body
                         if isinstance(child, ast.FunctionDef)]
                repeated = [n for n, count in collections.Counter(names).items() if count > 1]
                self.assertEqual(repeated, [], f"{path}, class {node.name}")

    def test_no_class_reads_an_attribute_nothing_set_up(self):
        """An attribute read before anything set it raises only when it is read.

        A line of the bridge's constructor went with an edit beside it, and
        from then on every search on the music page raised AttributeError and
        did nothing, while every test passed: the tests that reach the search
        stand in for the step that reads it. So every underscore attribute a
        class reads has to be set up in its constructor or a base class's, be
        named in __slots__, or be defined on the class itself.

        The bridge is made of areas that only ever exist together, so what one
        of them reads may be set up by any of the others, and each sets up its
        own share in a `_set_up_` method the constructor calls.
        """
        import ast

        found: dict[str, list[ast.ClassDef]] = {}
        for path in sorted(Path("weave").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ClassDef):
                    found.setdefault(node.name, []).append(node)

        [whole] = found["Bridge"]
        areas = {base.id for base in whole.bases if base.id.endswith("Area")}
        self.assertGreater(len(areas), 10)
        # Only what the constructor really calls counts as set up.
        set_up = {node.func.attr for node in ast.walk(next(
                      one for one in whole.body
                      if isinstance(one, ast.FunctionDef) and one.name == "__init__"))
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                  and node.func.attr.startswith("_set_up_")}

        def own(cls: ast.ClassDef) -> set[str]:
            names: set[str] = set()
            for node in cls.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(node.name)
                    if node.name != "__init__" and node.name not in set_up:
                        continue
                    names.update(sub.attr for sub in ast.walk(node)
                                 if isinstance(sub, ast.Attribute)
                                 and isinstance(sub.ctx, ast.Store)
                                 and isinstance(sub.value, ast.Name) and sub.value.id == "self")
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        if not isinstance(target, ast.Name):
                            continue
                        names.add(target.id)
                        if target.id == "__slots__":
                            names.update(ast.literal_eval(node.value))
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names.add(node.target.id)
            return names

        def known(cls: ast.ClassDef, seen: frozenset = frozenset()) -> set[str]:
            names = own(cls)
            for base in cls.bases:
                name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
                if name in seen:
                    continue
                for parent in found.get(name, []):
                    if parent is not cls:
                        names |= known(parent, seen | {name})
            return names

        unset = sorted(
            f"{name}.{node.attr} (line {node.lineno})"
            for name, classes in found.items() for cls in classes
            for node in ast.walk(cls)
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name) and node.value.id == "self"
            and node.attr.startswith("_") and not node.attr.startswith("__")
            and node.attr not in known(whole if name in areas else cls))
        self.assertEqual(unset, [])

    def test_no_two_areas_of_the_bridge_define_the_same_name(self):
        """The one named first would silently stand in for the other."""
        from weave.ui.bridge import Bridge

        where: dict[str, list[str]] = {}
        for part in Bridge.__mro__:
            if not part.__module__.startswith("weave.ui"):
                continue
            for name in vars(part):
                if not name.startswith("__") and name != "staticMetaObject":
                    where.setdefault(name, []).append(part.__name__)
        self.assertGreater(len(where), 500)
        self.assertEqual({name: parts for name, parts in where.items() if len(parts) > 1}, {})

    def test_every_worker_that_counts_requests_is_run_here(self):
        """A worker that counts requests has to be run by a test, or the next
        missing attribute reaches the app the way the last one did."""
        import re

        run_here = {"FeedPoller", "SubsImporter", "ChannelDetailsFetcher",
                    "HistoryImporter", "RecommendationsFetcher", "PlaylistsFetcher",
                    "PlaylistItemsFetcher", "SearchFetcher", "LiveWatcher",
                    "ChannelFeedFetcher", "ChannelPlaylistsFetcher",
                    "ChannelMembersFetcher",
                    "DetailFetcher", "ChannelAvatarsFetcher", "OwnerFetcher",
                    "LengthFiller", "StreamCheck", "AnnouncementCheck", "MembersCheck", "Suggester",
                    "CompanionFetcher", "QueueNamer", "ChannelAdder", "MusicHome",
                    "LinkTarget", "SourceDetails"}
        # The checkup runs the doctor, which counts its own requests.
        run_here.add("Checkup")
        source = Path("weave/poller.py").read_text()
        spenders = {match.group(1)
                    for match in re.finditer(r"class (\w+)\((?:Asker|Worker)\):(.*?)(?=\nclass |\Z)",
                                             source, re.S)
                    if "_asked(" in match.group(2) or "budget.spend(" in match.group(2)}
        spenders.remove("Asker")
        self.assertEqual(spenders - run_here, set())
        self.assertTrue(spenders, "the pattern no longer matches the workers")

    def test_the_bar_says_it_is_working_before_the_check_even_starts(self):
        """A Twitch answer arrives in a fraction of a second, so a flag raised
        only while the request is in flight was never on screen long enough to
        read. It goes up when the check is promised instead, and a check that
        never happens must not leave it up for ever.
        """
        from weave.ui.bridge import Bridge

        class Recorder:
            def emit(self, *_a):
                pass

        bridge = Bridge.__new__(Bridge)
        bridge._live = None
        bridge._live_checking = False
        bridge._live_ready = False
        bridge.liveChanged = Recorder()

        Bridge.expectLiveCheck(bridge)
        self.assertTrue(bridge._live_checking)

        # Nothing ever ran, so the guard puts it back down.
        Bridge._live_check_gave_up(bridge)
        self.assertFalse(bridge._live_checking)

    def test_a_running_check_is_left_alone_by_the_guard(self):
        from weave.ui.bridge import Bridge

        class Recorder:
            def emit(self, *_a):
                pass

        class Running:
            def isRunning(self):
                return True

        bridge = Bridge.__new__(Bridge)
        bridge._live = Running()
        bridge._live_checking = True
        bridge.liveChanged = Recorder()
        Bridge._live_check_gave_up(bridge)
        self.assertTrue(bridge._live_checking)

    def test_the_live_check_says_it_is_working_and_stops_saying_so(self):
        """The bar sits empty until the first check comes back, so it says it
        is checking in the meantime. A check ends three ways and can also be
        cancelled, and every one of them has to put the flag back down, or the
        line stays up for the rest of the evening.
        """
        from weave.ui.areas import live
        from weave.ui.bridge import Bridge

        class Recorder:
            def __init__(self):
                self.count = 0

            def emit(self, *_a):
                self.count += 1

        class Wire:
            """A signal that keeps its slots, so the test can fire it."""

            def __init__(self):
                self.slots = []

            def connect(self, slot, *_a):
                self.slots.append(slot)

            def emit(self, *args):
                for slot in list(self.slots):
                    slot(*args)

        class Watcher:
            def __init__(self, *_a, **_k):
                self.updated = Wire()
                self.twitchLogin = Wire()
                self.failed = Wire()
                self.finished = Wire()
                self.started = False

            def isRunning(self):
                return False

            def isFinished(self):
                return self.started

            def start(self):
                self.started = True

            def deleteLater(self):
                pass

        def make():
            bridge = Bridge.__new__(Bridge)
            bridge._db = self.db
            bridge._cfg = self.cfg
            bridge._live = None
            bridge._live_checking = False
            bridge._live_ready = False
            bridge._twitch_needs_login = False
            bridge._status = ""
            bridge._stopping = False
            bridge._threads = set()
            bridge._source_details = []
            bridge.liveChanged = Recorder()
            bridge.twitchChanged = Recorder()
            bridge.statusChanged = Recorder()
            bridge.sender = lambda: None
            return bridge

        self.patch(live, "LiveWatcher", Watcher)

        # The success path. Results arrive and the line goes.
        bridge = make()
        Bridge.refreshLive(bridge)
        self.assertTrue(bridge._live.started)
        self.assertTrue(live_checking(bridge), "the bar was never told a check began")
        Bridge._on_live(bridge, 1)
        self.assertFalse(live_checking(bridge))

        # The failure path. Twitch said no, and the line still goes.
        bridge = make()
        Bridge.refreshLive(bridge)
        self.assertTrue(live_checking(bridge))
        bridge._live.failed.emit("Twitch is unhappy")
        self.assertFalse(live_checking(bridge), "a failed check left the bar checking")
        self.assertIn("Twitch is unhappy", bridge._status)

        # And the end that carries no result at all, a check cancelled on the
        # way out, which reaches finished only.
        bridge = make()
        Bridge.refreshLive(bridge)
        self.assertTrue(live_checking(bridge))
        bridge._live.finished.emit()
        self.assertFalse(live_checking(bridge), "a check cancelled left the bar checking")

        # Whether Twitch knows who is asking is its own matter, and what the
        # line under it says goes with it.
        for connected, status in ((False, "not connected to Twitch"), (True, "")):
            Bridge._on_twitch_login(bridge, connected)
            self.assertEqual((bridge._twitch_needs_login, bridge._twitch_status),
                             (not connected, status))

        # Nothing starts once the window is going, so nothing may claim to be
        # checking either.
        bridge = make()
        bridge._stopping = True
        Bridge.refreshLive(bridge)
        self.assertFalse(live_checking(bridge))

    def test_a_finished_check_does_not_cut_short_the_one_after_it(self):
        """finished is delivered queued, so it can arrive after the timer has
        already started the next check. The flag belongs to that next check by
        then, and the late arrival must leave it alone."""
        from weave.ui.bridge import Bridge

        class Recorder:
            def emit(self, *_a):
                pass

        bridge = Bridge.__new__(Bridge)
        bridge._live_checking = True
        bridge._live_ready = False
        bridge.liveChanged = Recorder()
        older, newer = object(), object()
        bridge._live = newer
        bridge.sender = lambda: older
        Bridge._on_live_done(bridge)
        self.assertTrue(live_checking(bridge), "the running check was cut short")

        bridge.sender = lambda: newer
        Bridge._on_live_done(bridge)
        self.assertFalse(live_checking(bridge))

    def test_every_worker_is_built_on_the_base(self):
        """A worker that is not is a worker with no cancel, which Qt turns into
        an abort on the way out."""
        import inspect

        from PySide6.QtCore import QThread

        strays = [name for name, cls in inspect.getmembers(poller, inspect.isclass)
                  if issubclass(cls, QThread) and cls not in (QThread, poller.Worker)
                  and not issubclass(cls, poller.Worker)]
        self.assertEqual(strays, [])

    def test_every_worker_does_its_work_in_work_and_leaves_run_alone(self):
        """run belongs to the base. It is the one place an exception that
        escaped the work is caught and said, and a worker that overrides it
        has stepped out from under that net without anyone noticing."""
        import inspect

        for name, cls in inspect.getmembers(poller, inspect.isclass):
            # The two the others are built on.
            if cls in (poller.Worker, poller.Asker) or not issubclass(cls, poller.Worker):
                continue
            with self.subTest(worker=name):
                self.assertIn("work", vars(cls), f"{name} defines no work")
                self.assertNotIn("run", vars(cls), f"{name} overrides run")

    def test_an_exception_nobody_expected_is_said_rather_than_swallowed(self):
        """The bug class behind two evenings of a window that said working
        and did nothing. An exception leaving run ends the thread with no
        signal at all, so the base catches it and turns it into one."""
        import io
        from contextlib import redirect_stderr

        class Closing:
            closed = False

            def close(self):
                self.closed = True

        class Dies(poller.Worker):
            def __init__(self):
                super().__init__()
                self._db = Closing()

            def work(self):
                raise RuntimeError("boom")

        worker = Dies()
        said = []
        worker.crashed.connect(said.append)
        with redirect_stderr(io.StringIO()):
            worker.run()
        self.assertEqual(said, ["RuntimeError: boom"])
        # The connection this thread opened is closed on the way out, whatever
        # the way out was.
        self.assertTrue(worker._db.closed)

    def test_a_cancel_is_not_a_crash(self):
        class Leaves(poller.Worker):
            def work(self):
                raise poller.ProcessCancelled("cancelled")

        worker = Leaves()
        said = []
        worker.crashed.connect(said.append)
        worker.run()
        self.assertEqual(said, [])

    def test_the_members_fetcher(self):
        from weave.sources import rss

        self.db.add_channel("yt:UC5", "youtube", "UC5", "One")
        made = VideoRow("youtube", "aaaaaaaaaaa", "yt:UC5", "Behind the membership",
                        published_at=1_700_000_000, members_only=True)
        self.patch(poller.rss, "fetch",
                   lambda *a, **k: rss.FeedResult("UC5", "One", [made], rss.MEMBERS))
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: poller.livecheck.LiveState("aaaaaaaaaaa", None, False,
                                                              None, False, True, False))
        said = self.run_worker(poller.ChannelMembersFetcher(self.db, self.cfg, "yt:UC5", "UC5"))
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertEqual(self.db.video("yt:aaaaaaaaaaa")["members_only"], 1)
        self.assertEqual(self.db.channel("yt:UC5")["members"], 1)
        # subscriber_only with nothing to play is a membership nobody holds.
        self.assertEqual(self.db.channel("yt:UC5")["member_of"], 0)

    def test_the_members_fetcher_knows_a_membership_you_hold(self):
        from weave.sources import rss

        self.db.add_channel("yt:UC6", "youtube", "UC6", "One")
        made = VideoRow("youtube", "bbbbbbbbbbb", "yt:UC6", "Behind the membership",
                        published_at=1_700_000_000, members_only=True)
        self.patch(poller.rss, "fetch",
                   lambda *a, **k: rss.FeedResult("UC6", "One", [made], rss.MEMBERS))
        # Formats came back, which is the thing a member gets and nobody else.
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: poller.livecheck.LiveState("bbbbbbbbbbb", None, False,
                                                              None, False, True, True))
        self.run_worker(poller.ChannelMembersFetcher(self.db, self.cfg, "yt:UC6", "UC6"))
        self.assertEqual(self.db.channel("yt:UC6")["member_of"], 1)

    def test_the_stream_check(self):
        """The question asked of one stream the moment it is pressed."""
        self.db.add_channel("yt:UC7", "youtube", "UC7", "One")
        self.db.upsert_videos([
            VideoRow("youtube", "ccccccccccc", "yt:UC7", "A broadcast",
                     published_at=1_700_000_000, live_status="is_live")])
        self.db.set_live_state("yt:ccccccccccc", 40, True)

        self.patch(poller.livecheck, "check",
                   lambda *a, **k: poller.livecheck.LiveState("ccccccccccc", 51, True))
        answers = []
        worker = poller.StreamCheck(self.db, self.cfg, "yt:ccccccccccc", "ccccccccccc")
        worker.answered.connect(lambda *args: answers.append(args))
        said = self.run_worker(worker)
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertEqual(answers, [("yt:ccccccccccc", True, False)])
        # Still live, so nothing about the row is touched.
        self.assertEqual(self.db.video("yt:ccccccccccc")["live_status"], "is_live")

        # And one that has finished, which is the case it exists for.
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: poller.livecheck.LiveState("ccccccccccc", None, False))
        answers.clear()
        worker = poller.StreamCheck(self.db, self.cfg, "yt:ccccccccccc", "ccccccccccc")
        worker.answered.connect(lambda *args: answers.append(args))
        self.run_worker(worker)
        self.assertEqual(answers, [("yt:ccccccccccc", False, False)])
        row = self.db.video("yt:ccccccccccc")
        self.assertEqual(row["live_status"], "was_live")
        self.assertIsNone(row["live_viewers"])

    def test_the_announcement_check(self):
        """A few announced streams asked about, each with its own ending, and
        one that fails does not keep the next from being asked."""
        from weave.db import VideoRow

        State, livecheck = poller.livecheck.LiveState, poller.livecheck
        self.db.add_channel("yt:UC9", "youtube", "UC9", "One")
        ids = [letter * 11 for letter in "fghij"]
        for ext_id in ids:
            self.db.upsert_videos([VideoRow("youtube", ext_id, "yt:UC9", "Soon",
                                            published_at=1_700_000_000)])
            self.db.set_upcoming(f"yt:{ext_id}", 1_900_000_000)
        says = {ids[0]: State(ids[0], None, False, 1_900_003_600, True),
                ids[1]: livecheck.LiveCheckError("503"),
                ids[2]: livecheck.CalledOff("private"),
                ids[3]: State(ids[3], 12, True),
                ids[4]: State(ids[4], None, False, ordinary=True)}

        def check(_cfg, ext_id, *_a, **_k):
            if isinstance(says[ext_id], Exception):
                raise says[ext_id]
            return says[ext_id]

        self.patch(poller.livecheck, "check", check)
        answered, off = [], []
        worker = poller.AnnouncementCheck(self.db, self.cfg, [(f"yt:{one}", one) for one in ids])
        worker.answered.connect(lambda *args: answered.append(args))
        worker.calledOff.connect(off.append)
        said = self.run_worker(worker)
        self.assertFalse([word for word in MISTAKES if word in said])
        self.assertEqual(answered, [("yt:" + ids[0], True), ("yt:" + ids[1], False),
                                    ("yt:" + ids[3], True), ("yt:" + ids[4], True)])
        self.assertEqual(off, ["yt:" + ids[2]])
        self.assertEqual([(self.db.video(f"yt:{one}")["live_status"],
                           self.db.video(f"yt:{one}")["scheduled_at"]) for one in ids],
                         [("is_upcoming", 1_900_003_600), ("is_upcoming", 1_900_000_000),
                          ("is_upcoming", 1_900_000_000), ("is_live", 1_900_000_000),
                          (None, None)])

    def test_the_members_check(self):
        """A press on a card marked for members, asked about before it is
        refused. Three answers, and what each one writes down."""
        from weave.db import VideoRow

        self.db.add_channel("yt:UC8", "youtube", "UC8", "One")
        self.db.upsert_videos([VideoRow("youtube", "eeeeeeeeeee", "yt:UC8", "Theirs",
                                        published_at=1_700_000_000, members_only=True)])
        State = poller.livecheck.LiveState

        def ask():
            answers = []
            worker = poller.MembersCheck(self.db, self.cfg, "yt:eeeeeeeeeee",
                                         "eeeeeeeeeee", "yt:UC8")
            worker.answered.connect(lambda *args: answers.append(args))
            said = self.run_worker(worker)
            self.assertFalse([word for word in MISTAKES if word in said])
            return answers

        # Still behind it, nothing to play: refused, and nothing is changed.
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: State("eeeeeeeeeee", None, False, None, False, True, False))
        self.assertEqual(ask(), [("yt:eeeeeeeeeee", "locked")])
        self.assertEqual(self.db.video("yt:eeeeeeeeeee")["members_only"], 1)
        self.assertEqual(self.db.channel("yt:UC8")["member_of"], 0)

        # Formats came back, which only a member is given. Kept on the
        # channel, so the next press plays without asking.
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: State("eeeeeeeeeee", None, False, None, False, True, True))
        self.assertEqual(ask(), [("yt:eeeeeeeeeee", "member")])
        self.assertEqual(self.db.channel("yt:UC8")["member_of"], 1)

        # Open to everybody now, so the mark comes off.
        self.patch(poller.livecheck, "check",
                   lambda *a, **k: State("eeeeeeeeeee", None, False, None, False, False, True))
        self.assertEqual(ask(), [("yt:eeeeeeeeeee", "open")])
        self.assertEqual(self.db.video("yt:eeeeeeeeeee")["members_only"], 0)

    def test_a_stream_check_that_cannot_ask_says_so_rather_than_crashing(self):
        def refuse(*_a, **_k):
            raise poller.livecheck.LiveCheckError("yt-dlp said: no")

        self.patch(poller.livecheck, "check", refuse)
        worker = poller.StreamCheck(self.db, self.cfg, "yt:ddddddddddd", "ddddddddddd")
        answers = []
        worker.answered.connect(lambda *args: answers.append(args))
        failures = []
        worker.failed.connect(lambda *args: failures.append(args))
        crashes = []
        worker.crashed.connect(crashes.append)
        worker.run()
        self.assertEqual(crashes, [])
        self.assertEqual(answers, [])
        self.assertEqual(len(failures), 1)

    def test_the_bridge_puts_down_the_flag_a_crashed_worker_left_up(self):
        """Every worker raises some flag in the bridge while it runs, and each
        one used to be lowered only by that worker's own success or failure
        signal. A crash emitted neither, so the flag stayed up for good."""
        from weave.ui.bridge import Bridge

        class Recorder:
            def __init__(self):
                self.count = 0

            def emit(self, *_a):
                self.count += 1

        class Timer:
            def stop(self):
                pass

            def start(self, *_a):
                pass

        holders = ("_poller", "_importer", "_adder", "_details", "_searcher", "_recommended",
                   "_history", "_search", "_tracks", "_station", "_detail", "_cache_job",
                   "_twitch", "_checkup", "_playlists", "_playlist_items", "_lengths",
                   "_channel_members", "_channel_lists", "_now_side", "_now_detail",
                   "_artist_music", "_artist_open", "_stream_check", "_music_history",
                   "_members_check", "_listen_reporter", "_link_facts", "_link_target",
                   "_playlist_maker", "_companion_fetch", "_watch_detail", "_reporter")

        def make(held: str):
            bridge = Bridge.__new__(Bridge)
            for name in holders:
                setattr(bridge, name, None)
            # Playlists are read beside one another, so there may be several.
            bridge._playlist_items = {}
            worker = object()
            setattr(bridge, held, {"PL1": worker} if held == "_playlist_items" else worker)
            bridge._problems = []
            bridge._status = ""
            bridge._notice = "Working"
            bridge._notice_timer = Timer()
            bridge._channel_looking = "Opening the channel"
            bridge._looking_timer = Timer()
            bridge._pending_members = ("yt:x", "watch")
            bridge._card_note_key = "yt:x"
            bridge._card_note = "Checking the membership"
            bridge._card_note_busy = True
            bridge._card_note_timer = Timer()
            # Which page is said to be read again at its top, for the three
            # workers that read a page.
            bridge._page_reading = {"_recommended": ("recommended", "", "Asking"),
                                    "_history": ("history", "videos", "Reading"),
                                    "_music_history": ("history", "music", "Reading"),
                                    "_playlist_items": ("playlist", "PL1", "Reading"),
                                    }.get(held, ("", "", ""))
            bridge._busy = True
            bridge._import_state = "working"
            bridge._import_message = ""
            bridge._add_state = "working"
            bridge._add_message = ""
            bridge._add_queue = []
            bridge._adding = 3
            bridge._details_queue = []
            bridge._loading_more = True
            bridge._searching = True
            bridge._detail_loading = True
            bridge._now_busy = "words"
            bridge._channel_music_busy = True
            bridge._channel_playlists_busy = True
            bridge._cache_working = True
            bridge._twitch_status = "asking Twitch for a code"
            bridge._making_playlist = "Road trip"
            bridge._making_rows = [{"ext_id": "aaaaaaaaaaa"}]
            bridge._cache_next = ""
            bridge._boxes_after_read = {"PL1", "PL2"}
            bridge._companion_state = "asking"
            bridge._companion_why = ""
            # The members button crashing has to put itself back to off, on
            # the channel it was pressed on, whichever one is on screen by now.
            bridge._members_channel = "yt:UC1"
            bridge._view_channel = "yt:UC2"
            bridge._db = _MembersDb()
            for signal in ("problemsChanged", "statusChanged", "noticeChanged", "busyChanged",
                           "importChanged", "addChanged", "musicChanged", "detailChanged",
                           "cacheChanged", "twitchChanged", "viewChanged",
                           "nowChanged", "channelTabChanged", "pageReadingChanged",
                           "channelLookingChanged", "cardNoteChanged", "musicBoxesChanged",
                           "companionChanged", "watchSideChanged"):
                setattr(bridge, signal, Recorder())
            return bridge, worker

        bridge, worker = make("_poller")
        Bridge._on_worker_crashed(bridge, worker, "RuntimeError: boom")
        self.assertFalse(bridge._busy, "a dead poll left the window busy for good")
        self.assertTrue(bridge._problems and "boom" in bridge._problems[0])
        self.assertIn("boom", bridge._status)

        bridge, worker = make("_importer")
        Bridge._on_worker_crashed(bridge, worker, "OSError: disk")
        self.assertEqual(bridge._import_state, "failed")
        self.assertIn("disk", bridge._import_message)

        bridge, worker = make("_adder")
        Bridge._on_worker_crashed(bridge, worker, "ValueError: odd")
        self.assertEqual(bridge._add_state, "failed")
        self.assertEqual(bridge._adding, -1)

        for held in ("_searcher", "_recommended", "_history"):
            bridge, worker = make(held)
            Bridge._on_worker_crashed(bridge, worker, "x")
            self.assertFalse(bridge._loading_more, held)
            self.assertEqual(bridge._notice, "", held)

        # A members check that dies takes its note off the card.
        bridge, worker = make("_members_check")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertIsNone(bridge._pending_members)
        self.assertEqual(bridge._card_note, "")

        # The words beside the pointer come down with the lookup that put
        # them up.
        bridge, worker = make("_artist_open")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual(bridge._channel_looking, "")

        # A page said to be read again at its top stops saying so.
        for held in ("_recommended", "_history", "_music_history", "_playlist_items"):
            bridge, worker = make(held)
            Bridge._on_worker_crashed(bridge, worker, "x")
            self.assertEqual(bridge._page_reading, ("", "", ""), held)

        # A playlist that was being made says so no longer, and a playlist
        # that was being read for a box is not copied when nothing came.
        bridge, worker = make("_playlist_maker")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual((bridge._making_playlist, bridge._making_rows), ("", []))
        bridge, worker = make("_playlist_items")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual(bridge._boxes_after_read, {"PL2"}, "the other one is still read")
        # The companion page stops saying it is asking.
        bridge, worker = make("_companion_fetch")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual(bridge._companion_state, "failed")

        bridge, worker = make("_channel_members")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual(bridge._notice, "")
        self.assertEqual(bridge._db.wanted, [("yt:UC1", False)],
                         "a crashed members read left the button switched on")

        for held in ("_search", "_tracks", "_station"):
            bridge, worker = make(held)
            Bridge._on_worker_crashed(bridge, worker, "x")
            self.assertFalse(bridge._searching, held)

        bridge, worker = make("_detail")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertFalse(bridge._detail_loading)

        for held in ("_now_side", "_now_detail"):
            bridge, worker = make(held)
            Bridge._on_worker_crashed(bridge, worker, "x")
            self.assertEqual(bridge._now_busy, "", held)

        bridge, worker = make("_watch_detail")
        bridge._watch_busy = "comments"
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertEqual(bridge._watch_busy, "", "a crashed read left the video's tab waiting")

        bridge, worker = make("_artist_music")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertFalse(bridge._channel_music_busy)

        # Holds no flag of its own. What it must not do is leave the line
        # saying it is still looking for the channel.
        bridge, worker = make("_artist_open")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertIn("x", bridge._status, "a dead lookup said nothing")

        bridge, worker = make("_channel_lists")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertFalse(bridge._channel_playlists_busy,
                         "a crashed playlists read left the page saying it was reading")

        bridge, worker = make("_cache_job")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertFalse(bridge._cache_working)

        bridge, worker = make("_twitch")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertIn("failed", bridge._twitch_status)

        # This one holds no flag at all, and must still be reported rather
        # than fall through the chain of elifs into nothing.
        bridge, worker = make("_lengths")
        Bridge._on_worker_crashed(bridge, worker, "x")
        self.assertTrue(bridge._problems and "x" in bridge._problems[0])

        # A worker the bridge holds nowhere in particular is still reported.
        bridge, worker = make("_checkup")
        Bridge._on_worker_crashed(bridge, object(), "y")
        self.assertEqual(len(bridge._problems), 1)

    def test_launching_connects_the_crash_report(self):
        from weave.ui.bridge import Bridge

        class Wire:
            def __init__(self):
                self.slots = []

            def connect(self, slot, *_a):
                self.slots.append(slot)

        class Crashes:
            def __init__(self):
                self.finished = Wire()
                self.crashed = Wire()

            def start(self):
                pass

        bridge = Bridge.__new__(Bridge)
        bridge._stopping = False
        bridge._threads = set()
        worker = Crashes()
        self.assertTrue(Bridge._launch(bridge, worker))
        self.assertEqual(len(worker.crashed.slots), 1)


class _MembersDb:
    """Just enough database for the crashed members read to put itself back."""

    def __init__(self):
        self.wanted = []

    def set_members_wanted(self, key, wanted):
        self.wanted.append((key, wanted))


if __name__ == "__main__":
    unittest.main()
