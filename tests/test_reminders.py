"""Being told that an announced stream is about to begin.

The clock is turned by hand here, YouTube is a list of answers, and the
desktop and the sound only write down what was asked of them.
"""

import time
import unittest
from unittest import mock

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal

from weave import poller, reminders
from weave.config import Config
from weave.db import VideoRow
from weave.reminders import Reminders, countdown, should_ring, worth_asking
from weave.sources import livecheck

from .support import scratch_db

_app = QCoreApplication.instance() or QCoreApplication([])

CHANNEL = "yt:UCaaaaaaaaaaaaaaaaaaaaaa"
KEY = "yt:aaaaaaaaaaa"
OTHER = "yt:bbbbbbbbbbb"
MIN, HOUR, DAY = 60, 3600, 86400
# A fixed afternoon, so nothing here depends on when it is run.
NOON = 1_790_000_000


class FakeNotifier(QObject):
    answered = Signal(str)

    def __init__(self):
        super().__init__()
        self.up = {}
        self.said = []
        self.left = []

    def show(self, name, summary, body, button=None, stays=False):
        self.up[name] = (summary, body, button, stays)
        self.said.append((name, summary))

    def hide(self, name):
        self.up.pop(name, None)

    def say_and_leave(self, summary, body):
        self.left.append((summary, body))

    def shutdown(self):
        self.up.clear()


class FakeChime:
    def __init__(self):
        self.rung = 0
        self.playing = False

    def ring(self):
        self.rung += 1
        self.playing = True

    def stop(self):
        self.playing = False


class Case(unittest.TestCase):
    def setUp(self):
        self.db = scratch_db(self)
        self.now = NOON
        self.db.add_channel(CHANNEL, "youtube", "UCaaaaaaaaaaaaaaaaaaaaaa", "Orbital")
        self.notifier, self.chime = FakeNotifier(), FakeChime()
        self.launched = []
        self.allow = True
        # Held on to, since one let go takes its timer with it.
        self.every = []
        self.made = self.make()

    def make(self):
        made = Reminders(self.db, Config(raw={}), self.launch, self.notifier, self.chime,
                         clock=lambda: self.now)
        self.every.append(made)
        made.start()
        self.addCleanup(made._timer.stop)
        return made

    def launch(self, worker):
        if self.allow:
            self.launched.append(worker)
        return self.allow

    def announce(self, key=KEY, starts=NOON + 2 * HOUR, title="Launch window"):
        self.db.upsert_videos([VideoRow("youtube", key.split(":")[1], CHANNEL, title,
                                        published_at=NOON - DAY)])
        self.db.set_upcoming(key, starts)
        return key

    def turn_to(self, moment):
        """Turn the clock on second by second near the ends and in strides
        between, the way it would have run."""
        while self.now < moment:
            self.now = min(moment, self.now + (1 if moment - self.now < 12 else 5))
            self.made._tick()

    def answer(self, status, starts=None, key=KEY):
        """What YouTube says to the question that is out."""
        worker = self.launched.pop()
        state = livecheck.LiveState(key.split(":")[1], None, status == "live", starts,
                                    status == "upcoming", ordinary=status == "ordinary")
        with mock.patch.object(poller.livecheck, "check", return_value=state):
            worker.work()
        self.made._check_done()

    def rows(self):
        return {row["key"]: row for row in self.made.model.rows()}


