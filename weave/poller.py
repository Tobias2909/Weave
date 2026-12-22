"""Background work.

A refresh runs in two phases, and each one is allowed to fail on its own. RSS
is the only phase the feed truly needs, so a broken login or a missing yt-dlp
costs the duration badges while the feed itself keeps working.

  1  the subscriptions sweep, one paginated call that names every subscribed
     channel with something new and joins in durations and live flags
  2  channel RSS, which brings those videos in with their exact publish times

That order is the point. The sweep is one call covering every subscription, so
the feeds only have to be asked where there is a reason to, and a new video
reaches the grid within one sweep interval instead of within a full lap of
several hundred channels.

Rounds are small and frequent rather than large and rare. What the feed
endpoint objects to is a burst; the same hourly volume spread evenly is both
safer and quicker to come round. Each channel carries its own interval, from
how recently it published, so a channel that has not posted in years does not
cost the same as one that posts daily.

Concurrency is bounded three times over, by the executor, by the global
throttle, and by a persistent per endpoint budget that a restart cannot
forget.
"""

from __future__ import annotations

import random
import threading
import time
import traceback
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from . import backoff, ids, imagecache, tokens
from .budget import (BROWSE, COMPANION, DISLIKES, FEEDS, OEMBED, PLAYER, SHORTS, SUGGEST, TWITCH,
                     Budget)
from .config import Config
from .cookies import profile_path as cookie_profile
from .db import Database
from .ids import channel_key
from .imagecache import qml_source, square_source
from .net import Cancelled as FetchCancelled
from .net import Fetcher, HttpError, Throttle
from .process import Cancelled as ProcessCancelled
from .process import run as run_process
from .sources import channel as channel_source
from .sources import comments as comment_source
from .sources import dislikes as dislike_source
from .sources import flatlist, lengths, livecheck, oembed, rss, subs, sweep, twitch
from .sources import history as history_source
from .sources import kind as kind_source
from .sources import playlists as playlist_source
from .sources import recommended as recommended_source
from .sources import release as release_source
from .sources import search as search_source
from .sources import suggest as suggest_source
from .sources.ytdlp import prepare


def _spend(db: Database, cfg: Config, endpoint: str, count: int = 1, refused: int = 0) -> None:
    """Count what a one shot worker asked for.

    These paths cannot burst, since each is one deliberate click, so they are
    counted but never refused. Counting them anyway is what makes the report
    the whole truth rather than only the polling half of it.
    """
    Budget(db, cfg.budget_limits, cfg.budget_window_s).spend(endpoint, count, refused)


class Worker(QThread):
    """What every background worker here is built on.

    Qt aborts the whole process if a running QThread is destroyed, so every
    worker has to be stoppable, and the bridge cancels and waits for all of
    them on the way out. Each worker used to declare its own cancel event and
    its own cancel method, and twice a worker reached the person using the
    application with an attribute its constructor had never set. What they all
    need is here, once, so a new worker cannot forget it.
    """

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        """Ask the work to stop. Honoured at the next check, and by every
        subprocess and request underneath through the same event."""
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    @staticmethod
    def _throttle_for(cfg: Config, slots: int = 1) -> Throttle:
        """A throttle sized for one worker, with the configured gap."""
        return Throttle(slots, cfg.min_request_interval_s)

    # The work stopped on an exception nobody expected. Carries the
    # exception's name and message, so the window can say what happened and
    # put down whatever flag it raised while it waited.
    crashed = Signal(str)

    def run(self) -> None:
        """Do the work, and never let an exception leave the thread.

        An exception that escapes a QThread's run ends the thread quietly.
        No signal the worker promised is emitted, so a flag the window raised
        while it waited stays raised for the rest of the session, and the
        only trace is a traceback on a terminal nobody is watching. A poll
        died that way once and the window never refreshed again. So every
        worker does its work in `work`, and this is the one place an
        unexpected exception is caught, printed, and turned into a signal.

        A cancel is not a failure and says nothing. The database connection
        this thread opened belongs to this thread, so it is closed here on
        every way out rather than by each worker on each of its exits.
        """
        try:
            self.work()
        except (FetchCancelled, ProcessCancelled):
            pass
        except Exception as exc:
            traceback.print_exc()
            self.crashed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            db = getattr(self, "_db", None)
            if db is not None:
                db.close()

    def work(self) -> None:
        raise NotImplementedError(f"{type(self).__name__} defines no work")


# How many channels whose streams tab has never been asked get asked in one
# tick. A round of 15 channels a minute spends 225 feed requests in a fifteen
# minute window against a ceiling of 300, so there is room for about 60 more.
# Four a tick is 60 a window, which fits, and it settles a list of several
# hundred channels over a couple of hours without the feed itself slowing down.
LIVE_PROBES_PER_TICK = 4

# How many announced streams are asked about their start time in one live
# check. One request each, the answer is kept for good, and the live bar's own
# calls come first, so this is deliberately a trickle.
UPCOMING_PER_CHECK = 3

# How many freshly published streams are asked about in one live check. Same
# arithmetic as above, and the same trickle: this only has anything to do at
# all in the minutes after a channel announces something.
NEW_STREAMS_PER_CHECK = 3

# How many rounds in a row the long form feed has to answer 404 before that is
# believed. The endpoint refuses a burst with a 404 rather than with a busy
# signal, and a refusal lasts minutes while a missing tab lasts for ever, so
# one round says nothing. Two rounds are a quarter of an hour apart at the
# fastest tier, which no burst measured here has outlived.
LONG_FORM_STRIKES = 2

# How long a channel stays on the mixed feed before the long form tab is
# offered another chance. A channel that had no long form videos when it was
# first asked can post one at any time, and nothing else would ever notice.
VARIANT_RECHECK_S = 7 * 86400

# How many rows of unknown kind are asked about in one tick. Only a channel
# on the mixed feed has any, and only the ones its Shorts tab did not name, so
# in a settled library this is nothing at all. MEASURED on a real one during
# the worst of it: twenty five rows held back and nineteen arriving in a day,
# so five a tick clears a backlog in minutes and is never the reason anything
# waits.
KIND_TESTS_PER_TICK = 5

# What a 404 on the long form feed leaves behind, since the caller rather than
# the fetch decides what it meant.
MISSING_LONG_FORM = "missing-long-form"


def _column(row, name: str, default=None):
    """Read a column that an older row or a hand built one may not carry."""
    try:
        value = row[name]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def _on_mixed_feed(row) -> bool:
    return (_column(row, "feed_variant", "") or "") == rss.CHANNEL


def _worth_a_one_off_probe(row, tiers) -> bool:
    """Whether to spend a one off question on this channel, about its streams
    tab or its members tab.

    Only a channel that is still publishing, or one nothing is stored from at
    all, which is a first look rather than a dormant one.

    MEASURED on a real list of 466 channels: 301 of the 307 never asked had
    published nothing in ninety days, and the probes were a fifth of the whole
    feed ceiling. A dormant channel that starts up again publishes something,
    which moves it into a faster tier by itself, and it is asked then.

    Judged on the channel's own tier and NEVER on the interval it is actually
    polled at. Those were the same number until sweep driven polling raised a
    covered channel's interval to six hours. Read from there, every channel
    the sweep watches looks dormant, which is the exact opposite of what being
    in the sweep means, and the probe silently stopped for the liveliest
    channels in the list. `interval_s` remains the fallback for a caller whose
    rows do not carry a tier.
    """
    if _column(row, "last_published_at") is None:
        return True
    tier = _column(row, "tier_s", None)
    if tier is None:
        tier = _column(row, "interval_s", tiers.warm_s)
    return int(tier) <= tiers.warm_s


def _wants_shorts_sweep(row, now: int) -> bool:
    """Whether this channel's Shorts tab is owed a look.

    Only a channel on the mixed feed is: every other channel is asked for the
    long form tab, which carries no Shorts at all. Paced by the channel's own
    interval, so a busy channel is sorted out as often as it is polled and a
    dormant one is not asked about a tab it barely uses.
    """
    if not _on_mixed_feed(row):
        return False
    swept = _column(row, "shorts_sweep_at")
    return not swept or swept <= now - int(_column(row, "interval_s", 0))


def _wants_variant_retest(row, now: int, unsorted: Collection[str] = ()) -> bool:
    """Whether to ask the long form tab of a channel that fell back to the
    mixed one.

    Not while that channel still holds a row of unknown kind. Those rows were
    stored from the mixed feed, and being on the mixed feed is the only record
    that they could be Shorts at all: clear the fallback first and a Short
    among them shows for good. So they are sorted out first and the channel
    leaves afterwards.

    This used to wait for the channel's Shorts tab to have been read, which
    is not the same thing and deadlocked. MEASURED on a real library: 14 of
    the 44 channels on the mixed feed had never had that tab read, because the
    sweep was capped at two a tick and the cap was spent on whichever channels
    were most overdue, which are the dormant ones. A channel that never gets
    a sweep never gets a retest either, so it stayed on the mixed feed for
    good and kept pouring rows of unknown kind into the feed. What the rows
    need is an answer, from the Shorts tab or from the kind test, not a stamp.
    """
    if not _on_mixed_feed(row) or _column(row, "key") in unsorted:
        return False
    checked = _column(row, "variant_checked_at")
    return not checked or checked <= now - VARIANT_RECHECK_S


