"""The single object QML talks to.

Keeping one bridge rather than exposing the database and the poller directly
means QML never makes a blocking call, and every action the interface can
trigger is listed in one place.

The current view is one piece of state rather than several independent filters,
because all, a group, a box and a channel page are mutually exclusive and
letting them be set separately would allow combinations with no meaning.

What it does for one area of the window is in `areas`, one file each.
"""

from __future__ import annotations

from PySide6.QtCore import Property, QObject, QRunnable, QThreadPool, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QGuiApplication

from .. import format as fmt, ids, trace
from ..config import Config
from ..db import Database, GROUP_SHOWS_ALL, GROUP_SHOWS_STREAMS
from ..imagecache import plain_source, qml_source
from ..player.mpv import Player
from ..player.waiting import Box, Waiting
from ..poller import (
    ChannelPlaylistsFetcher, FeedPoller, LengthFiller, LinkTarget, MusicSearch, SearchFetcher,
    TrackList,
)
from ..sources import progress as mpv_progress, search as search_source
from ..video import RESUME_FROM_S
from .feed_model import FeedModel
from .navigation import History, MusicList, TrackCache
from .names import (
    ALL, BOX, CHANNEL, COMPANION, DEBUG, GROUP, HISTORY, MUSIC, MUSIC_SETTINGS, NOWPLAYING,
    PLAYLIST, RECOMMENDED, SEARCH, SETTINGS, WATCHING,
)
from .areas.boxes import BoxesArea
from .areas.channels import ChannelsArea
from .areas.companion import CompanionArea
from .areas.finding import FindingArea
from .areas.following import FollowingArea
from .areas.links import LinksArea
from .areas.live import LiveArea
from .areas.music import MusicArea
from .areas.panel import PanelArea
from .areas.playlists import PlaylistsArea
from .areas.songboxes import SongBoxesArea
from .areas.themes import ThemesArea
from .areas.upkeep import UpkeepArea
from .areas.watching import WatchingArea
from .areas.signals import Signals

# How long the wheel has to rest on a row of the sidebar before its page is
# opened. MEASURED, a page takes 20 to 70 ms to open, and a wheel turned
# quickly passes a row every 20 to 50, so opening each one on the way put the
# window seconds behind the hand.
WALK_REST_MS = 80

# Said on a card whose address was just put on the clipboard.
COPIED_NOTE = "Copied, ready to paste"

# Told apart from an explicit None, which is the shelves. A route into music
# that names no list means wherever music was left, which is what coming back
# to it did before a track list was a place of its own.
KEEP_MUSIC = object()


class _ChallengeProbe(QObject, QRunnable):
    """Asks what a signed in request is missing, off the interface thread.

    Finding out runs a small program, so it is asked on the thread pool the
    way a picture is and the answer arrives as a signal. A `QRunnable` is not
    a `QObject`, which is why this is both.
    """

    answered = Signal(str)

    def __init__(self) -> None:
        QObject.__init__(self)
        QRunnable.__init__(self)
        # The bridge holds it for as long as the window lives, so the pool
        # must not delete it once it has run.
        self.setAutoDelete(False)

    def run(self) -> None:
        from ..sources.ytdlp import challenge_missing

        try:
            trouble = challenge_missing()
        except Exception as exc:
            # A hint on a banner is not worth a crash, and the failure path
            # quotes yt-dlp itself when a press actually goes wrong.
            print(f"the challenge probe could not answer, {type(exc).__name__}: {exc}")
            trouble = ""
        self.answered.emit(trouble)


