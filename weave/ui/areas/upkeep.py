"""The settings, the checks, the picture cache, updates and the first start."""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import Property, QUrl, Slot
from PySide6.QtGui import QDesktopServices

from ... import __version__, audio, browsers, cookies, format as fmt, imagecache, paths
from ...imagecache import SECONDS_PER_DAY
from ...poller import Checkup, ImageCacheJob, ReportWriter, UpdateCheck
from ...sources import release as release_source
from ..names import DEBUG, SETTINGS
from .signals import Signals

# How long an answer about the newest release is kept before asking again. A
# day, because a release is not published twice in an afternoon and the check
# is worth exactly one request.
UPDATE_INTERVAL_S = 24 * 60 * 60

# The pages of the walk through, counted from the welcome one, so the number
# reads as how far there is to go rather than as a page number.
WIZARD_LAST = 6


class UpkeepArea(Signals):
    """Looking after Weave itself."""

    def _set_up_upkeep(self) -> None:
        # Filled the first time the cookie menu is looked at, dropped
        # when it is refreshed. Finding them reads every jar on the box.
        self._cookie_profiles: list | None = None
        # Where the last report went, so the page can offer to open it.
        self._report_path = ""
        self._checkup: Checkup | None = None
        self._reporter: ReportWriter | None = None
        self._cache_job: ImageCacheJob | None = None
        self._update: UpdateCheck | None = None
        # The pages a fresh install is walked through.
        self._wizard_open = False
        self._wizard_step = 0
        # What the last measurement found, so lowering the ceiling knows
        # whether anything actually has to be dropped.
        self._cache_held = 0
        self._cache_working = False
        # The job that waits for the one running.
        self._cache_next = ""

    def _get_cache_text(self) -> str:
        """What the picture cache holds, in the words the cache subcommand
        prints, since both are reading the same two numbers."""
        if not self._cache_line:
            return "Measuring" if self._cache_working else ""
        return self._cache_line

    def _get_cookie_source(self) -> str:
        """Where yt-dlp is told to look for cookies, and who said so. The
        checks answer this from the same call, so the two cannot disagree."""
        return cookies.resolve(self._cfg).text

    def _profiles(self) -> list:
        """The Firefox family profiles on this machine, read once and kept.

        Finding them copies every jar, which is cheap but not free, and they
        do not appear while a menu is open. refreshCookieProfiles is what
        looks again, and the menu asks for that before it opens.
        """
        if self._cookie_profiles is None:
            self._cookie_profiles = browsers.found()
        return self._cookie_profiles

    def _get_cookie_choice(self) -> str:
        """The button's own text: which profile is in force, in the words the
        menu uses for it."""
        picked = self._db.browser_profile()
        if not picked:
            return "Automatic"
        for profile in self._profiles():
            if str(profile.path) == picked:
                return profile.label
        # Picked, and not among the ones found. A profile can be on a drive
        # that is not mounted today, and the name it was picked by is still
        # the truthful answer to which one is in force.
        return Path(picked).name

    def _get_cookie_choices(self) -> list:
        """What the menu offers. Automatic first, because it is what a fresh
        install runs on and what a person picks to undo a choice."""
        auto = cookies.resolve(self._cfg) if not self._db.browser_profile() else None
        rows = [{
            "path": "",
            "label": "Automatic",
            "state": auto.origin if auto is not None else "whatever is found here",
            "current": not self._db.browser_profile(),
        }]
        picked = self._db.browser_profile()
        for profile in self._profiles():
            rows.append({
                "path": str(profile.path),
                "label": profile.label,
                "state": profile.state,
                "current": str(profile.path) == picked,
            })
        return rows

    def _get_music_identity(self) -> str:
        """Which YouTube identity the music requests speak as.

        What the config decides, not what the page says. Reading it off the
        page is a request, and this is a line of text on a page that is only
        being looked at.
        """
        pinned = self._cfg.music_identity
        if pinned and pinned != "auto":
            return f"{pinned}, pinned in the config"
        return "read from the music page"

    checks = Property("QVariantList", lambda self: list(self._checks), notify=Signals.checksChanged)
    cacheText = Property(str, _get_cache_text, notify=Signals.cacheChanged)
    cacheWorking = Property(bool, lambda self: self._cache_working, notify=Signals.cacheChanged)

    updateVersion = Property(str, lambda self: self._newer_version(), notify=Signals.updateChanged)
    # What is running, for the line that says a newer one exists.
    version = Property(str, lambda _self: __version__, constant=True)
    # The newest release the check has heard of and where it stands against
    # this one, so the settings page can state it either way.
    newestWords = Property(str, lambda self: self._newest_words(), notify=Signals.updateChanged)
    hasRelease = Property(bool, lambda self: bool(self._update_address), notify=Signals.updateChanged)
    wizardOpen = Property(bool, lambda self: self._wizard_open, notify=Signals.wizardChanged)
    wizardStep = Property(int, lambda self: self._wizard_step, notify=Signals.wizardChanged)
    wizardHidden = Property(bool, lambda self: self._db.get_state("wizard_hidden") == "1",
                            notify=Signals.wizardChanged)
    videoCeiling = Property(int, lambda self: self._video_ceiling(),
                           notify=Signals.videoQualityChanged)
    videoCeilingText = Property(str, lambda self: audio.height_label(self._video_ceiling()),
                                notify=Signals.videoQualityChanged)
    videoChoices = Property("QVariantList", lambda _self: [
        {"height": step, "label": audio.height_label(step)}
        for step in audio.VIDEO_HEIGHT_STEPS], notify=Signals.videoQualityChanged)

    cacheCeiling = Property(int, lambda self: self._ceiling_mb(), notify=Signals.cacheChanged)
    cacheCeilingText = Property(str, lambda self: imagecache.ceiling_label(self._ceiling_mb()),
                                notify=Signals.cacheChanged)
    cacheChoices = Property("QVariantList", lambda _self: [
        {"megabytes": step, "label": imagecache.ceiling_label(step)}
        for step in imagecache.CEILING_STEPS_MB], notify=Signals.cacheChanged)
    schedule = Property("QVariantList", lambda self: self._get_schedule(),
                        notify=Signals.checksChanged)
    traffic = Property("QVariantList", lambda self: self._get_traffic(),
                       notify=Signals.checksChanged)
    trafficWindowText = Property(str, lambda self: self._get_traffic_window_text(),
                                 notify=Signals.checksChanged)
    # Where the cookies come from can be changed here, so it says when it
    # does. The identity is read from the config once at startup and cannot.
    cookieSource = Property(str, _get_cookie_source, notify=Signals.cookiesChanged)
    cookieChoice = Property(str, _get_cookie_choice, notify=Signals.cookiesChanged)
    cookieChoices = Property("QVariantList", _get_cookie_choices, notify=Signals.cookiesChanged)
    musicIdentity = Property(str, _get_music_identity, constant=True)

    def _get_traffic(self) -> list:
        """Where the requests go, for the small table on How things are."""
        from ... import doctor

        rows = doctor.traffic(self._db, self._cfg)
        for row in rows:
            row["usualText"] = ("no history yet" if not row["windows"]
                                else "usually none" if not row["usual"]
                                else f"usually {row['usual']}")
            row["limitText"] = "no ceiling" if not row["limit"] else f"of {row['limit']}"
        return rows

    def _get_traffic_window_text(self) -> str:
        from ... import doctor

        minutes = max(1, self._cfg.budget_window_s // 60)
        days = doctor.TRAFFIC_DAYS
        span = "day" if days == 1 else f"{days} days"
        return (f"What each endpoint has cost in the last {minutes} min, beside what it usually "
                f"costs and the most it has cost in an unbroken {minutes} min of asking, over the "
                f"last {span}. Measured over spells of asking rather than slices of the clock, "
                f"since the app is not always running. A figure well past the usual one is worth "
                f"a look long before the ceiling is reached.")

    def _get_schedule(self) -> list:
        from ... import doctor

        rows = doctor.schedule(self._db, self._cfg, limit=60)
        for row in rows:
            row["lastText"] = ("never" if not row["last_polled_at"]
                               else fmt.age_text(row["last_polled_at"]) or "just now")
            row["dueText"] = ("now" if not row["due_in_s"]
                              else fmt.duration_text(row["due_in_s"]))
            # How often it is really asked, and where that number came from.
            # A channel that posts often but is covered by the sweep is asked
            # every six hours, which looks like a fault until it says why.
            row["everyText"] = fmt.every_text(row["interval_s"])
            row["whyText"] = "held by the sweep" if row["covered"] else ""
        return rows

    @Slot()
    def showDebug(self) -> None:
        self._set_view(DEBUG, -1)

    @Slot()
    def showSettings(self) -> None:
        self._set_view(SETTINGS, -1)

    @Slot()
    def measureCache(self) -> None:
        """How much room the pictures take. Asked for on the way into the
        settings page, and again after anything has been dropped."""
        self._run_cache_job(ImageCacheJob.MEASURE)

    @Slot()
    def pruneImageCache(self) -> None:
        """Drop what has aged out and whatever has spilled over the ceiling,
        which is what a launch does and what the cache subcommand prunes."""
        self._run_cache_job(ImageCacheJob.PRUNE)

    @Slot()
    def clearImageCache(self) -> None:
        """Drop the lot. Every picture is fetched again the next time it is
        looked at, so this costs time rather than anything else."""
        self._run_cache_job(ImageCacheJob.CLEAR)

    def _newest_words(self) -> str:
        """What the settings page says about the newest release.

        Three answers and not two. A stored answer older than this copy used
        to read as this copy, so a check asked the morning before an upgrade
        said the old version was the one running.
        """
        newest = release_source.numbers_text(self._update_tag)
        if not newest:
            return "not asked yet"
        return {
            "newer": f"{newest}, newer than this one",
            "older": f"{newest}, older than this one",
            "same": f"{newest}, which is this one",
        }.get(release_source.standing(self._update_tag, __version__), newest)

    def _newer_version(self) -> str:
        """The version worth saying something about, or nothing.

        Compared here rather than when the answer arrives, so a release that
        was newer once stops being announced the moment a copy of it is
        running, with no second request and nothing to clear by hand.
        """
        if release_source.is_newer(self._update_tag, __version__):
            return release_source.numbers_text(self._update_tag)
        return ""

    @Slot()
    def checkForUpdate(self) -> None:
        """Ask once a day whether there is a newer release.

        One request to the repository, no account and nothing sent but the
        request. Held to a day by a stamp in the database rather than by the
        process, or restarting the program would ask every time.

        The day holds only for an answer this version was given. One asked
        before an upgrade says nothing about what came after it, and was
        trusted until the next day: the release that was just installed was
        not known to exist, and the page named the one before it.
        """
        if self._at_it(self._update):
            return
        asked = self._db.get_int("update_checked_at", 0)
        if (time.time() - asked < UPDATE_INTERVAL_S
                and self._db.get_state("update_checked_by") == __version__):
            return
        self._update = UpdateCheck(self._cfg, self)
        self._update.found.connect(self._on_update_found)
        self._launch(self._update)

    def _on_update_found(self, tag: str, address: str) -> None:
        self._update_tag = tag
        self._update_address = address
        self._db.set_state("update_tag", tag)
        self._db.set_state("update_address", address)
        self._db.set_state("update_checked_at", str(int(time.time())))
        self._db.set_state("update_checked_by", __version__)
        self.updateChanged.emit()

    @Slot()
    def openRelease(self) -> None:
        """The release page, in the browser. Nothing is downloaded here."""
        if self._update_address:
            QDesktopServices.openUrl(QUrl(self._update_address))

    # ---- the pages a fresh install is walked through ---------------------

    def _wizard_is_needed(self) -> bool:
        """Whether there is anything left for those pages to offer.

        Two ways out of them. The box, which is the reader's own answer to
        never seeing them again, and simply being set up, since a copy that already
        has channels and a Twitch connection has nothing to be walked through
        and being asked every launch would be nagging.
        """
        if self._db.get_state("wizard_hidden") == "1":
            return False
        return not (self._db.channels() and self._get_twitch_connected())

    @Slot()
    def showWizardIfNeeded(self) -> None:
        if self._wizard_is_needed():
            self.openWizard()

    @Slot()
    def openWizard(self) -> None:
        self._wizard_step = 0
        self._wizard_open = True
        self.wizardChanged.emit()

    @Slot()
    def closeWizard(self) -> None:
        self._wizard_open = False
        self.wizardChanged.emit()

    @Slot(int)
    def stepWizard(self, by: int) -> None:
        self._wizard_step = max(0, min(WIZARD_LAST, self._wizard_step + by))
        self.wizardChanged.emit()

    @Slot(bool)
    def setWizardHidden(self, hidden: bool) -> None:
        self._db.set_state("wizard_hidden", "1" if hidden else "0")
        self.wizardChanged.emit()

    def _ceiling_mb(self) -> int:
        """The ceiling in force. The config holds the default and the choice
        made here overrides it."""
        return self._db.image_max_mb(self._cfg.image_max_mb)

    @Slot(int)
    def setCacheCeiling(self, megabytes: int) -> None:
        """Choose how much room the pictures may take.

        Lowering it drops the oldest at once rather than waiting for the next
        launch, since the point of choosing a smaller number is usually that
        the room is wanted now. Raising it deletes nothing and only measures,
        so the line under the buttons is right either way.
        """
        megabytes = int(megabytes)
        if megabytes not in imagecache.CEILING_STEPS_MB or megabytes == self._ceiling_mb():
            return
        held = self._cache_held
        self._db.set_image_max_mb(megabytes)
        self.cacheChanged.emit()
        self._run_cache_job(ImageCacheJob.PRUNE if held > megabytes * 1024 * 1024
                            else ImageCacheJob.MEASURE)

    def _video_ceiling(self) -> int:
        """The ceiling in force for the music player's picture. The config
        carries the default and the choice made here overrides it."""
        return self._db.video_height(self._cfg.music_video_height)

    @Slot(int)
    def setVideoCeiling(self, height: int) -> None:
        """Choose how large a picture the music player may fetch.

        It takes hold on the next song rather than this one. Changing it
        mid song would mean dropping a picture that is already decoding and
        resolving a second address for the same track, which is a few seconds
        of waiting and a second request to pay for a difference nobody asked
        to see right now.
        """
        height = int(height)
        if height not in audio.VIDEO_HEIGHT_STEPS or height == self._video_ceiling():
            return
        self._db.set_video_height(height)
        self.videoQualityChanged.emit()

    @Slot()
    def refreshCookieProfiles(self) -> None:
        """Look for browser profiles again. Called as the menu opens, so a
        browser signed in to while the window was open is offered."""
        self._cookie_profiles = None
        self.cookiesChanged.emit()

    @Slot(str)
    def setCookieProfile(self, path: str) -> None:
        """Choose which browser profile the cookies are read from.

        An empty path means automatic, which is the order in weave/cookies.py
        with nothing picked. The identity cache is dropped with it: a
        different profile can be a different account, and the page id read
        for the old one would speak as somebody who is not signed in here.
        """
        path = (path or "").strip()
        if path == self._db.browser_profile():
            return
        self._db.set_browser_profile(path)
        cookies.remember(path)
        from ...sources import ytmusic

        ytmusic.configure(self._cfg.music_identity)
        self._shelves = []
        self.cookiesChanged.emit()
        self.musicChanged.emit()
        self._set_status(f"Cookies now read from {self._get_cookie_choice()}")

    def tidyPictures(self) -> None:
        """Drop the pictures that are past their time or over the ceiling."""
        self._run_cache_job(ImageCacheJob.TIDY)

    def _run_cache_job(self, what: str) -> None:
        """Start one, or keep it for after the one running. Dropping it would
        leave a press unanswered, or the tidying at the start undone until the
        next start. Of two that wait the one that takes more away is kept, and
        measuring need not wait at all, since each of them measures at its end.
        """
        if self._cache_working:
            by_reach = ("", ImageCacheJob.TIDY, ImageCacheJob.PRUNE, ImageCacheJob.CLEAR)
            if what in by_reach:
                self._cache_next = max(what, self._cache_next, key=by_reach.index)
            return
        self._cache_working = True
        self.cacheChanged.emit()
        self._cache_job = ImageCacheJob(paths.IMAGE_CACHE, what,
                                        self._cfg.image_days * SECONDS_PER_DAY,
                                        self._ceiling_mb() * 1024 * 1024, self)
        self._cache_job.done.connect(self._on_cache_job)
        if not self._launch(self._cache_job):
            self._cache_working = False
            self.cacheChanged.emit()

    def _end_cache_job(self) -> None:
        self._cache_working = False
        self.cacheChanged.emit()
        waiting, self._cache_next = self._cache_next, ""
        if waiting:
            self._run_cache_job(waiting)

    def _on_cache_job(self, what: str, held: int, dropped: int) -> None:
        self._cache_held = held
        self._cache_line = (f"{held / 1024 / 1024:.1f} MB of a "
                            f"{imagecache.ceiling_label(self._ceiling_mb())} "
                            f"ceiling, kept for {self._cfg.image_days} days")
        self._end_cache_job()
        if what in (ImageCacheJob.PRUNE, ImageCacheJob.CLEAR):
            self._set_status(f"{dropped} pictures dropped from the cache")

    @Slot(bool)
    def runChecks(self, network: bool = True) -> None:
        if self._at_it(self._checkup):
            return
        self._set_notice("Checking", clear_after_s=60)
        self._checkup = Checkup(self._db, self._cfg, network, self)
        self._checkup.ready.connect(self._on_checks)
        self._launch(self._checkup)

    def _on_checks(self, checks: list) -> None:
        self._set_notice("")
        self._checks = [dict(check) for check in checks]
        self.checksChanged.emit()

    @Slot()
    def exportReport(self) -> None:
        """Write everything this page knows to one file, to be sent on.

        The page answers what is wrong on the machine it is running on. This
        is the same answers in something that can be attached to a message,
        for a problem somebody else has to look at. It carries no channel
        names, no video titles and nothing secret.
        """
        if self._at_it(self._reporter):
            return
        self._set_notice("Writing the report", clear_after_s=30)
        self._reporter = ReportWriter(self._db, self._cfg, list(self._problems), self)
        self._reporter.written.connect(self._on_report_written)
        self._reporter.failed.connect(self._on_report_failed)
        self._launch(self._reporter)

    def _on_report_written(self, path: str) -> None:
        self._set_notice("")
        self._report_path = path
        self.reportChanged.emit()
        self._set_status(f"report written to {path}")

    def _on_report_failed(self, why: str) -> None:
        self._set_notice("")
        self._set_status(f"the report could not be written, {why}")

    reportPath = Property(str, lambda self: self._report_path, notify=Signals.reportChanged)

    @Slot()
    def showReport(self) -> None:
        """Open the folder the last report went to, so it can be attached to
        something without hunting for it."""
        if self._report_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._report_path).parent)))