class WhenItRings(Case):
    def test_it_rings_five_minutes_before_and_once(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN - 1)
        self.assertEqual(self.chime.rung, 0)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN + 30)
        self.assertEqual(self.chime.rung, 1)
        self.assertEqual(self.notifier.up[KEY],
                         ("Starts in 5 minutes", "Launch window  ·  Orbital",
                          ("gotit", "Got it"), True))

    def test_it_opens_the_list_with_that_one_first(self):
        self.announce(OTHER, NOON + HOUR, "Sooner, set and already heard")
        self.announce()
        self.made.toggle(OTHER)
        self.made.toggle(KEY)
        opened = []
        self.made.rang.connect(opened.append)
        self.turn_to(NOON + HOUR)
        self.made.gotIt(OTHER)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.assertEqual(opened, [OTHER, KEY])
        self.assertEqual([row["key"] for row in self.made.model.rows()], [KEY, OTHER])
        self.assertTrue(self.rows()[KEY]["ringing"])

    def test_got_it_stops_the_sound_and_leaves_the_card(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.assertTrue(self.chime.playing)
        self.notifier.answered.emit(KEY)
        self.assertFalse(self.chime.playing)
        self.assertEqual(self.notifier.up, {})
        self.assertFalse(self.rows()[KEY]["ringing"])
        self.assertFalse(self.made.ringing)

    def test_the_lead_is_the_one_chosen(self):
        self.announce()
        self.made.toggle(KEY)
        self.made.setLead(30)
        self.made.setLead(7)
        self.assertEqual(self.made.leadMinutes, 30)
        self.turn_to(NOON + 2 * HOUR - 30 * MIN)
        self.assertEqual(self.chime.rung, 1)

    def test_at_the_start_itself(self):
        self.announce()
        self.made.toggle(KEY)
        self.made.setLead(0)
        self.turn_to(NOON + 2 * HOUR - 1)
        self.assertEqual(self.chime.rung, 0)
        self.turn_to(NOON + 2 * HOUR)
        self.assertEqual(self.notifier.up[KEY][0], "Starting now")

    def test_one_set_inside_the_lead_rings_when_it_begins(self):
        self.announce(starts=NOON + 3 * MIN)
        self.made.toggle(KEY)
        self.turn_to(NOON + 10 * MIN)
        self.assertEqual(self.chime.rung, 0)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(NOON + 10 * MIN + 6)
        self.assertEqual((self.chime.rung, self.notifier.up[KEY][0]), (1, "Live now"))

    def test_one_that_begins_early_rings_at_once(self):
        self.announce()
        self.made.toggle(KEY)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(NOON + 6)
        self.assertEqual((self.chime.rung, self.notifier.up[KEY][0]), (1, "Live now"))
        # And that was the word that it is on, so it is not said again.
        self.turn_to(NOON + 60)
        self.assertEqual(len(self.notifier.said), 1)


class WhenItIsReallyOn(Case):
    def rung_and_heard(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.made.gotIt(KEY)

    def test_a_quiet_word_and_no_second_alarm(self):
        self.rung_and_heard()
        self.turn_to(NOON + 2 * HOUR + 7 * MIN)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(NOON + 2 * HOUR + 7 * MIN + 6)
        self.assertEqual(self.chime.rung, 1)
        self.assertEqual(self.notifier.up[f"live {KEY}"],
                         ("Live now", "Launch window  ·  Orbital", None, False))
        self.assertEqual((self.rows()[KEY]["whenText"], self.rows()[KEY]["isLive"]),
                         ("Live now", True))

    def test_nothing_is_said_to_somebody_already_watching(self):
        self.rung_and_heard()
        self.made.watching = lambda key: key == KEY
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.now + 6)
        self.assertNotIn(f"live {KEY}", self.notifier.up)

    def test_one_set_late_and_waited_for_in_mpv_does_not_ring_over_the_stream(self):
        self.announce(starts=NOON + 3 * MIN)
        self.made.toggle(KEY)
        self.made.watching = lambda key: key == KEY
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(NOON + 3 * MIN)
        self.assertEqual((self.chime.rung, self.notifier.said, self.made.ringing), (0, [], False))
        self.assertTrue(self.made.isSet(KEY))

    def test_an_alarm_nobody_answered_goes_quiet_once_it_is_watched(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.made.watching = lambda key: key == KEY
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.now + 6)
        self.assertEqual((self.made.ringing, self.notifier.up), (False, {}))

    def test_an_alarm_still_up_changes_its_words_instead(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.now + 6)
        self.assertEqual(list(self.notifier.up), [KEY])
        self.assertEqual(self.notifier.up[KEY][0], "Live now")

    def test_the_card_goes_when_the_stream_has_ended(self):
        self.rung_and_heard()
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.now + 6)
        self.assertTrue(self.made.isSet(KEY))
        self.db.set_live_state(KEY, None, False)
        self.turn_to(self.now + 6)
        self.assertFalse(self.made.isSet(KEY))
        self.assertEqual(self.db.reminders(), [])

    def test_a_premiere_that_ran_goes_too(self):
        self.rung_and_heard()
        self.db.set_ordinary(KEY)
        self.turn_to(self.now + 6)
        self.assertEqual(self.made.count, 0)