class Bridge(BoxesArea, PlaylistsArea, ChannelsArea, UpkeepArea, LiveArea, CompanionArea, LinksArea,
             PanelArea, WatchingArea, MusicArea, SongBoxesArea, FindingArea, ThemesArea,
             FollowingArea, QObject):
    """All the areas as one object, and what belongs to none of them alone.

    Which view is up and the way back through them, the words at the foot of
    the window, and the workers: starting them, letting go of them, and what
    happens when one of them breaks.
    """

    def __init__(self, db: Database, cfg: Config, model: FeedModel,
                 player: Player, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._model = model
        self._player = player

        self._set_up_boxes()
        self._set_up_playlists()
        self._set_up_channels()
        self._set_up_upkeep()
        self._set_up_live()
        self._set_up_companion()
        self._set_up_links()
        self._set_up_panel()
        self._set_up_watching()
        self._set_up_music()
        self._set_up_songboxes()
        self._set_up_finding()
        self._set_up_following()

        self._poller: FeedPoller | None = None
        self._view_playlist = ""
        # Set once the window is going away, so nothing starts a new thread
        # after the shutdown has already waited for the old ones.
        self._stopping = False
        # Every worker that has been started and has not finished. Kept so
        # the shutdown knows exactly what to wait for, and so a finished one
        # can be let go rather than kept for the life of the window.
        self._threads: set = set()
        self._reminders = None
        self._waiting: Waiting | None = None
        self._box: Box | None = None
        self.liveChanged.connect(self._refresh_live)
        self._detail_key = ""
        # What mpv is playing, so a time written in the panel's description is
        # something to press only while that is the video it belongs to.
        self._mpv_key = ""
        self._detail_comments: list = []
        self._detail_threads = 5
        self._detail_loading = False
        self._detail_closed = False
        # Whether the page is on its Recommended tab, which is what makes the
        # song playing the one whose recommendations are followed.
        self._now_rec_open = False
        self._audio = None
        # The videos played in the window, given after construction like the
        # music. None until then, which is also what a harness has.
        self._video = None
        self._watch_rec_open = False
        self._watch_comments: list = []
        self._watch_threads = 5
        self._watch_busy = ""
        self._watch_detail = None
        self._results: list = []
        self._searching = False
        # The YouTube Music search in flight, one at a time.
        self._search: MusicSearch | None = None
        self._shelves: list = []
        self._tracks: TrackList | None = None
        # The station a pressed song built. Its own worker, so asking to hear
        # a song and asking to look at a list never wait on each other.
        self._station: TrackList | None = None
        self._source_details: list = []
        self._results_label = ""
        # Which track list the music view is showing, None being the shelves.
        # Kept while another view is up, since the results are kept too, so
        # coming back to music lands where it was left.
        self._music_list: MusicList | None = None
        # The lists that were visited, so walking back onto one puts it back
        # instead of asking YouTube Music again.
        self._music_cache = TrackCache()

        self._busy = False
        self._problems: list[str] = []
        self._lengths = None
        self._status = ""

        self._view_kind = ALL
        self._view_id = -1
        self._view_channel = ""
        self._search_text = ""
        # Stored is the local query, youtube is the one that costs a request.
        self._search_scope = "stored"
        # What a YouTube search is narrowed to. New words start without any,
        # the way they do on YouTube.
        self._search_filters = search_source.Filters()
        # A short line about something happening now, shown over the grid. The
        # status text in the bar is easy to miss, and some of these take
        # several seconds with nothing else on screen to show for them.
        self._notice = ""
        self._notice_timer = QTimer(self)
        self._notice_timer.setSingleShot(True)
        self._notice_timer.timeout.connect(lambda: self._set_notice(""))
        # A scroll can turn up several gone videos at once, and each of them
        # would otherwise rebuild the grid under the pointer. They are written
        # down as they arrive and the view is redrawn once, shortly after the
        # last of them.
        self._loss_timer = QTimer(self)
        self._loss_timer.setSingleShot(True)
        self._loss_timer.setInterval(2000)
        self._loss_timer.timeout.connect(self.reload)
        # Named apart from the music search results, which live on the same
        # object under a name that used to be _results as well.
        self._web_results: list[dict] = []
        self._searcher: SearchFetcher | None = None
        self._checks: list = []
        self._channel_lists: ChannelPlaylistsFetcher | None = None
        # The playlists to be copied into a box once they have been read, since
        # one never opened has nothing stored to copy.
        self._boxes_after_read: set[str] = set()
        self._mpv_running = False
        self._link_target: LinkTarget | None = None
        # A time the video is to start at once mpv reports it, since the
        # address handed over cannot carry one through the wrapper.
        self._seek_on_start: tuple[str, int, float] | None = None
        # The rest of a playlist or of a box, put around the pressed video
        # once mpv reports it: what follows it, when it was asked for, what
        # comes ahead of it, and what each of those is called.
        self._queue_on_start: tuple[str, list[str], float, list[str],
                                    dict[str, str]] | None = None
        self._members_cleared = ""
        # Which half of a channel page is showing. Not part of the view, since
        # walking back and forth between the two is not walking anywhere.
        self._channel_tab = "videos"
        self._channel_music_groups: list = []
        # What was last handed to mpv, so the thing that was pressed can say
        # so itself. Cleared when mpv reports back, on a failure, and by a
        # timer, because a chip that never leaves is worse than none.
        self._starting_key = ""
        # A newer release than this one, remembered from the last time the
        # question was asked so the foot of the panel can say so before any
        # request is made.
        self._update_tag = self._db.get_state("update_tag") or ""
        self._update_address = self._db.get_state("update_address") or ""
        # Where the wheel over the sidebar has got to, kind, id and playlist,
        # until it rests and that page is opened.
        self._walk_to: tuple[str, int, str] | None = None
        self._walk_timer = QTimer(self)
        self._walk_timer.setSingleShot(True)
        self._walk_timer.setInterval(WALK_REST_MS)
        self._walk_timer.timeout.connect(self._open_walked_to)
        self.viewChanged.connect(self.sidebarChanged)
        # Connected before the window is, so nothing is handed the old groups.
        self.groupsChanged.connect(self._forget_groups)
        self._starting_timer = QTimer(self)
        self._starting_timer.setSingleShot(True)
        self._starting_timer.timeout.connect(lambda: self._set_starting(""))
        # A word said on one card, over its picture, for something done to
        # that card that leaves nothing else on screen, the way a copied
        # address does. Which card, and what it says.
        self._card_note_key = ""
        self._card_note = ""
        self._card_note_busy = False
        self._card_note_timer = QTimer(self)
        self._card_note_timer.setSingleShot(True)
        self._card_note_timer.timeout.connect(lambda: self._set_card_note("", ""))
        # A page being read again, said at the top of that page beside the
        # button that asked for it rather than at the foot of the window. Which
        # page, which part of it, and the words.
        self._page_reading = ("", "", "")
        self.viewChanged.connect(self.pageReadingChanged)
        # Which view a name was pressed in while its channel is looked up, so
        # an answer arriving after somebody has gone elsewhere does not pull
        # the window away from them.
        self._looking_from: tuple = ()
        self._looking_timer = QTimer(self)
        self._looking_timer.setSingleShot(True)
        self._looking_timer.timeout.connect(self._stop_channel_looking)
        # What the picture cache holds, as the line the settings page shows.
        # Empty until it has been measured, because walking the whole cache
        # directory is not free and nothing else needs the answer.
        self._cache_line = ""
        self._exhausted = False
        # The history view shows what YouTube says was watched, or what has
        # been listened to. One view, two lists, since they answer the same
        # question about two kinds of thing.
        self._history_music = False
        self._theme = None
        # Every view landed on, walked by the back and forward mouse buttons.
        # Seeded with the view the window opens on, so the first step back has
        # somewhere to land rather than one fewer place than was visited.
        self._nav = History((self._view_kind, self._view_id, self._view_channel,
                             self._view_playlist, self._music_list))
        # Raised while a remembered view is being restored. Without it the
        # replay would record itself as a fresh step and forward would never
        # be reachable. An explicit flag rather than comparing the view being
        # set against the one the record points at, since those are equal in
        # ordinary use as well.
        self._nav_replaying = False

        self._hide_watched = self._db.get_state("hide_watched", "1") == "1"
        self._live_collapsed = self._db.get_state("live_collapsed", "0") == "1"
        self._live_all = self._db.get_state("live_all", "0") == "1"
        self._panel_width = self._db.get_int("panel_width", 380)

        self._player.watched.connect(self._on_watched)
        self._player.left.connect(self._on_left)
        self._player.nowPlaying.connect(self._on_now_playing)
        self._player.moving.connect(self._on_mpv_moving)
        self._player.stopped.connect(self._on_player_stopped)
        self._player.failed.connect(self._on_player_failed)
        self._player.playlistChanged.connect(self._on_mpv_playlist)
        self._player.loopChanged.connect(self._on_mpv_loop)
        self._player.connectionChanged.connect(self._on_mpv_connection)
        if self._player.error:
            self._problems.append(self._player.error)
        # A music library that is too old fails inside itself, one press at a
        # time, and reads as a broken account. Said once on the way in, where
        # a person sees it without having to run the checks.
        from ..sources import ytmusic

        stale = ytmusic.too_old()
        if stale:
            self._problems.append(f"the music area needs a newer library, {stale}")
        # Asked a moment after the window is up, and on the pool rather than
        # here, since finding out runs a small program and neither launching
        # nor the interface may wait on it.
        self._challenge = _ChallengeProbe()
        self._challenge.answered.connect(self._on_challenge_answered)
        QTimer.singleShot(2000, lambda: QThreadPool.globalInstance().start(self._challenge))
        # Favourites that do not say who made them learn it, a little after
        # the window is up. Once each: an answer is kept, an empty one too.
        QTimer.singleShot(4000, self._name_favourite_makers)

        # A stream watched live is judged once it has ended, so the answer
        # arrives on the pass after the one that read its length.
        self._judge_finished_streams()
        self.reload()
        self._set_status(self._idle_status())

    # ---- properties ------------------------------------------------------

    def _get_status(self) -> str:
        return self._status

    def _get_busy(self) -> bool:
        return self._busy

    def _get_hide_watched(self) -> bool:
        return self._hide_watched

    def _get_problems(self) -> list:
        return list(self._problems)

    # A feed that did not answer is news, not a task. The endpoint replies to
    # a burst with a refusal rather than saying it is busy, it clears on its
    # own, and there is nothing whatever to do about it but wait. On the
    # banner it read as the application being broken, every time it was not,
    # so it is kept off it. It still reaches How things are, and the sidebar
    # carries a dot so it can be found without hunting for it.
    QUIET = "feed "

    def _get_loud_problems(self) -> list:
        return [p for p in self._problems if not p.startswith(self.QUIET)]

    def _get_feed_trouble(self) -> bool:
        return any(p.startswith(self.QUIET) for p in self._problems)

    def _get_view_kind(self) -> str:
        return self._view_kind

    def _get_view_id(self) -> int:
        return self._view_id

    def _get_can_go_back(self) -> bool:
        return self._nav.can_go_back()

    def _get_empty_hint(self) -> str:
        """What to say when the grid is empty. There are several different
        reasons for that and they need different answers."""
        if self._view_kind == PLAYLIST:
            return "This playlist is empty."
        if self._view_kind == RECOMMENDED:
            return "Nothing suggested yet.\nPress Fresh recommendations above."
        if self._view_kind == SEARCH and self._search_scope == "youtube":
            return f"YouTube found nothing for {self._search_text}."
        if self._view_kind == SEARCH:
            return (f"Nothing stored matches {self._search_text}.\n"
                    "Press Enter to search YouTube itself.")
        if self._view_kind == HISTORY:
            return "Nothing in your YouTube history yet."
        if self._view_kind == BOX:
            return ("This box is empty.\nRight click any video and put it in here.")
        if self._view_kind == CHANNEL and self._channel_tab == "members":
            # This half only exists once something has been read into it, so
            # an empty one means the button was switched off and everything
            # read before was watched or hidden rather than nothing being here.
            return "Nothing here from this channel's members tab."
        if self._view_kind == CHANNEL:
            return "No videos stored for this channel yet.\nPress Refresh."
        counts = self._db.counts()
        if not counts["channels"]:
            return ("Nothing here yet.\nFollow a channel with the plus beside Channels, "
                    "then press Refresh.")
        if self._view_kind == GROUP:
            shows = self._db.group_shows(self._view_id)
            if shows != GROUP_SHOWS_ALL:
                # Reading half of a group that does have rows in the other
                # half. Saying it has no channels would be a lie, and the way
                # out is the row of buttons above rather than managing it.
                found = next((row for row in self._db.groups()
                              if row["id"] == self._view_id), None)
                if found and found["members"]:
                    what = ("streams" if shows == GROUP_SHOWS_STREAMS else "videos")
                    return (f"No {what} in this group.\n"
                            "Press All above to see everything in it.")
            return ("This group has no channels in it yet.\n"
                    "Right click the group and manage it, or right click a video.")
        if not len(self._db.channels(platform="youtube")):
            return ("Only Twitch channels are followed so far.\n"
                    "A Twitch channel shows in the live bar while it streams and "
                    "puts no rows here.\nFollow a YouTube channel to fill the feed.")
        if not counts["videos"]:
            return "No videos stored yet.\nPress Refresh to fetch them."
        return "Everything here is watched.\nTurn off Hide watched to see it again."

    # ---- the one thing to do about an empty page -------------------------

    # An empty page said what was wrong and left the doing to be found. The
    # sentence names it, so the page may as well carry it. The key says which
    # act it is and the window performs it, since some of them are windows of
    # its own rather than anything here.
    EMPTY_ACTIONS = {
        "recommend": "Fresh recommendations",
        "youtube": "Search YouTube",
        "history": "Read it again",
        "refresh": "Refresh",
        "import": "Import subscriptions",
        "group": "Manage this group",
    }

    def _get_empty_action(self) -> str:
        if self._view_kind in (PLAYLIST, BOX):
            return ""
        if self._view_kind == RECOMMENDED:
            return "recommend"
        if self._view_kind == SEARCH:
            return "" if self._search_scope == "youtube" else "youtube"
        if self._view_kind == HISTORY:
            return "" if self._history_music else "history"
        if self._view_kind == CHANNEL:
            return "refresh"
        if not self._db.counts()["channels"]:
            return "import"
        if self._view_kind == GROUP:
            found = next((row for row in self._db.groups() if row["id"] == self._view_id), None)
            return "refresh" if found and found["members"] else "group"
        return "refresh"

    def _get_empty_action_text(self) -> str:
        return self.EMPTY_ACTIONS.get(self._get_empty_action(), "")

    status = Property(str, _get_status, notify=Signals.statusChanged)
    busy = Property(bool, _get_busy, notify=Signals.busyChanged)
    hideWatched = Property(bool, _get_hide_watched, notify=Signals.hideWatchedChanged)
    problems = Property("QVariantList", _get_problems, notify=Signals.problemsChanged)
    loudProblems = Property("QVariantList", _get_loud_problems, notify=Signals.problemsChanged)
    feedTrouble = Property(bool, _get_feed_trouble, notify=Signals.problemsChanged)
    emptyHint = Property(str, _get_empty_hint, notify=Signals.emptyHintChanged)
    emptyAction = Property(str, _get_empty_action, notify=Signals.emptyHintChanged)
    emptyActionText = Property(str, _get_empty_action_text, notify=Signals.emptyHintChanged)
    notice = Property(str, lambda self: self._notice, notify=Signals.noticeChanged)
    startingKey = Property(str, lambda self: self._starting_key, notify=Signals.startingChanged)
    cardNoteKey = Property(str, lambda self: self._card_note_key, notify=Signals.cardNoteChanged)
    cardNote = Property(str, lambda self: self._card_note, notify=Signals.cardNoteChanged)
    cardNoteBusy = Property(bool, lambda self: self._card_note_busy, notify=Signals.cardNoteChanged)

    def _set_page_reading(self, kind: str = "", part: str = "", words: str = "") -> None:
        """Say that a page is being read again, or stop saying it."""
        if (kind, part, words) != self._page_reading:
            self._page_reading = (kind, part, words)
            self.pageReadingChanged.emit()

    def _stop_page_reading(self, kind: str, part: str = "") -> None:
        """The answer for one page came, whichever way it came. Naming the
        part leaves the words up while another one of that kind is read."""
        if self._page_reading[0] == kind and part in ("", self._page_reading[1]):
            self._set_page_reading()

    def _get_page_reading(self) -> str:
        """The words, only while the page they belong to is the one open.

        Kept while another page is looked at, so coming back to one still being
        read says so again. A history has two halves read by two different
        things, and a playlist is only the one it was read for.
        """
        kind, part, words = self._page_reading
        if not words or kind != self._view_kind:
            return ""
        if kind == HISTORY and part != ("music" if self._history_music else "videos"):
            return ""
        if kind == PLAYLIST and part != self._view_playlist:
            return ""
        return words

    pageReading = Property(str, _get_page_reading, notify=Signals.pageReadingChanged)

    @Slot()
    def tickPageReading(self) -> None:
        """Say the page reading again, so an age on screen keeps up with the
        clock while the page stays open."""
        self.pageReadingChanged.emit()

    def _here(self) -> tuple:
        return (self._view_kind, self._view_id, self._view_channel, self._view_playlist)

    viewKind = Property(str, _get_view_kind, notify=Signals.viewChanged)
    viewId = Property(int, _get_view_id, notify=Signals.viewChanged)
    viewPlaylist = Property(str, lambda self: self._view_playlist, notify=Signals.viewChanged)
    canGoBack = Property(bool, _get_can_go_back, notify=Signals.navChanged)

    def _get_scroll_rows(self) -> float:
        return self._cfg.scroll_rows_per_notch

    scrollRowsPerNotch = Property(float, _get_scroll_rows, constant=True)

    def _set_status(self, text: str) -> None:
        if text != self._status:
            self._status = text
            self.statusChanged.emit()

    def _set_busy(self, value: bool) -> None:
        if value != self._busy:
            self._busy = value
            self.busyChanged.emit()

    def _idle_status(self) -> str:
        counts = self._db.counts()
        return (f"{counts['channels']} channels, {counts['videos']} videos, "
                f"{counts['watched']} watched")

    @Slot(str)
    def pictureMissing(self, ext_id: str) -> None:
        """A thumbnail answered 404, which means the video behind it is gone.

        Connected to the image cache's reporter, which emits from the pool
        thread the pictures are fetched on, so this arrives queued and the
        writing happens here on the window's own thread.

        The row is marked rather than deleted, and only a row that was not
        marked already redraws anything.
        """
        if self._db.mark_unavailable(ext_id):
            self._loss_timer.start()

    # ---- the current view ------------------------------------------------

    @Slot()
    def reload(self, in_place: bool = False) -> None:
        """The view read again. In place is the same list read after a change
        to it, which keeps the grid where it is if rows only went."""
        # Fired unconditionally, not only from the playlist branch below, so
        # the foot of the list clears the moment the view moves on rather than
        # keeping a stale count from whichever playlist was open before.
        self.playlistSkippedChanged.emit()
        # A channel page and a box both ignore the hide watched toggle. The
        # channel page is meant to show everything that channel has, and a box
        # was hand picked, so hiding half of it would be surprising.
        if self._view_kind in (MUSIC, DEBUG, SETTINGS, MUSIC_SETTINGS, NOWPLAYING, WATCHING,
                               COMPANION):
            # These draw their own page and the grid is hidden behind them, so
            # the rows in it are nobody's business. Emptying it cost a query
            # that could only answer nothing, and a walk along the sidebar
            # emptied and refilled it once per row, throwing away rows the
            # grid was still building each time.
            self.emptyHintChanged.emit()
            self._count_groups_again()
            self.boxesChanged.emit()
            return
        if self._view_kind == SEARCH and self._search_scope == "youtube":
            # Results from YouTube are not stored anywhere. They are joined to
            # what is known here so a channel already followed keeps its icon.
            # What was watched is read again each time, since these rows are
            # held here and a video marked while they are on screen has to say
            # so on its card.
            seen = self._db.watched_among([row["key"] for row in self._web_results])
            for row in self._web_results:
                row["watched"] = row["key"] in seen
            self._model.show(self._web_results)
            self.emptyHintChanged.emit()
            return
        if self._view_kind == PLAYLIST:
            # A playlist keeps the order somebody put it in, which is why it
            # is not sorted by date like the feed.
            self._model.show(self._db.playlist_items(self._view_playlist))
            self.emptyHintChanged.emit()
            return
        if self._view_kind == HISTORY and self._history_music:
            self._model.show(self._db.music_history())
            self.emptyHintChanged.emit()
            return
        if self._view_kind in (RECOMMENDED, HISTORY):
            # Both come from YouTube rather than from the feed, and are shaped
            # the same so one grid draws them. Nothing here is a video you
            # follow.
            kind = self._db.RECOMMENDED if self._view_kind == RECOMMENDED else self._db.HISTORY
            self._model.show(self._db.cached(kind))
            self.emptyHintChanged.emit()
            return
        # A search and the history both ignore the hide watched toggle. A
        # search is asking for one particular thing, and hiding the watched
        # half of the history would leave nothing at all.
        honour_toggle = self._view_kind in (ALL, GROUP)
        # A channel's videos and its streams are two halves of one page, so
        # each half asks for its own rows. Nowhere else says anything here: a
        # stream of a channel you follow belongs in what you follow.
        streams = None
        if self._view_kind == CHANNEL and self._channel_tab in ("videos", "streams"):
            streams = self._channel_tab == "streams"
        # A group is read the same way, from what that group was last told to
        # show. A feed or a box still says nothing here and holds both: a
        # stream of a channel you follow belongs in what you follow.
        if self._view_kind == GROUP:
            shows = self._db.group_shows(self._view_id)
            if shows != GROUP_SHOWS_ALL:
                streams = shows == GROUP_SHOWS_STREAMS
        # The members half is asked for by name. Everywhere else leaves those
        # rows out, since for almost every channel they cannot be opened.
        members = self._view_kind == CHANNEL and self._channel_tab == "members"
        self._model.reload(
            hide_watched=self._hide_watched and honour_toggle,
            group_id=self._view_id if self._view_kind == GROUP else None,
            box_id=self._view_id if self._view_kind == BOX else None,
            channel_key=self._view_channel if self._view_kind == CHANNEL else None,
            query=self._search_text if self._view_kind == SEARCH else None,
            streams=streams,
            # A group holds them too, while the button is on. That rule lives
            # in the query beside the one that keeps them out of everywhere
            # else, so no caller can forget half of it.
            members=members,
            in_place=in_place,
        )
        self.emptyHintChanged.emit()
        self._count_groups_again()
        self.boxesChanged.emit()

    def _set_starting(self, key: str, clear_after_s: float = 30.0) -> None:
        """Say which item is on its way to mpv.

        Handing a URL over takes a few seconds, and until mpv has a window
        there is nothing on screen to say the press landed. It is said on the
        thing that was pressed rather than in a corner, so the answer is where
        the eye already is.
        """
        self._starting_timer.stop()
        if self._starting_key != key:
            self._starting_key = key
            self.startingChanged.emit()
        if key and clear_after_s > 0:
            self._starting_timer.start(int(clear_after_s * 1000))

    def _set_card_note(self, key: str, text: str, clear_after_s: float = 3.0,
                       busy: bool = False) -> None:
        """Say something on the card it happened to, and stop saying it.

        The same place and the same shape as the word that a video is starting,
        since both answer a press whose result is otherwise invisible, and the
        eye is still on the card that was pressed. Busy is something still
        going on, drawn with the turning mark rather than the one that says
        it is done.
        """
        self._card_note_timer.stop()
        if (key, text, busy) != (self._card_note_key, self._card_note, self._card_note_busy):
            self._card_note_key = key
            self._card_note = text
            self._card_note_busy = busy
            self.cardNoteChanged.emit()
        if key and text and clear_after_s > 0:
            self._card_note_timer.start(int(clear_after_s * 1000))

    def _set_notice(self, text: str, clear_after_s: float = 0) -> None:
        """Say what is happening, and stop saying it when it stops.

        A fallback timer clears it, because the thing being waited for can
        fail to arrive at all. mpv may never report a file, and a line that
        never goes away is worse than no line.
        """
        if text != self._notice:
            self._notice = text
            self.noticeChanged.emit()
        self._notice_timer.stop()
        if text and clear_after_s:
            self._notice_timer.start(int(clear_after_s * 1000))

    def _set_view(self, kind: str, view_id: int = -1, channel_key: str = "",
                  playlist_id: str = "", music=KEEP_MUSIC) -> None:
        # Wherever the wheel was on its way to, this is where it goes.
        walking, self._walk_to = self._walk_to is not None, None
        # Only music has a place inside it. A route in that names no list
        # means wherever music was left, so reaching it from the sidebar shows
        # the list that was open rather than throwing it away.
        if kind != MUSIC:
            music = None
        elif music is KEEP_MUSIC:
            music = self._music_list
        showing = self._music_list if self._view_kind == MUSIC else None
        if (kind, view_id, channel_key, playlist_id, music) == (
                self._view_kind, self._view_id, self._view_channel,
                self._view_playlist, showing):
            if walking:
                self.sidebarChanged.emit()
            return
        left_search = self._view_kind == SEARCH and kind != SEARCH
        self._view_kind = kind
        self._view_id = view_id
        self._view_channel = channel_key
        self._view_playlist = playlist_id
        if kind == MUSIC:
            self._music_list = music
        # Below the guard above, which returns before this on a view that is
        # already showing, so setting the same view twice is one entry rather
        # than two. The words come along for a search only, and only as
        # something to restore, never as part of what makes a view itself.
        if not self._nav_replaying and self._nav.record(
                (kind, view_id, channel_key, playlist_id, music),
                self._search_text if kind == SEARCH else ""):
            self.navChanged.emit()
        if left_search:
            # Going anywhere else ends the search, so the words go with it
            # rather than sitting in the box describing a view you left.
            self._search_text = ""
            self._search_scope = "stored"
            self._search_filters = search_source.Filters()
            # The results themselves are kept. The panel follows what mpv is
            # playing, and that can well be a result you found and then walked
            # away from.
            self.searchEnded.emit()
        self.viewChanged.emit()
        # Arriving somewhere else, which is what the window draws a movement
        # for. Its own signal rather than viewChanged, which a dozen other
        # things raise, and never raised by walking between the halves of one
        # page, since that movement is a sideways one of its own.
        self.viewArrived.emit()
        # Which half of a group is showing belongs to the group, so arriving
        # on a different one is the moment the row of buttons is wrong.
        self.groupShowsChanged.emit()
        # The line above the suggestions is about that page, and arriving on it
        # is one of the two moments it can be wrong.
        self.recommendedChanged.emit()
        # The bar above a playlist is about which playlist, so it is wrong the
        # moment the view moves and right again here.
        self.playlistViewChanged.emit()
        self.reload()
        # Work a view needs on entry happens here, so every way of reaching it
        # behaves the same. It used to hang off the sidebar row, and the wheel
        # then landed on an empty page.
        if kind == MUSIC:
            if not self._shelves:
                self.loadHome()
            self._show_music_list(music)
        # Walking back or forward lands on a channel without going through
        # the opener, so nothing was reading the music half again and it sat
        # there showing the songs of the channel before it.
        if kind == CHANNEL and self._channel_tab == "music":
            self._fetch_channel_music()
        if kind == DEBUG and not self._checks:
            self.runChecks(True)
        if kind == SETTINGS and not self._cache_line:
            self.measureCache()
        if kind == RECOMMENDED:
            self._exhausted = False
            self._fetch_recommended()
        if kind == HISTORY:
            self._exhausted = False
            if self._history_music:
                self._read_music_history()
            else:
                self._fetch_history()
        if kind == PLAYLIST:
            self._fetch_playlist_items(playlist_id)
        if kind == COMPANION:
            self._companion_arrive()
        if kind == NOWPLAYING:
            self._read_now_tab()
        if kind == WATCHING:
            self._read_watch_tab()

    def _name_of_view(self, view) -> str:
        """What to call a view in a sentence, from the record of it.

        Read from the history rather than written next to each button, since a
        label that names a fixed parent goes wrong the moment a view gains a
        second way in, which is exactly what happened with the music page.
        """
        kind, view_id, channel_key, playlist_id, _music = view
        if kind == GROUP:
            found = next((g for g in self._db.groups() if g["id"] == view_id), None)
            return found["name"] if found else "the group"
        if kind == BOX:
            found = next((box for box in self._db.boxes() if box["id"] == view_id), None)
            return found["name"] if found else "the box"
        if kind == PLAYLIST:
            found = self._db.playlist(playlist_id) if playlist_id else None
            return found["title"] if found else "the playlist"
        if kind == CHANNEL:
            found = self._db.channel(channel_key) if channel_key else None
            return (found["title"] if found and found["title"] else "the channel")
        return {
            ALL: "the feed", MUSIC: "music", HISTORY: "history",
            RECOMMENDED: "suggestions", SEARCH: "the search",
            SETTINGS: "settings", DEBUG: "how things are",
            MUSIC_SETTINGS: "music settings", COMPANION: "the companion",
            NOWPLAYING: "what is playing", WATCHING: "the video",
        }.get(kind, "the feed")

    def _get_back_label(self) -> str:
        """What the back button in a view should call itself."""
        entry = self._nav.previous()
        if entry is None:
            return ""
        return f"Back to {self._name_of_view(entry.view)}"

    backLabel = Property(str, _get_back_label, notify=Signals.navChanged)

    @Slot()
    def goBack(self) -> None:
        """One view back, the way a browser's back button walks."""
        self._walk(self._nav.back())

    @Slot()
    def goForward(self) -> None:
        """Back towards where walking back came from."""
        self._walk(self._nav.forward())

    def _walk(self, entry) -> None:
        """Show a remembered view without recording it as a new one.

        A search is put back with the words it was made with, and always
        against what is stored rather than against YouTube. The results of a
        web search are held in memory and a later search replaces them, so
        restoring that scope could show one search's results under another
        search's words. Pressing Enter asks YouTube again.
        """
        if entry is None:
            return
        self._nav_replaying = True
        try:
            if entry.view[0] == SEARCH:
                self._search_text = entry.search_text
                self._restore_kept_search()
            self._set_view(*entry.view)
        finally:
            self._nav_replaying = False
        if entry.view[0] == SEARCH:
            # After the view has moved, so the box refilling itself lands on a
            # search that is already showing and is dropped by the guard in
            # search() rather than starting one.
            self.searchRestored.emit(self._search_text)
        self.navChanged.emit()

    def _sidebar_playlists(self) -> list[dict]:
        """Both playlist lists as one, in the order the sidebar draws them.

        The wheel walks positions rather than ids, since the ids are long
        strings and the walk is about order, so the ones kept off a channel
        page have to be counted here or the wheel stops at the last of yours
        and never reaches them.
        """
        return self._db.playlists() + self._db.playlists(origin="channel")

    def _places(self) -> list[str]:
        """The window's own pages, as the top of the sidebar draws them: the
        companion only while videos go to mpv, and the way back to the video
        in the window while one is queued there. That one last, so no other
        moves when it comes and goes."""
        places = [ALL, RECOMMENDED]
        if not self._get_videos_in_weave():
            places.append(COMPANION)
        places += [HISTORY, MUSIC]
        if self._video is not None and self._video.hasQueue:
            places.append(WATCHING)
        return places

    places = Property("QVariantList", _places, notify=Signals.placesChanged)

    @Slot(int)
    def openPlace(self, number: int) -> None:
        """One of them by its place from the top, counted from one, which is
        what Ctrl and a number ask for."""
        places = self._places()
        if 1 <= number <= len(places):
            self._set_view(places[number - 1], -1)

    def _selectable(self) -> list[tuple[str, int]]:
        """Everything the sidebar offers, in the order it is drawn.

        The order has to match the sidebar exactly. When the playlists moved
        below the boxes and this did not, the wheel walked straight past the
        boxes and landed in the playlists, which is not where the eye was.
        A channel page is not in here because it is not reachable from the
        sidebar.
        """
        entries: list[tuple[str, int]] = [(kind, -1) for kind in self._places()]
        entries.extend((GROUP, int(row["id"])) for row in self._get_groups() if row["id"] >= 0)
        entries.extend((BOX, int(row["id"])) for row in self._db.boxes())
        entries.extend((PLAYLIST, index) for index, _ in enumerate(self._sidebar_playlists()))
        # Last, because these two are drawn at the foot of the panel rather
        # than among the lists that are yours.
        entries.append((DEBUG, -1))
        entries.append((SETTINGS, -1))
        return entries

    @Slot(int)
    def stepSelection(self, delta: int) -> None:
        """Move up or down the sidebar. From a channel page this lands on All
        going one way and on the last entry going the other, since a channel
        page has no place in the list.

        Only the mark moves. The page is opened once the wheel rests, so the
        ones passed on the way are neither built nor asked for, and do not
        stand between here and there when walking back."""
        entries = self._selectable()
        if not entries:
            return
        playlists = [row["ext_id"] for row in self._sidebar_playlists()]
        kind, view_id, playlist_id = self._walk_to or (
            self._view_kind, self._view_id, self._view_playlist)
        if kind == PLAYLIST:
            # The walk carries a position rather than an id, since the ids are
            # long strings and the walk is about order.
            position = playlists.index(playlist_id) if playlist_id in playlists else 0
            current = (PLAYLIST, position)
        else:
            current = (kind, view_id)
        try:
            index = entries.index(current)
        except ValueError:
            index = 0 if delta > 0 else len(entries) - 1
        else:
            index = max(0, min(len(entries) - 1, index + (1 if delta > 0 else -1)))
        if entries[index] == current:
            # At an end of the list, where a wheel still turning must not put
            # off opening what it has reached.
            return
        kind, view_id = entries[index]
        if kind == PLAYLIST:
            self._walk_to = (PLAYLIST, -1, playlists[view_id])
        else:
            self._walk_to = (kind, view_id, "")
        self._walk_timer.start()
        self.sidebarChanged.emit()

    def _open_walked_to(self) -> None:
        # None when something else was opened since the wheel last turned.
        if self._walk_to is not None:
            kind, view_id, playlist_id = self._walk_to
            self._set_view(kind, view_id, "", playlist_id)

    sidebarKind = Property(
        str, lambda self: self._walk_to[0] if self._walk_to else self._view_kind,
        notify=Signals.sidebarChanged)
    sidebarId = Property(
        int, lambda self: self._walk_to[1] if self._walk_to else self._view_id,
        notify=Signals.sidebarChanged)
    sidebarPlaylist = Property(
        str, lambda self: self._walk_to[2] if self._walk_to else self._view_playlist,
        notify=Signals.sidebarChanged)

    @Slot(str)
    def hideVideo(self, key: str) -> None:
        """Take a card out of sight, wherever it was pressed.

        A card can spoil something, or simply be unpleasant to keep meeting,
        and the answer to that is to stop drawing it. It is not a deletion:
        the video keeps its place in any box it was put in by hand, keeps its
        watched mark, and the settings page offers every one of them back.

        The title and the picture go with it, because a suggestion or a search
        result is not a video this database holds and the next read of that
        list drops the row, which would leave nothing to offer back.
        """
        if not key:
            return
        row = self._card(key) or {}
        # The address without the wrapper the window reads it through. What is
        # stored is stored plain, or wrapping it again on the way back out
        # would throw it away.
        picture = plain_source(str(row.get("thumbnail") or ""))
        self._db.hide_video(key, str(row.get("title") or ""), picture or None)
        self._set_notice("Hidden. Settings has them all, to bring back.",
                         clear_after_s=6)
        self._set_status(f"hid {row.get('title', key)}")
        self.hiddenChanged.emit()
        self.reload()
        self.groupsChanged.emit()

    @Slot(str)
    def unhideVideo(self, key: str) -> None:
        """Put one back, from the settings page."""
        if not self._db.unhide_video(key):
            return
        self._set_status("brought a video back")
        self.hiddenChanged.emit()
        self.reload()
        self.groupsChanged.emit()

    @Slot()
    def unhideEverything(self) -> None:
        brought = self._db.unhide_all()
        if not brought:
            return
        self._set_notice(f"Brought back {brought} "
                         f"{'video' if brought == 1 else 'videos'}.", clear_after_s=5)
        self.hiddenChanged.emit()
        self.reload()
        self.groupsChanged.emit()

    def _get_hidden(self) -> list:
        return [{
            "key": row["key"],
            "title": row["title"] or row["key"],
            "channelTitle": row["channel_title"] or "",
            "thumbnail": qml_source(row["thumbnail_url"] or ""),
            # When it was put away. The list is in that order, so saying it
            # is what lets the order be read rather than taken on trust.
            "hiddenAgo": fmt.age_text(row["hidden_at"]),
        } for row in self._db.hidden_videos()]

    hiddenVideos = Property("QVariantList", _get_hidden, notify=Signals.hiddenChanged)
    hiddenCount = Property(int, lambda self: self._db.hidden_count(), notify=Signals.hiddenChanged)

    @Slot(int)
    def selectGroup(self, group_id: int) -> None:
        self._set_view(ALL if group_id < 0 else GROUP, group_id)

    @Slot(int)
    def selectBox(self, box_id: int) -> None:
        self._set_view(BOX, box_id)

    # ---- actions ---------------------------------------------------------

    @Slot()
    def refresh(self) -> None:
        """The button. Sweeps every subscription at once and asks the most
        overdue feeds, ignoring their intervals.

        The sweep is one call and it covers everything you are subscribed to,
        so pressing this does find whatever is new. What it does not do is ask
        several hundred feeds at once, because the endpoint on the other end
        is the same one either way.
        """
        self._start_poll(force_all=True)

    @Slot()
    def poll(self) -> None:
        """The timer. Takes only the channels actually due, so a large
        subscription list is spread out instead of arriving as one burst."""
        self._start_poll(force_all=False)

    def _start_poll(self, force_all: bool) -> None:
        if self._busy:
            return
        self._problems = [p for p in self._problems if not p.startswith("feed ")]
        self.problemsChanged.emit()
        self._set_busy(True)
        self._set_status("refreshing")
        self._poller = FeedPoller(self._db, self._cfg, force_all, self)
        self._poller.progress.connect(
            lambda phase, done, total: self._set_status(
                f"{phase} {done} of {total}" if total > 1 else phase))
        self._poller.failure.connect(self._on_poll_failure)
        self._poller.finished_poll.connect(self._on_poll_finished)
        self._launch(self._poller)

    @Slot(str)
    def copyLink(self, key: str) -> None:
        """Put the address of a video on the clipboard.

        Inside a playlist the list travels with it, so whoever opens the
        address lands in the list at that video, which is what the address in
        a browser's own bar would have been.
        """
        row = self._card(key)
        if not row and self._companion_card(key) is not None:
            row = {"url": ids.watch_url("youtube", key.split(":", 1)[1])}
        if not row:
            return
        url = row["url"]
        if self._view_kind == PLAYLIST and self._view_playlist \
                and not key.startswith("twitch:") \
                and self._model.row_for_key(key) is not None:
            url = ids.playlist_watch_url(key.split(":", 1)[1], self._view_playlist)
        QGuiApplication.clipboard().setText(url)
        self._set_status("address copied")
        # On the card that was shared, the way a video starting is said on the
        # card that was pressed, since a copy is just as invisible and the eye
        # is still there rather than at the foot of the window.
        self._set_card_note(key, COPIED_NOTE)

    @Slot(str)
    def markWatched(self, key: str) -> None:
        self._db.set_watched(key, None, "manual")
        self.reload()
        self._say_watched(key)

    @Slot(str)
    def markUnwatched(self, key: str) -> None:
        self._db.clear_watched(key)
        self.reload()
        self._say_watched(key)

    def _say_watched(self, key: str) -> None:
        """The panel's menu offers the other of the two marks, so it has to
        hear about this one."""
        if key == self._detail_key:
            self.detailChanged.emit()

    @Slot(bool)
    def setHideWatched(self, value: bool) -> None:
        if value == self._hide_watched:
            return
        self._hide_watched = value
        self._db.set_state("hide_watched", "1" if value else "0")
        self.hideWatchedChanged.emit()
        self.reload()

    @Slot(str, "QVariantMap")
    def traceMark(self, event: str, fields: dict) -> None:
        """A step in the window worth a line in the trace, for what only the
        window sees, like where a carried row was taken and when its list
        began to scroll."""
        trace.mark(event, **{str(name): value for name, value in (fields or {}).items()})

    def _launch(self, thread) -> bool:
        """Start a background thread, unless the application is going away.

        Cancelling the running threads is not enough on its own. A timer that
        was already due can fire after the shutdown has finished, start a
        fresh thread, and Qt then aborts the process when it destroys a live
        QThread. So starting is refused once shutdown has begun.

        Every worker is parented to this object so Qt owns its lifetime, and
        without the reaping below each one would then be kept until the window
        closed. A poll a minute and a live check every ninety seconds add up
        over an evening, so a finished worker is let go and the attribute that
        held it is cleared.
        """
        if self._stopping:
            return False
        self._threads.add(thread)
        thread.finished.connect(self._reap, Qt.ConnectionType.QueuedConnection)
        # A worker that died on an exception nobody expected says so through
        # this, and the flag that was raised for it is put down again. The
        # worker itself is captured rather than read off sender(), since this
        # runs before the reaper has cleared the attribute that holds it.
        crashed = getattr(thread, "crashed", None)
        if crashed is not None:
            crashed.connect(lambda message, worker=thread:
                            self._on_worker_crashed(worker, message))
        thread.start()
        return True

    @staticmethod
    def _at_it(worker) -> bool:
        return worker is not None and worker.isRunning()

    def _instead(self, name: str, worker, about: object = None) -> bool:
        """Start this worker in the place of the one under that name.

        The newest press is the one that is wanted. Refusing it because an
        older one was still running is how a second song pressed within the
        three seconds a station takes did nothing at all, and how a list or a
        search was never asked for and the page went on showing the one before.

        What the older one still says is not listened to, see `_while`.
        """
        worker.about = about
        older = getattr(self, name)
        setattr(self, name, worker)
        if self._at_it(older):
            older.cancel()
        return self._launch(worker)

    def _asking(self, name: str, about: object) -> bool:
        """Whether that worker is at it for this very thing."""
        worker = getattr(self, name)
        return self._at_it(worker) and worker.about == about

    def _while(self, name: str, worker, slot):
        """That slot, for as long as the worker is the one under that name."""
        return lambda *said: slot(*said) if getattr(self, name) is worker else None

    def _on_worker_crashed(self, worker, message: str) -> None:
        """A worker stopped on an exception it never expected.

        Every worker raises some flag in here while it runs, and every one of
        them used to lower it only on its own success or failure signal. An
        exception that escaped emitted neither, so the window sat saying
        "working" for the rest of the evening with nothing working. This is
        the one place that knows which flag belongs to which worker, and it
        lowers the right one before saying what happened.
        """
        name = type(worker).__name__
        line = f"{name} stopped on an error, {message}"
        if worker is self._poller:
            self._set_busy(False)
        elif worker is self._importer:
            self._set_import("failed", line)
        elif worker is self._adder:
            self._on_channel_failed(message)
            return
        elif worker is self._details:
            self._next_details()
        elif worker in (self._searcher, self._recommended, self._history):
            self._loading_more = False
            self._set_notice("")
            self._stop_page_reading(RECOMMENDED if worker is self._recommended else HISTORY)
        elif worker is self._music_history:
            self._stop_page_reading(HISTORY)
        elif worker in (self._search, self._tracks, self._station):
            self._searching = False
            self.musicChanged.emit()
        elif worker is self._detail:
            self._detail_loading = False
            self.detailChanged.emit()
        elif worker in (self._now_side, self._now_detail):
            self._now_busy = ""
            self.nowChanged.emit()
        elif worker is self._watch_detail:
            self._watch_detail = None
            self._watch_busy = ""
            self.watchSideChanged.emit()
        elif worker is self._artist_music:
            self._channel_music_busy = False
            self.channelTabChanged.emit()
        elif worker is self._channel_lists:
            self._channel_playlists_busy = False
            self.channelTabChanged.emit()
        elif worker is self._link_facts:
            if self._preview:
                self._preview = dict(self._preview, loading=False)
                self.linkPreviewChanged.emit()
        elif worker is self._link_target:
            self._stop_channel_looking()
        elif worker is self._listen_reporter:
            # Holds no flag. The next song waiting is told on its own finish,
            # which a crash still emits.
            pass
        elif worker is self._companion_fetch:
            self._companion_state = "failed"
            self._companion_why = "something went wrong while asking"
            self.companionChanged.emit()
        elif worker is self._playlist_maker:
            self._making_playlist = ""
            self._making_rows = []
            self._set_notice("")
            self.musicBoxesChanged.emit()
        elif worker is self._members_check:
            self._pending_members = None
            self._set_card_note("", "")
        elif worker is self._artist_open:
            # The words beside the pointer are this worker's, so they come
            # down here like any other flag.
            self._stop_channel_looking()
        elif worker is self._cache_job:
            self._end_cache_job()
        elif worker is self._twitch:
            self._twitch_status = f"Twitch login failed, {message}"
            self.twitchChanged.emit()
        elif worker in (self._checkup, self._playlists, self._reporter):
            self._set_notice("")
        elif worker in self._playlist_items.values():
            self._set_notice("")
            self._stop_page_reading(PLAYLIST)
            self._boxes_after_read -= {playlist_id for playlist_id, reading
                                       in self._playlist_items.items() if reading is worker}
        elif worker is self._channel_members:
            # The button was pressed and nothing came of it, so it goes back
            # to off rather than sitting on with an empty half behind it.
            self._db.set_members_wanted(self._members_channel, False)
            self._set_notice("")
            self.viewChanged.emit()
        elif worker is self._stream_check:
            # The press it was asked about is dropped rather than played on a
            # guess, and the card stops saying it is on its way.
            self._pending_play = None
            self._set_starting("")
        elif worker is self._lengths:
            # Holds no flag: it is background work nothing is waiting on, and
            # the channel it stopped on is left unstamped so it comes round
            # again. Named here all the same, because the inventory test
            # insists every worker with a handle on the bridge is.
            pass
        self._problems.append(line)
        self.problemsChanged.emit()
        self._set_status(line)

    @Slot()
    def _reap(self) -> None:
        """A worker has finished. Forget it everywhere and let Qt delete it.

        Runs on this object's thread through a queued connection, after the
        worker's own thread has stopped, which is the one moment a QThread
        may be deleted. Deleting it later rather than now is the idiom Qt
        documents for exactly this.
        """
        thread = self.sender()
        done = [thread] if thread is not None else [
            worker for worker in self._threads if worker.isFinished()]
        for worker in done:
            self._threads.discard(worker)
            for name, value in list(vars(self).items()):
                if value is worker:
                    setattr(self, name, None)
                # And out of anything holding several of them. A worker kept
                # in a dictionary was missed by the line above, and the entry
                # outlived the object Qt deleted a moment later, so the next
                # look at it asked a deleted C++ object whether it was still
                # running and raised. That raise came out through whatever had
                # set the song playing -- a press in the queue, among others --
                # and took the rest of that press with it.
                elif isinstance(value, dict):
                    for held in [k for k, v in value.items() if v is worker]:
                        del value[held]
            if worker in self._source_details:
                self._source_details.remove(worker)
            worker.deleteLater()

    def shutdown(self, timeout_ms: int = 15000) -> None:
        """Stop every background thread before Qt tears them down.

        Qt treats destroying a running QThread as fatal and aborts the whole
        process, so closing the window during a refresh used to crash on exit.
        All threads are cancelled first and then waited on, so they stop in
        parallel rather than one after another. This runs after the window is
        already gone, so any short wait here is invisible.

        What is waited for is what was launched and has not been reaped, so a
        worker added later is covered by being started the same way every
        other one is.
        """
        self._stopping = True
        if getattr(self, "_reminders", None) is not None:
            self._reminders.shutdown()
            self._waiting.leave()
            self._box.hide()
        alive = list(self._threads)
        for thread in alive:
            thread.cancel()
        for thread in alive:
            thread.wait(timeout_ms)
        chat = getattr(self, "_chat", None)
        if chat is not None:
            chat.shutdown()
        if self._video is not None:
            self._video.shutdown()
        if self._audio is not None:
            self._audio.shutdown()

    def _judge_finished_streams(self) -> None:
        """Mark the streams whose stopped position turned out to be most of
        them.

        Nothing is marked while a stream is live, so this is where a stream
        gets its answer: where playback stopped, over the length the recording
        ended up being. Where you joined and how long you sat there say
        nothing; the position you left at is the whole of it.

        mpv keeps that position itself, in the same resume file that draws the
        bar under a card, so there is nothing to record while watching.
        """
        rows = self._db.streams_to_judge()
        if not rows:
            return
        urls = {row["key"]: ids.watch_url(row["platform"], row["ext_id"]) for row in rows}
        found = mpv_progress.positions_for(list(urls.values()),
                                           self._model.watch_later_dir)
        marked = 0
        for row in rows:
            seconds = found.get(urls[row["key"]])
            if not seconds:
                continue
            share = min(1.0, seconds / row["duration_s"])
            if share >= self._cfg.watched_threshold:
                self._db.set_watched(row["key"], share, "mpv")
                marked += 1
        if marked:
            self._set_status(f"{marked} finished streams marked watched")

    def _on_watched(self, key: str, progress: float) -> None:
        self._db.set_watched(key, progress, "mpv")
        # Where it was left an earlier time, which its card would go on saying.
        self._db.forget_video_position(key)
        self.reload()
        self._say_watched(key)
        self._set_status(f"marked watched at {int(progress * 100)} percent")

    def _on_left(self, key: str, seconds: float, length: float) -> None:
        """mpv moved on from a video, or closed. Where it was is kept under the
        same rule as a video left in the window, and its card says so at once.
        One that got far enough to count as watched has no place to keep."""
        share = min(1.0, seconds / length)
        if share >= self._cfg.watched_threshold:
            self._db.forget_video_position(key)
        elif seconds >= RESUME_FROM_S:
            self._db.set_video_position(key, seconds, length)
            self._model.note_progress(key, share)

    def _on_challenge_answered(self, trouble: str) -> None:
        """What a signed in request is missing, said up front.

        Missing a runtime or the solver script, the feed still fills from RSS
        and everything past it fails, which reads as an account problem. The
        message names the package and the line that installs it, and empty
        means there is nothing to say.
        """
        if not trouble or trouble in self._problems:
            return
        self._problems.append(trouble)
        self.problemsChanged.emit()

    def _on_player_failed(self, message: str) -> None:
        # Nothing is starting after all, so the chip goes at once instead of
        # sitting on the card for half a minute.
        self._set_starting("")
        self._problems.append(message)
        self.problemsChanged.emit()
        self._set_status(message)

    def _on_poll_failure(self, source: str, message: str) -> None:
        self._problems.append(f"feed {source}: {message}")
        self.problemsChanged.emit()

    def _on_poll_finished(self, channels: int, touched: int, failures: int) -> None:
        self._set_busy(False)
        self._judge_finished_streams()
        self._fill_lengths()
        self.reload()
        # A round where nothing was due says nothing. The numbers were right
        # and the sentence was useless: a poll that finds no channel ready,
        # or one that arrives while the endpoint is being left alone, checked
        # nothing and changed nothing, and "0 channels checked, 0 rows
        # updated" reads as a failure rather than as a quiet minute.
        if not channels and not touched and not failures:
            return
        suffix = f", {failures} failed" if failures else ""
        self._set_status(f"{channels} channels checked, {touched} rows updated{suffix}")

    def _fill_lengths(self) -> None:
        """Close the gap RSS leaves in the lengths, a channel at a time.

        Off the end of a poll rather than on a timer of its own, so it can
        never run beside one and the requests stay counted together.
        """
        if not self._cfg.fill_lengths:
            return
        if self._at_it(self._lengths):
            return
        self._lengths = LengthFiller(self._db, self._cfg,
                                     self._cfg.length_channels_per_tick, self)
        self._lengths.filled.connect(self._on_lengths_filled)
        self._lengths.failed.connect(self._on_lengths_failed)
        self._launch(self._lengths)

    def _on_lengths_filled(self, rows: int, channels: int) -> None:
        if rows:
            self.reload()

    def _on_lengths_failed(self, message: str) -> None:
        # One channel's tabs not answering is not worth a banner. The channel
        # is left unstamped and comes round again.
        self._set_status(message)