class FeedPoller(Worker):
    finished_poll = Signal(int, int, int)   # channels polled, rows touched, failures
    progress = Signal(str, int, int)        # phase, done, total
    failure = Signal(str, str)              # source label, error text

    def __init__(self, db: Database, cfg: Config, force_all: bool = False,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._force_all = force_all
        self._throttle = self._throttle_for(cfg, cfg.max_concurrency)
        # What the sweep learned about videos that were not stored yet. Applied
        # again once the feeds have run, see _phase_details_again.
        self._late_details: list[tuple[str, int | None, str | None, int | None]] = []

    def work(self) -> None:
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        polled = touched = failures = 0
        try:
            # The sweep first, because what it finds decides which feeds are
            # worth asking in the same tick.
            touched += self._phase_sweep(budget)
            if not self._cancel.is_set():
                polled, rss_touched, failures = self._phase_rss(fetcher, budget)
                touched += rss_touched
            # Straight after the feeds, and in the same tick, because a row of
            # unknown kind is held out of the feed until this answers. The
            # Shorts tab has already had its say by now, so what is left is
            # only what one request per row can settle.
            if not self._cancel.is_set():
                touched += self._phase_kinds(fetcher, budget)
            touched += self._phase_details_again()
            self._prune_request_log()
        except (FetchCancelled, ProcessCancelled):
            pass
        except Exception as exc:
            # Nothing may escape here. The interface holds a flag while a poll
            # is in flight and clears it on finished_poll, so a poll that dies
            # on the way out leaves that flag raised and nothing refreshes
            # again for the rest of the session. One that says what happened
            # and then finishes is recoverable; a dead thread is not.
            traceback.print_exc()
            failures += 1
            self.failure.emit("feeds", f"the refresh stopped, {type(exc).__name__}: {exc}")
        finally:
            fetcher.close()
        self.finished_poll.emit(polled, touched, failures)

    def _prune_request_log(self) -> None:
        """Drop request counters nothing will read again. Once a day.

        This is the one piece of housekeeping the poller owns, because it is
        the only thing that writes that table. It had no caller at all until
        now, so the log grew for the life of the database: MEASURED on a real
        one, 1157 rows and 25 KB a day, which passes the videos table inside
        two months. Nothing was ever slow because of it, since the counter the
        poller reads on every allowance seeks the primary key and does not
        care how many rows there are. What it costs is disk, and the page
        queries, which filter on the minute alone and therefore scan: 18 ms at
        a year of rows against 2 ms at a month.

        A stamp rather than a tick count, so a session that is restarted
        twenty times does not run it twenty times.
        """
        now = int(time.time())
        if now - self._db.get_int("request_prune_at", 0) < 86400:
            return
        self._db.set_state("request_prune_at", str(now))
        self._db.prune_request_budget()

    def _budget_notice(self, endpoint: str, allowance) -> None:
        """Say when a ceiling is what stopped work, but not on every tick.

        A silent no-op is the worst possible behaviour here, because it is
        indistinguishable from the app being broken. Repeating it once a
        minute would be almost as bad.
        """
        stamp = self._db.get_int(f"budget_notice.{endpoint}", 0)
        now = int(time.time())
        if now - stamp < 300:
            return
        self._db.set_state(f"budget_notice.{endpoint}", str(now))
        wait = max(0, allowance.frees_at - now)
        self.failure.emit(
            endpoint,
            f"asked as much as it should for now, {wait // 60 + 1} min until there is room")

    def _resting(self) -> bool:
        """Whether the feed endpoint is being left alone at the moment.

        A forced refresh goes anyway. That is somebody asking, in front of the
        window, and an application that ignores a button is worse than one
        that asks too often.
        """
        left = self._db.resting_until(FEEDS) - int(time.time())
        if left <= 0:
            return False
        if self._force_all:
            self._db.rest_endpoint(FEEDS, 0, self._db.rest_step(FEEDS))
            return False
        self._rest_notice(left)
        return True

    def _rest_notice(self, left: int) -> None:
        """Say it, but not once a minute for half an hour."""
        stamp = self._db.get_int(f"rest_notice.{FEEDS}", 0)
        now = int(time.time())
        if now - stamp < 300:
            return
        self._db.set_state(f"rest_notice.{FEEDS}", str(now))
        self.failure.emit(FEEDS, backoff.said("feed", left))

    def _weigh_refusals(self) -> None:
        """Decide, after a round, whether the endpoint is pushing back.

        Read from what was recorded rather than from this round alone, so a
        small round lands against the same few minutes a large one does, and
        so a restart's first round sees what the last one ran into.
        """
        sent, refused = self._db.requests_in_window(FEEDS, backoff.WINDOW_S)
        rest = backoff.next_rest(sent, refused, self._db.rest_step(FEEDS))
        if not rest.resting:
            if self._db.resting_until(FEEDS) or self._db.rest_step(FEEDS):
                self._db.rest_endpoint(FEEDS, 0, 0)
            return
        self._db.rest_endpoint(FEEDS, int(time.time()) + rest.seconds, rest.step)
        self._db.set_state(f"rest_notice.{FEEDS}", "0")
        self._rest_notice(rest.seconds)

    # ---- phase 1 ---------------------------------------------------------

    def _phase_sweep(self, budget: Budget) -> int:
        """One call over every subscription. Fills in durations and live
        flags, and names the channels that have something new."""
        if not self._cfg.sweep_limit:
            return 0
        interval = self._cfg.sweep_interval_s
        last = self._db.get_int("sweep_at", 0)
        if not self._force_all and interval and time.time() - last < interval:
            return 0
        allowance = budget.allowance(BROWSE, 1, background=True)
        if allowance.empty:
            self._budget_notice(BROWSE, allowance)
            return 0

        self.progress.emit("durations", 0, 1)
        budget.spend(BROWSE, 1)
        try:
            videos = sweep.fetch(self._cfg, self._cfg.sweep_limit, self._throttle,
                                 cancel=self._cancel)
        except ProcessCancelled:
            return 0
        except sweep.SweepError as exc:
            budget.spend(BROWSE, 0, refused=1)
            # Said plainly, because more rides on this call now than the
            # durations: while it does not answer, anything new is found by
            # the per channel feeds again, slower and at the old cost.
            self.failure.emit(
                "sweep",
                f"the subscriptions sweep did not answer, {exc}. Until it does, every "
                f"channel is asked on its own interval and new videos take longer to show")
            return 0

        # Stamped only on an answer, so a failure is retried on the next tick
        # rather than waiting out the interval.
        self._db.set_state("sweep_at", str(int(time.time())))
        # Every channel the sweep lists is one it watches, and one that is
        # therefore asked on its own only now and then. And the views it
        # carries keep the counts of the newest videos fresh for nothing.
        self._db.mark_sweep_seen({channel_key(v.channel_id) for v in videos if v.channel_id})
        self._db.raise_views([(v.key, v.views) for v in videos if v.views])
        filled = self._db.fill_details(
            [(v.key, v.duration_s, v.live_status, v.scheduled_at) for v in videos])

        unknown = self._db.unknown_video_keys([v.key for v in videos])
        # fill_details is an update, so what it was told about a video the
        # feeds have not stored yet went nowhere. Kept for after the feeds.
        self._late_details = [(v.key, v.duration_s, v.live_status, v.scheduled_at)
                              for v in videos if v.key in unknown]
        if unknown:
            owners = {channel_key(v.channel_id) for v in videos
                      if v.key in unknown and v.channel_id}
            promoted = self._db.promote_channels(owners)
            if promoted:
                self.progress.emit("new", promoted, promoted)
        self.progress.emit("durations", 1, 1)
        return filled

    def _sweep_fresh(self) -> bool:
        """Whether the sweep can be leaned on for finding what is new.

        While it answers, a channel it covers is asked on its own only every
        few hours, since anything new from it arrives through the sweep and a
        promotion. The moment it has been silent longer than sweep_stale_s,
        because yt-dlp broke or the cookies died, every channel is back on its
        tiered interval, so the feed keeps moving with nothing to notice but
        the doctor saying so.

        The rule itself lives with the doctor, because the page that says when
        each channel is next asked has to answer this the same way the poller
        does or it describes a schedule nothing follows.
        """
        from . import doctor

        return doctor.sweep_fresh(self._db, self._cfg)

    # ---- phase 3 ---------------------------------------------------------

    def _phase_kinds(self, fetcher: Fetcher, budget: Budget) -> int:
        """Settle the kind of the rows the feed is holding back.

        A row from the mixed channel feed arrives of no stated kind, and the
        feed holds it back rather than showing it, since that feed carries
        Shorts and ordinary videos alike. The channel's Shorts tab names the
        Shorts among them for one request, which is why it is read in the same
        round; what it cannot do is say that the rest are ordinary videos, so
        those would wait for ever. This asks about them one at a time.

        Cheap for two reasons. Length settles what it can for free first, and
        only a channel stuck on the mixed feed has rows here at all, so the
        whole phase does nothing once those channels are back on their own
        tabs. It also asks www.youtube.com rather than the feed host, on its
        own budget line, so it can neither be starved by a round of feeds nor
        starve one.

        An unclear answer settles nothing. See sources/kind.py: a refusal, a
        consent page and a 5xx all look alike from here, and marking a row
        wrongly either puts a Short in the feed for good or loses an ordinary
        video for good, so the row keeps its stamp and is asked again later.
        """
        settled = self._db.settle_kinds_by_length()
        rows = self._db.videos_owed_a_kind(limit=KIND_TESTS_PER_TICK)
        if not rows:
            return settled
        allowance = budget.allowance(SHORTS, len(rows), background=True)
        if allowance.empty:
            self._budget_notice(SHORTS, allowance)
            return settled
        rows = rows[:allowance.granted]
        asked = 0
        unanswered: list[str] = []
        for row in rows:
            if self._cancel.is_set():
                break
            asked += 1
            try:
                short = kind_source.is_short(fetcher, row["ext_id"])
            except (FetchCancelled, ProcessCancelled):
                break
            except Exception:
                # Nothing is reported to the window here. A row waiting for
                # its kind is invisible rather than broken, and the endpoint
                # that answers this is not the one anybody is waiting on.
                short = None
            if short is None:
                unanswered.append(row["key"])
                continue
            self._db.set_video_kind(row["key"], short)
            settled += 1
        self._db.stamp_kind_tried(unanswered)
        # Counted per row rather than off the Fetcher's own counter, which is
        # what the feed phase does because a feed is retried. This is not:
        # head_status asks once, so a row asked about is a request sent.
        budget.spend(SHORTS, asked, refused=len(unanswered))
        return settled

    def _phase_details_again(self) -> int:
        """Apply the sweep's durations and live flags a second time.

        The sweep runs first, so anything it named that the feeds went on to
        store in the same round was not there to be updated when it spoke.
        A stream is the case that matters: RSS carries no live flag at all, so
        without this the badge and the live bar wait for the next sweep, which
        is a quarter of an hour away. It costs no request, since this is the
        answer the sweep already gave.
        """
        late, self._late_details = self._late_details, []
        return self._db.fill_details(late) if late else 0

    # ---- phase 2 ---------------------------------------------------------

    def _feed_jobs(self, rows: list,
                   unsorted: Collection[str] = ()) -> list[tuple[str, str, str]]:
        """One job per feed to fetch, as key, channel id and which tab.

        Streams live in their own tab, so a channel not asked for that tab
        shows a stream only once it has ended. Every channel known to stream
        is asked for it every round, which is cheap because most channels do
        not stream.

        The ones nobody has looked at are asked a few at a time, and only if
        they are still publishing. Nothing else reveals that a channel
        streams, so they have to be asked, but asking all of them at once
        would double a round and press against the request ceiling, and there
        is no hurry about a question that is answered once and then remembered
        for good.

        MEASURED on a real list: 301 of the 307 channels that had never been
        asked had published nothing in ninety days, and those probes were a
        fifth of the whole feed ceiling, spent on channels with nothing to
        stream. A channel that publishes anything climbs back into a faster
        tier by that alone, and is asked then.
        """
        now = int(time.time())
        # A channel that fell back to the mixed feed is asked for the long
        # form tab again now and then, rather than being left there for good
        # on the strength of one 404.
        jobs = [(row["key"], row["ext_id"],
                 rss.VIDEOS if _wants_variant_retest(row, now, unsorted)
                 else (row["feed_variant"] or rss.VIDEOS))
                for row in rows]
        # The mixed feed says nothing about the kind of what it carries, so
        # the Shorts tab of a channel on it is read in the same round, which
        # is what names its Shorts before anybody sees them.
        #
        # Every such channel in the round, not a couple of them. This was
        # capped at two a tick to keep a one off cost off the endpoint, and
        # the cap cost more than it saved: the round is ordered by how far
        # past due a channel is, so the two slots went to the most dormant
        # channels, and MEASURED on a real library, in one tick ten channels
        # on the mixed feed were polled and two were swept, while 24 of the 30
        # sweeps that had happened went to channels that post nothing. The
        # eight left out waited six hours with their rows unsorted.
        #
        # It is not extra volume either. A channel qualifies once per its own
        # interval whether the cap is there or not, so the same 44 channels
        # cost the same 44 requests every six hours; the cap only moved them
        # into a round where they no longer helped. The round itself is the
        # bound, at channels_per_tick, and the budget trims it after this.
        jobs += [(row["key"], row["ext_id"], rss.SHORTS) for row in rows
                 if _wants_shorts_sweep(row, now)
                 and not _wants_variant_retest(row, now, unsorted)]
        tiers = self._cfg.feed_tiers
        if self._cfg.poll_live_feeds:
            streamers = self._db.channels_that_stream()
            unasked = self._db.channels_not_asked_for_streams()
            wanted = [row for row in rows if row["key"] in streamers]
            wanted += [row for row in rows if row["key"] in unasked
                       and _worth_a_one_off_probe(row, tiers)][:LIVE_PROBES_PER_TICK]
            jobs += [(row["key"], row["ext_id"], rss.LIVE) for row in wanted
                     if (row["feed_variant"] or "") != rss.CHANNEL]
        # The members tab, for the channels somebody asked for by name. There
        # is deliberately no discovery: most channels sell nothing, and
        # looking for the ones that do would spend a request per channel in
        # the library to be told 404. The button on the channel page is the
        # whole question, so this list is short by construction.
        asked = self._db.channels_wanting_members()
        jobs += [(row["key"], row["ext_id"], rss.MEMBERS) for row in rows
                 if row["key"] in asked and (row["feed_variant"] or "") != rss.CHANNEL]
        return jobs

    def _fetch_one(self, fetcher: Fetcher, ext_id: str, kind: str) -> tuple[object, int, str | None]:
        """Fetch one feed, returning the result, how many requests it cost and
        a variant to remember.

        A 404 on a tab feed is ambiguous. It means the channel has no such tab,
        and it also means the endpoint is refusing us, which it does with a 404
        rather than with a busy signal, in bursts, and for channels that are
        perfectly fine. Asking the mixed feed there and then does not tell the
        two apart: measured on this endpoint, a burst refuses the per tab
        playlist feeds while the mixed channel feed keeps answering, which is
        how a hundred healthy channels ended up on the mixed feed for good,
        and Shorts with them.

        So nothing is decided here. A 404 on the long form tab returns no
        result and says what happened, and the caller counts it against the
        channel; only a channel that answers 404 in several rounds in a row
        falls back. Nothing is fetched in its place in the meantime, which
        costs that channel one round and costs a burst nothing at all.

        The streams and Shorts tabs are the cases with nothing to fall back
        to, since a channel that has never streamed or never posted a Short
        genuinely has no such tab. A 404 there returns no result as well, and
        the caller decides what it meant.
        """
        try:
            return rss.fetch(fetcher, ext_id, kind), 1, None
        except HttpError as exc:
            if exc.status != 404 or kind == rss.CHANNEL:
                raise
            if kind == rss.VIDEOS:
                return None, 1, MISSING_LONG_FORM
            return None, 1, None

    def _phase_rss(self, fetcher: Fetcher, budget: Budget) -> tuple[int, int, int]:
        if self._resting():
            return 0, 0, 0
        rows = self._db.channels_due(self._cfg.feed_tiers,
                                     limit=self._cfg.channels_per_tick,
                                     force=self._force_all,
                                     sweep_fresh=self._sweep_fresh())
        if not rows:
            return 0, 0, 0
        # Channels on the mixed feed that still hold a row of unknown kind.
        # None of those may be offered its long form tab yet, see
        # _wants_variant_retest.
        unsorted = self._db.channels_with_unsorted_rows()
        jobs = self._feed_jobs(rows, unsorted)
        now = int(time.time())
        # Channels being offered the long form tab again after having fallen
        # back to the mixed one. A stamp goes on whatever the answer is, so a
        # channel that really has no such tab is not asked every round.
        retests = {row["key"] for row in rows
                   if _wants_variant_retest(row, now, unsorted)}
        # Channels carrying a 404 from an earlier round. An answer clears it.
        struck = {row["key"] for row in rows if _column(row, "long_form_404s", 0)}

        allowance = budget.allowance(FEEDS, len(jobs), background=True)
        if allowance.empty:
            self._budget_notice(FEEDS, allowance)
            return 0, 0, 0
        jobs = jobs[:allowance.granted]
        # Shuffled so the same order is not sent every time. NewPipe does the
        # same thing and says why: a fixed order over a large subscription list
        # is itself identifying.
        random.shuffle(jobs)

        touched = failures = done = 0
        spent = 0
        wire_before = fetcher.sent if fetcher is not None else 0
        refused: list[str] = []
        polled: set[str] = set()
        # Channels whose streams tab answered 404. Whether that means they have
        # no such tab is decided after the round, since the endpoint refuses
        # with a 404 as well.
        no_streams: set[str] = set()
        # Channels whose long form tab answered 404. What that meant is decided
        # after the round rather than per channel, see below.
        missing: list[str] = []
        # And the same for the members tab, decided the same way afterwards.
        no_members: set[str] = set()
        total = len(jobs)
        with ThreadPoolExecutor(max_workers=self._cfg.max_concurrency) as pool:
            futures = {pool.submit(self._fetch_one, fetcher, ext_id, kind): (key, kind)
                       for key, ext_id, kind in jobs}
            for future in as_completed(futures):
                if self._cancel.is_set():
                    # Drops what has not started. Anything already in flight
                    # finishes on its own timeout, which is why the request
                    # timeout is kept short.
                    pool.shutdown(wait=False, cancel_futures=True)
                    break
                key, kind = futures[future]
                try:
                    result, cost, note = future.result()
                except (FetchCancelled, ProcessCancelled):
                    break
                except Exception as exc:
                    failures += 1
                    spent += 1
                    message = f"{type(exc).__name__}: {exc}"
                    self._db.mark_polled(key, message)
                    # Not one report per channel. The endpoint answers a burst
                    # with a refusal per channel, and a few hundred of those
                    # say one thing, not a few hundred things.
                    refused.append(key)
                else:
                    spent += cost
                    pending: list[str] = []
                    if note == MISSING_LONG_FORM:
                        # Ambiguous on its own, and nothing is decided here.
                        # Counted as a refusal, since a 404 is what this
                        # endpoint says when it is pushing back and a round
                        # full of them is what the rest is there to answer.
                        # Except for a channel already on the mixed feed being
                        # offered the tab again: it has answered that way in
                        # several rounds already, so a Shorts only channel
                        # saying so once more a week is an answer, not the
                        # endpoint refusing. What it meant for the channel is
                        # weighed after the round, where the round can be seen.
                        if key not in retests:
                            refused.append(key)
                        missing.append(key)
                        # Stamped, though nothing was stored: the channel is
                        # one round late, and that is the price of not letting
                        # a refusal rewrite where it is read from. It is not
                        # one of the channels that answered, since a 404 is
                        # exactly what the endpoint refusing us looks like and
                        # the streams verdict below leans on that set.
                        self._db.mark_polled(key, None)
                        done += 1
                        self.progress.emit("feeds", done, total)
                        continue
                    if kind == rss.SHORTS:
                        # Whatever the tab said, the question has been asked.
                        # A channel with no Shorts tab answers 404, which is
                        # an answer like any other.
                        self._db.stamp_shorts_sweep(key)
                        if result is not None:
                            # Stored as Shorts, which is what keeps them out
                            # of the feed. A row already here from the mixed
                            # feed carries no kind at all, and this is what
                            # fills that in.
                            touched += self._db.upsert_videos(result.videos)
                        done += 1
                        self.progress.emit("feeds", done, total)
                        continue
                    if kind == rss.VIDEOS:
                        if key in retests:
                            # The long form tab answers again, so the fallback
                            # goes and this channel is back to a feed that
                            # carries no Shorts.
                            self._db.set_feed_variant(key, None)
                            self._db.stamp_variant_checked(key)
                        elif key in struck:
                            self._db.clear_long_form_strikes(key)
                    if kind == rss.MEMBERS:
                        if result is None:
                            no_members.add(key)
                            done += 1
                            self.progress.emit("feeds", done, total)
                            continue
                        self._db.set_channel_members(key, True)
                        # Nothing is asked about these rows the way a stream
                        # tab entry is. Every one of them is behind the
                        # membership, the row says so on arrival, and a video
                        # nobody can open is not owed a question about whether
                        # it has started.
                    if kind == rss.LIVE:
                        if result is None:
                            no_streams.add(key)
                            done += 1
                            self.progress.emit("feeds", done, total)
                            continue
                        self._db.set_channel_streams(key, True)
                        # An announcement is published with nothing watching
                        # it, and in a streams tab that is the one thing an
                        # ordinary entry never looks like: every real stream
                        # in there has been watched by somebody. Measured on
                        # a live feed, the announced one was the only entry of
                        # fifteen with no views. The ones that look like that
                        # and are new here are asked about once, since the
                        # feed itself never says which is which and a card
                        # that cannot be played must not look like one that
                        # can.
                        fresh = self._db.unknown_video_keys([v.key for v in result.videos])
                        pending = [v.key for v in result.videos
                                   if v.key in fresh and not v.views]
                    touched += self._db.upsert_videos(result.videos)
                    if kind == rss.LIVE and pending:
                        self._db.mark_streams_pending(pending)
                    if result.channel_title:
                        # The name only. Following the channel again here
                        # raised its place in All on every poll, so a channel
                        # put in one group showed up in All after the first.
                        self._db.remember_channel(key, "youtube", key.split(":", 1)[1],
                                                  result.channel_title)
                    self._db.mark_polled(key, None)
                    polled.add(key)
                    if (kind not in (rss.LIVE, rss.MEMBERS) and not result.videos
                            and self._db.channel_has_videos(key)):
                        # Zero entries with no error is what a broken source
                        # looks like. But a channel that has never produced a
                        # video is simply empty, and there are plenty of those
                        # in a large subscription list, so only a channel that
                        # used to have videos and now has none is reported.
                        self.failure.emit(key, "returned no entries")
                done += 1
                self.progress.emit("feeds", done, total)

        # What a 404 on the long form tab meant. The channel has no such tab,
        # or the endpoint is refusing us, and it says both the same way, so it
        # cannot be read one channel at a time: it is a property of the round.
        #
        # In a round that looks like the endpoint pushing back, nothing is
        # counted against any channel at all. Strikes were being recorded
        # inside the loop, before the round could be weighed, so an episode of
        # refusals struck every channel it touched and two such rounds moved
        # them onto the mixed feed in their dozens, with Shorts coming in
        # behind them. Measured on a real library during one such episode:
        # thirty channels carrying a strike and forty six moved over, against
        # two the week before, while the whole round was thirty requests.
        pushed_back = backoff.pushing_back(total, len(refused))
        if not pushed_back:
            for key in missing:
                if self._db.note_long_form_missing(key) >= LONG_FORM_STRIKES:
                    self._db.set_feed_variant(key, rss.CHANNEL)
                if key in retests:
                    self._db.stamp_variant_checked(key)

        # A streams tab that 404s while the same channel's videos feed
        # answered is a channel that does not stream, and it is not asked
        # again. One that 404s in a round where that channel answered nothing
        # is the endpoint pushing back, so no verdict is stored and it is
        # asked again later.
        for key in no_streams & polled:
            self._db.set_channel_streams(key, False)
        # Same reasoning for the members tab: a 404 alongside an answer from
        # the same channel means it sells nothing, and a 404 in a round where
        # that channel answered nothing at all is the endpoint pushing back.
        for key in no_members & polled:
            self._db.set_channel_members(key, False)

        if fetcher is not None:
            # What went over the wire, retries included, rather than what was
            # asked for. The endpoint counts it that way.
            spent = max(spent, fetcher.sent - wire_before)
        budget.spend(FEEDS, spent, refused=len(refused))
        # After the spend, so this round's refusals count towards the decision
        # rather than only the rounds before it.
        self._weigh_refusals()
        if pushed_back and not self._db.resting_until(FEEDS):
            # Said only when the round looks like the endpoint pushing back.
            # One channel in thirty not answering is a Shorts only channel
            # without a long form tab, or one bad connection, and a banner
            # about the endpoint for that read as the application being
            # throttled every time it was not. What one channel said is kept
            # on the channel and shown by the doctor.
            self.failure.emit(
                "feeds",
                f"{len(refused)} of {total} feeds did not answer. The feed endpoint "
                f"replies to a burst with a refusal rather than saying it is busy, so "
                f"this usually clears on its own")
        return len(polled), touched, failures


class ChannelAdder(Worker):
    """Resolves a channel reference off the interface thread.

    Resolving costs about half a second, short enough not to need a progress
    bar and long enough to be felt as a freeze on the interface thread.
    """

    added = Signal(str, str, str, str)   # key, platform, ext_id, title
    failed = Signal(str)

    def __init__(self, ref, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._ref = ref
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        from .sources.resolve import ResolveError, resolve

        try:
            result = resolve(self._ref, throttle=self._throttle, cancel=self._cancel)
        except ProcessCancelled:
            return
        except ResolveError as exc:
            self.failed.emit(str(exc))
            return
        self.added.emit(result.key, result.platform, result.ext_id, result.title or "")


class SubsImporter(Worker):
    """Imports the subscription list, names and avatars included."""

    imported = Signal(int, int)          # total found, newly added
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            channels = subs.fetch(self._cfg, self._throttle, cancel=self._cancel)
        except ProcessCancelled:
            return
        except subs.ImportError_ as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(str(exc))
            return
        added = 0
        for channel in channels:
            if self._db.add_channel(channel.key, "youtube", channel.ext_id,
                                    channel.title, channel.avatar_url):
                added += 1
        self.imported.emit(len(channels), added)


class HistoryImporter(Worker):
    """Reads the history YouTube keeps, which is the whole of it.

    mpv already tells YouTube when it plays something, so YouTube's copy is
    the complete one. It is kept as its own list, and the stored videos in it
    are marked watched as well, since that is what the feed's hide watched
    toggle reads.
    """

    imported = Signal(int, int)          # entries read, newly marked as watched
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, limit: int = 200,
                 start: int = 1, append: bool = False,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._limit = limit
        self._start = start
        self._append = append
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            found = history_source.fetch(self._cfg, self._limit, self._throttle,
                                         cancel=self._cancel, start=self._start)
        except ProcessCancelled:
            return
        except history_source.HistoryError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(str(exc))
            return
        rows = [flatlist.as_row(item) for item in found]
        kind = self._db.HISTORY
        added = (self._db.append_cached(kind, rows) if self._append
                 else self._db.replace_cached(kind, rows))
        marked, _ = self._db.mark_watched_many(history_source.keys_of(found), "youtube")
        self.imported.emit(added, marked)


class RecommendationsFetcher(Worker):
    """What YouTube suggests, fetched on demand.

    Kept out of the feed and out of the videos table, so a suggestion never
    looks like something followed.
    """

    ready = Signal(int)
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, limit: int = 48,
                 start: int = 1, append: bool = False,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._limit = limit
        self._start = start
        self._append = append
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            found = recommended_source.fetch(self._cfg, self._limit, self._throttle,
                                             cancel=self._cancel, start=self._start)
        except ProcessCancelled:
            return
        except recommended_source.RecommendedError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(str(exc))
            return
        rows = [flatlist.as_row(item) for item in found]
        count = (self._db.append_recommended(rows) if self._append
                 else self._db.replace_recommended(rows))
        self.ready.emit(count)


class PlaylistsFetcher(Worker):
    """The list of your playlists, without their contents.

    Two calls rather than one, because the list is cheap and the contents are
    not, and most playlists are never opened.
    """

    ready = Signal(int)
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            found = playlist_source.fetch_list(self._cfg, throttle=self._throttle,
                                               cancel=self._cancel)
        except ProcessCancelled:
            return
        except playlist_source.PlaylistError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(str(exc))
            return
        count = self._db.replace_playlists(
            [{"ext_id": item.ext_id, "title": item.title} for item in found])
        self.ready.emit(count)


class PlaylistItemsFetcher(Worker):
    """One playlist's videos, read when it is first opened."""

    ready = Signal(str, int)
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, playlist_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._playlist_id = playlist_id
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            items, skipped = playlist_source.fetch_items(self._cfg, self._playlist_id,
                                                         throttle=self._throttle,
                                                         cancel=self._cancel)
        except ProcessCancelled:
            return
        except playlist_source.PlaylistError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(self._playlist_id, str(exc))
            return
        count = self._db.replace_playlist_items(
            self._playlist_id, [flatlist.as_row(item) for item in items], skipped)
        self.ready.emit(self._playlist_id, count)


class SearchFetcher(Worker):
    """Searching YouTube itself, one page at a time.

    Weave's own search is a query over the stored database and costs nothing.
    This one costs a request, so it runs when asked for rather than while
    typing.
    """

    results = Signal(str, int, "QVariantList")     # query, page start, results
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, query: str, start: int = 1,
                 count: int = 24, parent: QObject | None = None,
                 filters: search_source.Filters | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._query = query
        self._start = start
        self._count = count
        self._filters = filters
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            found = search_source.fetch(self._cfg, self._query, self._start, self._count,
                                        self._throttle, cancel=self._cancel,
                                        filters=self._filters)
        except ProcessCancelled:
            return
        except search_source.SearchError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(str(exc))
            return
        self.results.emit(self._query, self._start,
                          [flatlist.as_row(item) | {"views": item.views} for item in found])


class Checkup(Worker):
    """The doctor's checks, off the interface thread.

    Two of them make a request, and all of them touch the disk, so this does
    not belong on the thread that draws.
    """

    ready = Signal("QVariantList")

    def __init__(self, db: Database, cfg: Config, network: bool = True,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._network = network

    def work(self) -> None:
        from . import doctor

        report = doctor.run(self._cfg, self._db, network=self._network)
        self.ready.emit([{"name": check.name, "state": check.state,
                          "detail": check.detail, "fix": check.fix}
                         for check in report.checks])


class UpdateCheck(Worker):
    """Whether a newer release than this one has been published.

    One request, at most once a day, and the answer is remembered so a
    restart does not ask again. The stamp is written only when the answer
    arrives, so being offline at launch means asking again next time rather
    than going quiet for a day.
    """

    # tag, address of the release page
    found = Signal(str, str)

    def __init__(self, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._throttle = self._throttle_for(cfg, 1)

    def work(self) -> None:
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        try:
            tag, address = release_source.fetch(fetcher)
        except Exception:
            # Nothing is said and nothing is remembered. A version check is
            # the least important thing here and not worth a line in the
            # problems list when the network is unhappy, and the day only
            # begins counting once an answer has actually arrived.
            return
        finally:
            fetcher.close()
        self.found.emit(tag, address)


class ImageCacheJob(Worker):
    """The picture cache measured, tidied or emptied, off the interface thread.

    All three walk the whole cache directory, which on a full one is tens of
    thousands of files, so none of them belongs on the thread that draws. The
    rules stay in imagecache, where the launch and the cache subcommand read
    them too, so the three cannot come to mean different things.
    """

    MEASURE = "measure"
    PRUNE = "prune"
    CLEAR = "clear"

    # what was asked for, bytes held afterwards, pictures dropped
    done = Signal(str, int, int)

    def __init__(self, directory: Path, what: str = MEASURE, ttl_seconds: int = 0,
                 max_bytes: int = 0, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._directory = directory
        self._what = what
        self._ttl = ttl_seconds
        self._max_bytes = max_bytes

    def work(self) -> None:
        dropped = 0
        if self._what == self.CLEAR:
            # Everything is past its window when the window is nothing, so
            # emptying is the same call rather than a second way to delete.
            dropped, _freed = imagecache.prune(self._directory, 0)
        elif self._what == self.PRUNE:
            aged, _freed = imagecache.prune(self._directory, self._ttl)
            spilled, _over = imagecache.enforce_ceiling(self._directory, self._max_bytes)
            dropped = aged + spilled
        self.done.emit(self._what, imagecache.size_bytes(self._directory), dropped)


class ChannelDetailsFetcher(Worker):
    """Fills in a channel's banner and subscriber count the first time its page
    is opened."""

    fetched = Signal(str)
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, channel_key: str, ext_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = channel_key
        self._ext_id = ext_id
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            details = channel_source.fetch(self._ext_id, self._throttle, self._cancel)
        except ProcessCancelled:
            return
        except channel_source.DetailsError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(self._key, str(exc))
            return
        self._db.set_channel_details(self._key, details.title, details.avatar_url,
                                     details.banner_url, details.follower_count)
        self.fetched.emit(self._key)


class ChannelFeedFetcher(Worker):
    """One channel's own feed, asked for because its page was opened.

    The feed poller asks after the channels somebody follows, in an order and
    at a pace of its own. A channel page opened off a card is often neither
    followed nor due, and until this it showed whatever happened to be stored,
    which for a stranger is nothing at all.

    One request, against the same ceiling as the poller's, and the same
    fallback: a channel with no long form tab answers on the mixed feed.
    """

    fetched = Signal(str, int)            # channel key, rows touched
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, channel_key: str, ext_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = channel_key
        self._ext_id = ext_id
        self._throttle = self._throttle_for(cfg, 1)

    def work(self) -> None:
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        if budget.allowance(FEEDS, 1).empty:
            fetcher.close()
            self.failed.emit(self._key, "asked as much as it should for now")
            return
        variant = self._db.channel(self._key)
        variant = (variant or {}).get("feed_variant") or rss.VIDEOS
        try:
            budget.spend(FEEDS)
            try:
                result = rss.fetch(fetcher, self._ext_id, variant)
            except HttpError as exc:
                if exc.status != 404 or variant == rss.CHANNEL:
                    raise
                # Either there is no long form tab or the endpoint is refusing
                # us, and one call cannot tell those apart. The page is opened
                # either way, from the mixed feed, but nothing is remembered
                # from it: which feed answers for a channel is decided by the
                # poller, which sees the same channel round after round.
                budget.spend(FEEDS)
                result = rss.fetch(fetcher, self._ext_id, rss.CHANNEL)
        except (FetchCancelled, ProcessCancelled):
            fetcher.close()
            return
        except Exception as exc:
            budget.spend(FEEDS, count=0, refused=1)
            fetcher.close()
            self.failed.emit(self._key, f"{type(exc).__name__}: {exc}")
            return
        touched = self._db.upsert_videos(result.videos)
        if result.channel_title:
            # remember rather than add. Opening a stranger's page is not
            # following them, and add_channel would do exactly that.
            self._db.remember_channel(self._key, "youtube", self._ext_id, result.channel_title)
        self._db.mark_polled(self._key, None)
        touched += self._read_streams_once(fetcher, budget, variant)
        fetcher.close()
        self.fetched.emit(self._key, touched)

    def _read_streams_once(self, fetcher, budget, variant: str) -> int:
        """The streams tab, the first time this channel's page is opened.

        The page offers a streams half only for a channel with a stream stored,
        so a channel nobody has asked about would never grow one: the poller
        asks after the channels somebody follows, a few unasked ones a round,
        and a stranger opened from a search is in neither list.

        Once. The answer is remembered either way, so this is one request in
        the life of a channel rather than one per visit. A channel with no
        long form tab is skipped, the same way the poller skips it: what it
        has is a mixed feed, which the videos half already read.
        """
        if variant == rss.CHANNEL or not self._cfg.poll_live_feeds:
            return 0
        if (self._db.channel(self._key) or {}).get("streams") is not None:
            return 0
        if budget.allowance(FEEDS, 1).empty:
            return 0
        try:
            budget.spend(FEEDS)
            streams = rss.fetch(fetcher, self._ext_id, rss.LIVE)
        except HttpError as exc:
            if exc.status == 404:
                self._db.set_channel_streams(self._key, False)
            return 0
        except (FetchCancelled, ProcessCancelled):
            return 0
        except Exception:
            budget.spend(FEEDS, count=0, refused=1)
            return 0
        self._db.set_channel_streams(self._key, bool(streams.videos))
        return self._db.upsert_videos(streams.videos)


class ChannelMembersFetcher(Worker):
    """One channel's members tab, asked for because somebody pressed for it.

    What is behind a channel's membership is in no other feed at all, so a
    button that only set a flag would show nothing until the poller next came
    round to that channel, which can be hours. A press asks now.

    It answers three different things at once, which is why it is one worker
    and not a flag plus a wait. Whether the channel sells a membership at all,
    which is whether the tab answers. What is in it, which is stored marked.
    And whether the membership is one you hold, since what is behind it can be
    opened if it is and the press should only be refused where it cannot go
    anywhere. That last one is a single look at the newest of them.
    """

    fetched = Signal(str, int)            # channel key, rows stored
    failed = Signal(str, str)
    absent = Signal(str)                  # the channel sells no membership

    def __init__(self, db: Database, cfg: Config, channel_key: str, ext_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = channel_key
        self._ext_id = ext_id
        self._throttle = self._throttle_for(cfg, 1)

    def work(self) -> None:
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        if budget.allowance(FEEDS, 1).empty:
            fetcher.close()
            self.failed.emit(self._key, "asked as much as it should for now")
            return
        try:
            budget.spend(FEEDS)
            try:
                result = rss.fetch(fetcher, self._ext_id, rss.MEMBERS)
            except HttpError as exc:
                if exc.status != 404:
                    raise
                # A 404 here is the same ambiguity as everywhere else on this
                # endpoint: no such tab, or a burst being refused. A person is
                # waiting, so it is reported as no such tab and remembered
                # only as the button being switched off again. The poller
                # decides nothing from one call either.
                fetcher.close()
                self._db.set_members_wanted(self._key, False)
                self._db.set_channel_members(self._key, False)
                self.absent.emit(self._key)
                return
        except (FetchCancelled, ProcessCancelled):
            fetcher.close()
            return
        except Exception as exc:
            budget.spend(FEEDS, count=0, refused=1)
            fetcher.close()
            self.failed.emit(self._key, f"{type(exc).__name__}: {exc}")
            return
        fetcher.close()
        self._db.set_channel_members(self._key, True)
        stored = self._db.upsert_videos(result.videos)
        self._read_membership(result, budget)
        self.fetched.emit(self._key, stored)

    def _read_membership(self, result, budget: Budget) -> None:
        """Whether this is a membership you hold.

        One look at the newest of them. yt-dlp names the availability either
        way, so that says nothing on its own; what separates a member from
        everybody else is whether there are formats to play. Asked once when
        the button is pressed rather than per video or per round, because it
        is a thing that changes when somebody joins or leaves and not
        otherwise, and pressing the button again asks it again.
        """
        newest = next((row for row in result.videos), None)
        if newest is None or budget.allowance(PLAYER, 1).empty:
            return
        budget.spend(PLAYER)
        try:
            state = livecheck.check(self._cfg, newest.ext_id, self._throttle, self._cancel)
        except ProcessCancelled:
            return
        except livecheck.LiveCheckError:
            budget.spend(PLAYER, count=0, refused=1)
            return
        # It said subscriber_only and had nothing to play, which is what a
        # membership somebody does not hold looks like. Anything else, and the
        # press is allowed through.
        self._db.set_member_of(self._key, not state.members_only or state.playable)


class ChannelPlaylistsFetcher(Worker):
    """What one channel's playlists tab lists.

    One call for the whole tab, and only names: the listing carries no video
    count and a real one is a call per playlist, so a count arrives later and
    free, from opening one.
    """

    fetched = Signal(str, int)            # channel key, how many
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, channel_key: str, ext_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = channel_key
        self._ext_id = ext_id
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        _spend(self._db, self._cfg, BROWSE)
        try:
            found = playlist_source.fetch_channel_lists(
                self._cfg, self._ext_id, throttle=self._throttle, cancel=self._cancel)
        except ProcessCancelled:
            return
        except playlist_source.PlaylistError as exc:
            _spend(self._db, self._cfg, BROWSE, count=0, refused=1)
            self.failed.emit(self._key, str(exc))
            return
        self._db.replace_channel_playlists(self._key, found)
        self.fetched.emit(self._key, len(found))


class OwnerFetcher(Worker):
    """Who made the videos in a listing that nothing here knows the owner of.

    The history is what this is for. A row there carries an id, a title, a
    duration and a picture and says nothing whatsoever about the channel, so
    a card from a channel nobody follows had no name, no face and nothing to
    press. Most of them answer from the videos table; these are the rest.

    One small call each, 868 bytes measured, and once in the life of a video,
    because a video does not change hands. A few at a time so a page of
    history costs a trickle rather than a burst.
    """

    fetched = Signal(int)                 # how many were named
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, kind: str, limit: int = 12,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._kind = kind
        self._limit = limit
        self._throttle = self._throttle_for(cfg, 1)

    def work(self) -> None:
        wanted = self._db.videos_without_an_owner(self._kind, self._limit)
        if not wanted:
            return
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        allowance = budget.allowance(OEMBED, len(wanted), background=True)
        if allowance.empty:
            return
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        named = 0
        try:
            for ext_id in wanted[:allowance.granted]:
                if self._cancel.is_set():
                    break
                try:
                    budget.spend(OEMBED)
                    owner = oembed.fetch(fetcher, ext_id)
                except (FetchCancelled, ProcessCancelled):
                    break
                except Exception:
                    # A private or removed video answers with an error rather
                    # than a name. That is one card keeping the blank it had,
                    # not a failure worth reporting.
                    budget.spend(OEMBED, count=0, refused=1)
                    continue
                if owner is None:
                    continue
                self._db.remember_owner(ext_id, owner.channel_name, owner.handle,
                                        owner.channel_ext_id)
                named += 1
        finally:
            fetcher.close()
        if named:
            self.fetched.emit(named)


class LengthFiller(Worker):
    """The lengths RSS could not carry, filled in a channel at a time.

    RSS carries no duration, and the only thing that fills one in is the
    subscriptions sweep, which reaches the newest thousand videos across every
    subscription. Everything older arrived through a channel feed's fifteen
    entry window or through somebody opening a channel page, and was already
    past the sweep's reach when it was stored. Nothing asked a second time, so
    the durations simply stopped partway down a feed, which is exactly how it
    was reported.

    One call answers a whole channel, so this is ordered by how many rows a
    channel is owed rather than by anything about the channel. Two calls at
    most: the long form tab, and the streams tab for a channel known to
    stream, because a stream that came in through RSS carries no live state
    either and sits in the videos half of a group being a stream.

    Stamped whatever comes back. A channel whose remaining rows are private,
    deleted, or members only can never be answered, and asking again every
    poll would spend a request a minute for ever on nothing.
    """

    filled = Signal(int, int)             # rows filled, channels looked at
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, channels: int = 1,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._channels = max(1, channels)
        self._throttle = self._throttle_for(cfg, 1)

    def work(self) -> None:
        wanted = self._db.channels_missing_lengths(
            self._channels, older_than_s=self._cfg.length_recheck_s)
        if not wanted:
            return
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        filled = looked = 0
        for row in wanted:
            if self._cancel.is_set():
                break
            # Two at most, and both are wanted together or neither: a channel
            # stamped after only half its tabs were read would keep the other
            # half's gap until the recheck came round.
            #
            # channels.streams has three states and NULL is a question, not a
            # no, so the streams tab is read for anything but a definite no.
            # Measured on a copy of a real library: skipping the NULL ones left
            # exactly half of each of those channels' rows owed, because the
            # half that was left were the streams. The answer is kept while we
            # are here, so this also settles that question for free.
            #
            # A no is read too when the videos tab leaves rows owed. It comes
            # from one 404 on the streams feed, and the feeds answer pushback
            # with 404. Measured on a real library: 38 channels marked as not
            # streaming owed 172 rows between them, and the streams tab of one
            # held all fifteen it owed, with their lengths.
            allowance = budget.allowance(BROWSE, 2, background=True)
            if allowance.granted < 2:
                break
            owed = self._db.videos_without_a_length(row["key"])
            if not owed:
                self._db.mark_lengths_read(row["key"])
                continue
            found: list[tuple[str, int | None, str | None]] = []
            answered: set[str] = set()
            trouble = ""
            for kind in (rss.VIDEOS, rss.LIVE):
                if kind == rss.LIVE and row["streams"] == 0 and owed <= answered:
                    continue
                try:
                    budget.spend(BROWSE)
                    answer = lengths.fetch(row["ext_id"], kind, throttle=self._throttle,
                                           cancel=self._cancel)
                except (FetchCancelled, ProcessCancelled):
                    return
                except lengths.NoSuchTab:
                    # An answer rather than a refusal: there is no such tab, so
                    # there is nothing there to owe a length and the channel is
                    # settled. Not counted as refused, because the far side
                    # answered perfectly well.
                    if kind == rss.LIVE and row["streams"] is None:
                        self._db.set_channel_streams(row["key"], False)
                    continue
                except Exception as exc:
                    budget.spend(BROWSE, count=0, refused=1)
                    trouble = f"{type(exc).__name__}: {exc}"
                    break
                # A stream found here takes back a no, so the poll reads the
                # channel's streams feed again from now on.
                if kind == rss.LIVE and (row["streams"] is None or answer):
                    self._db.set_channel_streams(row["key"], bool(answer))
                found.extend((f"yt:{item.ext_id}", item.duration_s, item.live_status)
                             for item in answer if item.ext_id in owed)
                answered.update(item.ext_id for item in answer if item.ext_id in owed)
            if trouble:
                # Left unstamped, so it is tried again rather than written off
                # on one bad answer.
                self.failed.emit(f"could not read a channel's tabs, {trouble}")
                break
            filled += self._db.fill_lengths(found)
            self._db.mark_lengths_read(row["key"])
            looked += 1
        if filled or looked:
            self.filled.emit(filled, looked)


class TwitchLogin(Worker):
    """The device code login, and the follow list that comes with it.

    Twitch hands back an address that already contains the code, so the browser
    can be opened straight at a page with nothing to type.
    """

    codeReady = Signal(str, str)          # user code, address to open
    finished_login = Signal(int)          # channels imported
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg

    def work(self) -> None:
        client_id = self._cfg.twitch_client_id
        if not client_id:
            self.failed.emit("no Twitch client id is configured")
            return
        try:
            login = twitch.start_login(client_id)
        except twitch.TwitchError as exc:
            self.failed.emit(str(exc))
            return

        self.codeReady.emit(login.user_code, login.verification_uri)
        deadline = time.monotonic() + login.expires_in
        while not self._cancel.is_set() and time.monotonic() < deadline:
            if self._cancel.wait(login.interval):
                return
            try:
                got = twitch.poll_login(client_id, login.device_code)
            except twitch.AuthPending:
                continue
            except twitch.TwitchError as exc:
                self.failed.emit(str(exc))
                return
            try:
                tokens.save(got)
            except OSError as exc:
                # The login worked and the file did not. Said as what it is,
                # since a login that has to be done again next launch looks
                # like Twitch refusing rather than a disk refusing.
                self.failed.emit(f"the login could not be stored, {exc}")
                return
            self.finished_login.emit(self._import_follows(client_id, got))
            return
        if not self._cancel.is_set():
            self.failed.emit("the login was not approved in time")

    def _import_follows(self, client_id: str, got: twitch.Tokens) -> int:
        """Track every followed channel, so they appear in the feed and can go
        into groups like any other."""
        try:
            client = twitch.Client(client_id, got, on_tokens=tokens.save)
            follows = client.follows(client.account_id())
        except twitch.TwitchError:
            return 0
        added = 0
        for login, display in follows:
            if self._db.add_channel(f"twitch:{login}", "twitch", login, display):
                added += 1
        return added


def write_announcement(db: Database, key: str, state: livecheck.LiveState) -> None:
    """Write down what was learned about a stream that had been announced."""
    if state.members_only and not state.playable:
        # A start time that cannot be read, on a stream that cannot be
        # opened. Marking it is what takes it out of the list the live check
        # walks, so it is asked once and never again.
        db.set_members_only(key)
    elif not state.upcoming:
        # It began, or it was called off. Either way it is not an
        # announcement any more, so it stops being asked about. Asked
        # before the time, which a premiere that has run still answers
        # with: read first, it left the video announced for good.
        if state.ordinary:
            db.set_ordinary(key)
        else:
            db.set_live_state(key, state.viewers, state.still_live)
    elif state.starts_at is not None:
        db.set_scheduled_at(key, state.starts_at)


class AnnouncementCheck(Worker):
    """Where a few announced streams stand, for the ones somebody waits for.

    The live check asks about an announcement until its time is known and then
    not again until that time has passed, which is enough for a card and not
    for an alarm: a stream put back an hour would ring an hour early. So the
    ones with a reminder, and the one mpv is waiting for, are asked about again
    as their time comes near. When that is, is decided in `reminders`.
    """

    # The stream, and whether it was answered at all.
    answered = Signal(str, bool)
    # It was taken down or made private, in the site's own words.
    calledOff = Signal(str)

    def __init__(self, db: Database, cfg: Config, streams: list[tuple[str, str]],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._streams = streams
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        for key, ext_id in self._streams:
            if self._cancel.is_set():
                return
            _spend(self._db, self._cfg, PLAYER)
            try:
                state = livecheck.check(self._cfg, ext_id, self._throttle, self._cancel)
            except ProcessCancelled:
                return
            except livecheck.CalledOff:
                self.calledOff.emit(key)
                continue
            except livecheck.LiveCheckError:
                _spend(self._db, self._cfg, PLAYER, count=0, refused=1)
                self.answered.emit(key, False)
                continue
            write_announcement(self._db, key, state)
            self.answered.emit(key, True)


class StreamCheck(Worker):
    """Whether one stream is still on air, asked the moment it is pressed.

    A card says live because something said so when it was last asked, and a
    broadcast that ended hours ago goes on saying it until the next round
    reaches that video. Handing mpv the address of a stream that has finished
    does not open a window with a message in it, it gives mpv nothing to play,
    so the press looks like the application ignoring it.

    One call, about two and a half seconds, and only for YouTube. Twitch says
    who is live through its own interface every ninety seconds, which is never
    stale enough to be worth a second question.
    """

    answered = Signal(str, bool, bool)    # key, still live, not started yet
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, key: str, ext_id: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = key
        self._ext_id = ext_id
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        # Spent rather than weighed. A press is one deliberate act that cannot
        # burst, and the background share of the ceiling exists so that there
        # is always room for one.
        _spend(self._db, self._cfg, PLAYER)
        try:
            state = livecheck.check(self._cfg, self._ext_id, self._throttle, self._cancel)
        except ProcessCancelled:
            return
        except livecheck.LiveCheckError as exc:
            _spend(self._db, self._cfg, PLAYER, count=0, refused=1)
            self.failed.emit(self._key, str(exc))
            return
        if self._cancel.is_set():
            return
        if not state.upcoming:
            # What it is now, so the card stops saying live whatever else
            # happens next. A stream that has ended is an ordinary video and
            # stays in the feed. One pressed while its card said it had not
            # begun says it is on the air from here on, and a premiere that
            # has run is an ordinary video again.
            if state.ordinary:
                self._db.set_ordinary(self._key)
            else:
                self._db.set_live_state(self._key, state.viewers, state.still_live)
        self.answered.emit(self._key, state.still_live, state.upcoming)


class MembersCheck(Worker):
    """Whether a video marked for members is still for members, asked the
    moment it is pressed.

    A mark is what a listing said when it was read, and a video made for
    members first is opened to everybody later without its mark having to
    follow. So a press on one is not refused on the mark alone. One call says
    which of three it is now: still behind a membership that is not held, in
    which case the press is refused as before; behind one that is held after
    all, which is written down for the channel so the next press plays without
    asking; or open to everybody, which takes the mark off wherever it is
    stored. Never asked for a video whose membership is known to be held,
    since that one plays with nothing to find out.
    """

    STILL_LOCKED = "locked"
    MEMBER = "member"
    OPEN = "open"

    answered = Signal(str, str)          # key, one of the three above
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, key: str, ext_id: str,
                 channel_key: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = key
        self._ext_id = ext_id
        self._channel_key = channel_key
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        # Spent rather than weighed, like the stream check: one deliberate press.
        _spend(self._db, self._cfg, PLAYER)
        try:
            state = livecheck.check(self._cfg, self._ext_id, self._throttle, self._cancel)
        except ProcessCancelled:
            return
        except livecheck.LiveCheckError as exc:
            _spend(self._db, self._cfg, PLAYER, count=0, refused=1)
            self.failed.emit(self._key, str(exc))
            return
        if self._cancel.is_set():
            return
        if state.members_only and state.playable:
            # Formats came back, which is what a member is given and nobody
            # else. Kept on the channel, so its videos stop asking.
            if self._channel_key.startswith("yt:"):
                if not self._db.channel(self._channel_key):
                    self._db.remember_channel(self._channel_key, "youtube",
                                              self._channel_key.split(":", 1)[1])
                self._db.set_member_of(self._channel_key, True)
            verdict = self.MEMBER
        elif state.members_only:
            verdict = self.STILL_LOCKED
        else:
            self._db.set_open_to_everybody(self._ext_id)
            verdict = self.OPEN
        self.answered.emit(self._key, verdict)


class LiveWatcher(Worker):
    """Who is live right now. Runs on its own timer, far more often than the
    feed, because a live bar that is fifteen minutes stale is wrong."""

    updated = Signal(int)
    needsLogin = Signal()
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._throttle = self._throttle_for(cfg, 2)

    def work(self) -> None:
        client_id = self._cfg.twitch_client_id
        stored = tokens.load()
        if not client_id or stored is None:
            self.needsLogin.emit()
            return
        try:
            client = twitch.Client(client_id, stored, on_tokens=tokens.save)
            # Two calls, the identity and the follow list. Twitch publishes a
            # generous points per minute limit and answers with a real 429, so
            # this is counted for the report rather than to hold anything back.
            _spend(self._db, self._cfg, TWITCH, 2)
            streams = client.followed_streams(client.account_id())

            # Channels added by hand are not necessarily followed, so they are
            # asked about separately and merged.
            tracked = {row["ext_id"].lower()
                       for row in self._db.channels(platform="twitch")}
            missing = sorted(tracked - {stream.login for stream in streams})
            if missing and not self._cancel.is_set():
                _spend(self._db, self._cfg, TWITCH)
                streams.extend(client.streams_for(missing))
        except twitch.NeedsLogin:
            self.needsLogin.emit()
            return
        except twitch.TwitchError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            return

        # A stream says nothing about what its broadcaster looks like, so the
        # icons are fetched once per channel and stored alongside it. A
        # picture that cannot be fetched is not a reason to lose the streams
        # that were, so this failing is said and then set aside.
        try:
            self._fetch_missing_avatars(client)
        except Exception as exc:
            self.failed.emit(f"channel pictures, {type(exc).__name__}: {exc}")

        known = {row["key"] for row in self._db.channels(platform="twitch")}
        rows = [{
            "channel_key": stream.key, "login": stream.login,
            "display_name": stream.display_name, "title": stream.title,
            "game": stream.game, "viewers": stream.viewers,
            "started_at": stream.started_at, "thumbnail_url": stream.thumbnail_url,
        } for stream in streams if stream.key in known]
        self._db.replace_live("twitch", rows)
        try:
            youtube = self._check_youtube()
        except Exception as exc:
            # One half failing must not cost the other. Before this, a mistake
            # in here stopped the whole check and the update was never
            # reported, so the Twitch results never reached the bar either.
            self.failed.emit(f"{type(exc).__name__}: {exc}")
            youtube = 0
        self.updated.emit(len(rows) + youtube)

    def _settle_streams(self, budget: Budget) -> None:
        """Ask what a freshly published stream actually is.

        The feeds carry no live state at all and the subscriptions sweep only
        reaches the newest entries across a whole list, so an announcement
        arrived looking exactly like an ordinary video for as long as it took
        the sweep to notice it. It is one question per stream and the answer
        is kept, so this only ever runs on what has just appeared.
        """
        rows = self._db.streams_to_settle(NEW_STREAMS_PER_CHECK)
        rows = rows[:budget.allowance(PLAYER, len(rows), background=True).granted]
        for row in rows:
            if self._cancel.is_set():
                return
            budget.spend(PLAYER)
            try:
                state = livecheck.check(self._cfg, row["ext_id"], self._throttle, self._cancel)
            except ProcessCancelled:
                return
            except livecheck.LiveCheckError:
                budget.spend(PLAYER, count=0, refused=1)
                # Left pending. A refusal is not an answer, and asking again
                # in a minute and a half costs one request.
                continue
            if state.members_only and not state.playable:
                # Behind the channel's membership and there is nothing to play,
                # so there is no live state to settle: the answer is the same
                # sentence every time. Marked and settled, which is what stops
                # it being asked about, and the card and the press read the
                # mark from there. A membership that is held gives formats, and
                # then this is an ordinary stream that happens to be marked.
                self._db.set_members_only(row["key"])
                self._db.settle_stream(row["key"])
            elif state.upcoming:
                self._db.set_upcoming(row["key"], state.starts_at)
            else:
                self._db.set_live_state(row["key"], state.viewers, state.still_live)
                self._db.settle_stream(row["key"])

    def _check_upcoming(self, budget: Budget) -> None:
        """Learn when an announced stream is actually due, and whether one
        that was due has begun.

        The subscriptions sweep reports the time as NA for every one of them,
        so the card could say a stream was announced and never when. It is one
        request per video, so a few are asked each round. What comes back also
        says whether it is still announced, which is what keeps one that has
        since gone live, ended or been cancelled from being asked about for
        ever, and from saying "Starting soon" for ever.
        """
        rows = self._db.announcements_to_ask(UPCOMING_PER_CHECK)
        rows = rows[:budget.allowance(PLAYER, len(rows), background=True).granted]
        for row in rows:
            if self._cancel.is_set():
                return
            budget.spend(PLAYER)
            try:
                state = livecheck.check(self._cfg, row["ext_id"], self._throttle, self._cancel)
            except ProcessCancelled:
                return
            except livecheck.LiveCheckError:
                budget.spend(PLAYER, count=0, refused=1)
                continue
            write_announcement(self._db, row["key"], state)

    def _check_youtube(self) -> int:
        """Give the YouTube streams a viewer count so they order against the
        Twitch ones, and drop the ones that have finished."""
        found = 0
        rows = self._db.live_youtube()
        # One call per stream, every ninety seconds, is the busiest thing here
        # after the feeds, so it is held to a ceiling like they are. Trimmed
        # rather than skipped: the ones left out keep their old count for one
        # more cycle instead of the whole bar going stale.
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        rows = rows[:budget.allowance(PLAYER, len(rows), background=True).granted]
        for row in rows:
            if self._cancel.is_set():
                break
            budget.spend(PLAYER)
            try:
                state = livecheck.check(self._cfg, row["ext_id"], self._throttle, self._cancel)
            except ProcessCancelled:
                break
            except livecheck.LiveCheckError:
                budget.spend(PLAYER, count=0, refused=1)
                continue
            if state.members_only and not state.playable:
                # It cannot be watched and its count cannot be read, so it
                # leaves the bar rather than sitting in it with a number that
                # will never move again.
                self._db.set_members_only(row["key"])
                self._db.set_live_state(row["key"], None, False)
                continue
            self._db.set_live_state(row["key"], state.viewers, state.still_live)
            found += 1 if state.still_live else 0
        # After the streams that are on, since a viewer count going stale is
        # felt and a start time is not. The freshly published ones come first
        # of those two, because until one is settled its card looks like a
        # video that can be played and is not.
        self._settle_streams(budget)
        self._check_upcoming(budget)
        return found

    def _fetch_missing_avatars(self, client: twitch.Client) -> None:
        missing = self._db.channels_missing_avatar("twitch")
        if not missing or self._cancel.is_set():
            return
        for login, display, picture in client.users(missing):
            # A name and a picture, written without following the channel
            # again, which would put one kept for a group into All.
            self._db.remember_channel(f"twitch:{login}", "twitch", login, display,
                                      picture or None)


class DetailFetcher(Worker):
    """Everything the detail panel needs that is not already stored.

    The dislike count and the comments come from different places and take very
    different amounts of time, so each is reported as it lands rather than the
    panel waiting for both.
    """

    votes = Signal(str, int)              # video key, dislikes
    comments = Signal(str, "QVariantList", "QVariantMap")
    failed = Signal(str, str)

    def __init__(self, db: Database, cfg: Config, video_key: str, ext_id: str,
                 url: str, threads: int = 5, parent: QObject | None = None,
                 announced: bool = False) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._key = video_key
        self._ext_id = ext_id
        self._url = url
        self._threads = threads
        # A stream that has not begun yet.
        self._announced = announced
        self._throttle = self._throttle_for(cfg, 2)

    def work(self) -> None:
        fetcher = Fetcher(self._throttle, cancel=self._cancel)
        try:
            if not self._cancel.is_set():
                self._fetch_votes(fetcher)
            if not self._cancel.is_set():
                self._fetch_comments()
        finally:
            fetcher.close()

    def _fetch_votes(self, fetcher: Fetcher) -> None:
        _spend(self._db, self._cfg, DISLIKES)
        try:
            found = dislike_source.fetch(fetcher, self._ext_id)
        except Exception as exc:
            _spend(self._db, self._cfg, DISLIKES, count=0, refused=1)
            self.failed.emit("dislikes", f"{type(exc).__name__}: {exc}")
            return
        if found.dislikes is not None:
            self._db.set_dislikes(self._key, found.dislikes)
            self.votes.emit(self._key, found.dislikes)

    def _fetch_comments(self) -> None:
        _spend(self._db, self._cfg, PLAYER)
        try:
            threads, details = comment_source.fetch(self._cfg, self._url, self._threads,
                                                    self._throttle, self._cancel,
                                                    announced=self._announced)
        except ProcessCancelled:
            return
        except comment_source.CommentsError as exc:
            _spend(self._db, self._cfg, PLAYER, count=0, refused=1)
            self.failed.emit("comments", str(exc))
            return
        # The metadata file the same call writes carries the like count and
        # the publish date, which no cheap listing does. So they come along
        # rather than costing a second request.
        self.comments.emit(self._key, [self._as_map(thread) for thread in threads], {
            # An announcement answers with no views, which would still be said
            # once the stream is on.
            "views": None if self._announced else details.views, "likes": details.likes,
            "published_at": details.published_at, "duration_s": details.duration_s,
            "description": details.description, "title": details.title,
            "channel": details.channel, "channel_id": details.channel_id, "live": details.live,
        })

    @staticmethod
    def _as_map(comment) -> dict:
        return {
            "author": comment.author,
            # Through the cache like every other picture.
            "avatar": qml_source(comment.avatar_url),
            "text": comment.text,
            "likes": comment.likes,
            "when": comment.when,
            "pinned": comment.pinned,
            "byUploader": comment.by_uploader,
            "verified": comment.verified,
            "replies": [DetailFetcher._as_map(reply) for reply in comment.replies],
        }


class Suggester(Worker):
    """What YouTube or its music suggests for the words in a search box.

    One per pause in the typing, and the window only ever listens to the
    newest. Counted against a ceiling of its own and refused past it, since
    this is the one thing a person can make Weave ask for as fast as they can
    type. A failure is said to nobody: a suggestion that does not come is the
    box behaving like a box.
    """

    answered = Signal(str, str, "QVariantList")     # where, words, suggestions

    def __init__(self, db: Database, cfg: Config, where: str, words: str,
                 signed_in: bool, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._where = where
        self._words = words
        self._signed_in = signed_in
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        if budget.allowance(SUGGEST).empty:
            return
        budget.spend(SUGGEST)
        profile = cookie_profile(self._cfg)
        try:
            if self._where == "music":
                found = suggest_source.music(profile, self._words, self._signed_in)
            else:
                headers = (suggest_source.signed_in_headers(profile) if self._signed_in
                           else None)
                fetcher = Fetcher(self._throttle, timeout=4.0, attempts=1, cancel=self._cancel)
                try:
                    found = suggest_source.youtube(fetcher, self._words, headers)
                finally:
                    fetcher.close()
        except (suggest_source.SuggestError, FetchCancelled, HttpError, OSError):
            budget.spend(SUGGEST, count=0, refused=1)
            return
        self.answered.emit(self._where, self._words, found)


class CompanionFetcher(Worker):
    """What YouTube puts beside the video mpv is playing, for the companion
    page: the mix, the chips and All in one call, or one chip pressed.

    Asked as the account, which is what makes the side of a watch page what
    it is, and anonymously when no login can be read, which still answers.
    Counted against a ceiling of its own and refused past it, since a song
    changing is not somebody pressing anything.
    """

    beside = Signal(str, "QVariantList", "QVariantMap")   # video id, chips, cards per chip
    chipped = Signal(str, str, "QVariantList")            # video id, chip, cards
    refused = Signal(str)                                 # video id
    failed = Signal(str, str)                             # video id, why

    def __init__(self, db: Database, cfg: Config, video_id: str, chip: str = "",
                 token: str = "", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._video_id = video_id
        self._chip = chip
        self._token = token
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        from dataclasses import asdict

        from .sources import watchnext

        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        if budget.allowance(COMPANION).empty:
            self.refused.emit(self._video_id)
            return
        budget.spend(COMPANION)
        try:
            sent = watchnext.headers(cookie_profile(self._cfg))
        except (watchnext.WatchNextError, ImportError):
            sent = None
        fetcher = Fetcher(self._throttle, timeout=20.0, attempts=1, cancel=self._cancel)
        try:
            if self._token:
                cards = watchnext.chip(fetcher, self._token, sent)
                self.chipped.emit(self._video_id, self._chip, [asdict(card) for card in cards])
                return
            answer = watchnext.beside(fetcher, self._video_id, sent)
            self.beside.emit(self._video_id, [asdict(chip) for chip in answer.chips],
                             {label: [asdict(card) for card in cards]
                              for label, cards in answer.cards.items()})
        except FetchCancelled:
            return
        except (watchnext.WatchNextError, HttpError, OSError, ValueError) as exc:
            budget.spend(COMPANION, count=0, refused=1)
            self.failed.emit(self._video_id, str(exc))
        finally:
            fetcher.close()


class QueueNamer(Worker):
    """Titles for the entries of mpv's playlist that nothing here knows,
    which is a video put there from the browser. oembed, one small answer
    each, a few at a time."""

    named = Signal("QVariantMap")      # video id: {title, channel}

    def __init__(self, db: Database, cfg: Config, video_ids: list[str],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._video_ids = list(video_ids)
        self._throttle = self._throttle_for(cfg)

    def work(self) -> None:
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        allowance = budget.allowance(OEMBED, len(self._video_ids))
        if allowance.empty:
            return
        fetcher = Fetcher(self._throttle, attempts=1, cancel=self._cancel)
        found: dict[str, dict] = {}
        try:
            for ext_id in self._video_ids[:allowance.granted]:
                if self._cancel.is_set():
                    break
                try:
                    budget.spend(OEMBED)
                    owner = oembed.fetch(fetcher, ext_id)
                except FetchCancelled:
                    break
                except Exception:
                    budget.spend(OEMBED, count=0, refused=1)
                    continue
                if owner is not None and owner.title:
                    found[ext_id] = {"title": owner.title, "channel": owner.channel_name}
        finally:
            fetcher.close()
        if found:
            self.named.emit(found)


class MusicSearch(Worker):
    """Searching YouTube Music, off the interface thread."""

    results = Signal("QVariantList")
    failed = Signal(str)

    def __init__(self, cfg: Config, query: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._query = query

    def work(self) -> None:
        from .sources import ytmusic

        try:
            tracks = ytmusic.search(cookie_profile(self._cfg), self._query)
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        self.results.emit([{
            "key": track.key, "videoId": track.video_id, "title": track.title,
            "artist": track.artist, "album": track.album, "duration": track.duration,
            "thumbnail": qml_source(track.thumbnail_url),
            "artistId": track.artist_id,
        } for track in tracks])


# How many shelves of the music page are read. The limit counts shelves rather
# than items, and YouTube pages them, so this is how far down its front page
# Weave looks. Six stopped well short of the end: measured on a real account,
# the page carries twenty to twenty three shelves and Forgotten favourites is
# ALWAYS THE LAST OF THEM. Thirty is comfortably past the
# end with room for YouTube adding more. The whole set took under five seconds
# and is kept for six hours, so the cost is per morning rather than per visit.
HOME_SHELVES = 30


class MusicHome(Worker):
    """The shelves YouTube Music opens on, which is what fills the music view
    before anything has been searched for."""

    shelves = Signal("QVariantList")
    failed = Signal(str)

    def __init__(self, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg

    def work(self) -> None:
        from .sources import ytmusic

        try:
            found = ytmusic.home(cookie_profile(self._cfg), limit=HOME_SHELVES)
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        for shelf in found:
            for item in shelf["items"]:
                item["thumbnail"] = qml_source(item["thumbnail"])
        # What was played recently is the most useful thing to open on.
        for index, shelf in enumerate(found):
            if "listen again" in shelf["title"].lower():
                found.insert(0, found.pop(index))
                break
        # And Forgotten favourites, which YouTube always puts last, where
        # nobody scrolls. Moved up beside the other thing worth opening on,
        # since it is reached for often. Matched by name the same way
        # the line above matches, so a shelf YouTube renames simply stays where
        # it was put rather than going missing.
        pinned = 0
        for index, shelf in enumerate(found):
            if "forgotten" in shelf["title"].lower():
                found.insert(1 if found else 0, found.pop(index))
                pinned = 1
                break
        # After both of those, or after whichever of them was there. Where it
        # went before was simply second, and second is now taken.
        found.insert(min(1 + pinned, len(found)), self._own_playlists())
        # Kept, but after the music ones, since those are the real thing now.
        found.append(self._from_youtube())
        if self.cancelled:
            return
        self.shelves.emit([shelf for shelf in found if shelf["items"]])

    def _own_playlists(self) -> dict:
        from .sources import ytmusic

        try:
            found = ytmusic.playlists(cookie_profile(self._cfg), limit=40)
        except ytmusic.MusicError:
            return {"title": "Your playlists", "items": []}
        return {"title": "Your playlists", "items": [{
            "title": entry["title"], "subtitle": (f"{entry['count']} tracks"
                                                  if entry.get("count") else ""),
            "videoId": "", "playlistId": entry["id"],
            # Empty, and present. Every item Weave builds carries the same
            # keys as one that came from the music service, because what was
            # kept from last time is checked for them before it is trusted and
            # a shelf of this kind has no artist to name.
            "artistId": "",
            "thumbnail": square_source(entry["thumbnail"]),
        } for entry in found]}

    def _from_youtube(self) -> dict:
        """A shelf of what YouTube itself suggests.

        The music side of the account has never been used, so its own shelves
        are what a new listener sees. This one is built from the account that
        does have a history behind it.
        """
        from .cookies import args as cookie_args

        command = prepare(
            ["yt-dlp", "--no-warnings", "--flat-playlist", "--playlist-end", "24",
             *cookie_args(self._cfg),
             "--print", "%(id)s\t%(title)s\t%(channel)s", ":ytrec"])
        try:
            # With the cancel, so closing the window stops it. Without, the
            # shutdown waited out its turn on this yt-dlp and then destroyed
            # the thread still running, which Qt answers by aborting.
            result = run_process(command, cancel=self._cancel, timeout=120)
        except Exception:
            return {"title": "From your YouTube", "items": []}

        items = []
        for line in result.stdout.splitlines():
            parts = line.split("\t")
            # The feed mixes in radio playlist rows, which are not videos.
            if len(parts) < 2 or len(parts[0]) != 11:
                continue
            items.append({
                "title": parts[1], "subtitle": parts[2] if len(parts) > 2 else "",
                "videoId": parts[0], "playlistId": "",
                # These come from the ordinary suggestions, which carry no
                # address for whoever made them, so the key is here and empty.
                "artistId": "",
                # Asked for in a shape that suits a square tile. The plain
                # thumbnail is a widescreen frame inside a four by three plate,
                # and a square box keeps the black bands rather than cropping
                # them off the way a card does.
                "thumbnail": square_source(f"https://i.ytimg.com/vi/{parts[0]}/hqdefault.jpg"),
            })
        return {"title": "From your YouTube", "items": items}


class MusicHistoryReader(Worker):
    """What the music service remembers having listened to.

    A snapshot, like the other lists that come from outside, so it replaces
    the last one. Songs played in Weave itself are written as they play and
    are not touched by this.
    """

    ready = Signal(int)
    failed = Signal(str)

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg

    def work(self) -> None:
        # Imported here like every other use of it in this file, so a machine
        # without the music library still runs everything else.
        from .sources import ytmusic

        try:
            rows = ytmusic.history(cookie_profile(self._cfg))
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        if self.cancelled:
            return
        self._db.replace_service_music_history(rows)
        self.ready.emit(len(rows))


class FavouriteMakers(Worker):
    """Who made each music favourite that does not say.

    The name under a favourite leads to whoever made it only when that is
    known, and a song made a favourite from a card and never played as music
    afterwards never learned it. What is already stored names most of them
    for nothing. The rest are asked of the music service one at a time, which
    is one call each to its browse endpoint and the same question the channel
    music tab asks, and the answer is kept, an empty one included, so each
    favourite is asked at most once.
    """

    ready = Signal(int)

    # Far more than any launch should find. A bound on a list that might have
    # grown some other way, not a figure expected to be reached.
    ASK_CAP = 40

    def __init__(self, db: Database, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg

    def work(self) -> None:
        named = self._db.fill_favourite_makers()
        waiting = self._db.favourites_without_maker(self.ASK_CAP)
        if waiting:
            from .sources import ytmusic

            profile = cookie_profile(self._cfg)
            for ext_id in waiting:
                if self.cancelled:
                    break
                try:
                    makers = ytmusic.artist_of(profile, ext_id)
                # A machine without the music library has nobody to ask.
                except (ytmusic.MusicError, ImportError):
                    # Offline, signed out, or the service being difficult.
                    # Nothing is written, so the next launch asks again.
                    break
                maker = next((one["id"] for one in makers if one.get("id")), "")
                self._db.set_favourite_maker(ext_id, maker)
                named += 1 if maker else 0
        self.ready.emit(named)


class LinkFacts(Worker):
    """What a video behind a pressed link is, for the card that shows it.

    One call to the music service, about a tenth of a second. The bridge
    stores the answer, so the same video is not asked about twice.
    """

    ready = Signal(str, "QVariantMap")   # video id, facts
    failed = Signal(str, str)

    def __init__(self, cfg: Config, video_id: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._video_id = video_id

    def work(self) -> None:
        from .sources import ytmusic

        try:
            facts = ytmusic.video_facts(cookie_profile(self._cfg), self._video_id)
        except (ytmusic.MusicError, ImportError) as exc:
            self.failed.emit(self._video_id, str(exc))
            return
        self.ready.emit(self._video_id, facts)


class LinkTarget(Worker):
    """Which channel a channel link names, or what a playlist link is called.

    A handle has to be looked up to become a channel, and a playlist opened
    from an address has no name until something asks. One call either way,
    about half a second, the same one adding a channel by hand makes.
    """

    channel = Signal(str, str)           # channel key, name
    playlist = Signal(str, str)          # playlist id, title
    failed = Signal(str)

    def __init__(self, cfg: Config, link, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._link = link

    def work(self) -> None:
        from .cookies import args as cookie_args
        from .sources import resolve as channel_resolve
        from .sources import ytdlp

        if self._link.kind == "channel":
            try:
                found = channel_resolve.resolve(self._link.channel, cancel=self._cancel)
            except channel_resolve.ResolveError as exc:
                self.failed.emit(str(exc))
                return
            self.channel.emit(found.key, found.title or "")
            return
        command = ["yt-dlp", "--no-warnings", "--flat-playlist", "--playlist-items", "0",
                   *cookie_args(self._cfg), "--print", "playlist:%(title)s",
                   f"https://www.youtube.com/playlist?list={self._link.playlist_id}"]
        try:
            result = ytdlp.run(command, RuntimeError, "reading the playlist's name",
                               None, self._cancel, 60.0)
        except RuntimeError as exc:
            self.failed.emit(str(exc))
            return
        title = next((line.strip() for line in result.stdout.splitlines() if line.strip()), "")
        self.playlist.emit(self._link.playlist_id, "" if title == "NA" else title)


class ListenReporter(Worker):
    """Tell the music service that one song was listened to.

    Only ever started for a song heard for long enough, and only while that
    has been switched on in the settings. A music call, so it is not counted
    against a feed budget; it is one small call and one visit per song, at the
    pace of somebody listening, which cannot burst.
    """

    reported = Signal(str)          # ext id
    failed = Signal(str, str)       # ext id, why

    def __init__(self, cfg: Config, ext_id: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._ext_id = ext_id

    def work(self) -> None:
        from .sources import ytmusic

        try:
            ytmusic.report_heard(cookie_profile(self._cfg), self._ext_id)
        except (ytmusic.MusicError, ImportError) as exc:
            self.failed.emit(self._ext_id, str(exc))
            return
        self.reported.emit(self._ext_id)


class PlaylistMaker(Worker):
    """A box of songs made into a playlist on the account.

    A write, and only ever started by a press that asked for it by name. A
    music call, not counted against a feed budget, like the listening note.
    """

    made = Signal(str, str, int)    # playlist id, title, how many songs
    failed = Signal(str)            # why

    def __init__(self, cfg: Config, title: str, privacy: str, video_ids: list[str],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._title = title
        self._privacy = privacy
        self._video_ids = list(video_ids)

    def work(self) -> None:
        from .sources import ytmusic

        try:
            made = ytmusic.make_playlist(cookie_profile(self._cfg), self._title,
                                         self._privacy, self._video_ids)
        except (ytmusic.MusicError, ImportError) as exc:
            self.failed.emit(str(exc))
            return
        self.made.emit(made, self._title, len(self._video_ids))


class TrackList(Worker):
    """Tracks for one thing that was chosen. A playlist from YouTube Music, or
    the liked videos from YouTube, which are a different list entirely."""

    tracks = Signal("QVariantList", str)
    failed = Signal(str)

    LIKED = "liked"
    RADIO = "radio"

    def __init__(self, cfg: Config, what: str, playlist_id: str = "",
                 label: str = "", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._what = what
        self._playlist_id = playlist_id
        self._label = label

    def work(self) -> None:
        if self._what == self.LIKED:
            self._liked()
        elif self._what == self.RADIO:
            self._radio()
        else:
            self._playlist()

    def _radio(self) -> None:
        """A station built from one song, which is what a recently played tile
        stands for. The song itself comes back first, with things like it after
        it, which is what pressing one in the music application does."""
        from .sources import ytmusic

        try:
            found = ytmusic.radio(cookie_profile(self._cfg), self._playlist_id)
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        self.tracks.emit([{
            "key": t.key, "videoId": t.video_id, "title": t.title, "artist": t.artist,
            "album": t.album, "duration": t.duration, "thumbnail": qml_source(t.thumbnail_url),
            "artistId": t.artist_id,
        } for t in found], self._label)

    def _playlist(self) -> None:
        from .sources import ytmusic

        try:
            found, offered = ytmusic.playlist_tracks(cookie_profile(self._cfg),
                                                     self._playlist_id)
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        label = self._label
        if offered and len(found) < offered:
            # Otherwise a playlist of mostly removed videos looks like a
            # failure rather than what it is.
            label = f"{label}, {len(found)} of {offered} still playable"
        self.tracks.emit([{
            "key": t.key, "videoId": t.video_id, "title": t.title, "artist": t.artist,
            "album": t.album, "duration": t.duration, "thumbnail": qml_source(t.thumbnail_url),
            "artistId": t.artist_id,
        } for t in found], label)

    def _liked(self) -> None:
        """Liked music, which is a playlist like any other."""
        self._playlist_id = "LIKED"
        self._playlist()


class SourceDetails(Worker):
    """A picture and a name for a saved address, so the row is worth looking
    at rather than being a bare string."""

    done = Signal()

    def __init__(self, db: Database, cfg: Config, url: str,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._url = url

    def work(self) -> None:
        from .cookies import args as cookie_args

        command = prepare(
            ["yt-dlp", "--no-warnings", "--simulate", *cookie_args(self._cfg),
             "--print", "%(title)s\t%(thumbnail)s", "--", self._url])
        try:
            result = run_process(command, cancel=self._cancel, timeout=120)
        except Exception:
            return
        line = next((row for row in result.stdout.splitlines() if row.strip()), "")
        parts = line.split("\t")
        title = parts[0].strip() if parts and parts[0] != "NA" else None
        picture = parts[1].strip() if len(parts) > 1 and parts[1] != "NA" else None
        self._db.set_source_details(self._url, title, picture)
        self.done.emit()


class ChannelAvatarsFetcher(Worker):
    """Fills in a picture for the channels behind a list of suggestions.

    A suggestion names its channel, but yt-dlp's flat listing of them never
    carries a picture, only a channel's own page does, and that page costs
    about six tenths of a second. Fetched here for a whole batch at once with
    several requests in flight, rather than on the interface thread or as a
    swarm of unrelated workers, and stopped by the same request budget every
    other browse call answers to. A channel that fails is asked about again
    on the next batch that names it, since a permanent memory of the failure
    would need its own bookkeeping and the budget is already the backstop
    against asking too often.
    """

    ready = Signal(int)   # channels that now have a picture

    def __init__(self, db: Database, cfg: Config, channel_keys: list[str],
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._keys = channel_keys
        self._throttle = self._throttle_for(cfg, cfg.max_concurrency)

    def work(self) -> None:
        budget = Budget(self._db, self._cfg.budget_limits, self._cfg.budget_window_s)
        allowance = budget.allowance(BROWSE, len(self._keys), background=True)
        keys = self._keys[:allowance.granted]
        found = spent = refused = 0
        if keys:
            with ThreadPoolExecutor(max_workers=self._cfg.max_concurrency) as pool:
                futures = {pool.submit(channel_source.fetch, key.split(":", 1)[1],
                                       self._throttle, self._cancel): key for key in keys}
                for future in as_completed(futures):
                    if self._cancel.is_set():
                        pool.shutdown(wait=False, cancel_futures=True)
                        break
                    key = futures[future]
                    try:
                        details = future.result()
                    except (FetchCancelled, ProcessCancelled):
                        break
                    except channel_source.DetailsError:
                        spent += 1
                        refused += 1
                        continue
                    spent += 1
                    self._db.set_channel_details(key, details.title, details.avatar_url,
                                                 details.banner_url, details.follower_count)
                    if details.avatar_url:
                        found += 1
        budget.spend(BROWSE, spent, refused=refused)
        self.ready.emit(found)


class SongSide(Worker):
    """The words of the song on the Now playing page.

    Two steps: the station answer carries the address of the words, and the
    words are read from there. The address is handed back for keeping, so the
    tab opened again spends nothing looking it up, and so is whether the
    timing in them can be trusted for what is playing.

    A music video has no words of its own (four of four, signed in or not).
    The song it is the video of does, and the station answer names that song
    when signed in, so the words are read from there. Their timing belongs to
    the song, though, and a video often runs longer with an intro of its own
    (Blinding Lights is 4:23 as a video and 3:22 as a song), which would light
    every line up early by the length of it. So the timing is only used when
    the two are as long as each other, and otherwise the words come as one
    block with no timing.
    """

    answered = Signal("QVariantMap")
    failed = Signal(str)

    WORDS = "words"
    # A song, as the music service marks one. Its words are timed against
    # exactly what plays.
    SONG = "MUSIC_VIDEO_TYPE_ATV"
    # How far apart a video and its song may be in length and still be taken
    # for the same recording.
    SAME_LENGTH_S = 2

    def __init__(self, cfg: Config, what: str, video_id: str, words_id: str = "",
                 synced: bool = True, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._what = what
        self._video_id = video_id
        self._words_id = words_id
        self._synced = synced

    @classmethod
    def in_step(cls, found: dict) -> bool:
        """Whether timing read for the song can be followed on this entry.

        A song is its own timing. Anything else only when it has a song beside
        it that is as long as it is. A station answer that names no type at
        all is read as a song, which is what every song answer has been, so a
        change in how the type is written does not quietly untime every song.
        """
        if found["video_type"] in ("", cls.SONG):
            return True
        mine, theirs = found["length_s"], found["counterpart_length_s"]
        return bool(mine and theirs and abs(mine - theirs) <= cls.SAME_LENGTH_S)

    def work(self) -> None:
        from .sources import ytmusic

        profile = cookie_profile(self._cfg)
        answer = {"what": self._what, "videoId": self._video_id,
                  "wordsId": self._words_id, "synced": self._synced,
                  "text": "", "source": "", "lines": []}
        try:
            if not self._words_id:
                found = ytmusic.watch(profile, self._video_id, limit=1)
                self._words_id = found["lyrics_id"] or ""
                self._synced = self.in_step(found)
                if not self._words_id and found["counterpart_id"]:
                    song = ytmusic.watch(profile, found["counterpart_id"], limit=1)
                    self._words_id = song["lyrics_id"] or ""
                answer["wordsId"] = self._words_id
                answer["synced"] = self._synced
            words = ytmusic.lyrics(profile, self._words_id, timed=self._synced)
            answer["text"] = words["text"]
            answer["source"] = words["source"]
            answer["lines"] = words["lines"]
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        self.answered.emit(answer)


class ArtistMusic(Worker):
    """The music belonging to a channel, and who the music service calls it.

    A channel and the artist it releases under are often not the same channel.
    Much of what an artist puts out is uploaded by a separate generated one, so
    there is no reliable walk from a channel to its music. There is a reliable
    walk from a video to its artist, and every channel here already has videos,
    so that is the way round this takes.

    The answer is handed back for keeping, a negative one included, or an
    ordinary channel would be asked this on every visit and answer nothing every
    time.
    """

    ready = Signal(str, "QVariantMap")
    # Who it is and which channel to stand on, said the moment the artist page
    # answers and before a single record is read. Somebody who pressed a name
    # is waiting to be taken somewhere, and the records can arrive on the page
    # they were taken to rather than keep them standing where they pressed.
    identified = Signal(str, str, str)       # artist id, channel id, name
    # The records read so far, said as each one lands. Sixteen calls and eight
    # seconds for a channel with fifteen records is a long time to look at an
    # empty page, and every one of them is worth looking at on its own.
    growing = Signal(str, "QVariantList")
    failed = Signal(str)

    # Enough to outvote one track that names a guest rather than the channel's
    # own artist. More than this is paying for a tie that does not happen.
    SAMPLE = 3

    # How many albums and singles a channel is allowed to have read. Each one
    # is a single call to the music browse endpoint, measured at 0.11 to 0.24 s
    # with no refusal for fifteen in a row, and the answer is kept for hours.
    # The cap is what stops a discography of two hundred records from becoming
    # two hundred calls the moment a tab is opened.
    RELEASE_CAP = 30

    # How many songs a record nobody named has to show before it is drawn as
    # one. Two is a single beside its instrumental or live version, measured:
    # fifteen of twenty blocks on one artist were exactly that.
    RECORD_MIN = 3

    def __init__(self, cfg: Config, channel_key: str, channel_id: str,
                 video_ids: list[str], known_id: str = "",
                 parent: QObject | None = None, identify_only: bool = False) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._key = channel_key
        self._channel_id = channel_id
        self._video_ids = list(video_ids)[:self.SAMPLE]
        self._known_id = known_id
        # Only who it is and where to stand, which is what a pressed name
        # needs. The records are the tab's to read, if it is ever opened.
        self._identify_only = identify_only

    def work(self) -> None:
        from .sources import ytmusic

        profile = cookie_profile(self._cfg)
        try:
            artist_id, name = self._identity(ytmusic, profile)
            if not artist_id:
                # Asked, and there is none. Said plainly so it can be kept.
                self.ready.emit(self._key, {"artistId": "", "artistName": "",
                                            "channelId": "", "songs": [],
                                            "groups": []})
                return
            found = ytmusic.artist(profile, artist_id)
        except ytmusic.MusicError as exc:
            self.failed.emit(str(exc))
            return
        self.identified.emit(artist_id, self._real_channel(
            artist_id, found.get("channel_id", "")), found["name"] or name)
        if self._identify_only:
            return
        songs = [self._song(track) for track in found["songs"]]
        self.ready.emit(self._key, {
            "artistId": artist_id,
            "artistName": found["name"] or name,
            # The channel with everything else on it. An artist is often
            # reached through a generated channel that carries the songs and
            # nothing more, and this is the one worth standing on.
            "channelId": self._real_channel(
                artist_id, found.get("channel_id", "")),
            "songs": songs,
            "groups": self._grouped(ytmusic, profile, found, songs),
        })

    @staticmethod
    def _song(track, picture: str = "") -> dict:
        """One song as the window wants it.

        The picture falls back to the record's own, because a track read off an
        album often carries none of its own and a square of nothing beside a
        title reads as a song that failed to load.
        """
        return {
            "key": track.key, "videoId": track.video_id, "title": track.title,
            "artist": track.artist, "album": track.album,
            "duration": track.duration,
            "thumbnail": qml_source(track.thumbnail_url or picture),
            "artistId": track.artist_id,
        }

    def _grouped(self, ytmusic, profile, found: dict, songs: list[dict]) -> list[dict]:
        """The songs arranged as the records they came out on.

        The records themselves are already in the artist page, so naming them
        costs nothing. What is on each is one call, capped by RELEASE_CAP, and
        the whole answer is kept by the window for hours, so a second visit
        costs nothing either.

        Singles go into one group rather than one group each, or a page of
        them reads as a shelf of albums with one song on them. That group is
        marked to be played in a random order, which is what was asked for:
        pressing a single is picking the singles, not picking a running order.

        Whatever is left over keeps the songs that belong to no record here,
        so nothing an artist has is lost by grouping.
        """
        records: list[dict] = []
        singles: list[dict] = []
        placed: set[str] = set()
        for release in (found.get("releases") or [])[:self.RELEASE_CAP]:
            try:
                tracks = ytmusic.release_tracks(profile, release["playlist_id"],
                                                release["browse_id"])
            except ytmusic.MusicError:
                # One record that will not answer is not the whole tab. The
                # rest of them, and the songs, are still worth showing.
                continue
            on_it = [self._song(track, release["thumbnail"]) for track in tracks]
            if not on_it:
                continue
            placed.update(song["key"] for song in on_it)
            if release["kind"] == "single":
                singles.extend(on_it)
            else:
                records.append({
                    "title": release["title"], "year": release["year"],
                    "picture": qml_source(release["thumbnail"]),
                    "kind": "album", "shuffled": False, "songs": on_it,
                })
            # As it lands, so the page fills rather than sitting empty for the
            # length of the whole reading. The leftovers are deliberately not
            # in this: they are whatever no record has claimed yet, so they
            # would start as everything and shrink as the records arrive,
            # which reads as songs jumping about.
            self.growing.emit(self._key, self._records(records, singles))
        rest = [song for song in songs if song["key"] not in placed]
        return self._with_the_rest(records, singles, rest)

    def _with_the_rest(self, records: list[dict], singles: list[dict],
                       rest: list[dict]) -> list[dict]:
        """Everything the page did not name, put where it belongs anyway.

        An artist page names a handful of records, five albums and ten singles
        on the two measured, while the songs behind it run past a hundred.
        Everything else used to land in one heap called "Other songs", which
        was most of the catalogue and told nobody anything.

        Every song says which record it came out on, and that costs nothing
        because it is in the answer already. Measured on two real artists, 60
        of 60 and 14 of 14 of those leftovers named one. So they are gathered
        by that name, joined to a record already drawn where the name matches,
        and only a song naming no record at all is left over.

        A gathered record of one or two songs is a single by any reading: the
        two song ones are a single beside its instrumental or its live version,
        which the title of the second says outright. Measured, fifteen of
        twenty blocks were exactly that, so a record has to show three songs to
        stand as one and the rest join the singles, where they belong.
        """
        known = {record["title"].strip().lower(): record for record in records}
        gathered: dict[str, list[dict]] = {}
        order: list[str] = []
        loose: list[dict] = []
        for song in rest:
            name = str(song.get("album") or "").strip()
            if not name:
                loose.append(song)
                continue
            record = known.get(name.lower())
            if record is not None:
                # A record whose reading missed a track, or a track that names
                # it without being listed on it. Either way it belongs there.
                record["songs"].append(song)
                continue
            if name.lower() not in gathered:
                gathered[name.lower()] = []
                order.append(name)
            gathered[name.lower()].append(song)

        for name in order:
            on_it = gathered[name.lower()]
            if len(on_it) < self.RECORD_MIN:
                singles.extend(on_it)
                continue
            records.append({
                # No year and no cover of its own: this record was never named
                # by the page, so what is known about it is its name and the
                # songs claiming it. The cover is the first song's picture,
                # which for a record is the record's own artwork anyway.
                "title": name, "year": "",
                "picture": on_it[0].get("thumbnail", ""),
                "kind": "album", "shuffled": False, "songs": on_it,
            })

        groups = self._records(records, singles)
        if loose:
            groups.append({
                # Named for what it is. Standing alone these are simply the
                # songs, and calling them "other" invites the question of what
                # they are other than.
                "title": "Other songs" if groups else "Songs", "year": "",
                "picture": loose[0].get("thumbnail", ""),
                "kind": "other", "shuffled": False, "songs": loose,
            })
        return groups

    @staticmethod
    def _records(records: list[dict], singles: list[dict]) -> list[dict]:
        """The records, with every single gathered into one group.

        A group per single reads as a shelf of albums with one song on each,
        and that group is marked to be heard in no order: picking a single is
        picking the singles, not picking a running order.
        """
        out = list(records)
        if singles:
            out.append({
                "title": "Singles", "year": "",
                "picture": singles[0].get("thumbnail", ""),
                "kind": "singles", "shuffled": True, "songs": list(singles),
            })
        return out

    def _real_channel(self, artist_id: str, named: str) -> str:
        """The channel worth standing on, rather than the one the songs are
        filed under.

        Only what the artist page says outright, which is free because that
        page was being read anyway. Measured, it names a different channel for
        about one artist in six.

        Finding the rest by name was built and then taken out again, because it
        does not work and cannot be made to. A generated channel is titled
        "<name> - Topic", and searching for that name does not return a channel
        belonging to the artist: for two ensembles measured it returned other
        people's upload channels and a broadcaster, and nothing named after the
        artist at all. Matching loosely would send somebody who pressed an
        ensemble's name to a radio station instead, which is worse than leaving
        them where they asked to go. Many of these artists simply have no other
        channel, and a generated one is then the only thing that exists.
        """
        if named and ids.CHANNEL_ID.match(named) and named != artist_id:
            return named
        return ""

    def _identity(self, ytmusic, profile) -> tuple[str, str]:
        """Which artist this channel is, by the cheapest question first."""
        if self._known_id:
            return self._known_id, ""
        # The channel may be the artist already, which is the case every time
        # one is reached from a song rather than from the feed.
        if self._channel_id:
            # An ordinary channel has no artist page at all, which arrives as
            # an empty answer rather than as a failure, so this asks and moves
            # on rather than guarding the call.
            page = ytmusic.artist(profile, self._channel_id)
            if page["songs"] or page["name"]:
                return self._channel_id, page["name"]
        # Otherwise its own videos are asked who made them.
        votes: dict[str, str] = {}
        counted: dict[str, int] = {}
        for video_id in self._video_ids:
            for named in ytmusic.artist_of(profile, video_id):
                if not named["id"]:
                    continue
                votes[named["id"]] = named["name"]
                counted[named["id"]] = counted.get(named["id"], 0) + 1
        if not counted:
            return "", ""
        best = max(counted, key=lambda one: counted[one])
        return best, votes[best]