class WhenTheStartMoves(Case):
    def test_the_alarm_goes_with_it(self):
        self.announce()
        self.made.toggle(KEY)
        self.db.set_scheduled_at(KEY, NOON + 3 * HOUR)
        self.turn_to(NOON + 2 * HOUR)
        self.assertEqual(self.chime.rung, 0)
        self.assertTrue(self.rows()[KEY]["whenText"].startswith("moved to "))
        self.turn_to(NOON + 3 * HOUR - 5 * MIN)
        self.assertEqual(self.chime.rung, 1)

    def test_put_back_after_it_rang_it_rings_again(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.db.set_scheduled_at(KEY, NOON + 4 * HOUR)
        self.turn_to(self.now + 6)
        self.assertEqual((self.notifier.up, self.made.ringing), ({}, False))
        self.turn_to(NOON + 4 * HOUR - 5 * MIN)
        self.assertEqual(self.chime.rung, 2)

    def test_a_few_seconds_are_not_called_a_move(self):
        self.announce()
        self.made.toggle(KEY)
        self.db.set_scheduled_at(KEY, NOON + 2 * HOUR + 20)
        self.turn_to(NOON + 6)
        self.assertFalse(self.rows()[KEY]["whenText"].startswith("moved"))

    def test_one_called_off_says_so_without_an_alarm(self):
        self.announce()
        self.made.toggle(KEY)
        worker = self.launched.pop()
        with mock.patch.object(poller.livecheck, "check",
                               side_effect=livecheck.CalledOff("gone")):
            worker.work()
        self.assertEqual((self.made.count, self.chime.rung), (0, 0))
        self.assertEqual(self.notifier.up[f"off {KEY}"][0], "Called off")

    def test_a_question_that_died_is_not_asked_over_and_over(self):
        self.announce()
        self.made.toggle(KEY)
        self.launched.pop().crashed.emit("ValueError: nobody expected this")
        self.made._check_done()
        self.turn_to(NOON + 30 * MIN)
        self.assertEqual(self.launched, [])

    def test_a_question_that_failed_calls_nothing_off(self):
        self.announce()
        self.made.toggle(KEY)
        worker = self.launched.pop()
        with mock.patch.object(poller.livecheck, "check",
                               side_effect=livecheck.LiveCheckError("503")):
            worker.work()
        self.made._check_done()
        self.turn_to(NOON + 30)
        self.assertEqual(self.launched, [])
        self.turn_to(NOON + 2 * HOUR - 5 * MIN)
        self.assertEqual(self.chime.rung, 1)


class TheNumberOnTheBell(Case):
    """It says there is something to look at, not how many are set."""

    START = NOON + 2 * HOUR

    def news(self):
        return self.made.news

    def test_setting_one_is_no_news(self):
        self.announce()
        self.made.toggle(KEY)
        self.assertEqual((self.made.count, self.news()), (1, 0))

    def test_one_that_rings_counts_until_it_is_answered(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(self.START - 5 * MIN)
        self.assertEqual(self.news(), 1)
        self.made.looked()
        self.assertEqual(self.news(), 1)
        self.made.gotIt(KEY)
        self.assertEqual(self.news(), 0)

    def test_going_live_counts_until_the_list_was_open(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(self.START - 5 * MIN)
        self.made.gotIt(KEY)
        self.turn_to(self.START)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.START + 10)
        self.assertEqual(self.news(), 1)
        self.made.looked()
        self.turn_to(self.START + 30)
        self.assertEqual((self.news(), self.made.count), (0, 1))

    def test_or_until_it_is_watched(self):
        self.announce()
        self.made.toggle(KEY)
        self.turn_to(self.START - 5 * MIN)
        self.made.gotIt(KEY)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.START)
        self.assertEqual(self.news(), 1)
        self.made.watching = lambda key: key == KEY
        self.turn_to(self.START + 6)
        self.assertEqual(self.news(), 0)

    def test_a_moved_start_counts_once_for_each_move(self):
        self.announce()
        self.made.toggle(KEY)
        told = []
        self.made.changed.connect(lambda: told.append(self.news()))
        for hours in (3, 4):
            self.db.set_upcoming(KEY, NOON + hours * HOUR)
            self.turn_to(self.now + 6)
            self.assertEqual(self.news(), 1)
            self.made.looked()
            self.assertEqual(self.news(), 0)
            # What the card says about it stays.
            self.assertIn("moved to", self.rows()[KEY]["whenText"])
        self.assertEqual(told, [1, 0, 1, 0])
        # And Weave opened again does not bring it back.
        self.made._timer.stop()
        self.made = self.make()
        self.assertEqual(self.news(), 0)


class OpenedLater(Case):
    """Weave was closed when it came due."""

    def left_set(self, starts):
        self.announce(starts=starts)
        self.made.toggle(KEY)
        self.made._timer.stop()

    def test_still_on_it_rings_once_that_is_known(self):
        self.left_set(NOON + HOUR)
        self.now = NOON + 2 * HOUR
        self.made = self.make()
        self.assertEqual(self.chime.rung, 0)
        self.db.set_live_state(KEY, 900, True)
        self.turn_to(self.now + 6)
        self.assertEqual((self.chime.rung, self.notifier.up[KEY][0]), (1, "Live now"))

    def test_over_it_is_simply_gone(self):
        self.left_set(NOON + HOUR)
        self.db.set_live_state(KEY, None, False)
        self.now = NOON + 5 * HOUR
        self.made = self.make()
        self.assertEqual((self.made.count, self.chime.rung, self.notifier.up), (0, 0, {}))

    def test_closing_says_which_will_not_ring(self):
        self.left_set(NOON + HOUR)
        self.made.shutdown()
        self.assertEqual(len(self.notifier.left), 1)
        self.assertIn("Launch window starts", self.notifier.left[0][1])

    def test_closing_with_one_days_away_says_nothing(self):
        self.left_set(NOON + 3 * DAY)
        self.made.shutdown()
        self.assertEqual(self.notifier.left, [])


class NoKnownStart(Case):
    def test_it_is_asked_about_and_then_set(self):
        self.announce(starts=None)
        notes = []
        self.made.cardNote.connect(lambda *said: notes.append(said))
        self.made.toggle(KEY)
        self.assertFalse(self.made.isSet(KEY))
        self.answer("upcoming", NOON + 5 * HOUR)
        self.assertTrue(self.made.isSet(KEY))
        self.assertEqual(notes, [(KEY, "Asking when it starts", True), (KEY, "Reminder set", False)])

    def test_still_none_says_so_and_sets_nothing(self):
        self.announce(starts=None)
        notes = []
        self.made.cardNote.connect(lambda *said: notes.append(said))
        self.made.toggle(KEY)
        self.answer("upcoming", None)
        self.assertEqual((self.made.count, notes[-1]), (0, (KEY, "No start time yet", False)))
        self.assertFalse(self.made._timer.isActive())

    def test_a_video_nothing_can_store_sets_nothing(self):
        self.made.keep = lambda _key: False
        self.made.toggle(KEY)
        self.assertEqual((self.made.count, self.launched), (0, []))


class OnlyInAList(Case):
    """A suggestion and a search result are gone with the list they came in,
    so one with a reminder is stored first."""

    def bridge(self):
        from weave.ui.bridge import Bridge

        bridge = Bridge.__new__(Bridge)
        bridge._db, bridge._web_results, bridge._mpv_met = self.db, [], None
        return bridge

    def listed(self, status="is_upcoming"):
        self.db.conn.execute(
            "INSERT INTO cached_videos(kind, ext_id, title, channel_name, channel_ext_id, "
            "position, seen_at, live_status, scheduled_at) VALUES(?,?,?,?,?,?,?,?,?)",
            ("recommended", "sssssssssss", "Somebody new", "New", "UCbbbbbbbbbbbbbbbbbbbbbb",
             0, NOON, status, NOON + 5 * HOUR))
        self.db.conn.commit()
        return "yt:sssssssssss"

    def test_it_is_stored_with_its_start_and_its_channel_not_followed(self):
        key = self.listed()
        self.made.keep = self.bridge()._keep_announced
        self.made.toggle(key)
        self.assertTrue(self.made.isSet(key))
        self.assertEqual(self.rows()[key]["channelTitle"], "New")
        self.assertNotIn(key, [row["key"] for row in self.db.feed(limit=50)])

    def test_a_list_that_knows_more_than_what_is_stored_is_believed(self):
        key = self.listed()
        self.db.upsert_videos([VideoRow("youtube", "sssssssssss", CHANNEL, "Somebody new",
                                        published_at=NOON)])
        self.assertTrue(self.bridge()._keep_announced(key))
        self.assertEqual(self.db.video(key)["live_status"], "is_upcoming")

    def test_an_ordinary_video_is_not_kept(self):
        self.assertFalse(self.bridge()._keep_announced(self.listed(status=None)))


class AskingYouTube(Case):
    def asked_at(self, starts, waited=False, lead=5 * MIN, until=None, checked=None):
        """Every minute of the clock at which a question goes out."""
        asked, now = [], NOON
        while now <= (until or starts + 20 * MIN):
            if worth_asking(starts, checked, now, lead, waited_for=waited):
                asked.append(now - starts)
                checked = now
            now += 5
        return asked

    def test_an_evening_stream_costs_four(self):
        # On setting it, an hour, a quarter of an hour and six minutes before.
        self.assertEqual(self.asked_at(NOON + 5 * HOUR), [-5 * HOUR, -HOUR, -900, -360])

    def test_far_off_it_is_one_a_day(self):
        asked = self.asked_at(NOON + 3 * DAY + HOUR)
        self.assertEqual(asked[:4], [-(3 * DAY + HOUR), -(2 * DAY + HOUR), -(DAY + HOUR), -HOUR])

    def test_waited_for_it_stays_well_inside_the_ceiling(self):
        asked = self.asked_at(NOON + 3 * HOUR, waited=True, until=NOON + 4 * HOUR)
        busiest = max(sum(1 for one in asked if at <= one < at + 900) for at in asked)
        self.assertLessEqual(busiest, 20)
        # And it is noticed within half a minute of when it was due.
        self.assertTrue([one for one in asked if 0 <= one <= 30])

    def test_two_waited_for_at_once_are_both_asked_about(self):
        """One in mpv and one in the window."""
        other = "yt:bbbbbbbbbbb"
        for key in (KEY, other):
            self.announce(key, NOON + 10 * MIN)
            self.made.wait_for(key, key.split(":", 1)[1])
            self.answer("upcoming", NOON + 10 * MIN)
            self.launched.clear()
        self.assertEqual(set(self.made._waited), {KEY, other})
        self.made.stop_waiting(KEY)
        self.assertEqual(set(self.made._waited), {other})
        self.made.stop_waiting(KEY)
        self.assertEqual(set(self.made._waited), {other})

    def test_setting_one_asks_and_the_answer_is_not_asked_for_again(self):
        self.announce()
        self.made.toggle(KEY)
        self.assertEqual(len(self.launched), 1)
        self.answer("upcoming", NOON + 2 * HOUR)
        self.turn_to(NOON + 30 * MIN)
        self.assertEqual(self.launched, [])

    def test_the_live_round_asks_about_these_first(self):
        for number in range(6):
            self.announce(f"yt:late{number:07d}", NOON - HOUR)
        self.announce(KEY, NOON - 5 * HOUR)
        self.db.set_members_only(KEY)
        self.db.set_reminder(KEY, NOON - 5 * HOUR, NOON - DAY)
        for _ in range(10):
            rows = self.db.announcements_to_ask(3, now=NOON)
            self.assertEqual((rows[0]["key"], len(rows)), (KEY, 3))

    def test_one_that_never_began_loses_its_place_after_a_day(self):
        for number in range(6):
            self.announce(f"yt:late{number:07d}", NOON - HOUR)
        self.announce(KEY, NOON - 3 * DAY)
        self.db.set_reminder(KEY, NOON - 3 * DAY, NOON - 4 * DAY)
        for _ in range(10):
            self.assertNotIn(KEY, [row["key"] for row in self.db.announcements_to_ask(3, now=NOON)])

    def test_one_nobody_stored_cannot_be_set(self):
        self.assertFalse(self.db.set_reminder("yt:nobodyknows", NOON))

    def test_one_after_another_through_the_window_that_deletes_them(self):
        """The bridge deletes a worker once it has finished, and asking the
        deleted one whether it still ran took the clock down with it."""
        from weave.ui.bridge import Bridge

        bridge = Bridge.__new__(Bridge)
        QObject.__init__(bridge)
        bridge._threads, bridge._stopping, bridge._source_details = set(), False, []
        self.launch = bridge._launch
        self.made = self.make()
        starts = NOON + 10 * MIN
        self.announce(starts=starts)
        state = livecheck.LiveState("aaaaaaaaaaa", None, False, starts, True)
        with mock.patch.object(poller.livecheck, "check", return_value=state) as asked:
            self.made.toggle(KEY)
            for round_ in (1, 2):
                self.assertTrue(self.until(lambda: self.made._check is None))
                self.assertEqual(asked.call_count, round_)
                self.now = starts - 5 * MIN - 30
                self.made._look()
        self.assertTrue(self.until(lambda: not bridge._threads))

    @staticmethod
    def until(answer, seconds=5):
        ends = time.monotonic() + seconds
        while not answer() and time.monotonic() < ends:
            _app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            time.sleep(0.005)
        return answer()

    def test_nothing_is_started_on_the_way_out(self):
        self.announce()
        self.allow = False
        self.made.toggle(KEY)
        self.assertIsNone(self.made._check)


class Words(unittest.TestCase):
    def test_a_countdown_turns_to_seconds_at_the_end(self):
        said = [countdown(NOON + left, NOON) for left in
                (0, 5, 252, 300, 301, 42 * MIN, 59 * MIN + 30, HOUR + 5 * MIN, 4 * HOUR,
                 25 * HOUR, 6 * DAY)]
        self.assertEqual(said, ["", "0:05", "4:12", "5:00", "in 6 min", "in 42 min", "in 1 h",
                                "in 1 h 5 min", "in 4 h", "in 25 h", "in 6 days"])

    def test_the_clock_that_ran_out_while_asleep_stays_quiet(self):
        row = {"rang_at": None, "live_status": "is_upcoming", "starts_at": NOON, "set_at": NOON - DAY}
        self.assertTrue(should_ring(row, NOON - 10, 300))
        self.assertFalse(should_ring(row, NOON + 10 * MIN, 300))


class CalledOffInWords(unittest.TestCase):
    def check(self, stderr):
        result = mock.Mock(returncode=1, stdout="", stderr=stderr)
        with mock.patch.object(livecheck.ytdlp, "run", return_value=result):
            livecheck.check(Config(raw={}), "aaaaaaaaaaa")

    def test_private_and_removed_are_called_off(self):
        for said in ("ERROR: [youtube] a: Private video. Sign in if you've been granted access",
                     "ERROR: [youtube] a: Video unavailable. This video has been removed by "
                     "the uploader"):
            with self.assertRaises(livecheck.CalledOff):
                self.check(said)

    def test_a_refusal_is_not(self):
        for said in ("ERROR: [youtube] a: Sign in to confirm you're not a bot",
                     "ERROR: unable to download: HTTP Error 503"):
            with self.assertRaises(livecheck.LiveCheckError) as raised:
                self.check(said)
            self.assertNotIsInstance(raised.exception, livecheck.CalledOff)


class TheLeadOnOffer(unittest.TestCase):
    def test_the_usual_one_is_among_them(self):
        self.assertIn(reminders.LEAD_MIN, reminders.LEADS)


if __name__ == "__main__":
    unittest.main()
