"""The single object QML talks to.

Keeping one bridge rather than exposing the database and the poller directly
means QML never makes a blocking call, and every action the interface can
trigger is listed in one place.

The current view is one piece of state rather than several independent filters,
because all, a group, a box and a channel page are mutually exclusive and
letting them be set separately would allow combinations with no meaning.
"""

from __future__ import annotations

import html
import json
import random
import time
from bisect import bisect_right
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import (Property, QObject, QRunnable, Qt, QThread, QThreadPool, QTimer, QUrl,
                            Signal, Slot)
from PySide6.QtGui import QDesktopServices, QGuiApplication

from .. import __version__
from .. import format as fmt
from .. import imagecache
from .. import palette, themes, trace
from .. import audio
from .. import browsers, cookies, ids
from .. import paths, tokens
from ..config import Config
from ..db import GROUP_SHOWS, GROUP_SHOWS_ALL, GROUP_SHOWS_STREAMS, Database
from ..imagecache import SECONDS_PER_DAY, live_source, plain_source, qml_source, square_source
from ..sources import flatlist
from ..sources import playlists as playlist_source
from ..sources import release as release_source
from ..sources import search as search_source
from ..sources import watchnext
from ..sources import progress as mpv_progress
from ..player.mpv import WRAPPER_NAME, Player
from ..player.waiting import Box, Waiting
from ..reminders import WAIT_FROM_S
from ..video import RESUME_FROM_S
from ..poller import (
    ChannelAdder,
    ChannelAvatarsFetcher,
    ChannelDetailsFetcher,
    Checkup,
    DetailFetcher,
    FeedPoller,
    HistoryImporter,
    ChannelFeedFetcher,
    ChannelMembersFetcher,
    ChannelPlaylistsFetcher,
    CompanionFetcher,
    FavouriteMakers,
    LinkFacts,
    LinkTarget,
    ImageCacheJob,
    ListenReporter,
    LiveWatcher,
    MembersCheck,
    MusicHistoryReader,
    MusicHome,
    MusicSearch,
    QueueNamer,
    LengthFiller,
    OwnerFetcher,
    PlaylistItemsFetcher,
    ReportWriter,
    PlaylistMaker,
    PlaylistsFetcher,
    RecommendationsFetcher,
    SearchFetcher,
    ArtistMusic,
    SongSide,
    SourceDetails,
    StreamCheck,
    SubsImporter,
    Suggester,
    TrackList,
    TwitchLogin,
    UpdateCheck,
)
from .feed_model import FeedModel
from .live_model import LiveModel
from .navigation import History, MusicList, TrackCache

ALL = "all"
MUSIC = "music"
GROUP = "group"
BOX = "box"
CHANNEL = "channel"
SEARCH = "search"
HISTORY = "history"
RECOMMENDED = "recommended"
PLAYLIST = "playlist"
DEBUG = "debug"
SETTINGS = "settings"
# The page that arranges the music page: its shelves, its boxes, what is kept.
MUSIC_SETTINGS = "musicSettings"
NOWPLAYING = "nowplaying"
# What YouTube puts beside the video mpv plays, with mpv's own playlist.
COMPANION = "companion"
# The page a video plays on when videos play in the window rather than in mpv.
WATCHING = "watching"

# Where a pressed video plays: handed to mpv, or played on a page in the window.
# Per machine, since it lives in the database: two screens make mpv's own
# window the natural place, one screen makes a page of the window it.
VIDEOS_IN_STATE = "videos_in"
IN_MPV, IN_WEAVE = "mpv", "weave"

# How long a set of recommendations is worth showing before asking for another,
# and how long a playlist's contents are trusted before reading them again.
RECOMMENDED_TRUST_S = 6 * 3600
PLAYLIST_TRUST_S = 6 * 3600
# What an artist has released changes about as often as a playlist does, and
# reading it costs a call per record, measured at eight seconds for a channel
# with fifteen of them. So what was read last time is drawn at once whatever
# its age, and only asked for again behind it once it is older than this.
# There is no ceiling on the showing: a catalogue from a week ago is a better
# answer than an empty page while sixteen calls are made.
CHANNEL_MUSIC_TRUST_S = 6 * 3600
# Shorter, because a history changes every time something is played.
HISTORY_TRUST_S = 30 * 60
# How long the wheel has to rest on a row of the sidebar before its page is
# opened. MEASURED, a page takes 20 to 70 ms to open, and a wheel turned
# quickly passes a row every 20 to 50, so opening each one on the way put the
# window seconds behind the hand.
WALK_REST_MS = 80
# How long a set of search results is worth showing before asking again, and
# how long the words are kept at all. Searching for the same thing twice is
# something a person does all the time, and it used to cost a request every
# time; the second ask is now free for most of a day. Kept far longer than
# that so the page has something to draw at once while a fresh set arrives,
# and so a search repeated next week is one request rather than one per page
# scrolled. What is not repeated in a month goes.
SEARCH_TRUST_S = 20 * 3600
SEARCH_KEEP_S = 30 * 86400

# How many channels may be waiting for their details at once. A page fetch each
# against the same budget as everything else, so opening a group of a hundred
# channels asks for the first of them and not for all hundred.
DETAILS_WAITING = 25

# How many results one page of a YouTube search or one more helping of
# recommendations asks for. Small enough to arrive quickly, since scrolling to
# the bottom is what asks for it.
PAGE = 24

# How long the shelves are trusted before being gathered again. They are a
# recommendation, not a fact, and they cost several seconds to fetch.
SHELF_LIFETIME_S = 6 * 3600

# A search of YouTube Music is a track list like any other, so it is a place
# with the same shape as one. Its own kind, since it is not one of the fetches
# TrackList knows.
MUSIC_SEARCH = "search"
MUSIC_SEARCH_LABEL = "Search results"

# Said on a press that cannot go anywhere. One wording for both the card and
# the headphone, since it is the same address being refused for the same
# reason.
MEMBERS_NOTICE = "that one is for members of the channel"

# Said on a card whose address was just put on the clipboard.
COPIED_NOTE = "Copied, ready to paste"
# The same, on a card of the live bar, whose picture has room for one word.
COPIED_LIVE_NOTE = "Copied"

# Said on a card marked for members while it is asked whether it still is, and
# what the press was for.
CHECKING_MEMBERS_NOTE = "Checking the membership"
WATCH = "watch"
LISTEN = "listen"

# Where the switch for telling YouTube Music what was heard is kept. Off by
# default, since it is the one write Weave can make to an account.
REPORT_LISTENS_STATE = "music_report_listens"
# Whether the suggestions under a search box come from the account or from
# nobody. Anything but "account" is anonymous, which is what a fresh copy does.
SUGGEST_STATE = "search_suggestions"
# The chip last picked on the companion page.
COMPANION_CHIP_STATE = "companion_chip"
# The chip last picked on the video's page in Weave, kept apart from the
# music's: a mix is what goes on after a song, and beside a video it is the
# whole of what YouTube suggests that is wanted first.
WATCH_CHIP_STATE = "watch_chip"

# Said beside the pointer while the channel behind a pressed name is looked up,
# and for how long at most.
LOOKING_WORDS = "Opening the channel"
LOOKING_LIMIT_S = 30
# How long the card says its address was copied.
COPIED_ON_CARD_S = 2.5
# Said beside the pointer while a playlist link is looked up.
OPENING_PLAYLIST = "Opening the playlist"
# How long a video handed to mpv may take to report itself and still be sent
# to the time its link asked for.
SEEK_ON_START_LIMIT_S = 60
# The lookup answered after somebody had already gone somewhere else.
CHANNEL_FOUND_LATE = "Found that channel. Press the name again to go there."

# What the channel page says after the members button has been pressed. Said
# there rather than only in the bar at the foot, because the bar clears itself
# and this is an answer about the page being looked at. Three answers, because
# there are three things that can be true and they want different words.
MEMBERS_NONE_YET = ("No membership videos on this channel at the moment.\n"
                    "Press Members again to look again later.")
MEMBERS_HELD = ("This membership is one your account holds, so these play "
                "like any other video.")
MEMBERS_NOT_HELD = ("These are behind a membership your account does not hold, "
                    "so they are listed but cannot be opened.")

# One shelf shown in full, which is where the tile at the end of a shelf goes.
# A place with the same shape as a track list, so the mouse buttons walk on and
# off it, but nothing is fetched for it. It is the shelf that is already held.
MUSIC_SHELF = "shelf"
# What the section of kept songs is called, in one place, because the
# arrangement of the sections is stored by title.
FAVORITES = "Favorites"
# The box the favourites are, which has no row of its own since everything
# about a favourite is in the history.
FAVORITES_BOX = 0

# Told apart from an explicit None, which is the shelves. A route into music
# that names no list means wherever music was left, which is what coming back
# to it did before a track list was a place of its own.
KEEP_MUSIC = object()


# How long an answer about the newest release is kept before asking again. A
# day, because a release is not published twice in an afternoon and the check
# is worth exactly one request.
UPDATE_INTERVAL_S = 24 * 60 * 60

# How recently a channel must have been asked for opening its page to ask
# again. The feed itself is cached for fifteen minutes on the other end, so
# anything shorter would spend a request to be told the same thing.
CHANNEL_FEED_TRUST_S = 15 * 60

# How long a channel's playlists tab is trusted. A day: a channel does not
# make a playlist every hour and reading the tab is a request.
CHANNEL_PLAYLISTS_TRUST_S = 24 * 60 * 60

# The pages of the walk through, counted from the welcome one, so the number
# reads as how far there is to go rather than as a page number.
WIZARD_LAST = 6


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


# What stands for the music where nobody sings: the music service's own mark
# for it, so a gap it marks and one it does not read the same.
REST = "\u266a"


def sung_at(lines: list, starts: list, seconds: float) -> dict:
    """The line being sung at this point of the song, and the one after it.

    `at` says which line that is, -1 before the first and one past the last
    once the last has ended, so a step to the next line can be told from a
    jump. A line with no words is music, said with the music service's mark.
    """
    at = bisect_right(starts, seconds) - 1
    if at >= 0 and at == len(lines) - 1 and seconds >= lines[at]["end"]:
        at = len(lines)
    now = lines[at]["text"] if 0 <= at < len(lines) else ""
    after = lines[at + 1]["text"] if at + 1 < len(lines) else ""
    return {"at": at, "now": now or REST, "next": after}


class Bridge(QObject):
    statusChanged = Signal()
    busyChanged = Signal()
    hideWatchedChanged = Signal()
    problemsChanged = Signal()
    emptyHintChanged = Signal()
    viewArrived = Signal()
    groupsChanged = Signal()
    playlistsChanged = Signal()
    playlistSkippedChanged = Signal()
    noticeChanged = Signal()
    searchEnded = Signal()
    # The words a search is being walked back onto, so the box can say what
    # the page on screen is answering. Sent after the view has moved, or the
    # box refilling itself would read as somebody typing them again.
    searchRestored = Signal(str)
    checksChanged = Signal()
    cacheChanged = Signal()
    hiddenChanged = Signal()
    videoQualityChanged = Signal()
    cookiesChanged = Signal()
    startingChanged = Signal()
    cardNoteChanged = Signal()
    pageReadingChanged = Signal()
    channelLookingChanged = Signal()
    reportListensChanged = Signal()
    # The suggestions under a search box, and where they come from.
    suggestionsChanged = Signal()
    linkPreviewChanged = Signal()
    updateChanged = Signal()
    wizardChanged = Signal()
    recommendedChanged = Signal()
    channelTabChanged = Signal()
    # Which half of a group is showing. Its own signal rather than
    # viewChanged, since pressing one of the three is not going anywhere.
    groupShowsChanged = Signal()
    playlistViewChanged = Signal()
    reportChanged = Signal()
    addChanged = Signal()
    importChanged = Signal()
    boxesChanged = Signal()
    viewChanged = Signal()
    # Which row of the sidebar is marked, which is the page showing except
    # while the wheel is on its way to another.
    sidebarChanged = Signal()
    liveChanged = Signal()
    twitchChanged = Signal()
    detailChanged = Signal()
    # Its own, and not detailChanged: every binding to what is shown in the
    # panel read it all again with each width, the description marked up
    # three dozen times a step.
    panelWidthChanged = Signal()
    nowChanged = Signal()
    videosInChanged = Signal()
    # The pages at the top of the sidebar are not the ones they were.
    placesChanged = Signal()
    waitingChanged = Signal()
    # A heading and the words of a reminder, for a box over a picture that
    # fills the screen.
    saidOverPicture = Signal(str, str)
    # The video playing in the window changed, or what is known about it grew.
    watchChanged = Signal()
    # What the tabs of its page show: the comments, and what is being read.
    watchSideChanged = Signal()
    # The line being sung, apart from everything else about the song, because
    # it changes every few seconds and nothing else on the page should be
    # read again when it does.
    nowLyricChanged = Signal()
    musicChanged = Signal()
    navChanged = Signal()
    favoritesChanged = Signal()
    musicBoxesChanged = Signal()
    # The companion page: what is beside the song, and mpv's playlist, apart
    # so a skip in mpv does not draw every tile again.
    companionChanged = Signal()
    companionQueueChanged = Signal()
    # Which tiles beside a video are in the queue they go into. Apart from the
    # tiles themselves, so a tile queued does not hand the grid a new list,
    # which takes it back to its top.
    tilesQueuedChanged = Signal()
    musicTabChanged = Signal()
    themesChanged = Signal()

    def __init__(self, db: Database, cfg: Config, model: FeedModel,
                 player: Player, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._db = db
        self._cfg = cfg
        self._model = model
        self._player = player

        self._poller: FeedPoller | None = None
        self._adder: ChannelAdder | None = None
        # References waiting to be resolved, as (ref, group id), and the group
        # the running one belongs to. Resolving is one at a time by design, and
        # before this a second reference typed while the first was in flight
        # was simply refused, which is felt as the window ignoring a paste.
        # A group id below zero is a plain follow, which goes into All.
        self._add_queue: list[tuple[Any, int]] = []
        self._adding = -1
        self._importer: SubsImporter | None = None
        self._history: HistoryImporter | None = None
        self._recommended: RecommendationsFetcher | None = None
        self._avatars: ChannelAvatarsFetcher | None = None
        self._playlists: PlaylistsFetcher | None = None
        self._playlist_items: dict[str, PlaylistItemsFetcher] = {}
        self._view_playlist = ""
        # Set once the window is going away, so nothing starts a new thread
        # after the shutdown has already waited for the old ones.
        self._stopping = False
        # Every worker that has been started and has not finished. Kept so
        # the shutdown knows exactly what to wait for, and so a finished one
        # can be let go rather than kept for the life of the window.
        self._threads: set = set()
        self._details: ChannelDetailsFetcher | None = None
        # Channels whose details are wanted and whose turn has not come, as
        # (key, ext id). A group can hold more channels than anyone would want
        # fetched at once, so the list is capped.
        self._details_queue: list[tuple[str, str]] = []
        self._live: LiveWatcher | None = None
        # Raised while a live check is in flight.
        self._live_checking = False
        # Nothing is shown in the live bar until the first check has answered.
        # Twitch takes a few seconds while YouTube is there at once, and a bar
        # that appears and then grows again a moment later looks broken.
        self._live_ready = False
        self._reminders = None
        self._waiting: Waiting | None = None
        self._box: Box | None = None
        # The cards of the live bar, changed where they stand on every check.
        self._live_model = LiveModel(self)
        # When the bar last asked for fresh frames. Held still while the bar
        # is rolled up, so a bar nobody can see fetches no pictures.
        self._live_frames_at = time.time()
        # Hidden streams drawn as well, faded, after the others. A look for the
        # moment rather than a setting, so it is not kept.
        self._live_show_hidden = False
        self.liveChanged.connect(self._refresh_live)
        self._twitch: TwitchLogin | None = None
        self._twitch_status = ""
        self._twitch_needs_login = False
        self._detail: DetailFetcher | None = None
        self._detail_key = ""
        # Dislikes for a video that is not in the videos table. Storing them
        # has nowhere to go there, and they are worth showing anyway.
        self._detail_dislikes: tuple[str, int] | None = None
        # Likes, the publish date and an exact view count for a video that is
        # not in the feed. They arrive with the comments, from the metadata
        # file that call already writes.
        # What the comments call said about the videos it was made for, by
        # key. The panel and the Now playing page each make one, so a single
        # slot let reading the song's comments wipe the panel's likes, date and
        # description. A few are kept, the newest last.
        self._detail_extra: dict[str, dict] = {}
        # What mpv is playing, so a time written in the panel's description is
        # something to press only while that is the video it belongs to.
        self._mpv_key = ""
        self._detail_comments: list = []
        self._detail_threads = 5
        self._detail_loading = False
        self._detail_closed = False
        # The Now playing page. It reads the same facts about the song as the
        # panel does about a video, through the same builder, but keeps its own
        # workers so that opening a tab here cannot disturb what the panel is
        # following.
        self._now_side: SongSide | None = None
        self._now_detail: DetailFetcher | None = None
        self._now_words: dict = {}
        self._now_comments: list = []
        # Whether the page is on its Recommended tab, which is what makes the
        # song playing the one whose recommendations are followed.
        self._now_rec_open = False
        # Which tab the page is on, so a new song, or the page opened again,
        # asks for what that tab shows.
        self._now_tab = "video"
        self._now_threads = 5
        self._now_busy = ""
        # Which tabs have been answered for the song playing. Kept here rather
        # than in the window, because only this side knows whether a press
        # actually started anything. The window used to mark a tab as asked and
        # then call, and a call made while another tab was still loading was
        # refused, leaving that tab marked as asked and permanently empty.
        self._now_read: set = set()
        # Which song everything beside it is about.
        self._now_song = ""
        # Where the words are, from the station answer, kept per song so that
        # opening the tab again spends nothing looking it up. With it, whether
        # their timing fits what plays.
        self._now_ids: dict = {}
        # The words line by line with when each is sung, and the line the
        # song is at. Empty when the words have no timing.
        self._now_lines: list = []
        self._now_starts: list = []
        self._now_lyric: dict = {}
        self._audio = None
        # The videos played in the window, given after construction like the
        # music. None until then, which is also what a harness has.
        self._video = None
        self._chat = None
        # A card whose next press goes the other way: "Play in mpv" in the
        # window's mode, "Play in Weave" in mpv's. Held by key, because a live
        # press is answered only after a question to YouTube.
        self._elsewhere_key = ""
        # Set while the page hands its video to mpv, when the window's player
        # stopping is not the video being over: mpv carries on with it, and
        # the music stays where it is until mpv is done.
        self._handing_to_mpv = False
        # The tabs of the video's page, kept apart from the music page's since
        # the two play different things at once.
        self._watch_tab = "video"
        self._watch_rec_open = False
        self._watch_on = ""
        self._watch_comments: list = []
        self._watch_threads = 5
        self._watch_busy = ""
        self._watch_detail = None
        self._results: list = []
        self._searching = False
        # The YouTube Music search in flight, one at a time.
        self._search: MusicSearch | None = None
        self._home: MusicHome | None = None
        # Filled the first time the cookie menu is looked at, dropped
        # when it is refreshed. Finding them reads every jar on the box.
        self._cookie_profiles: list | None = None
        self._shelves: list = []
        self._shelves_age = 0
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
        # Where the last report went, so the page can offer to open it.
        self._report_path = ""
        # The one that asks who made a video nothing here knows the owner of.
        self._owners = None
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
        # Where the next page of a YouTube search starts. Counted in the rows
        # YouTube sent, not the ones shown, since a filtered page loses a few.
        self._search_next = 1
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
        # Suggestions under a search box. Only the newest words typed are ever
        # asked about: while one answer is on its way the latest words wait,
        # and whatever was typed in between is never asked at all.
        self._suggester: Suggester | None = None
        self._suggest_wanted: tuple[str, str] | None = None
        self._suggest_asked: tuple[str, str] | None = None
        self._suggestions: list[str] = []
        self._suggestions_for = ""
        self._checkup: Checkup | None = None
        self._reporter: ReportWriter | None = None
        self._checks: list = []
        self._cache_job: ImageCacheJob | None = None
        self._channel_feed: ChannelFeedFetcher | None = None
        self._channel_lists: ChannelPlaylistsFetcher | None = None
        self._channel_playlists_busy = False
        self._channel_members: ChannelMembersFetcher | None = None
        # The channel that read is about, which need not be the one on screen
        # by the time it answers.
        self._members_channel = ""
        self._stream_check: StreamCheck | None = None
        # A press on a card marked for members, asked about before it is
        # refused. What the press was, so the answer can carry it out, and the
        # one key allowed past the mark while that happens.
        self._members_check: MembersCheck | None = None
        # Songs heard long enough to count, waiting to be told to the music
        # service, one at a time. Only filled while that is switched on.
        self._listen_reporter: ListenReporter | None = None
        # A box of songs being made into a playlist on the account, the box's
        # name while it is, and the songs it is being made of, which become
        # the new playlist's contents here without reading it back.
        self._playlist_maker: PlaylistMaker | None = None
        self._making_playlist = ""
        self._making_rows: list[dict] = []
        # A playlist to be copied into a box once it has been read, since
        # one never opened has nothing stored to copy.
        self._box_after_read = ""
        # The companion page. Every answer is kept for as long as Weave runs,
        # by video and then by chip, so a playlist that goes round asks once.
        self._companion_cache: dict[str, dict] = {}
        self._companion_video = ""
        self._companion_fetch: CompanionFetcher | None = None
        self._companion_state = ""
        self._companion_why = ""
        # mpv's playlist as it last said, whether it goes round, whether
        # there is an mpv at all, and what is known about what is in it.
        self._mpv_playlist: list[dict] = []
        self._mpv_looping = False
        self._mpv_running = False
        self._companion_known: dict[str, dict] = {}
        self._companion_namer: QueueNamer | None = None
        self._companion_asked: set[str] = set()
        # A video behind a pressed link, shown on a card beside the press
        # rather than opened, and the lookups behind the card and the other
        # links. A time the video is to start at once mpv reports it, since
        # the address handed over cannot carry one through the wrapper.
        self._preview: dict = {}
        self._link_facts: LinkFacts | None = None
        self._link_target: LinkTarget | None = None
        # A broadcast mpv was handed from somewhere else, the browser most
        # often, as the panel's read described it. It is not stored.
        self._mpv_met: dict | None = None
        self._seek_on_start: tuple[str, int, float] | None = None
        # The rest of a playlist or of a box, put around the pressed video
        # once mpv reports it: what follows it, when it was asked for, what
        # comes ahead of it, and what each of those is called.
        self._queue_on_start: tuple[str, list[str], float, list[str],
                                    dict[str, str]] | None = None
        self._heard_waiting: list[str] = []
        self._pending_members: tuple[str, str] | None = None
        self._members_cleared = ""
        # The press waiting on that question, as the key, the address and the
        # title. Held rather than asked for again, because the view can have
        # moved on by the time the answer arrives and the press was about the
        # thing that was pressed.
        self._pending_play: tuple[str, str, str, bool] | None = None
        # What the last press of the members button found, and which channel
        # it was about. Said on the channel page rather than only in the bar,
        # because the bar clears itself and the answer is about the page you
        # are looking at. Kept here rather than stored: it is about a press,
        # and pressing again is how you ask again.
        self._members_note = ""
        self._members_note_channel = ""
        # Bumped every time an answer is given, even when it is the same answer
        # as last time. The words alone cannot say "asked again", so pressing
        # the button twice and being told the same thing would otherwise leave
        # the second answer running out the first one's clock.
        self._members_note_at = 0
        # Which half of a channel page is showing. Not part of the view, since
        # walking back and forth between the two is not walking anywhere.
        self._channel_tab = "videos"
        # The music belonging to the channel being looked at. Held here rather
        # than stored, because only the identity is worth keeping and the songs
        # themselves go stale.
        self._artist_music: ArtistMusic | None = None
        # The song a station was started from, already playing while the
        # rest of that station is still being fetched.
        self._station_seed = ""
        # Finding which channel an artist really is, before going there.
        self._artist_open: ArtistMusic | None = None
        self._channel_music: list = []
        self._channel_music_groups: list = []
        # Whether what is on the page came off the disk. While it did, a
        # reading that is still arriving is not drawn over it: records that
        # are already there would go away and come back one by one.
        self._channel_music_from_cache = False
        self._channel_music_name = ""
        self._channel_music_busy = False
        self._channel_music_key = ""
        # What was last handed to mpv, so the thing that was pressed can say
        # so itself. Cleared when mpv reports back, on a failure, and by a
        # timer, because a chip that never leaves is worse than none.
        self._starting_key = ""
        # A newer release than this one, remembered from the last time the
        # question was asked so the foot of the panel can say so before any
        # request is made.
        self._update_tag = self._db.get_state("update_tag") or ""
        self._update_address = self._db.get_state("update_address") or ""
        self._update: UpdateCheck | None = None
        # The pages a fresh install is walked through, and how the import on
        # one of them is going, since that is the step that fails and the page
        # has to be able to say why.
        self._wizard_open = False
        self._wizard_step = 0
        self._import_state = ""
        self._import_message = ""
        # How the last attempt at adding a channel went. The status line says
        # so too, but it is one truncated line in a corner of the toolbar, and
        # the window that manages a group is modal over it, so what happened
        # to something typed in there was invisible.
        self._add_state = ""
        self._add_message = ""
        # Where the wheel over the sidebar has got to, kind, id and playlist,
        # until it rests and that page is opened.
        self._walk_to: tuple[str, int, str] | None = None
        self._walk_timer = QTimer(self)
        self._walk_timer.setSingleShot(True)
        self._walk_timer.setInterval(WALK_REST_MS)
        self._walk_timer.timeout.connect(self._open_walked_to)
        self.viewChanged.connect(self.sidebarChanged)
        # The groups with their counts, until something about them changes.
        # Connected before the window is, so nothing is handed the old ones.
        self._groups_read: list | None = None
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
        # A name pressed whose channel has to be looked up first, which takes a
        # second or two. Said beside the pointer rather than in the corner.
        # Which view the press came from,
        # so an answer arriving after somebody has gone elsewhere does not pull
        # the window away from them.
        self._channel_looking = ""
        self._looking_from: tuple = ()
        self._looking_timer = QTimer(self)
        self._looking_timer.setSingleShot(True)
        self._looking_timer.timeout.connect(self._stop_channel_looking)
        # What the last measurement found, so lowering the ceiling knows
        # whether anything actually has to be dropped.
        self._cache_held = 0
        # What the picture cache holds, as the line the settings page shows.
        # Empty until it has been measured, because walking the whole cache
        # directory is not free and nothing else needs the answer.
        self._cache_line = ""
        self._cache_working = False
        self._loading_more = False
        self._exhausted = False
        # Where the next helping of suggestions starts, and how many slices in
        # a row have come back with nothing. One empty slice is not the end of
        # the list, so it takes two.
        self._recommended_next = 1
        self._empty_slices = 0
        # Where a search started, so emptying the box goes back there.
        self._before_search: tuple[str, int, str, str] = (ALL, -1, "", "")
        # The history view shows what YouTube says was watched, or what has
        # been listened to. One view, two lists, since they answer the same
        # question about two kinds of thing.
        self._history_music = False
        # The order the kept songs are shown in, shuffled once so the tiles
        # stay where they are between reads.
        self._favorites_order: list[str] = []
        # Which tab the music page shows: the shelves, or one box by its id.
        self._music_tab = -1
        self._theme = None
        self._music_history: MusicHistoryReader | None = None
        self._favourite_makers: FavouriteMakers | None = None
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

    def _get_groups(self) -> list:
        """All first, under the name the window has for it, then the configured
        groups. One list, since a channel is put into any of them alike."""
        # Kept until they change. The window reads the list again for every
        # row it takes out of it, 12 times for one page opened, and each time
        # counted every video there is, 126 of the 180 ms that took, MEASURED.
        if self._groups_read is None:
            # Counted over the channels in All rather than every channel
            # followed. One kept for a group alone is followed, and is counted
            # as such on the settings page, but it is not part of this row.
            self._groups_read = [{"id": -1, "name": "Feed",
                                  "members": len(self._db.channels(in_all_only=True)),
                                  "unwatched": self._db.unwatched_total()},
                                 *self._db.groups()]
        return self._groups_read

    def _forget_groups(self) -> None:
        self._groups_read = None

    def _count_groups_again(self) -> None:
        """Say so when a count or a name among the groups is another one now,
        and nothing otherwise, since every row and every menu entry of them is
        made again for it."""
        before, self._groups_read = self._groups_read, None
        if self._get_groups() != before:
            self.groupsChanged.emit()

    def _get_boxes(self) -> list:
        return self._db.boxes()

    def _get_playlists(self) -> list:
        return self._db.playlists()

    def _get_kept_playlists(self) -> list:
        """The ones kept off a channel page, which are somebody else's and are
        listed apart from your own for that reason."""
        return self._db.playlists(origin="channel")

    def _get_playlist_view(self) -> dict:
        """What the bar above a playlist has to say, when one is showing that
        came off a channel page.

        Empty for your own playlists, which were not opened from anywhere and
        need no way back."""
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return {}
        found = self._db.playlist_source(self._view_playlist)
        if not found:
            return {}
        return {
            "ext_id": found["ext_id"],
            "title": found["title"],
            "kept": found["origin"] == "channel",
            "reversed": self._db.playlist_reversed(found["ext_id"]),
            "channel_key": found["channel_key"],
            "channel_title": found["channel_title"],
        }

    def _get_all_playlists(self) -> list:
        """Every playlist including the hidden ones, for the chooser. Hiding
        is not forgetting, so the chooser has to show what is hidden too."""
        return self._db.playlists(include_hidden=True)

    def _get_view_kind(self) -> str:
        return self._view_kind

    def _get_view_id(self) -> int:
        return self._view_id

    def _get_can_go_back(self) -> bool:
        return self._nav.can_go_back()

    def _get_can_go_forward(self) -> bool:
        return self._nav.can_go_forward()

    def _get_channel_info(self) -> dict:
        if self._view_kind != CHANNEL:
            return {}
        found = self._db.channel(self._view_channel) or {}
        return {
            "key": found.get("key", ""),
            "title": found.get("title") or found.get("ext_id", ""),
            "avatar": qml_source(found.get("avatar_url")),
            "banner": qml_source(found.get("banner_url")),
            "followers": found.get("follower_count") or 0,
            "followersText": fmt.count_text(found.get("follower_count")),
            "videos": found.get("video_count") or 0,
            "platform": found.get("platform", "youtube"),
            # Nothing stored means no button. A channel that has never
            # streamed must not offer a half with nothing on it, and a tab
            # that answers at all often answers with nothing.
            "streams": self._db.channel_stream_count(self._view_channel) if found else 0,
            # The button is a toggle, and the half it fills only exists once
            # something is in it. A channel nobody has pressed it on has no
            # half, and neither has one whose tab answered with nothing.
            "membersWanted": bool(found.get("members_wanted")),
            "members": self._db.channel_members_count(self._view_channel) if found else 0,
            # What the last press found. Empty until something is pressed, and
            # only ever about the channel being looked at.
            "membersNote": (self._members_note
                            if self._members_note_channel == self._view_channel else ""),
            # Which answer this is, so the same words said twice still read as
            # a fresh one and get their own full time on screen.
            "membersNoteAt": self._members_note_at,
        }

    def _get_playlist_skipped_text(self) -> str:
        """A private or a deleted entry is left off the grid rather than shown
        as a broken card, since there is nothing behind either one to play.
        Said once here instead, for the foot of the list, pre-formatted since
        the QML side never builds sentences of its own."""
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return ""
        count = int((self._db.playlist(self._view_playlist) or {}).get("skipped") or 0)
        if count <= 0:
            return ""
        if count == 1:
            return "1 video in this playlist is private or has been deleted, and is left out."
        return (f"{count} videos in this playlist are private or have been deleted, "
                "and are left out.")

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

    def _get_twitch_connected(self) -> bool:
        return tokens.load() is not None

    status = Property(str, _get_status, notify=statusChanged)
    busy = Property(bool, _get_busy, notify=busyChanged)
    hideWatched = Property(bool, _get_hide_watched, notify=hideWatchedChanged)
    problems = Property("QVariantList", _get_problems, notify=problemsChanged)
    loudProblems = Property("QVariantList", _get_loud_problems, notify=problemsChanged)
    feedTrouble = Property(bool, _get_feed_trouble, notify=problemsChanged)
    emptyHint = Property(str, _get_empty_hint, notify=emptyHintChanged)
    emptyAction = Property(str, _get_empty_action, notify=emptyHintChanged)
    emptyActionText = Property(str, _get_empty_action_text, notify=emptyHintChanged)
    playlistSkippedText = Property(str, _get_playlist_skipped_text,
                                   notify=playlistSkippedChanged)
    groups = Property("QVariantList", _get_groups, notify=groupsChanged)
    boxes = Property("QVariantList", _get_boxes, notify=boxesChanged)
    notice = Property(str, lambda self: self._notice, notify=noticeChanged)
    checks = Property("QVariantList", lambda self: list(self._checks), notify=checksChanged)
    cacheText = Property(str, _get_cache_text, notify=cacheChanged)
    cacheWorking = Property(bool, lambda self: self._cache_working, notify=cacheChanged)
    startingKey = Property(str, lambda self: self._starting_key, notify=startingChanged)
    cardNoteKey = Property(str, lambda self: self._card_note_key, notify=cardNoteChanged)
    cardNote = Property(str, lambda self: self._card_note, notify=cardNoteChanged)
    cardNoteBusy = Property(bool, lambda self: self._card_note_busy, notify=cardNoteChanged)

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

    pageReading = Property(str, _get_page_reading, notify=pageReadingChanged)

    def _playlist_read_line(self) -> str:
        """When the open playlist was last read, and when opening it reads it
        again by itself, for the bar while it is not being read.

        Opening one reads it again only once what is stored is older than
        PLAYLIST_TRUST_S, so most presses read nothing, and nothing said so:
        there was no telling a read that was about to bring new videos from
        one that was never going to happen.
        """
        if self._view_kind != PLAYLIST or not self._view_playlist:
            return ""
        stamp = (self._db.playlist(self._view_playlist) or {}).get("items_at")
        if not stamp:
            return ""
        now = int(time.time())
        said = f"Read {fmt.age_text(int(stamp), now)}"
        left = PLAYLIST_TRUST_S - (now - int(stamp))
        # Past it, opening the playlist is what reads it, so there is nothing
        # to wait for and the age alone is the news.
        return f"{said} · again in {fmt.span_text(left)}" if left > 0 else said

    playlistReadText = Property(str, _playlist_read_line, notify=pageReadingChanged)

    @Slot()
    def tickPageReading(self) -> None:
        """Say the page reading again, so an age on screen keeps up with the
        clock while the page stays open."""
        self.pageReadingChanged.emit()

    channelLooking = Property(str, lambda self: self._channel_looking,
                              notify=channelLookingChanged)

    def _here(self) -> tuple:
        return (self._view_kind, self._view_id, self._view_channel, self._view_playlist)

    def _start_channel_looking(self, words: str = "") -> None:
        words = words or LOOKING_WORDS
        self._looking_from = self._here()
        # Bounded, so a lookup that never answers cannot leave the words up
        # for the rest of the session.
        self._looking_timer.start(LOOKING_LIMIT_S * 1000)
        if self._channel_looking != words:
            self._channel_looking = words
            self.channelLookingChanged.emit()

    def _stop_channel_looking(self) -> None:
        self._looking_timer.stop()
        if self._channel_looking:
            self._channel_looking = ""
            self.channelLookingChanged.emit()

    updateVersion = Property(str, lambda self: self._newer_version(), notify=updateChanged)
    # What is running, for the line that says a newer one exists.
    version = Property(str, lambda _self: __version__, constant=True)
    # The newest release the check has heard of and where it stands against
    # this one, so the settings page can state it either way.
    newestWords = Property(str, lambda self: self._newest_words(), notify=updateChanged)
    hasRelease = Property(bool, lambda self: bool(self._update_address), notify=updateChanged)
    wizardOpen = Property(bool, lambda self: self._wizard_open, notify=wizardChanged)
    wizardStep = Property(int, lambda self: self._wizard_step, notify=wizardChanged)
    wizardHidden = Property(bool, lambda self: self._db.get_state("wizard_hidden") == "1",
                            notify=wizardChanged)
    # "" before anything was asked, then working, done or failed.
    importState = Property(str, lambda self: self._import_state, notify=importChanged)
    # "" before anything was asked, then working, added or failed.
    addState = Property(str, lambda self: self._add_state, notify=addChanged)
    addMessage = Property(str, lambda self: self._add_message, notify=addChanged)
    importMessage = Property(str, lambda self: self._import_message, notify=importChanged)
    recommendedText = Property(str, lambda self: self._recommended_line(),
                               notify=recommendedChanged)
    videoCeiling = Property(int, lambda self: self._video_ceiling(),
                           notify=videoQualityChanged)
    videoCeilingText = Property(str, lambda self: audio.height_label(self._video_ceiling()),
                                notify=videoQualityChanged)
    videoChoices = Property("QVariantList", lambda _self: [
        {"height": step, "label": audio.height_label(step)}
        for step in audio.VIDEO_HEIGHT_STEPS], notify=videoQualityChanged)

    cacheCeiling = Property(int, lambda self: self._ceiling_mb(), notify=cacheChanged)
    cacheCeilingText = Property(str, lambda self: imagecache.ceiling_label(self._ceiling_mb()),
                                notify=cacheChanged)
    cacheChoices = Property("QVariantList", lambda _self: [
        {"megabytes": step, "label": imagecache.ceiling_label(step)}
        for step in imagecache.CEILING_STEPS_MB], notify=cacheChanged)
    schedule = Property("QVariantList", lambda self: self._get_schedule(),
                        notify=checksChanged)
    traffic = Property("QVariantList", lambda self: self._get_traffic(),
                       notify=checksChanged)
    trafficWindowText = Property(str, lambda self: self._get_traffic_window_text(),
                                 notify=checksChanged)
    playlists = Property("QVariantList", _get_playlists, notify=playlistsChanged)
    keptPlaylists = Property("QVariantList", _get_kept_playlists, notify=playlistsChanged)
    playlistView = Property("QVariantMap", _get_playlist_view, notify=playlistViewChanged)
    allPlaylists = Property("QVariantList", _get_all_playlists, notify=playlistsChanged)
    viewKind = Property(str, _get_view_kind, notify=viewChanged)
    viewId = Property(int, _get_view_id, notify=viewChanged)
    viewPlaylist = Property(str, lambda self: self._view_playlist, notify=viewChanged)
    searchScope = Property(str, lambda self: self._search_scope, notify=viewChanged)
    searchFilters = Property("QVariantMap", lambda self: {
        "sort": self._search_filters.sort, "when": self._search_filters.when,
        "length": self._search_filters.length}, notify=viewChanged)
    channelInfo = Property("QVariantMap", _get_channel_info, notify=viewChanged)
    canGoBack = Property(bool, _get_can_go_back, notify=navChanged)
    canGoForward = Property(bool, _get_can_go_forward, notify=navChanged)

    def _live_rows(self) -> list[dict]:
        if not self._live_collapsed:
            self._live_frames_at = time.time()
        hidden = self._db.hidden_streams()
        rows = []
        seen = set()
        for row in self._db.live_now():
            # A channel can be live twice on YouTube, so a broadcast is told
            # apart by its video where it has one.
            key = row.get("video_key") or row["channel_key"]
            if key in seen:
                continue
            seen.add(key)
            # Only a Twitch frame changes while the stream runs, so only that
            # is asked for again. A YouTube stream keeps the picture it was
            # given; see imagecache.LIVE_PICTURE_S.
            picture = (live_source(row.get("thumbnail_url"), self._live_frames_at)
                       if row["platform"] == "twitch"
                       else qml_source(row.get("thumbnail_url")))
            rows.append({
                "id": key,
                "channelKey": row["channel_key"],
                "platform": row["platform"],
                "login": row.get("login") or "",
                "name": row.get("display_name") or row.get("channel_title") or "",
                "title": row.get("title") or "",
                "game": row.get("game") or "",
                "viewers": int(row.get("viewers") or 0),
                "viewersText": fmt.count_text(row.get("viewers") or None),
                "thumbnail": picture,
                "avatar": qml_source(row.get("avatar_url")),
                "isHidden": row["channel_key"] in hidden,
            })
        return rows

    def _refresh_live(self) -> None:
        rows = self._live_rows()
        tucked = [row for row in rows if row["isHidden"]]
        # Hidden ones after all the others when they are asked for, so they
        # never push a wanted stream along and are easy to find to bring back.
        shown = [row for row in rows if not row["isHidden"]]
        if self._live_show_hidden:
            shown += tucked
        self._live_model.show(shown, hidden=len(tucked))

    def _get_twitch_status(self) -> str:
        return self._twitch_status

    def _get_twitch_needs_login(self) -> bool:
        return self._twitch_needs_login

    liveModel = Property(QObject, lambda self: self._live_model, constant=True)
    twitchStatus = Property(str, _get_twitch_status, notify=twitchChanged)
    twitchNeedsLogin = Property(bool, _get_twitch_needs_login, notify=twitchChanged)
    twitchConnected = Property(bool, _get_twitch_connected, notify=twitchChanged)
    # Where the cookies come from can be changed here, so it says when it
    # does. The identity is read from the config once at startup and cannot.
    cookieSource = Property(str, _get_cookie_source, notify=cookiesChanged)
    cookieChoice = Property(str, _get_cookie_choice, notify=cookiesChanged)
    cookieChoices = Property("QVariantList", _get_cookie_choices, notify=cookiesChanged)
    musicIdentity = Property(str, _get_music_identity, constant=True)

    def _get_live_collapsed(self) -> bool:
        return self._live_collapsed

    def _get_live_checking(self) -> bool:
        return self._live_checking

    liveCollapsed = Property(bool, _get_live_collapsed, notify=liveChanged)
    # Every card at once rather than one row of them, kept like the folding.
    liveAll = Property(bool, lambda self: self._live_all, notify=liveChanged)
    liveShowHidden = Property(bool, lambda self: self._live_show_hidden, notify=liveChanged)
    liveChecking = Property(bool, _get_live_checking, notify=liveChanged)

    def _get_live_ready(self) -> bool:
        return self._live_ready

    liveReady = Property(bool, _get_live_ready, notify=liveChanged)

    def _video_for_detail(self, key: str):
        """The video the panel is showing, from wherever it is known.

        Search results are held here and stored nowhere, on purpose, so they
        have to be looked up in memory or the panel comes up empty for exactly
        the videos that are hardest to find again.
        """
        if not key:
            return None
        found = self._db.video(key)
        if found:
            return found
        found = next((row for row in self._web_results if row["key"] == key), None)
        if found:
            return found
        met = self._mpv_met
        return met if met and met["key"] == key else None

    def _card(self, key: str) -> dict | None:
        """A video as its card has it, whether or not the page shows one. The
        menu of a card also opens on the picture of what is playing, which can
        be a video from anywhere."""
        shown = self._model.row_for_key(key)
        if shown is not None:
            return shown
        row = self._video_for_detail(key)
        return self._model.shaped(row) if row else None

    def _get_detail(self) -> dict:
        detail = self._detail_for(self._detail_key)
        row = self._video_for_detail(self._detail_key) if detail else None
        said = self._extra(row, "description") if row else None
        if said:
            # A time in it goes to that point, but only while mpv or the
            # window is playing this very video, which is the only one a time
            # can be about.
            playing = detail.get("key") in (self._mpv_key, self._watch_key())
            detail["descriptionText"] = fmt.linked(
                said, times=playing, within_s=self._extra(row, "duration_s"))
        return detail

    def _detail_for(self, key: str) -> dict:
        """What is known about one video, in the shape the window draws.

        Taken out of the panel's own reader because the Now playing page shows
        the same facts about a different video, and two builders for one shape
        would drift the moment either grew a field.
        """
        if key.startswith("twitch:"):
            return self._stream_detail(key)
        row = self._video_for_detail(key)
        if not row:
            return {}
        return {
            "key": row["key"],
            "title": row["title"],
            "channelKey": row["channel_key"],
            "channelTitle": row["channel_title"] or "",
            "channelAvatar": qml_source(row["avatar_url"]),
            "thumbnail": qml_source(row["thumbnail_url"]),
            "ageText": fmt.age_text(self._extra(row, "published_at")),
            "durationText": fmt.duration_text(self._extra(row, "duration_s")),
            # An announcement has no views yet, the same as on its card.
            "viewsText": "" if row["live_status"] == "is_upcoming"
                         else fmt.count_text(self._extra(row, "views")),
            "likesText": fmt.count_text(self._extra(row, "likes")),
            # An estimate rather than a count, and said so in the panel.
            "dislikesText": fmt.count_text(self._dislikes_for(row)),
            "watched": bool(row["watched"]),
            "isLive": row["live_status"] == "is_live",
            "isUpcoming": row["live_status"] == "is_upcoming",
            "watchingText": fmt.count_text(row.get("live_viewers"))
                            if row["live_status"] == "is_live" else "",
            "watchingCount": int(row.get("live_viewers") or 0)
                             if row["live_status"] == "is_live" else 0,
            # The panel is where somebody deciding whether to be there looks,
            # so it says the hour rather than how long there is to wait. Not
            # once it is on, since the time stays stored.
            "startsText": fmt.start_time_text(self._extra(row, "scheduled_at"))
                          if row["live_status"] == "is_upcoming" else "",
        }

    def _keep_extra(self, key: str, extra: dict) -> None:
        self._detail_extra.pop(key, None)
        self._detail_extra[key] = extra
        while len(self._detail_extra) > 4:
            self._detail_extra.pop(next(iter(self._detail_extra)))

    def _extra(self, row, name: str):
        """What is stored, or what the comments call brought back for a video
        that is not stored. Never the other way round, since a stored row is
        the more exact of the two."""
        stored = row.get(name)
        if stored is not None:
            return stored
        return (self._detail_extra.get(row["key"]) or {}).get(name)

    def _dislikes_for(self, row) -> int | None:
        if row.get("dislikes") is not None:
            return row["dislikes"]
        if self._detail_dislikes and self._detail_dislikes[0] == row["key"]:
            return self._detail_dislikes[1]
        return None

    def _stream_detail(self, key: str) -> dict:
        """A Twitch stream in the panel.

        It is not a video and has no row among them, so what it shows is what a
        stream has: who, what they are playing, how many are watching and how
        long it has been going. There are no comments and no likes to fetch.
        """
        row = self._db.live_stream(key)
        if not row:
            return {}
        started = row.get("started_at") or ""
        since = None
        if started:
            try:
                since = int(datetime.fromisoformat(
                    started.replace("Z", "+00:00")).timestamp())
            except ValueError:
                since = None
        return {
            "key": key,
            "title": row.get("title") or row.get("display_name") or "",
            "channelKey": key,
            "channelTitle": row.get("display_name") or row.get("channel_title") or "",
            "channelAvatar": qml_source(row.get("avatar_url")),
            "thumbnail": qml_source(row.get("thumbnail_url")),
            "ageText": f"live since {fmt.age_text(since)}" if since else "",
            "liveSince": since or 0,
            "durationText": "",
            "viewsText": "",
            "watchingText": fmt.count_text(row.get("viewers")),
            "watchingCount": int(row.get("viewers") or 0),
            "gameText": row.get("game") or "",
            "likesText": "",
            "dislikesText": "",
            "watched": False,
            "isLive": True,
            # For its menu, which offers to bring a hidden one back.
            "isHidden": key in self._db.hidden_streams(),
        }

    def _get_detail_open(self) -> bool:
        return bool(self._detail_key) and not self._detail_closed

    def _get_detail_comments(self) -> list:
        # A time in a comment goes to that point only while mpv or the window
        # is playing this very video, the same rule the description follows.
        key = self._detail_key
        row = self._video_for_detail(key) if key else None
        playing = bool(key) and key in (self._mpv_key, self._watch_key())
        return self._marked(self._detail_comments, times=playing,
                            within_s=self._extra(row, "duration_s") if row else None)

    @staticmethod
    def _marked(threads: list, times: bool, within_s: float | None = None) -> list:
        """Comments with their words as markup, so an address, a handle and a
        time in one can be pressed the way they can in a description."""
        def one(comment: dict) -> dict:
            out = dict(comment)
            out["markup"] = fmt.linked(str(comment.get("text") or ""), times=times,
                                       within_s=within_s)
            out["replies"] = [one(reply) for reply in comment.get("replies") or []]
            return out

        return [one(thread) for thread in threads]

    def _get_detail_loading(self) -> bool:
        return self._detail_loading

    def _get_panel_width(self) -> int:
        return self._panel_width

    detail = Property("QVariantMap", _get_detail, notify=detailChanged)
    detailOpen = Property(bool, _get_detail_open, notify=detailChanged)
    detailComments = Property("QVariantList", _get_detail_comments, notify=detailChanged)
    detailLoading = Property(bool, _get_detail_loading, notify=detailChanged)
    panelWidth = Property(int, _get_panel_width, notify=panelWidthChanged)

    def _now_key(self) -> str:
        track = (self._audio.track if self._audio else {}) or {}
        return str(track.get("key") or "")

    def _get_now_detail(self) -> dict:
        """What is known about the song playing, in the panel's shape.

        A song that came from YouTube Music alone has no row among the videos,
        so the stored half of this is empty for it. That is the normal case
        rather than a failure, and the resolve that found the address answers
        for the rest: it is a full extraction whatever is printed, so the
        views, the likes, the date and the album cost nothing.
        """
        detail = dict(self._detail_for(self._now_key()))
        return self._with_player_facts(detail)

    # What a fact from the player is called once it is drawn, and how it is
    # turned into words. A stored row is the more exact of the two sources and
    # is never overwritten here, the same rule `_extra` follows.
    _FACT_TEXT = (
        ("channel", "channelTitle", None),
        ("views", "viewsText", fmt.count_text),
        ("likes", "likesText", fmt.count_text),
        ("published_at", "ageText", fmt.age_text),
        ("comments", "commentsText", fmt.count_text),
        ("followers", "followersText", fmt.count_text),
        ("album", "albumText", None),
        ("artist", "artistText", None),
        ("category", "categoryText", None),
        # A time in it goes to that point in the song.
        ("description", "descriptionText", lambda text: fmt.linked(text, times=True)),
    )

    def _with_player_facts(self, detail: dict) -> dict:
        """Fill what the videos know nothing about from what the resolve said.

        Only where the stored row said nothing, so a song that is also a
        followed channel's video keeps the exact figures Weave already has
        and does not flicker between two accounts of the same number.
        """
        if self._audio is None:
            return detail
        return self._with_facts(detail, self._audio.trackFacts)

    def _with_facts(self, detail: dict, facts: dict) -> dict:
        """The same filling, from whichever player's resolve said it."""
        if not facts:
            return detail
        for name, into, shape in self._FACT_TEXT:
            if detail.get(into):
                continue
            value = facts.get(name)
            if value in (None, "", 0):
                continue
            detail[into] = shape(value) if shape else str(value)
        year = facts.get("year")
        if year and not detail.get("ageText"):
            detail["ageText"] = str(year)
        if not detail.get("channelAvatar"):
            detail["channelAvatar"] = self._avatar_for(facts.get("channel_id"))
        return detail

    def _avatar_for(self, channel_id: str | None) -> str:
        """The face of whoever made the song, if this is a channel Weave
        already knows.

        A song from the music service carries no row among the videos, so its
        picture has to be found by the channel the extraction named. One that
        is followed has an avatar stored already; one that is not has no
        picture anywhere short of a request, and gets none.
        """
        if not channel_id:
            return ""
        found = self._db.channel(ids.channel_key(str(channel_id)))
        return qml_source(found["avatar_url"]) if found else ""

    def _get_now_words(self) -> dict:
        return dict(self._now_words)

    def _get_now_lyric(self) -> dict:
        return dict(self._now_lyric)

    def _get_now_comments(self) -> list:
        # A time in one goes to that point in the song.
        return self._marked(self._now_comments, times=True)

    def _get_now_comments_more(self) -> bool:
        """Whether asking for more could bring more. An answer with fewer
        threads than were asked for is the whole of them."""
        return bool(self._now_comments) and len(self._now_comments) >= self._now_threads

    def _get_now_busy(self) -> str:
        return self._now_busy

    def _get_now_read(self) -> list:
        return sorted(self._now_read)

    nowDetail = Property("QVariantMap", _get_now_detail, notify=nowChanged)

    def _get_watch_detail(self) -> dict:
        """What is known about the video playing in the window, in the same
        shape: the stored row where there is one, the resolve for the rest."""
        if self._video is None:
            return {}
        key = (self._video.track or {}).get("key") or ""
        detail = dict(self._detail_for(key)) if key else {}
        facts = self._video.trackFacts
        detail = self._with_facts(detail, facts)
        if self._video.isLive:
            self._with_air(detail, facts, key)
        return detail

    def _with_air(self, detail: dict, facts: dict, key: str) -> None:
        """A broadcast's own facts: how many are watching it and since when it
        has been on air, from the round that keeps the live bar if it knows
        this one, and from the resolve that started it if not. The page counts
        the time on air on from the moment itself."""
        if not detail.get("watchingText") and facts.get("watching"):
            detail["watchingText"] = fmt.count_text(facts["watching"])
        # Exactly, as the player says it over the picture.
        count = detail.get("watchingCount") or facts.get("watching")
        if count:
            detail["watchingExact"] = f"{int(count):,}"
        if not detail.get("liveSince") and facts.get("aired_at"):
            detail["liveSince"] = int(facts["aired_at"])
        if key.startswith("twitch:") and not detail.get("gameText") and facts.get("category"):
            detail["gameText"] = str(facts["category"])

    watchDetail = Property("QVariantMap", _get_watch_detail, notify=watchChanged)
    nowWords = Property("QVariantMap", _get_now_words, notify=nowChanged)
    # The line being sung and the one after it, and which line that is, so
    # the page can tell the next line coming up from a jump elsewhere.
    nowLyric = Property("QVariantMap", _get_now_lyric, notify=nowLyricChanged)
    nowComments = Property("QVariantList", _get_now_comments, notify=nowChanged)
    nowCommentsMore = Property(bool, _get_now_comments_more, notify=nowChanged)
    # Which tab is waiting on something, so only that one says so.
    nowBusy = Property(str, _get_now_busy, notify=nowChanged)
    # Which tabs have an answer, so an empty one can say so rather than looking
    # like a tab that was never asked.
    nowRead = Property("QVariantList", _get_now_read, notify=nowChanged)

    def _get_results(self) -> list:
        return list(self._results)

    def _get_searching(self) -> bool:
        return self._searching

    def _get_sources(self) -> list:
        return self._db.sources()

    def _hidden_shelves(self) -> set[str]:
        stored = self._db.get_state("music_shelves_hidden")
        try:
            names = json.loads(stored) if stored else []
        except ValueError:
            return set()
        return {str(name) for name in names} if isinstance(names, list) else set()

    def _get_shelves(self) -> list:
        """What the music page draws. A shelf put out of sight in the music
        settings is left out here and nowhere else, so every index the page
        hands back is an index into this and still finds the tile pressed."""
        hidden = self._hidden_shelves()
        return [shelf for shelf in self._arranged_shelves() if shelf["title"] not in hidden]

    def _arranged_shelves(self) -> list:
        """In the order they were arranged, with anything new on the end."""
        shelves = list(self._shelves)
        favorites = self._favorites_shelf()
        if favorites["items"]:
            shelves.insert(0, favorites)
        saved = self._saved_shelf()
        if saved["items"]:
            shelves.insert(0, saved)

        wanted = self._shelf_order()
        if not wanted:
            return shelves

        # Matched one at a time rather than through a map of title to section.
        # Two sections can arrive with the same name, and a map would keep one
        # of them and lose the other, which reads as a row vanishing.
        remaining = list(shelves)
        ordered = []
        for title in wanted:
            for index, shelf in enumerate(remaining):
                if shelf["title"] == title:
                    ordered.append(remaining.pop(index))
                    break
        ordered.extend(remaining)
        return ordered

    def _favorites_shelf(self) -> dict:
        """The songs kept on purpose, in a shuffled order.

        Shuffled once and remembered, not on every read. The section is read
        again whenever anything about music changes, so shuffling per read
        would make the tiles swap places under the pointer. The whole list is
        handed over and the window shows one row of it, so what is on that
        row is a sample of everything kept rather than the newest few.
        """
        rows = {row["ext_id"]: row for row in self._db.music_favorites()}
        if not rows:
            self._favorites_order = []
            return {"title": FAVORITES, "kind": "favorites", "items": []}
        kept = [ext_id for ext_id in self._favorites_order if ext_id in rows]
        fresh = [ext_id for ext_id in rows if ext_id not in set(kept)]
        if fresh:
            # Newly kept songs join the order rather than resettling all of
            # it, so keeping one does not rearrange what is on screen.
            random.shuffle(fresh)
            kept = fresh + kept
        self._favorites_order = kept
        return {"title": FAVORITES, "kind": "favorites", "items": [{
            "title": rows[ext_id]["title"],
            "subtitle": rows[ext_id]["channel_title"] or "",
            "videoId": ext_id,
            "playlistId": "",
            "artistId": rows[ext_id]["artist_id"] or "",
            "thumbnail": qml_source(rows[ext_id]["thumbnail_url"]),
        } for ext_id in kept]}

    def _saved_shelf(self) -> dict:
        """Saved addresses are a section like any other, so they can be moved
        around with the rest rather than being pinned to the top for ever."""
        return {"title": "Saved", "kind": "saved", "items": [{
            "title": row["label"], "subtitle": "live" if row["live"] else "",
            "videoId": "", "playlistId": "", "sourceId": row["id"],
            "thumbnail": qml_source(row["thumbnail"]),
        } for row in self._db.sources()]}

    def _shelf_order(self) -> list:
        stored = self._db.get_state("music_shelf_order")
        if not stored:
            return []
        try:
            order = json.loads(stored)
        except ValueError:
            return []
        return [str(title) for title in order] if isinstance(order, list) else []

    def _get_shelf_page(self) -> dict:
        """The shelf being shown in full, or an empty one when none is.

        Found by name rather than kept as a copy, so a shelf that was refreshed
        while it was open shows what arrived rather than what was pressed. Its
        place in the arranged list travels with it, since that is what a tile
        inside it is played by.
        """
        open_on = self._music_list
        if self._view_kind != MUSIC or open_on is None or open_on.what != MUSIC_SHELF:
            return {}
        for index, shelf in enumerate(self._get_shelves()):
            if shelf["title"] == open_on.ident:
                return {"title": shelf["title"], "kind": shelf.get("kind", ""),
                        "index": index, "items": shelf["items"]}
        return {}

    def _get_results_label(self) -> str:
        return self._results_label

    musicShelves = Property("QVariantList", _get_shelves, notify=musicChanged)
    musicShelfPage = Property("QVariantMap", _get_shelf_page, notify=musicChanged)
    musicLabel = Property(str, _get_results_label, notify=musicChanged)
    musicResults = Property("QVariantList", _get_results, notify=musicChanged)
    musicSearching = Property(bool, _get_searching, notify=musicChanged)
    audioSources = Property("QVariantList", _get_sources, notify=musicChanged)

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

    def _set_live_checking(self, value: bool) -> None:
        if value != self._live_checking:
            self._live_checking = value
            self.liveChanged.emit()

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

    backLabel = Property(str, _get_back_label, notify=navChanged)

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

    def _restore_kept_search(self) -> None:
        """Put back what a search was showing, for a walk back onto it.

        The words alone would search only what is stored here, and something
        that was looked for on YouTube was looked for there because it is not
        in the feed, so that answers nothing: an empty page under an empty
        box, which is what walking back onto a search used to be. What YouTube
        answered is kept per set of words, so the same rows are drawn again
        and nothing is asked.

        A set that has aged past its trust window is still drawn. This is a
        walk back onto a page that was on screen a moment ago, not a fresh
        search, so putting the page back is the whole job and pressing return
        is how somebody asks for newer.
        """
        self._web_results = []
        self._search_scope = "stored"
        self._exhausted = False
        if not self._search_text:
            return
        kind = self._db.search_kind(self._search_text)
        stored = self._db.cached_flat(kind)
        if not stored:
            # Never asked of YouTube, or dropped since. What is stored here
            # still answers, which is what typing the words gives.
            return
        age = self._db.cached_age_s(kind)
        self._search_scope = "youtube"
        # The same call a fresh page goes through, so a restored set and a new
        # one cannot draw differently.
        self._web_results = self._db.decorate(stored)
        self._search_next = len(stored) + 1
        self._set_status(f"{len(self._web_results)} results from YouTube, read "
                         f"{fmt.age_text(int(time.time()) - (age or 0))}")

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

    places = Property("QVariantList", _places, notify=placesChanged)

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
        notify=sidebarChanged)
    sidebarId = Property(
        int, lambda self: self._walk_to[1] if self._walk_to else self._view_id,
        notify=sidebarChanged)
    sidebarPlaylist = Property(
        str, lambda self: self._walk_to[2] if self._walk_to else self._view_playlist,
        notify=sidebarChanged)

    @Slot(str)
    def search(self, text: str) -> None:
        """Search everything stored, rather than inside whatever is showing.

        Searching is asking for one particular video, and having to remember
        which group it was in first would defeat that. Emptying the box goes
        back to where the search started, so it behaves like a detour and not
        like a place.
        """
        text = (text or "").strip()
        if not text:
            if self._view_kind == SEARCH:
                kind, view_id, channel, playlist = self._before_search
                self._search_text = ""
                self._set_view(kind, view_id, channel, playlist)
            return
        if self._view_kind == SEARCH and text == self._search_text:
            # The box saying what the page already answers, which is what a
            # walk back onto a search does to it. Going on would throw away
            # the results that were just put back.
            return
        first = self._view_kind != SEARCH
        if first:
            self._before_search = (self._view_kind, self._view_id, self._view_channel,
                                   self._view_playlist)
        self._search_text = text
        # Typing is always the local search. Asking YouTube is a separate
        # thing you press for, since it costs a request.
        self._search_scope = "stored"
        self._web_results = []
        # Filters chosen on the results page stay while the words are changed
        # there, and go only when the search is left, so a search begun from
        # any other page starts without them.
        if first:
            self._set_view(SEARCH, -1)
        else:
            # Same view, new words, so the guard in _set_view would drop it.
            self._nav.note_search(text)
            self.reload()
            self.viewChanged.emit()

    @Slot()
    def searchYouTube(self) -> None:
        """Search YouTube itself, for something that was never in the feed.

        The same words asked twice cost one request, not two. What one page
        answered is kept, so a search repeated within SEARCH_TRUST_S is drawn
        from here and nothing is asked at all, and an older one is drawn at
        once anyway while a fresh set is on its way.
        """
        if not self._search_text:
            return
        self._search_scope = "youtube"
        self._web_results = []
        self._exhausted = False
        if self._view_kind != SEARCH:
            self._set_view(SEARCH, -1)
        kind = self._search_kind(self._search_text)
        # Shaped exactly as a fresh page is, by the same call, so a set from
        # here and a set from YouTube cannot look different.
        stored = self._db.cached_flat(kind)
        age = self._db.cached_age_s(kind)
        if stored:
            self._web_results = self._in_order(self._db.decorate(stored))
            self._search_next = len(stored) + 1
            self._set_status(f"{len(self._web_results)} results from YouTube, read "
                             f"{fmt.age_text(int(time.time()) - (age or 0))}")
            self.reload()
        self.viewChanged.emit()
        if stored and age is not None and age < SEARCH_TRUST_S:
            return
        self._fetch_results(start=1)

    def _search_kind(self, query: str) -> str:
        """Where a YouTube search is kept, apart for every set of filters, so
        a filtered set is never drawn for the plain words or the other way."""
        tag = self._search_filters.tag()
        return self._db.search_kind(query) + (f" |{tag}" if tag else "")

    def _in_order(self, rows: list) -> list:
        """Newest first, when that is the sort. YouTube no longer sorts by
        date itself, so it is done over what has been loaded, and a row that
        does not say when it was published goes last."""
        if self._search_filters.sort != "newest":
            return rows
        return sorted(rows, key=lambda row: row.get("published_at") or 0, reverse=True)

    @Slot(str, str)
    def setSearchFilter(self, name: str, value: str) -> None:
        """Narrow the YouTube search on screen, and ask it again."""
        allowed = {"sort": search_source.SORTS, "when": search_source.WHENS,
                   "length": search_source.LENGTHS}.get(name)
        if allowed is None or value not in allowed:
            return
        current = self._search_filters
        changed = search_source.Filters(
            sort=value if name == "sort" else current.sort,
            when=value if name == "when" else current.when,
            length=value if name == "length" else current.length)
        if changed == current:
            return
        self._search_filters = changed
        self.viewChanged.emit()
        if self._view_kind == SEARCH and self._search_scope == "youtube":
            self.searchYouTube()

    @Slot()
    def loadMore(self) -> None:
        """Another helping, asked for by reaching the bottom of the grid.

        Both feeds page properly, verified against the endpoint, so this asks
        for a later slice rather than the same one again.
        """
        if self._loading_more or self._exhausted:
            return
        if self._view_kind == SEARCH and self._search_scope == "youtube":
            self._fetch_results(start=self._search_next)
        elif self._view_kind == RECOMMENDED:
            self._fetch_recommended(force=True, start=self._recommended_next, append=True)
        elif self._view_kind == HISTORY:
            self._fetch_history(force=True,
                                start=self._db.cached_count(self._db.HISTORY) + 1,
                                append=True)

    def _fetch_results(self, start: int) -> None:
        # The filters are part of what is asked, not only the words.
        asked = (self._search_kind(self._search_text), start)
        if self._asking("_searcher", asked):
            return
        self._loading_more = True
        self._set_status(f"searching YouTube for {self._search_text}")
        self._set_notice("Loading more" if start > 1 else "Searching YouTube",
                         clear_after_s=60)
        worker = SearchFetcher(self._db, self._cfg, self._search_text, start, PAGE, self,
                               filters=self._search_filters)
        worker.results.connect(self._while("_searcher", worker, self._on_web_results))
        worker.failed.connect(self._while("_searcher", worker, self._on_web_search_failed))
        self._instead("_searcher", worker, asked)

    def _on_web_results(self, query: str, start: int, rows: list) -> None:
        """Named apart from the music search handler, which this class already
        had under the shorter name. Two methods with one name silently leaves
        whichever came last, and the loss is invisible until it runs."""
        self._loading_more = False
        self._set_notice("")
        if query != self._search_text:
            return                          # the words moved on while it ran
        # The next page starts after what YouTube sent, whatever is kept of it.
        self._search_next = start + len(rows)
        sent = bool(rows)
        # YouTube's own shelves ride along on a filtered page and ignore the
        # filters, so what plainly does not belong is left out here.
        now = time.time()
        flat = [dict(row) for row in rows if self._search_filters.keeps(row, now)]
        kind = self._search_kind(query)
        if start <= 1:
            self._db.replace_cached(kind, flat)
            # Swept here rather than at startup: a search is the only thing
            # that adds one of these, so it is also the right moment to drop
            # the ones nobody has repeated in a month.
            self._db.forget_old_searches(SEARCH_KEEP_S)
        else:
            self._db.append_cached(kind, flat)
        found = self._db.decorate(flat)
        if start <= 1:
            self._web_results = self._in_order(found)
        else:
            known = {row["key"] for row in self._web_results}
            self._web_results = self._in_order(
                self._web_results + [row for row in found if row["key"] not in known])
        # A page YouTube sent nothing on is the end of the results. One whose
        # rows were all left out is not, since the next may hold some.
        self._exhausted = not sent
        self._set_status(f"{len(self._web_results)} results from YouTube")
        if self._view_kind == SEARCH:
            self.reload()

    def _on_web_search_failed(self, message: str) -> None:
        self._loading_more = False
        self._set_notice("")
        self._set_status(f"search, {message}")

    def _get_history_music(self) -> bool:
        return self._history_music

    historyShowsMusic = Property(bool, _get_history_music, notify=viewChanged)

    @Slot(bool)
    def showMusicInHistory(self, music: bool) -> None:
        """Switch the history between what was watched and what was heard."""
        if music == self._history_music:
            return
        self._history_music = music
        if music:
            self._read_music_history()
        self.reload()
        self.viewChanged.emit()

    @Slot()
    def readMusicHistory(self) -> None:
        """Ask the music service again, from the button beside Refresh."""
        self._read_music_history()

    def _read_music_history(self) -> None:
        """Ask the music service what it remembers, behind what is on screen.

        What Weave played is already stored as it played, so the view has
        something to draw at once and this only fills in the older listening.
        """
        if self._at_it(self._music_history):
            return
        self._music_history = MusicHistoryReader(self._db, self._cfg, self)
        self._music_history.ready.connect(self._on_music_history)
        self._music_history.failed.connect(self._on_music_history_failed)
        # Said beside the button like the other half's, where it used to say
        # nothing at all while the listening was asked for.
        self._set_page_reading(HISTORY, "music", "Reading the listening")
        self._launch(self._music_history)

    def _on_music_history_failed(self, message: str) -> None:
        self._stop_page_reading(HISTORY)
        self._set_status(f"music history, {message}")

    def _on_music_history(self, count: int) -> None:
        self._stop_page_reading(HISTORY)
        self._set_status(f"{count} songs from your listening history")
        if self._view_kind == HISTORY and self._history_music:
            self.reload()

    @Slot()
    def showHistory(self) -> None:
        self._set_view(HISTORY, -1)

    @Slot(str)
    def selectPlaylist(self, playlist_id: str) -> None:
        if playlist_id:
            self._set_view(PLAYLIST, -1, "", playlist_id)

    @Slot(str, int)
    def movePlaylist(self, playlist_id: str, delta: int) -> None:
        if self._db.move_playlist(playlist_id, delta):
            self.playlistsChanged.emit()

    @Slot(str, str)
    def movePlaylistTo(self, playlist_id: str, target_id: str) -> None:
        """Put a playlist where the one it was dropped on is."""
        if self._db.move_playlist_to(playlist_id, target_id):
            self.playlistsChanged.emit()

    @Slot(str, bool)
    def setPlaylistReversed(self, playlist_id: str, reversed_: bool) -> None:
        """Draw and play a playlist from its end, or from its start again."""
        self._db.set_playlist_reversed(playlist_id, reversed_)
        self.playlistsChanged.emit()
        self.playlistViewChanged.emit()
        if self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self.reload()

    @Slot(str, bool)
    def setPlaylistMusic(self, playlist_id: str, music: bool) -> None:
        """Say that a playlist holds music, or stop saying it.

        The list itself does not change. All it decides is that a press on one
        of its videos reaches the music player instead of mpv.
        """
        self._db.set_playlist_music(playlist_id, music)
        self.playlistsChanged.emit()

    @Slot(str, bool)
    def setPlaylistHidden(self, playlist_id: str, hidden: bool) -> None:
        self._db.set_playlist_hidden(playlist_id, hidden)
        if hidden and self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self._set_view(ALL, -1)
        self.playlistsChanged.emit()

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

    hiddenVideos = Property("QVariantList", _get_hidden, notify=hiddenChanged)
    hiddenCount = Property(int, lambda self: self._db.hidden_count(), notify=hiddenChanged)

    @Slot()
    def refreshPlaylists(self) -> None:
        if self._at_it(self._playlists):
            return
        self._set_status("reading your playlists")
        self._set_notice("Reading your playlists", clear_after_s=120)
        self._playlists = PlaylistsFetcher(self._db, self._cfg, self)
        self._playlists.ready.connect(self._on_playlists)
        self._playlists.failed.connect(
            lambda message: self._set_status(f"playlists, {message}"))
        self._launch(self._playlists)

    def _on_playlists(self, count: int) -> None:
        self._set_notice("")
        self._set_status(f"{count} playlists")
        # A playlist opened off a channel page a day ago and never kept has
        # been read once and is not coming back. Its row exists only so its
        # videos had somewhere to live, and this is the moment to sweep those
        # up, since the list of playlists is being rebuilt anyway.
        self._db.sweep_temporary_playlists()
        self.playlistsChanged.emit()

    @Slot()
    def refreshPlaylist(self) -> None:
        """Read the open playlist again. Its contents change without the list
        of playlists changing at all."""
        if self._view_kind == PLAYLIST:
            self._fetch_playlist_items(self._view_playlist, force=True)

    def _fetch_playlist_items(self, playlist_id: str, force: bool = False) -> None:
        if not playlist_id:
            return
        found = self._db.playlist(playlist_id)
        stamp = (found or {}).get("items_at")
        if not force and stamp and int(time.time()) - int(stamp) < PLAYLIST_TRUST_S:
            return
        self._set_status("reading the playlist")
        self._set_page_reading(PLAYLIST, playlist_id, "Reading the playlist")
        self._read_playlist(playlist_id)

    def _read_playlist(self, playlist_id: str) -> bool:
        """Read what is in one, beside any other being read: each keeps its
        own, and one of them may be on its way into a box."""
        running = self._playlist_items.get(playlist_id)
        if self._at_it(running):
            return True
        worker = PlaylistItemsFetcher(self._db, self._cfg, playlist_id, self)
        worker.ready.connect(self._on_playlist_items)
        worker.failed.connect(self._on_playlist_items_failed)
        self._playlist_items[playlist_id] = worker
        if self._launch(worker):
            return True
        del self._playlist_items[playlist_id]
        return False

    def _on_playlist_items_failed(self, playlist_id: str, message: str) -> None:
        self._stop_page_reading(PLAYLIST, playlist_id)
        self._set_status(f"playlist, {message}")
        if self._box_after_read and self._box_after_read == playlist_id:
            self._box_after_read = ""
            self._set_notice(f"The playlist could not be read, {message}", clear_after_s=8)

    def _on_playlist_items(self, playlist_id: str, count: int) -> None:
        self._stop_page_reading(PLAYLIST, playlist_id)
        self._set_status(f"{count} videos in this playlist")
        self.playlistsChanged.emit()
        if self._box_after_read and self._box_after_read == playlist_id:
            self._box_after_read = ""
            self._copy_playlist_into_box(playlist_id)
        if self._view_kind == PLAYLIST and self._view_playlist == playlist_id:
            self.reload()

    def _get_traffic(self) -> list:
        """Where the requests go, for the small table on How things are."""
        from .. import doctor

        rows = doctor.traffic(self._db, self._cfg)
        for row in rows:
            row["usualText"] = ("no history yet" if not row["windows"]
                                else "usually none" if not row["usual"]
                                else f"usually {row['usual']}")
            row["limitText"] = "no ceiling" if not row["limit"] else f"of {row['limit']}"
        return rows

    def _get_traffic_window_text(self) -> str:
        from .. import doctor

        minutes = max(1, self._cfg.budget_window_s // 60)
        days = doctor.TRAFFIC_DAYS
        span = "day" if days == 1 else f"{days} days"
        return (f"What each endpoint has cost in the last {minutes} min, beside what it usually "
                f"costs and the most it has cost in an unbroken {minutes} min of asking, over the "
                f"last {span}. Measured over spells of asking rather than slices of the clock, "
                f"since the app is not always running. A figure well past the usual one is worth "
                f"a look long before the ceiling is reached.")

    def _get_schedule(self) -> list:
        from .. import doctor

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

    # ---- the companion page ----------------------------------------------
    #
    # What YouTube puts beside the video mpv is playing, the way the side of a
    # watch page does, and mpv's own playlist beside it. A press puts a video
    # on the end of that playlist. Asked only while the page is open, once when
    # a song starts and once for each chip pressed.
    #
    # The Recommended tab of the Now playing page asks the same way about the
    # song Weave is playing. The two are never on screen together, so one set
    # of answers, one worker and one chip remembered serve both, and whichever
    # is showing is the one followed.

    def _rec_video(self) -> str:
        """The video whose recommendations are on screen, or nothing when
        neither page that shows them is."""
        if self._view_kind == COMPANION:
            return self._companion_video
        if self._view_kind == NOWPLAYING and self._now_rec_open:
            return self._now_video_id()
        if self._view_kind == WATCHING and self._watch_rec_open:
            return self._watch_video_id()
        return ""

    @Slot()
    def showCompanion(self) -> None:
        self._set_view(COMPANION, -1)

    def _companion_arrive(self) -> None:
        """On the page, about whatever mpv is playing now."""
        if self._mpv_key.startswith("yt:"):
            self._companion_video = self._mpv_key.split(":", 1)[1]
        self._companion_follow()
        self._name_queue()
        # Naming may have found the title of the one playing, which the page
        # is headed with.
        self.companionChanged.emit()
        self.companionQueueChanged.emit()

    def _companion_heard(self, key: str, title: str) -> None:
        """mpv moved to another video. Its title is kept for the queue, and
        the page follows when it is open."""
        if not key.startswith("yt:"):
            return
        video_id = key.split(":", 1)[1]
        if title and not title.startswith(("http://", "https://")):
            self._companion_known.setdefault(video_id, {})["title"] = title
        self._companion_video = video_id
        if self._view_kind == COMPANION:
            self._companion_follow()
            self.companionQueueChanged.emit()

    def _chip_memory(self, watching: bool | None) -> tuple[str, str]:
        """Where the chip picked is kept, and the one a page starts on: All
        on the video's page, the mix everywhere else. Asked of the view on
        screen unless the caller says which page it is drawing."""
        if watching is None:
            watching = self._view_kind == WATCHING
        if watching:
            return WATCH_CHIP_STATE, watchnext.ALL
        return COMPANION_CHIP_STATE, watchnext.MIX

    def _companion_chip(self, video_id: str, watching: bool | None = None) -> str:
        """The chip last picked, or the nearest this video has: another
        artist's From chip for a From chip, and the page's first chip for
        anything else."""
        state, first = self._chip_memory(watching)
        wanted = self._db.get_state(state, first) or first
        known = self._companion_cache.get(video_id)
        if known is None:
            return wanted
        labels = [chip["label"] for chip in known["chips"]]
        if wanted in labels:
            return wanted
        if wanted.startswith("From "):
            nearest = next((label for label in labels if label.startswith("From ")), "")
            if nearest:
                return nearest
        return first if first in labels else watchnext.MIX

    def _companion_follow(self) -> None:
        """Show what is known about the video, and ask for what is not."""
        if not (self._view_kind == COMPANION
                or (self._view_kind == NOWPLAYING and self._now_rec_open)
                or (self._view_kind == WATCHING and self._watch_rec_open)):
            return
        video_id = self._rec_video()
        if not video_id:
            self.companionChanged.emit()
            return
        chip = self._companion_chip(video_id)
        known = self._companion_cache.get(video_id)
        if known is None:
            self._companion_ask(video_id)
        elif chip not in known["cards"]:
            token = next((one["token"] for one in known["chips"] if one["label"] == chip), "")
            if token:
                self._companion_ask(video_id, chip, token)
        self.companionChanged.emit()

    def _companion_ask(self, video_id: str, chip: str = "", token: str = "") -> None:
        running = self._companion_fetch
        if self._at_it(running):
            # One at a time. Whatever is wanted by then is looked at again
            # when this one lands, which is all that matters after a skip.
            return
        worker = CompanionFetcher(self._db, self._cfg, video_id, chip, token, self)
        worker.beside.connect(self._on_companion_beside)
        worker.chipped.connect(self._on_companion_chipped)
        worker.refused.connect(self._on_companion_refused)
        worker.failed.connect(self._on_companion_failed)
        worker.finished.connect(self._on_companion_done)
        self._companion_fetch = worker
        self._companion_state = "asking"
        if not self._launch(worker):
            self._companion_fetch = None
            self._companion_state = ""

    def _remember_companion_cards(self, cards: list) -> None:
        for card in cards:
            facts = self._companion_known.setdefault(card["video_id"], {})
            facts.setdefault("title", card["title"])
            facts.setdefault("channel", card["channel"])
            facts.setdefault("channel_id", card["channel_id"])
            facts.setdefault("duration", card["duration"])

    def _on_companion_beside(self, video_id: str, chips: list, cards: dict) -> None:
        self._companion_cache[video_id] = {"chips": list(chips), "cards": dict(cards)}
        for found in cards.values():
            self._remember_companion_cards(found)
        self._companion_state = ""

    def _on_companion_chipped(self, video_id: str, chip: str, cards: list) -> None:
        known = self._companion_cache.get(video_id)
        if known is not None:
            known["cards"][chip] = list(cards)
        self._remember_companion_cards(cards)
        self._companion_state = ""

    def _on_companion_refused(self, _video_id: str) -> None:
        self._companion_state = "refused"

    def _on_companion_failed(self, _video_id: str, why: str) -> None:
        self._companion_state = "failed"
        self._companion_why = why

    def _on_companion_done(self) -> None:
        """Followed again whatever came back, since a chip picked before
        needs a second call once the first has said which chips there are,
        and mpv may have moved on meanwhile. Not after a refusal or a failure,
        which would only ask again at once."""
        self._companion_fetch = None
        if self._companion_state == "asking":
            self._companion_state = ""
        if self._companion_state in ("refused", "failed"):
            self.companionChanged.emit()
        else:
            self._companion_follow()
        # The tiles carry titles that the queue may have been waiting for.
        self.companionQueueChanged.emit()

    @Slot(str)
    def chooseCompanionChip(self, label: str) -> None:
        self._db.set_state(self._chip_memory(None)[0], label)
        self._companion_follow()

    @Slot()
    def refreshCompanion(self) -> None:
        """Ask again about the video and the chip shown, dropping what was
        kept for them."""
        video_id = self._rec_video()
        known = self._companion_cache.get(video_id)
        if known is None:
            self._companion_follow()
            return
        chip = self._companion_chip(video_id)
        if chip in (watchnext.MIX, watchnext.ALL):
            self._companion_cache.pop(video_id, None)
        else:
            known["cards"].pop(chip, None)
        self._companion_follow()

    def _companion_shown(self, video_id: str, watching: bool = False) -> list:
        known = self._companion_cache.get(video_id)
        if known is None:
            return []
        return list(known["cards"].get(self._companion_chip(video_id, watching)) or [])

    def _tiles(self, video_id: str, watching: bool = False) -> list:
        return [{"key": f"yt:{card['video_id']}", "title": card["title"],
                 "channel": card["channel"], "channelId": card["channel_id"],
                 "duration": card["duration"],
                 "picture": qml_source(card["picture"])}
                for card in self._companion_shown(video_id, watching)]

    @staticmethod
    def _queued_keys(video_ids) -> list:
        return sorted(f"yt:{one}" for one in video_ids if one)

    def _chips(self, video_id: str, watching: bool = False) -> list:
        known = self._companion_cache.get(video_id)
        chosen = self._companion_chip(video_id, watching)
        labels = ([chip["label"] for chip in known["chips"]] if known is not None
                  else [self._chip_memory(watching)[1]])
        return [{"label": label, "chosen": label == chosen} for label in labels]

    def _refusal_note(self) -> str:
        """Why there are no tiles, when the asking itself went wrong."""
        if self._companion_state == "refused":
            return ("This page has asked YouTube as often as its ceiling allows for now. "
                    "It frees up within a quarter of an hour.")
        if self._companion_state == "failed":
            return f"YouTube did not answer, {self._companion_why}"
        return ""

    def _get_companion_cards(self) -> list:
        return self._tiles(self._companion_video)

    def _get_companion_queued(self) -> list:
        return self._queued_keys(entry.get("video_id") for entry in self._queue_entries())

    companionCards = Property("QVariantList", _get_companion_cards, notify=companionChanged)
    companionQueued = Property("QVariantList", _get_companion_queued,
                               notify=tilesQueuedChanged)

    def _get_companion_chips(self) -> list:
        return self._chips(self._companion_video)

    companionChips = Property("QVariantList", _get_companion_chips, notify=companionChanged)

    def _get_companion_now(self) -> str:
        video_id = self._companion_video
        return str((self._companion_known.get(video_id) or {}).get("title") or "")

    companionNow = Property(str, _get_companion_now, notify=companionChanged)

    def _get_companion_busy(self) -> bool:
        return self._companion_state == "asking"

    companionBusy = Property(bool, _get_companion_busy, notify=companionChanged)

    def _get_companion_note(self) -> str:
        """A line for the page when there is something to say instead of
        tiles, or beside them."""
        if not self._companion_video:
            return ("Nothing is playing in mpv yet. Start a video there, and what YouTube "
                    "puts beside it shows up here.")
        refused = self._refusal_note()
        if refused:
            return refused
        if not self._mpv_running:
            return "mpv is not running. A press starts it with that video."
        return ""

    companionNote = Property(str, _get_companion_note, notify=companionChanged)

    # mpv's playlist.

    def _on_mpv_playlist(self, entries: list) -> None:
        self._mpv_playlist = list(entries)
        if self._view_kind == COMPANION:
            self._name_queue()
        # Whether a tile says it is in the queue follows the playlist.
        self.tilesQueuedChanged.emit()
        self.companionQueueChanged.emit()

    def _on_mpv_loop(self, looping: bool) -> None:
        self._mpv_looping = bool(looping)
        self.companionQueueChanged.emit()

    def _on_mpv_connection(self, connected: bool) -> None:
        self._mpv_running = bool(connected)
        if not connected:
            # Gone, or between two looks at it. Either way nothing goes round.
            self._mpv_looping = False
        self.companionChanged.emit()
        self.companionQueueChanged.emit()

    def _queue_entries(self) -> list[dict]:
        out = []
        for entry in self._mpv_playlist:
            video_id = ids.youtube_video_id(entry["url"]) or ""
            waiting = getattr(self, "_waiting", None)
            if not video_id and waiting is not None and waiting.holds(entry["url"]):
                # The picture mpv waits in stands for the stream.
                video_id = waiting.key.split(":", 1)[1]
            out.append(dict(entry, video_id=video_id))
        return out

    def _name_queue(self) -> None:
        """Titles for what is in mpv's playlist: from what was shown here,
        from what is stored, and from oembed for the rest, a few at a time."""
        wanted = [entry["video_id"] for entry in self._queue_entries()
                  if entry["video_id"] and not (self._companion_known.get(entry["video_id"])
                                                or {}).get("title")]
        if not wanted:
            return
        for video_id, facts in self._db.known_videos(wanted).items():
            known = self._companion_known.setdefault(video_id, {})
            if not known.get("title"):
                known["title"] = facts["title"]
            known.setdefault("channel", facts["channel"])
            known.setdefault("duration", fmt.duration_text(facts["duration_s"]))
        unknown = [video_id for video_id in wanted
                   if not (self._companion_known.get(video_id) or {}).get("title")
                   and video_id not in self._companion_asked]
        if not unknown or (self._companion_namer is not None
                           and self._companion_namer.isRunning()):
            return
        unknown = unknown[:8]
        self._companion_asked.update(unknown)
        self._companion_namer = QueueNamer(self._db, self._cfg, unknown, self)
        self._companion_namer.named.connect(self._on_queue_named)
        self._launch(self._companion_namer)

    def _on_queue_named(self, found: dict) -> None:
        for video_id, facts in found.items():
            known = self._companion_known.setdefault(video_id, {})
            if not known.get("title"):
                known["title"] = facts.get("title") or ""
            known.setdefault("channel", facts.get("channel") or "")
        self.companionQueueChanged.emit()
        # The one playing is among them, and the page is headed with it.
        self.companionChanged.emit()

    def _get_companion_queue(self) -> list:
        entries = self._queue_entries()
        playing = next((place for place, entry in enumerate(entries) if entry["current"]), -1)
        rows = []
        for place, entry in enumerate(entries):
            video_id = entry["video_id"]
            facts = self._companion_known.get(video_id) or {}
            rows.append({
                "key": f"yt:{video_id}" if video_id else "",
                "title": facts.get("title") or entry["title"] or entry["url"],
                "channel": facts.get("channel") or "",
                "channelId": facts.get("channel_id") or "",
                "duration": facts.get("duration") or "",
                "picture": (qml_source(f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg")
                            if video_id else ""),
                "playing": place == playing,
                "played": 0 <= place < playing,
            })
        return rows

    companionQueue = Property("QVariantList", _get_companion_queue,
                              notify=companionQueueChanged)

    def _get_companion_looping(self) -> bool:
        return self._mpv_looping

    companionLooping = Property(bool, _get_companion_looping, notify=companionQueueChanged)

    def _get_mpv_running(self) -> bool:
        return self._mpv_running

    mpvRunning = Property(bool, _get_mpv_running, notify=companionQueueChanged)

    # Presses.

    def _companion_card_at(self, index: int) -> dict | None:
        shown = self._companion_shown(self._companion_video)
        return shown[index] if 0 <= index < len(shown) else None

    def _companion_card(self, key: str) -> dict | None:
        """A video of the companion page by its key: a tile from any answer
        kept, or else an entry of mpv's playlist, as much as is known of it."""
        video_id = key.split(":", 1)[1] if key.startswith("yt:") else ""
        if not video_id:
            return None
        for known in self._companion_cache.values():
            for cards in known["cards"].values():
                for card in cards:
                    if card["video_id"] == video_id:
                        return card
        facts = self._companion_known.get(video_id) or {}
        if not facts.get("title"):
            return self._queued_song_card(video_id)
        return {"video_id": video_id, "title": facts["title"],
                "channel": facts.get("channel") or "", "channel_id": facts.get("channel_id") or "",
                "duration": facts.get("duration") or "", "views": "", "age": "",
                "picture": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"}

    def _queued_song_card(self, video_id: str) -> dict | None:
        """A song in Weave's own queue, in a tile's shape, so its menu can put
        it in a box and share it the way a tile's does."""
        if self._audio is None:
            return None
        for entry in self._audio.queue_entries():
            if str(entry.get("key") or "") != f"yt:{video_id}":
                continue
            return {"video_id": video_id, "title": str(entry.get("title") or ""),
                    "channel": str(entry.get("artist") or ""),
                    "channel_id": str(entry.get("artistId") or entry.get("channelId") or ""),
                    "duration": (str(entry.get("duration") or "")
                                 or fmt.duration_text(entry.get("duration_s"))),
                    "views": "", "age": "",
                    "picture": (plain_source(entry.get("thumbnail"))
                                or f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg")}
        return None

    def _companion_song(self, key: str) -> dict | None:
        """A tile as a box of songs keeps it."""
        card = self._companion_card(key)
        if card is None:
            return None
        return {"key": key, "ext_id": card["video_id"], "title": card["title"],
                "artist": card["channel"] or None, "artist_id": card["channel_id"] or None,
                "thumbnail_url": card["picture"] or None,
                "duration_s": self._seconds(card["duration"])}

    def _companion_hand(self, index: int, how: str) -> None:
        card = self._companion_card_at(index)
        if card is None:
            return
        url = ids.watch_url("youtube", card["video_id"])
        if how == "end":
            went = self._player.append(url)
            said = "Put on the end of mpv's queue"
        else:
            went = self._player.insert_next(url, play=how == "now")
            said = "Playing it now" if how == "now" else "Playing it next in mpv"
        if went:
            self._set_notice(said, clear_after_s=3)
            return
        # No mpv to tell, so one is started with it, the way any card does.
        self._hand_over(f"yt:{card['video_id']}", url, card["title"], None, False)

    @Slot(int)
    def companionAdd(self, index: int) -> None:
        self._companion_hand(index, "end")

    @Slot(int)
    def companionPlayNext(self, index: int) -> None:
        self._companion_hand(index, "next")

    @Slot(int)
    def companionPlayNow(self, index: int) -> None:
        self._companion_hand(index, "now")

    @Slot(int)
    def companionJump(self, index: int) -> None:
        self._player.jump(index)

    @Slot(int)
    def companionRemove(self, index: int) -> None:
        self._player.remove(index)

    @Slot()
    def companionClear(self) -> None:
        self._player.clear()

    @Slot(int, int)
    def companionMove(self, index: int, target: int) -> None:
        """A row of the queue put where another one is, the others moving
        aside, the way a playlist is dragged."""
        if index == target or index < 0 or target < 0:
            return
        self._player.move(index, target + 1 if target > index else target)

    @Slot(str, result=int)
    def companionSaveQueue(self, name: str) -> int:
        """mpv's playlist as a box of songs, in its order."""
        songs = []
        for entry in self._queue_entries():
            video_id = entry["video_id"]
            if not video_id:
                continue
            facts = self._companion_known.get(video_id) or {}
            songs.append({"ext_id": video_id, "title": facts.get("title") or video_id,
                          "artist": facts.get("channel") or None,
                          "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
                          "duration_s": self._seconds(facts.get("duration"))})
        if not songs:
            self._set_notice("Nothing in mpv's queue to keep", clear_after_s=4)
            return -1
        made = self.createMusicBox(name)
        if made < 0:
            return -1
        self._db.put_many_in_music_box(made, songs)
        self._set_notice(f"mpv's queue is kept as {name.strip()}", clear_after_s=4)
        self.musicBoxesChanged.emit()
        return made

    @Slot()
    def showMusicSettings(self) -> None:
        self._set_view(MUSIC_SETTINGS, -1)

    @Slot()
    def showNowPlaying(self) -> None:
        """The page about the track that is playing.

        A view like any other, so walking back from it lands wherever you were,
        and the back button describes that view rather than this one.
        """
        if self._audio is None or not self._audio.hasQueue:
            return
        self._set_view(NOWPLAYING, -1)

    @Slot()
    def closeNowPlaying(self) -> None:
        """Leave the page, keeping the music playing.

        Walking back is right when this page is what was landed on last.
        Anything else means it was left by another route already, and stepping
        back then would throw away a view nobody asked to leave.
        """
        if self._view_kind != NOWPLAYING:
            return
        if self._nav.previous() is not None:
            self.goBack()
        else:
            self._set_view(ALL, -1)

    @Slot()
    def toggleNowPlaying(self) -> None:
        if self._view_kind == NOWPLAYING:
            self.closeNowPlaying()
        else:
            self.showNowPlaying()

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

    def _recommended_line(self) -> str:
        """When the suggestions were last read, for the row above them.

        A page of cards with a button over it and nothing else says nothing
        about why they are what they are. Their age is the answer to that, and
        it is also the answer to whether pressing the button is worth a
        request.
        """
        age = self._db.recommended_age_s()
        count = self._db.recommended_count()
        if age is None or not count:
            return "Nothing read yet"
        return f"Read {fmt.age_text(int(time.time()) - age)} · {count} suggestions"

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
        from ..sources import ytmusic

        ytmusic.configure(self._cfg.music_identity)
        self._shelves = []
        self.cookiesChanged.emit()
        self.musicChanged.emit()
        self._set_status(f"Cookies now read from {self._get_cookie_choice()}")

    def tidyPictures(self) -> None:
        """Drop the pictures that are past their time or over the ceiling."""
        self._run_cache_job(ImageCacheJob.TIDY)

    def _run_cache_job(self, what: str) -> None:
        if self._at_it(self._cache_job):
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

    def _on_cache_job(self, what: str, held: int, dropped: int) -> None:
        self._cache_working = False
        self._cache_held = held
        self._cache_line = (f"{held / 1024 / 1024:.1f} MB of a "
                            f"{imagecache.ceiling_label(self._ceiling_mb())} "
                            f"ceiling, kept for {self._cfg.image_days} days")
        self.cacheChanged.emit()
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

    reportPath = Property(str, lambda self: self._report_path, notify=reportChanged)

    @Slot()
    def showReport(self) -> None:
        """Open the folder the last report went to, so it can be attached to
        something without hunting for it."""
        if self._report_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._report_path).parent)))

    @Slot()
    def showRecommended(self) -> None:
        self._set_view(RECOMMENDED, -1)

    @Slot()
    def refreshRecommended(self) -> None:
        self._fetch_recommended(force=True)

    def _fetch_recommended(self, force: bool = False, start: int = 1,
                           append: bool = False) -> None:
        # Whether or not this call ends up asking YouTube for anything new,
        # the suggestions already on hand may still be missing a picture for
        # the channel behind them, so that is checked every time this is
        # reached rather than only when a fresh page comes in.
        self._fetch_loose_avatars()
        if self._at_it(self._recommended):
            return
        # An empty list is worth asking for whatever its age. Otherwise a run
        # that came back with nothing wedges the view until the age runs out.
        age = self._db.recommended_age_s()
        if (not force and age is not None and age < RECOMMENDED_TRUST_S
                and self._db.recommended_count()):
            return
        self._loading_more = append
        self._set_status("asking YouTube for more" if append
                         else "asking YouTube what it suggests")
        if append:
            self._set_notice("Loading more", clear_after_s=90)
        else:
            self._set_page_reading(RECOMMENDED, "", "Asking YouTube what it suggests")
        # Where the next helping starts, counted in the positions asked for
        # rather than in the rows that survived. A slice is filtered on the way
        # in, radio rows and rows with no title among them, so deriving the
        # next start from how many rows are STORED stands still whenever a
        # slice yields none and asks for the same positions for ever.
        self._recommended_next = start + PAGE * 2
        self._recommended = RecommendationsFetcher(self._db, self._cfg, PAGE * 2, start,
                                                   append, parent=self)
        self._recommended.ready.connect(self._on_recommended)
        self._recommended.failed.connect(self._on_recommended_failed)
        self._launch(self._recommended)

    def _on_recommended_failed(self, message: str) -> None:
        """Something really went wrong, as opposed to a slice with nothing in
        it, which is an answer. The flag has to come down either way, or the
        foot of the page never asks for anything again."""
        self._loading_more = False
        self._set_notice("")
        self._stop_page_reading(RECOMMENDED)
        self._set_status(f"recommendations, {message}")

    def _on_recommended(self, count: int) -> None:
        # The row above the cards says how old they are, so it has to hear
        # about this. It used to be told only when the view changed, which
        # meant leaving the page and coming back to see the answer move.
        self.recommendedChanged.emit()
        self._loading_more = False
        self._set_notice("")
        self._stop_page_reading(RECOMMENDED)
        held = self._db.recommended_count()
        if count:
            self._empty_slices = 0
            self._set_status(f"{held} suggestions")
        else:
            # One empty slice is not the end. YouTube builds this list afresh
            # for every request and a slice with nothing in it can be followed
            # by a full one, measured against the endpoint. So the next slice
            # is asked for at once, since nothing was added and the foot of the
            # page cannot ask again by itself, and only the second empty one in
            # a row is taken as the end.
            self._empty_slices += 1
            if self._empty_slices < 2 and held:
                self._set_status("asking YouTube for more")
                # Asked for on the way back rather than from here. This is the
                # worker's own answer, and the thread that sent it has not
                # finished yet, so starting the next one now is refused as one
                # already running and the page is left waiting for ever.
                QTimer.singleShot(0, lambda: self._fetch_recommended(
                    force=True, start=self._recommended_next, append=True))
                return
            self._exhausted = bool(held)
            self._set_status(f"{held} suggestions, which is every one YouTube has for now"
                             if held else "YouTube suggested nothing")
        if self._view_kind == RECOMMENDED:
            self.reload()
        # The batch that just landed may name channels the earlier check, run
        # before this one was on hand, could not have seen yet.
        self._fetch_loose_avatars()

    def _fetch_loose_avatars(self) -> None:
        """Ask for a picture for every suggested channel that still has none.

        A suggestion names its channel but never carries a picture for it,
        only a channel's own page does, so this is what a card's icon is
        actually waiting on. One worker fetches the whole batch, bounded by
        the same request budget every other browse call answers to, and
        redraws the grid once it is done if the suggestions are still what is
        showing.
        """
        if self._at_it(self._avatars):
            return
        keys = self._db.channels_missing_picture(
            self._db.channels_named_in(self._db.RECOMMENDED))
        if not keys:
            return
        self._avatars = ChannelAvatarsFetcher(self._db, self._cfg, keys, parent=self)
        self._avatars.ready.connect(self._on_loose_avatars)
        self._launch(self._avatars)

    def _on_loose_avatars(self, found: int) -> None:
        if found and self._view_kind == RECOMMENDED:
            self.reload()

    @Slot(int)
    def selectGroup(self, group_id: int) -> None:
        self._set_view(ALL if group_id < 0 else GROUP, group_id)

    @Slot(int)
    def selectBox(self, box_id: int) -> None:
        self._set_view(BOX, box_id)

    @Slot(str)
    def openLink(self, address: str) -> None:
        """Hand an address written in a description to the browser.

        Weave opens videos itself and everything else outside, and a
        description is somebody else's writing, so what arrives here is not
        trusted to be an address at all. Only http and https are passed on:
        the markup is built from http and https alone, and a scheme that
        slipped past that would be handed to the desktop to act on.
        """
        # What a description's markup had to escape comes back escaped, so an
        # address with a second parameter arrived as ...&amp;t=90s, which
        # hides the time and hands the browser a parameter nobody wrote.
        address = html.unescape(address or "")
        url = QUrl(address)
        if url.scheme().lower() not in ("http", "https") or not url.host():
            self._set_status("that link cannot be opened")
            return
        # Something on YouTube is answered here rather than in a browser.
        found = ids.youtube_link(address)
        if found is not None and self._open_youtube_link(found):
            return
        QDesktopServices.openUrl(url)
        self._set_status(f"opened {url.host()} in the browser")

    @Slot(str, result=str)
    def titleLinks(self, title: str) -> str:
        """A title as markup when a channel's handle in it can be pressed, and
        empty when nothing in it can, so the title stays plain text."""
        return fmt.title_linked(title or "")

    # ---- a YouTube link pressed in a description ---------------------------

    def _open_youtube_link(self, link) -> bool:
        """Answer a YouTube address inside the window. Says whether it did.

        A time in a link to the very video being played goes to that time. A
        video is shown on a card beside the press, since most of the time what
        is wanted is to know what it is before deciding to watch it. A channel
        opens on its videos and a playlist opens as one, the way both do when
        they are reached from inside the window.
        """
        if link.kind == "video":
            key = ids.video_key(link.video_id)
            if link.start_s is not None:
                if key == self._mpv_key and self._player.seek(link.start_s):
                    return True
                if self._audio is not None and \
                        str((self._audio.track or {}).get("key") or "") == key:
                    self._audio.seekTo(link.start_s)
                    return True
            self._show_preview(link)
            return True
        if link.kind == "channel":
            if link.channel.kind == "id":
                self.openChannel(ids.channel_key(link.channel.value))
                return True
            return self._look_up_link(link)
        if link.kind == "playlist":
            return self._look_up_link(link)
        return False

    def _look_up_link(self, link) -> bool:
        if self._asking("_link_target", link):
            return True
        worker = LinkTarget(self._cfg, link, self)
        worker.channel.connect(self._while("_link_target", worker, self._on_link_channel))
        worker.playlist.connect(self._while("_link_target", worker, self._on_link_playlist))
        worker.failed.connect(self._while("_link_target", worker, self._on_link_target_failed))
        self._start_channel_looking(OPENING_PLAYLIST if link.kind == "playlist"
                                    else LOOKING_WORDS)
        if not self._instead("_link_target", worker, link):
            self._stop_channel_looking()
            return False
        return True

    def _on_link_channel(self, key: str, _name: str) -> None:
        self._stop_channel_looking()
        if self._here() == self._looking_from:
            self.openChannel(key)

    def _on_link_playlist(self, playlist_id: str, title: str) -> None:
        self._stop_channel_looking()
        if self._here() == self._looking_from:
            self.openChannelPlaylist(playlist_id, title or "A linked playlist")

    def _on_link_target_failed(self, why: str) -> None:
        self._stop_channel_looking()
        self._set_status(f"could not open that link, {why}")

    def _show_preview(self, link) -> None:
        """Put the card up with what is already known, and ask for the rest.

        The picture comes from the id for nothing. The title, who made it and
        how long it is are known already for a video stored here, and asked of
        the music service otherwise, which answers in about a tenth of a
        second. How long it is decides where the mark for the link's time goes.
        """
        key = ids.video_key(link.video_id)
        row = self._video_for_detail(key) or {}
        # Built apart from the card. The card is a look at a video, not an
        # entry for the queue; the one the card hands the player carries who
        # made it, and is built in previewListen.
        address = ids.watch_url("youtube", link.video_id)
        self._preview = {
            "key": key, "ext_id": link.video_id,
            "title": str(row.get("title") or ""),
            "channel": str(row.get("channel_title") or ""),
            "channelKey": str(row.get("channel_key") or ""),
            "thumbnail_url": f"https://i.ytimg.com/vi/{link.video_id}/hqdefault.jpg",
            "duration_s": row.get("duration_s"),
            "views": row.get("views"),
            "start_s": link.start_s,
            "url": address,
            "loading": not (row.get("title") and row.get("duration_s")),
        }
        self.linkPreviewChanged.emit()
        if not self._preview["loading"]:
            return
        if self._at_it(self._link_facts):
            self._link_facts.cancel()
        self._link_facts = LinkFacts(self._cfg, link.video_id, self)
        self._link_facts.ready.connect(self._on_link_facts)
        self._link_facts.failed.connect(self._on_link_facts_failed)
        if not self._launch(self._link_facts):
            self._preview["loading"] = False

    def _on_link_facts(self, video_id: str, facts: dict) -> None:
        # Kept whether or not the card is still up, since the press it answers
        # is the one most likely to be made again.
        self._keep_linked_video(video_id, facts)
        if self._preview.get("ext_id") != video_id:
            return
        self._preview = self._filled_preview(self._preview, facts)
        self.linkPreviewChanged.emit()

    @staticmethod
    def _filled_preview(preview: dict, facts: dict) -> dict:
        """The card with what the music service said filled into its gaps."""
        preview = dict(preview, loading=False)
        for name, into in (("title", "title"), ("channel", "channel"),
                           ("duration_s", "duration_s"), ("views", "views")):
            if not preview.get(into) and facts.get(name):
                preview[into] = facts[name]
        if not preview.get("channelKey") and ids.CHANNEL_ID.match(facts.get("channel_id") or ""):
            preview["channelKey"] = ids.channel_key(facts["channel_id"])
        return preview

    def _keep_linked_video(self, video_id: str, facts: dict) -> None:
        """Store a video met behind a link, or met in mpv when something else
        handed it over, as any other video is stored.

        Pressing the same link again then finds it here and asks nothing, and
        a search of what is stored finds it too. It comes in the way a video
        put in a box does: its channel is kept without being followed, so it
        never reaches All or the feed. A video already here keeps what it has
        and only gains a length it lacked, which is what made the card ask.
        A broadcast has no length to keep and is left out.
        """
        if facts.get("live"):
            return
        key = ids.video_key(video_id)
        self._db.remember_video(key, {
            "ext_id": video_id,
            "title": facts.get("title") or "",
            "channel_ext_id": facts.get("channel_id") if ids.CHANNEL_ID.match(
                facts.get("channel_id") or "") else "",
            "channel_name": facts.get("channel") or "",
            "duration_s": facts.get("duration_s"),
            "views": facts.get("views"),
            "published_at": facts.get("published_at"),
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        })
        # Nothing for a row that has its length, and a stored row keeps the
        # rest of what it had whatever this says.
        self._db.fill_lengths([(key, facts.get("duration_s"), None)])

    def _on_link_facts_failed(self, video_id: str, why: str) -> None:
        if self._preview.get("ext_id") != video_id:
            return
        self._preview = dict(self._preview, loading=False)
        self.linkPreviewChanged.emit()
        self._set_status(f"could not say what that video is, {why}")

    def _get_link_preview(self) -> dict:
        """The card, in the shape the window draws."""
        found = self._preview
        if not found:
            return {}
        length = found.get("duration_s")
        start = found.get("start_s")
        return {
            "key": found["key"],
            "title": found.get("title") or "A video on YouTube",
            "channel": found.get("channel") or "",
            "channelKey": found.get("channelKey") or "",
            "thumbnail": qml_source(found["thumbnail_url"]),
            "durationText": fmt.duration_text(length),
            "viewsText": fmt.count_text(found.get("views")),
            "startText": fmt.duration_text(start) if start else "",
            # Where the link's time falls along the video, for the mark on the
            # picture. Unknown until the length is.
            "startAt": (min(1.0, start / length) if start and length else -1.0),
            "loading": bool(found.get("loading")),
            "copied": bool(found.get("copied")),
        }

    linkPreview = Property("QVariantMap", _get_link_preview, notify=linkPreviewChanged)

    @Slot()
    def closePreview(self) -> None:
        if self._preview:
            self._preview = {}
            self.linkPreviewChanged.emit()

    @Slot()
    def previewPlay(self) -> None:
        """Watch it in mpv, from the link's time if it gave one."""
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        if start:
            self._seek_on_start = (found["key"], int(start), time.monotonic())
        self._hand_over(found["key"], found["url"], found.get("title") or "", None, False)
        self.closePreview()

    @Slot()
    def previewListen(self) -> None:
        """Listen to it, from the link's time if it gave one."""
        found = self._preview
        if not found or self._audio is None:
            return
        track = {
            "key": found["key"], "title": found.get("title") or "",
            "artist": found.get("channel") or "",
            "thumbnail": square_source(qml_source(found["thumbnail_url"])),
            "artistId": (found.get("channelKey") or "").split(":", 1)[-1],
            "live": False, "url": found["url"],
        }
        if not self._behind_the_rest([track]):
            self._audio.play_items([track], at_s=float(found.get("start_s") or 0))
        self.closePreview()

    @Slot(int)
    def previewToBox(self, box_id: int) -> None:
        found = self._preview
        if not found:
            return
        channel = (found.get("channelKey") or "").split(":", 1)[-1]
        row = {"key": found["key"], "ext_id": found["ext_id"],
               "title": found.get("title") or "", "channel_name": found.get("channel"),
               "channel_ext_id": channel if ids.CHANNEL_ID.match(channel) else None,
               "duration_s": found.get("duration_s"), "views": found.get("views"),
               "thumbnail_url": found["thumbnail_url"], "published_at": None}
        if not self._db.add_to_box(box_id, found["key"], row):
            self._set_status("that video could not be stored")
            return
        self.boxesChanged.emit()
        self._set_status("put in the box")
        self.closePreview()

    @Slot()
    def previewShare(self) -> None:
        """Put the address on the clipboard, with the link's time if it had
        one, and say so on the card for a moment."""
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        QGuiApplication.clipboard().setText(
            found["url"] + (f"&t={int(start)}s" if start else ""))
        self._set_status("address copied")
        self._preview = dict(found, copied=True)
        self.linkPreviewChanged.emit()
        key = found["key"]
        QTimer.singleShot(int(COPIED_ON_CARD_S * 1000), lambda: self._uncopy_preview(key))

    def _uncopy_preview(self, key: str) -> None:
        if self._preview.get("key") == key and self._preview.get("copied"):
            self._preview = dict(self._preview, copied=False)
            self.linkPreviewChanged.emit()

    @Slot()
    def previewInBrowser(self) -> None:
        found = self._preview
        if not found:
            return
        start = found.get("start_s")
        QDesktopServices.openUrl(QUrl(found["url"] + (f"&t={int(start)}s" if start else "")))
        self.closePreview()

    @Slot(str)
    def openChannel(self, channel_key: str) -> None:
        if not channel_key:
            return
        # Every channel opens on its videos. Which half of the last one was
        # showing says nothing about this one.
        if self._channel_tab != "videos":
            self._channel_tab = "videos"
            self.channelTabChanged.emit()
        self._set_view(CHANNEL, -1, channel_key)
        found = self._db.channel(channel_key)
        if not found:
            # Reached from a card in the suggestions, the history or a search,
            # where the channel is a stranger and has no row yet. One is kept
            # for it, not followed, so the page has somewhere to put the name
            # and the picture the lookup below is about to bring back.
            ext_id = channel_key.split(":", 1)[-1]
            if not ids.CHANNEL_ID.match(ext_id):
                return
            self._db.remember_channel(channel_key, "youtube", ext_id)
            found = self._db.channel(channel_key)
        if found and found["platform"] == "youtube" and \
                self._db.channel_details_are_stale(channel_key):
            self._fetch_channel_details(channel_key, found["ext_id"])
        if found and found["platform"] == "youtube":
            self._fetch_channel_feed(channel_key, found["ext_id"])

    channelTab = Property(str, lambda self: self._channel_tab, notify=channelTabChanged)
    channelPlaylists = Property("QVariantList", lambda self: self._channel_playlists(),
                                notify=channelTabChanged)

    def _channel_playlists(self) -> list:
        if not self._view_channel:
            return []
        return [{"key": row["ext_id"], "title": row["title"],
                 # A count only once it has been opened, since the listing
                 # carries none and asking for one is a request each.
                 "itemsText": f"{row['items']} videos" if row["items"] else "",
                 "thumbnail": qml_source(row["thumbnail_url"]),
                 "kept": row["origin"] == "channel"}
                for row in self._db.channel_playlists(self._view_channel)]

    def _get_group_shows(self) -> str:
        """Which half of the group showing is being looked at, or all of it.

        Answers all anywhere but in a group, so the row of buttons has
        something to be accented by even while it is on its way out of view.
        """
        if self._view_kind != GROUP:
            return GROUP_SHOWS_ALL
        return self._db.group_shows(self._view_id)

    groupShows = Property(str, _get_group_shows, notify=groupShowsChanged)

    @Slot(str)
    def showInGroup(self, which: str) -> None:
        """Look at all of this group, its videos or its streams.

        Stored on the group, so it is still what it was on the next visit and
        after a restart. Both readings are of rows already here, so this is a
        reload and never a request.
        """
        if which not in GROUP_SHOWS or self._view_kind != GROUP:
            return
        if which == self._db.group_shows(self._view_id):
            return
        if not self._db.set_group_shows(self._view_id, which):
            return
        self.groupShowsChanged.emit()
        self.reload()

    @Slot(str, bool)
    def wantMembers(self, channel_key: str, wanted: bool) -> None:
        """Start or stop reading this channel's members tab.

        Pressing it on asks now rather than waiting for the poller to come
        round to this channel, which can be hours: a button that only sets a
        flag and shows nothing reads as a button that does not work. Pressing
        it off keeps every row already read and simply stops asking, so what
        was paid for once is not thrown away and not fetched again.
        """
        if not channel_key:
            return
        self._db.set_members_wanted(channel_key, wanted)
        self._members_note = ""
        self._members_note_channel = ""
        self.viewChanged.emit()
        if not wanted:
            self._set_status("no longer reading that channel's members tab")
            self.reload()
            return
        found = self._db.channel(channel_key)
        if not found or found.get("platform") != "youtube":
            return
        if self._asking("_channel_members", channel_key):
            return
        self._set_notice("reading the members tab")
        self._members_channel = channel_key
        self._channel_members = ChannelMembersFetcher(
            self._db, self._cfg, channel_key, found["ext_id"], self)
        self._channel_members.fetched.connect(self._on_channel_members)
        self._channel_members.absent.connect(self._on_no_membership)
        self._channel_members.failed.connect(self._on_members_failed)
        self._channel_members.about = channel_key
        self._launch(self._channel_members)

    @Slot()
    def clearMembersNote(self) -> None:
        """Take the answer off the banner.

        Called by the bar that draws its own time running out, so the moment it
        fills and the moment the words go are the same event rather than two
        timers that can drift apart.
        """
        if not self._members_note:
            return
        self._members_note = ""
        self._members_note_channel = ""
        self.viewChanged.emit()

    def _say_about_members(self, channel_key: str, note: str) -> None:
        """Put an answer on the channel page itself."""
        self._members_note = note
        self._members_note_channel = channel_key
        self._members_note_at += 1
        self.viewChanged.emit()

    def _on_channel_members(self, channel_key: str, stored: int) -> None:
        self._set_notice("")
        held = bool((self._db.channel(channel_key) or {}).get("member_of"))
        count = self._db.channel_members_count(channel_key)
        if not count:
            # The tab answered, and with nothing in it. A channel can sell a
            # membership and have published nothing behind it.
            note = MEMBERS_NONE_YET
        elif held:
            note = MEMBERS_HELD
        else:
            note = MEMBERS_NOT_HELD
        self._say_about_members(channel_key, note)
        if self._view_channel == channel_key:
            self.reload()
        self._set_status(f"read {stored} from that channel's members tab" if stored
                         else "that channel's members tab holds nothing new")

    def _on_no_membership(self, channel_key: str) -> None:
        """The tab did not answer, so there is nothing to read.

        The button stays where it is. A channel can open a membership later,
        and a button that vanishes without a word looks like one that broke.
        """
        self._set_notice("")
        self._say_about_members(channel_key, MEMBERS_NONE_YET)
        self._set_status("that channel sells no membership")

    def _on_members_failed(self, channel_key: str, message: str) -> None:
        self._set_notice("")
        self._db.set_members_wanted(channel_key, False)
        self._say_about_members(channel_key,
                                f"That did not work.\n{message}\nPress Members to try again.")
        self._set_status(f"could not read the members tab, {message}")

    @Slot(str)
    def showChannelTab(self, which: str) -> None:
        if which not in ("videos", "playlists", "streams", "members",
                         "music") or which == self._channel_tab:
            return
        self._channel_tab = which
        self.channelTabChanged.emit()
        if which == "playlists":
            self._fetch_channel_playlists()
        elif which == "music":
            self._fetch_channel_music()
        else:
            # Videos and streams are two readings of what is stored, so
            # walking between them is a reload rather than a request.
            self.reload()

    # ---- the music a channel releases ------------------------------------

    def _fetch_channel_music(self) -> None:
        """The songs of whoever this channel releases as.

        Only when the tab is opened, and never for the whole feed, since the
        question costs requests and most channels have no answer to it. The
        identity found is kept on the channel, an empty one included, so an
        ordinary channel is asked once and never again.
        """
        key = self._view_channel
        if not key or (self._channel_music_busy and self._channel_music_key == key):
            return
        if self._channel_music_key == key and self._channel_music:
            return
        row = self._db.channel(key) or {}
        # One still reading another channel's records has them for nobody.
        if self._at_it(self._artist_music):
            self._artist_music.cancel()
        self._artist_music = None
        self._channel_music_busy = False
        self._channel_music_key = key
        self._channel_music = []
        self._channel_music_groups = []
        self._channel_music_from_cache = False
        self._channel_music_name = ""
        kept = self._kept_channel_music(key)
        if kept is not None:
            # Whatever its age. Something to press now beats the right answer
            # in eight seconds, and the right answer arrives behind it anyway.
            self._channel_music = kept.get("songs") or []
            self._channel_music_groups = kept.get("groups") or []
            self._channel_music_from_cache = True
            self._channel_music_name = str(row.get("music_artist_name") or "")
            self.channelTabChanged.emit()
            if time.time() - self._db.get_int(f"channel_music_at.{key}", 0) \
                    <= CHANNEL_MUSIC_TRUST_S:
                return
        asked = row.get("music_checked_at")
        known = str(row.get("music_artist_id") or "")
        if asked and not known:
            # Asked before, and this channel has no music side. Nothing is
            # spent finding that out a second time.
            self.channelTabChanged.emit()
            return
        self._channel_music_busy = True
        self.channelTabChanged.emit()
        worker = ArtistMusic(
            self._cfg, key, str(row.get("ext_id") or ""),
            self._db.channel_video_ids(key, ArtistMusic.SAMPLE), known, parent=self)
        worker.ready.connect(self._while("_artist_music", worker, self._on_channel_music))
        worker.growing.connect(
            self._while("_artist_music", worker, self._on_channel_music_growing))
        worker.failed.connect(
            self._while("_artist_music", worker, self._on_channel_music_failed))
        if not self._instead("_artist_music", worker, key):
            self._channel_music_busy = False

    def _kept_channel_music(self, key: str) -> dict | None:
        """What was read last time, while it is still worth trusting.

        Only the identity was being kept before, so every visit read the whole
        catalogue again, which is two requests and several seconds for a list
        that changes about as often as a playlist does. With the records read
        as well it is a good deal more than two.

        Age is not asked here on purpose. What was read last time is drawn at
        once however old it is, and the caller decides whether to read it
        again behind what is already on the page.

        A stored plain list is what this kept before the records existed. It is
        answered as nothing rather than as songs without their records, so the
        first visit after an update reads them once and keeps them.
        """
        if not self._db.get_int(f"channel_music_at.{key}", 0):
            return None
        stored = self._db.get_state(f"channel_music.{key}")
        if not stored:
            return None
        try:
            kept = json.loads(stored)
        except ValueError:
            return None
        return kept if isinstance(kept, dict) else None

    def _keep_channel_music(self, key: str, songs: list, groups: list) -> None:
        self._db.set_state(f"channel_music.{key}",
                           json.dumps({"songs": songs, "groups": groups}))
        self._db.set_state(f"channel_music_at.{key}", str(int(time.time())))

    def _on_channel_music_growing(self, key: str, groups: list) -> None:
        """The records read so far, while the rest are still being asked for.

        A channel with fifteen records is sixteen calls and eight seconds, and
        a page that sits empty for eight seconds and then fills all at once is
        the same wait spent worse.

        Only into a page that has nothing on it. Where something was drawn from
        what was kept, a partial reading would take records off the page and
        put them back one at a time, which is worse than a page that simply
        changes once when the reading lands.
        """
        if key != self._view_channel or self._channel_music_from_cache:
            return
        self._channel_music_groups = list(groups)
        self.channelTabChanged.emit()

    def _on_channel_music(self, key: str, found: dict) -> None:
        self._channel_music_busy = False
        # Kept whatever the answer was. A channel with no music side is a fact
        # worth remembering, not a question to put again on the next visit.
        self._db.set_channel_music(key, found["artistId"], found["artistName"])
        groups = found.get("groups") or []
        self._keep_channel_music(key, found["songs"], groups)
        if key == self._view_channel:
            self._channel_music = found["songs"]
            self._channel_music_groups = groups
            self._channel_music_from_cache = False
            self._channel_music_name = found["artistName"]
        self.channelTabChanged.emit()

    def _on_channel_music_failed(self, message: str) -> None:
        self._channel_music_busy = False
        self.channelTabChanged.emit()
        self._set_status(message)

    def _get_channel_music(self) -> list:
        return list(self._channel_music)

    def _get_channel_music_groups(self) -> list:
        return list(self._channel_music_groups)

    def _get_channel_music_by(self) -> str:
        """Named only when the music comes from somewhere else. Landing on a
        channel and finding a stranger's songs under it, with nothing saying
        why, would read as the wrong page rather than as the right one."""
        if not self._channel_music_name:
            return ""
        row = self._db.channel(self._view_channel) or {}
        if self._channel_music_name.strip().lower() == str(
                row.get("title") or "").strip().lower():
            return ""
        return self._channel_music_name

    channelMusic = Property("QVariantList", _get_channel_music,
                            notify=channelTabChanged)
    # The same songs, arranged as the records they came out on. The flat list
    # above is what the queue and the favourites are built from; this is what
    # the page draws.
    channelMusicGroups = Property("QVariantList", _get_channel_music_groups,
                                  notify=channelTabChanged)
    channelMusicBy = Property(str, _get_channel_music_by, notify=channelTabChanged)
    channelMusicBusy = Property(bool, lambda self: self._channel_music_busy,
                                notify=channelTabChanged)
    channelPlaylistsBusy = Property(bool, lambda self: self._channel_playlists_busy,
                                    notify=channelTabChanged)

    def _fetch_channel_playlists(self, force: bool = False) -> None:
        """Read the tab, once a day unless asked again.

        A channel does not make a playlist every hour, and this is a request,
        so what was read yesterday is read again and what was read this
        morning is not.
        """
        if self._asking("_channel_lists", self._view_channel):
            return
        found = self._db.channel(self._view_channel)
        if not found or found.get("platform") != "youtube":
            return
        age = self._db.channel_playlists_age_s(self._view_channel)
        # A listing stored before the pictures were read is old however
        # recently it was read, since it cannot answer for the tiles.
        stale = self._db.channel_playlists_lack_pictures(self._view_channel)
        if not force and not stale and age is not None and age < CHANNEL_PLAYLISTS_TRUST_S:
            return
        worker = ChannelPlaylistsFetcher(
            self._db, self._cfg, self._view_channel, found["ext_id"], self)
        worker.fetched.connect(self._while("_channel_lists", worker, self._on_channel_playlists))
        worker.failed.connect(
            self._while("_channel_lists", worker, self._on_channel_playlists_failed))
        # Said before it starts rather than after it lands. A channel with a
        # thousand playlists takes seconds to read, and a page that says
        # nothing for six seconds reads as a page that found nothing.
        self._channel_playlists_busy = True
        self.channelTabChanged.emit()
        if not self._instead("_channel_lists", worker, self._view_channel):
            self._channel_playlists_busy = False
            self.channelTabChanged.emit()

    def _on_channel_playlists(self, channel_key: str, count: int) -> None:
        self._channel_playlists_busy = False
        self.channelTabChanged.emit()
        if not count:
            self._set_status("that channel lists no playlists")
        elif count >= playlist_source.CHANNEL_LIST_CAP:
            # The stop was reached, so the box that finds one by name is
            # looking through part of a tab rather than all of it, and saying
            # so is the difference between a short list and a wrong one.
            self._set_status(f"that channel lists more than {count} playlists, "
                             "so this is the first of them")

    def _on_channel_playlists_failed(self, _channel_key: str, message: str) -> None:
        self._channel_playlists_busy = False
        self.channelTabChanged.emit()
        self._set_status(f"could not read the playlists, {message}")

    @Slot(str, str)
    def openChannelPlaylist(self, playlist_id: str, title: str) -> None:
        """Look inside one of a channel's playlists.

        Its videos need a playlists row to hang off, so one is made and marked
        as something being looked at rather than something kept.
        """
        if not playlist_id:
            return
        self._db.open_channel_playlist(playlist_id, title or playlist_id)
        self.playlistsChanged.emit()
        self.selectPlaylist(playlist_id)

    @Slot(str)
    def openChannelPlaylists(self, channel_key: str) -> None:
        """A channel's page, opened on its playlists rather than its videos.

        The way back out of a playlist that was opened from there, which is
        otherwise the mouse button not everybody has.
        """
        if not channel_key:
            return
        self.openChannel(channel_key)
        self.showChannelTab("playlists")

    @Slot(str, bool)
    def keepPlaylist(self, playlist_id: str, keep: bool = True) -> None:
        if not playlist_id:
            return
        self._db.keep_playlist(playlist_id, keep)
        self.playlistsChanged.emit()
        self.channelTabChanged.emit()
        self.playlistViewChanged.emit()
        self._set_status("playlist kept" if keep else "playlist let go")

    def _fetch_channel_feed(self, channel_key: str, ext_id: str) -> None:
        """Ask this one channel for its videos, because its page is open.

        The poller asks after the channels somebody follows, in its own order
        and at its own pace, so a page opened off a card showed whatever
        happened to be stored, which for a stranger is nothing at all and for
        one just put in a group is nothing yet.

        Only when what is stored is old enough to be worth a request. Walking
        back onto a page a minute later asks nothing.
        """
        if self._asking("_channel_feed", channel_key):
            return
        polled = (self._db.channel(channel_key) or {}).get("last_polled_at") or 0
        if time.time() - polled < CHANNEL_FEED_TRUST_S:
            return
        self._channel_feed = ChannelFeedFetcher(self._db, self._cfg, channel_key, ext_id, self)
        self._channel_feed.fetched.connect(self._on_channel_feed)
        self._channel_feed.failed.connect(
            lambda _key, message: self._set_status(f"could not read that channel, {message}"))
        self._channel_feed.about = channel_key
        self._launch(self._channel_feed)

    def _on_channel_feed(self, channel_key: str, touched: int) -> None:
        if self._view_kind == CHANNEL and self._view_channel == channel_key:
            self.reload()
            # What the page says about the channel, which now includes whether
            # it has ever streamed. The streams half appears here or not at
            # all, since this is the one look its tab gets.
            self.viewChanged.emit()
        if touched:
            self._set_status(f"{touched} rows from that channel")

    def _fetch_channel_details(self, channel_key: str, ext_id: str) -> None:
        """Ask for one channel's picture, banner and follower count.

        One at a time, since each is a page fetch against the same budget as
        everything else. A second while one is in flight waits rather than
        being dropped, which is what a group of channels none of which has
        been opened yet needs: it wants every name in the window, not the
        first one that happened to ask.
        """
        if self._at_it(self._details):
            pair = (channel_key, ext_id)
            if pair not in self._details_queue and len(self._details_queue) < DETAILS_WAITING:
                self._details_queue.append(pair)
            return
        self._start_details(channel_key, ext_id)

    def _start_details(self, channel_key: str, ext_id: str) -> None:
        self._details = ChannelDetailsFetcher(self._db, self._cfg, channel_key, ext_id, self)
        self._details.fetched.connect(self._on_details_fetched)
        self._details.failed.connect(self._on_details_failed)
        if not self._launch(self._details):
            self._details_queue.clear()

    def _on_details_fetched(self, _key: str) -> None:
        self.viewChanged.emit()
        # A group's window shows the name, the picture and the follower count
        # of each channel in it, and those are what just arrived.
        self.groupsChanged.emit()
        self._next_details()

    def _on_details_failed(self, _key: str, message: str) -> None:
        self._set_status(f"could not load the channel, {message}")
        self._next_details()

    def _next_details(self) -> None:
        if not self._details_queue:
            return
        channel_key, ext_id = self._details_queue.pop(0)
        self._start_details(channel_key, ext_id)

    # ---- boxes -----------------------------------------------------------

    @Slot(str, result=int)
    def createBox(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            return -1
        box_id = self._db.create_box(name)
        self.boxesChanged.emit()
        self._set_status(f"box {name} is ready")
        return box_id

    @Slot(int, str)
    def renameBox(self, box_id: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        if not self._db.rename_box(box_id, name):
            self._set_notice(f"A box called {name} already exists", clear_after_s=5)
            return
        self.boxesChanged.emit()
        self.viewChanged.emit()

    @Slot(int)
    def deleteBox(self, box_id: int) -> None:
        self._db.delete_box(box_id)
        if self._view_kind == BOX and self._view_id == box_id:
            self._set_view(ALL, -1)
        self.boxesChanged.emit()

    @Slot(int, str)
    def addToBox(self, box_id: int, video_key: str) -> None:
        """Put a video in a box, storing it first if it was only ever borrowed.

        A suggestion, a history entry and a search result are all snapshots
        that get replaced, so putting one in a box keeps it for good. The
        channel it brings along is kept as well, for its name and its picture,
        and is not followed by this.
        """
        if not self._db.add_to_box(box_id, video_key, self._loose_row(video_key)):
            self._set_status("that video could not be stored")
            return
        self.boxesChanged.emit()
        self._set_notice(f"Put in {self._video_box_name(box_id)}", clear_after_s=4)
        if self._view_kind == BOX:
            self.reload()

    def _loose_row(self, video_key: str) -> dict | None:
        """The row behind a video that is only held in memory.

        Results from YouTube are the one list with nowhere to be read back
        from, so the row goes to the database with the request to store it.
        Everything else is already in a table and is found there.
        """
        found = next((row for row in self._web_results if row["key"] == video_key), None)
        if found is not None:
            return found
        # A tile of the companion page is the other list held only in memory.
        card = self._companion_card(video_key)
        if card is None:
            return None
        return {"ext_id": card["video_id"], "title": card["title"],
                "channel_name": card["channel"] or None,
                "channel_ext_id": card["channel_id"] or None,
                "duration_s": self._seconds(card["duration"]),
                "thumbnail_url": card["picture"] or None}

    @Slot(int, str)
    def removeFromBox(self, box_id: int, video_key: str) -> None:
        self._db.remove_from_box(box_id, video_key)
        self.boxesChanged.emit()
        self._set_notice(f"Taken out of {self._video_box_name(box_id)}", clear_after_s=4)
        if self._view_kind == BOX:
            # Where the reader was in the box, not its top.
            self.reload(in_place=True)

    def _video_box_name(self, box_id: int) -> str:
        return next((box["name"] for box in self._db.boxes() if box["id"] == box_id), "the box")

    @Slot(str, result="QVariantList")
    def boxesHolding(self, video_key: str) -> list:
        return self._db.boxes_holding(video_key)

    # ---- groups ----------------------------------------------------------
    # A group is the channel level twin of a box. Everything below mirrors the
    # box slots above, because from the interface the two are the same idea
    # applied to different things.

    @Slot(str, result=int)
    def createGroup(self, name: str) -> int:
        name = (name or "").strip()
        if not name:
            return -1
        group_id = self._db.create_group(name)
        self.groupsChanged.emit()
        self._set_status(f"group {name} is ready")
        return group_id

    @Slot(int, str)
    def renameGroup(self, group_id: int, name: str) -> None:
        name = (name or "").strip()
        if not name:
            return
        if not self._db.rename_group(group_id, name):
            self._set_notice(f"A group called {name} already exists", clear_after_s=5)
            return
        self.groupsChanged.emit()
        self.viewChanged.emit()

    @Slot(int)
    def deleteGroup(self, group_id: int) -> None:
        self._db.delete_group(group_id)
        # Deleting a group keeps its channels, so falling back to All shows
        # everything that was in it rather than an empty page.
        if self._view_kind == GROUP and self._view_id == group_id:
            self._set_view(ALL, -1)
        self.groupsChanged.emit()

    @Slot(int, int)
    def moveGroup(self, group_id: int, delta: int) -> None:
        if self._db.move_group(group_id, delta):
            self.groupsChanged.emit()

    @Slot(int, int)
    def moveBox(self, box_id: int, delta: int) -> None:
        if self._db.move_box(box_id, delta):
            self.boxesChanged.emit()

    @Slot(int, result="QVariantList")
    def boxVideos(self, box_id: int) -> list:
        """What one box holds, by title, for the window that asks before it is
        deleted. The videos themselves are kept, so this is a reminder of what
        the box was rather than a warning about losing anything."""
        return [{"key": row["key"], "title": row["title"] or row["key"]}
                for row in self._db.feed(limit=200, hide_watched=False, box_id=box_id)]

    @Slot(int, str)
    def addChannelToGroup(self, group_id: int, channel_key: str) -> None:
        if not channel_key:
            return
        # All is one of the lists a channel can be put into. There is no
        # reason a channel followed here should not sit beside a subscribed
        # one, and putting it in All is exactly what following it means.
        if group_id < 0:
            self._db.restore_to_all(channel_key)
        else:
            self._db.add_to_group(group_id, channel_key)
        self.groupsChanged.emit()
        if self._view_kind in (GROUP, ALL):
            self.reload()

    @Slot(int, str)
    def removeChannelFromGroup(self, group_id: int, channel_key: str) -> None:
        if not channel_key:
            return
        found = self._db.channel(channel_key)
        # All is managed the same way a group is, and taking a channel out of
        # it is remembered, so the next subscription import cannot put it back.
        dropped = (self._db.remove_from_all(channel_key) if group_id < 0
                   else self._db.remove_from_group(group_id, channel_key))
        if dropped:
            # Worth saying. The channel was only ever followed because a group
            # asked for it, so taking it out of the last one stops it being
            # polled, and nothing on screen would otherwise show that.
            name = (found or {}).get("title") or channel_key.split(":", 1)[-1]
            self._set_status(f"{name} is no longer followed, nothing was left to show it in")
        self.groupsChanged.emit()
        if self._view_kind in (GROUP, ALL):
            self.reload()

    def _members_of(self, group_id: int) -> list:
        """Who is in a group, or in All, which is managed the same way.

        All is not a row in the groups table and never will be: it is every
        channel followed on its own account, which is a query rather than a
        list somebody keeps.
        """
        if group_id < 0:
            return self._db.channels(platform="youtube", in_all_only=True)
        return self._db.group_channels(group_id)

    @Slot(int, result="QVariantList")
    def groupChannels(self, group_id: int) -> list:
        """The channels in one group, for the window that manages it.

        A follower count is only there once the channel's own page has been
        fetched, so it is handed over pre-formatted and empty when it is not
        known yet rather than shown as a confident zero.
        """
        rows = []
        for row in self._members_of(group_id):
            found = dict(row)
            followers = found.get("follower_count")
            rows.append({
                "key": found.get("key", ""),
                "title": found.get("title") or found.get("ext_id", ""),
                "avatar": qml_source(found.get("avatar_url")),
                "followersText": fmt.count_text(followers) if followers else "",
                "platform": found.get("platform", "youtube"),
                "inAll": bool(found.get("in_all")),
            })
        return rows

    @Slot(int)
    def fillGroupDetails(self, group_id: int) -> None:
        """Ask for whatever this group's channels have not told us yet.

        A channel put in a group off a video card is known by id and by
        whatever name that card carried, which is often none and never a
        picture or a follower count. One page fetch each fills that in, queued
        so they go one at a time.
        """
        if group_id < 0:
            # All is every channel followed, which here is several hundred of
            # them, each already named and pictured by the subscription
            # import. The only thing a page fetch would add is a follower
            # count, and it is not worth one request per channel.
            return
        for row in self._members_of(group_id):
            found = dict(row)
            if found.get("platform") != "youtube":
                continue
            if found.get("title") and found.get("avatar_url") and found.get("follower_count"):
                continue
            if not self._db.channel_details_are_stale(found["key"]):
                continue
            self._fetch_channel_details(found["key"], found["ext_id"])

    @Slot(str, result="QVariantList")
    def groupsHolding(self, channel_key: str) -> list:
        return self._db.groups_holding(channel_key)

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
    def play(self, key: str) -> None:
        self._play_card(key, listen=True)

    @Slot(str, result=bool)
    def isAnnounced(self, key: str) -> bool:
        """Whether this is a stream that has not begun, for the menu of its
        card."""
        row = self._card(key) if key.startswith("yt:") else None
        return bool(row and row.get("isUpcoming"))

    @Slot(str, result=bool)
    def isWatched(self, key: str) -> bool:
        return key in self._db.watched_among([key])

    @Slot(str)
    def watchCard(self, key: str) -> None:
        """The card menu's way to the video where a press listens, in the
        music history and in a playlist marked as music: played wherever
        videos play, as a press plays it everywhere else."""
        self._play_card(key, listen=False)

    def _play_card(self, key: str, listen: bool) -> None:
        """A card played. Where its cards are songs, `listen` sends it to the
        music, the way the press means it there."""
        row = self._card(key)
        if not row:
            return
        if row.get("isLocked") and key != self._members_cleared:
            # Marked as behind a membership that is not held. There would be
            # nothing to hand mpv, only a sentence about joining the channel,
            # but the mark is what a listing said when it was read and a video
            # made for members first opens to everybody later. So it is asked
            # about first, and refused only if it still is. A membership that
            # is known to be held is not locked at all and plays like anything
            # else, with nothing asked.
            self._ask_about_the_membership(key, WATCH)
            return
        if row.get("isUpcoming"):
            # An announced stream is still just a listing. Handing its watch
            # URL to mpv crashes it, since there is nothing there yet, so the
            # click opens what can actually be shown right now instead. Unless
            # it may have begun: the card says what was said when it was last
            # asked, and a premiere that ran went on saying "Starting soon"
            # with a video behind it that plays. So that is asked first.
            if self._may_have_begun(key) and self._ask_whether_it_is_still_live(
                    key, str(row.get("url") or ""), str(row.get("title") or ""),
                    announced=True):
                return
            if not self._sit_down_for(key):
                self.openDetail(key)
            return
        if listen and self._view_kind == HISTORY and self._history_music:
            # These are songs, and they were listened to rather than watched.
            self.playAudio(key)
            return
        if listen and self._view_kind == PLAYLIST and self._playing_is_music():
            # A playlist marked as music is listened to rather than watched, so
            # a press means what the headphone on the card means.
            self.playAudio(key)
            return
        login = key.split(":", 1)[1] if key.startswith("twitch:") else None
        # A Twitch entry is only ever a live channel for now, and a YouTube one
        # says so in the row. Either way mpv must not mark it watched.
        live = bool(row["isLive"]) or login is not None
        url = row["url"]
        self._queue_on_start = None
        if (self._view_kind == PLAYLIST and self._view_playlist and not login
                and self._model.row_for_key(key) is not None):
            # Opened from a playlist, so the playlist is what mpv is given,
            # starting on the video that was clicked, or the window closes
            # after one and the list is not a list. The video pressed goes over
            # alone and the rest are put around it once mpv reports it, in the
            # order shown, which is the only way mpv plays a turned round list
            # at all. And only the rest that can be played: the address of the
            # list had mpv read it from YouTube, private and deleted entries
            # and all, and it stumbled on each when it got there.
            reversed_ = self._db.playlist_reversed(self._view_playlist)
            if reversed_ or not self._playlist_may_stop_short():
                before, after, titles = self._playlist_around(row["key"])
                self._queue_on_start = (row["key"], after, time.monotonic(), before, titles)
            else:
                # Stored only as far as a reading goes, so the list's own
                # address is the only way to the rest of it.
                url = ids.playlist_watch_url(row["key"].split(":", 1)[1], self._view_playlist)
        if live and login is None and self._ask_whether_it_is_still_live(
                row["key"], url, str(row.get("title") or "")):
            return
        self._hand_over(row["key"], url, str(row.get("title") or ""), login, live)

    def _playlist_around(self, key: str) -> tuple[list[str], list[str], dict[str, str]]:
        """The addresses ahead of one video of the open playlist and after it,
        in the order it is drawn, and what each is called. What would only be
        refused is left out: a video behind a membership not held, and one
        YouTube no longer has."""
        rows = self._db.playlist_items(self._view_playlist, limit=100000)
        keys = [row["key"] for row in rows]
        if key not in keys:
            return [], [], {}
        playable = [row for row in rows
                    if row["key"] == key
                    or (not (row["members_only"] and not row["member_of"])
                        and row["title"] not in flatlist.UNAVAILABLE_TITLES)]
        at = [row["key"] for row in playable].index(key)
        addresses = [ids.watch_url("youtube", row["ext_id"]) for row in playable]
        titles = {address: row["title"] or "" for address, row in zip(addresses, playable)
                  if row["key"] != key}
        return addresses[:at], addresses[at + 1:], titles

    def _playlist_may_stop_short(self) -> bool:
        """Whether what is stored of the open playlist may be less than the
        list: a reading stops at a fixed depth, and what it left out as private
        or deleted counts towards that depth too."""
        found = self._db.playlist(self._view_playlist) or {}
        held = len(self._db.playlist_items(self._view_playlist, limit=100000))
        return held + int(found.get("skipped") or 0) >= playlist_source.ITEM_CAP

    def _hand_over(self, key: str, url: str, title: str,
                   login: str | None, live: bool) -> None:
        """Give mpv the address, and say on the card that it is on its way.

        Or play it in the window, when that is where videos play, or when this
        one card was asked to go the other way."""
        if self._plays_here(key):
            self._watch_here(key, url, title, login, live)
            return
        if self._player.play(url, twitch_login=login, live=live):
            self._set_status(f"playing {title}")
            self._set_starting(key)

    # ---- videos played in the window ---------------------------------------

    def attach_video(self, video) -> None:
        """Given after construction, like the music."""
        self._video = video
        self.placesChanged.emit()
        video.started.connect(self._on_video_started)
        video.stopped.connect(self._on_video_stopped)
        video.watched.connect(self._on_video_watched)
        video.placeKept.connect(self._on_video_place)
        video.failed.connect(self._on_video_failed)
        video.gone.connect(self._on_video_gone)
        video.trackChanged.connect(self.watchChanged.emit)
        video.factsChanged.connect(self.watchChanged.emit)
        video.trackChanged.connect(self._on_watch_track)
        video.queueChanged.connect(self._on_video_queue_changed)
        video.waitOver.connect(self._on_wait_here_over)
        # A broadcast's viewers are counted again by the round that keeps the
        # live bar, and the page says the new count.
        self.liveChanged.connect(self._on_live_for_watch)

    def _on_live_for_watch(self) -> None:
        if self._video is not None and self._video.isLive:
            self.watchChanged.emit()

    def attach_reminders(self, reminders) -> None:
        """The reminders set on announced streams, given after construction
        like the players. They ask here what only the window knows."""
        self._reminders = reminders
        reminders.keep = self._keep_announced
        self._waiting = Waiting(self._player, self._launch, self)
        self._waiting.changed.connect(self.waitingChanged)
        self._waiting.shown.connect(self._on_wait_shown)
        self._waiting.over.connect(self._on_wait_over)
        self._box = Box(self._player.socket_path, self)
        reminders.watching = lambda key: key in (self._mpv_key, self._watch_key(),
                                                 self._waiting.key)
        reminders.cardNote.connect(self._on_reminder_note)
        reminders.learned.connect(self._on_announcement_learned)
        reminders.calledOff.connect(self._on_called_off)
        reminders.said.connect(self._say_over_a_video)

    # ---- waiting for a stream, in mpv or in the window ---------------------

    def _can_wait(self) -> bool:
        """Whether mpv here can be handed a picture to wait in. A plain mpv
        cannot be talked to, so there a press opens the panel instead."""
        waiting = getattr(self, "_waiting", None)
        return waiting is not None and self._player.can_wait

    mpvWaits = Property(bool, _can_wait, constant=True)
    waitingKey = Property(str, lambda self: self._waiting.key if self._waiting else "",
                          notify=waitingChanged)

    def _sit_down_for(self, key: str) -> bool:
        """A press on an announced stream near enough to its start: wait for it
        where videos play. Answers whether anything waits, which a plain mpv
        cannot."""
        starts = (self._video_for_detail(key) or {}).get("scheduled_at")
        if not starts or int(starts) - int(time.time()) > WAIT_FROM_S:
            return False
        if self._plays_here(key):
            return self._wait_here(key)
        if not self._can_wait():
            return False
        self.waitInMpv(key)
        return True

    @Slot(str)
    def waitInWeave(self, key: str) -> None:
        """The same on the page a video plays on: the stream's picture and the
        time left, and the stream in its place once it is on."""
        self._wait_here(key)

    def _wait_here(self, key: str) -> bool:
        if self._video is None or self._reminders is None or not self._keep_announced(key):
            return False
        if self._waiting is not None and self._waiting.key == key:
            # Waited for twice, it would play twice.
            self._set_card_note(key, "mpv is already waiting for it", clear_after_s=5)
            return True
        if self._video.waitingKey != key:
            row = self._video_for_detail(key)
            ext_id = key.split(":", 1)[1]
            # The large picture, since the one a card has is small for a page.
            wide = qml_source(f"https://i.ytimg.com/vi/{ext_id}/hq720.jpg")
            self._video.wait_for(dict(self._video_item(key, "", row["title"], None, False),
                                      wide=wide), row["scheduled_at"])
            self._reminders.wait_for(key, ext_id)
            self.openDetail(key)
            self._set_status(f"waiting for {row['title']}")
        self._set_view(WATCHING, -1)
        return True

    @Slot(str)
    def waitInMpv(self, key: str) -> None:
        """Open mpv on the stream's picture and the time left, and put the
        stream there once it is on. From the card menu at any time, and from a
        plain press when it starts soon."""
        if not self._can_wait() or not self._keep_announced(key):
            return
        if self._player.adds_instead():
            # The picture would be put behind the video playing, or beside
            # it, and be in the way there.
            self._reminders.add(key)
            self._set_card_note(key, "Reminder set, mpv is adding videos", clear_after_s=5)
            return
        if self._video is not None and self._video.waitingKey == key:
            # It goes over to mpv rather than being waited for twice.
            self._video.stop()
            self.closeWatching()
        row = self._video_for_detail(key)
        ext_id = key.split(":", 1)[1]
        if self._waiting.begin(key, ext_id, ids.watch_url("youtube", ext_id), row["title"],
                               row["channel_title"] or "", row["scheduled_at"]):
            self._set_starting(key, clear_after_s=40)
            self._reminders.wait_for(key, ext_id)
            self._set_status(f"mpv is waiting for {row['title']}")

    def _look_after_the_wait(self) -> None:
        """What is known of a stream waited for, told to whatever waits."""
        waiting = getattr(self, "_waiting", None)
        if waiting is not None and waiting.key:
            row = self._db.video(waiting.key) or {}
            if row.get("live_status") == "is_upcoming":
                waiting.set_start(row.get("scheduled_at"))
            else:
                # On, or already over and there to be watched.
                waiting.go()
        if self._video is not None and self._video.waitingKey:
            row = self._db.video(self._video.waitingKey) or {}
            if row.get("live_status") == "is_upcoming":
                self._video.set_start(row.get("scheduled_at"))
            else:
                self._video.go(live=row.get("live_status") == "is_live")

    def _on_wait_shown(self, key: str) -> None:
        """The picture is up in mpv. The panel shows the stream from here on,
        the way it does for a video mpv began."""
        self._set_starting("")
        self.openDetail(key)

    def _on_wait_here_over(self, key: str, why: str) -> None:
        self._reminders.stop_waiting(key)
        if why == "other" and not self._reminders.isSet(key):
            self._reminders.add(key)
        elif why == "closed":
            self._let_go_of_the_panel()

    def _on_wait_over(self, key: str, why: str) -> None:
        self._reminders.stop_waiting(key)
        self._set_starting("")
        trace.mark("wait_over", key=key, why=why)
        if why == "other" and not self._reminders.isSet(key):
            # Something else is being watched now, so this is told instead.
            self._reminders.add(key)
        elif why == "failed":
            self._set_status("mpv did not come up to wait for the stream")

    def _on_called_off(self, key: str) -> None:
        for waiting, waited_for in ((self._waiting, self._waiting.key),
                                    (self._video, self._video.waitingKey if self._video else "")):
            if waited_for == key:
                waiting.say("The stream was called off")

    def _say_over_a_video(self, key: str, heading: str, words: str) -> None:
        """A reminder, said over another video as well, in mpv and over one
        that fills the screen here. Not over the stream itself, nor over the
        picture waiting for it."""
        if self._reminders.watching(key):
            return
        self.saidOverPicture.emit(heading, words)
        if self._mpv_running:
            self._box.show(heading, words, str(self._theme.colors.get("accent") or "")
                           if self._theme is not None else "")

    def _keep_announced(self, key: str) -> bool:
        """Store an announced stream that is only in a list so far, since a
        suggestion and a search result are gone with the list they came in.
        Answers whether it is stored, and announced at all. What the list says
        counts as well as what is stored, since the card is drawn from it."""
        for row in (self._video_for_detail(key), self._db.unstored_video(key)):
            if row and row.get("live_status") == "is_upcoming":
                break
        else:
            return False
        if not self._db.remember_video(key):
            return False
        self._db.set_upcoming(key, row.get("scheduled_at"))
        return True

    def _on_reminder_note(self, key: str, words: str, busy: bool) -> None:
        self._set_card_note(key, words, clear_after_s=30 if busy else 3, busy=busy)

    def _on_announcement_learned(self, key: str) -> None:
        """An announced stream was asked about, so its card and the bar may
        say something else now."""
        row = self._db.video(key)
        if row:
            self._model.renew(row)
        self.liveChanged.emit()
        if key == self._detail_key:
            self.detailChanged.emit()
        if key == self._watch_key():
            self.watchChanged.emit()
        self._look_after_the_wait()

    def attach_chat(self, chat) -> None:
        """The chat beside a broadcast in the window, which follows whatever
        the window plays: a past broadcast's as soon as its resolve has said
        the chat was kept, and where the video is, for its replay."""
        self._chat = chat
        if self._video is not None:
            self._video.trackChanged.connect(self._follow_chat)
            self._video.extrasChanged.connect(self._follow_chat)
            self._video.progressChanged.connect(self._chat_position)

    def _follow_chat(self) -> None:
        if self._chat is not None and self._video is not None:
            entry = dict(self._video.track or {})
            entry["chat_replay"] = self._video.has_chat_replay()
            self._chat.follow(entry)

    def _chat_position(self) -> None:
        if self._chat is not None and self._video is not None:
            self._chat.setPosition(self._video.seconds)

    def _get_videos_in_weave(self) -> bool:
        return self._videos_in() == IN_WEAVE

    def _videos_in(self) -> str:
        """Where videos play: what was chosen on the welcome pages or in the
        settings. A copy from before there was a choice was given mpv as it
        was upgraded, since that is how it had always behaved.

        Never chosen, mpv where this machine has one set up for it, and the
        window where it only has the package or none. With no mpv at all it is
        the window whatever was chosen, since there is nothing to hand a video
        to."""
        if not self._player.command:
            return IN_WEAVE
        chosen = self._db.get_state(VIDEOS_IN_STATE)
        if chosen in (IN_MPV, IN_WEAVE):
            return chosen
        return IN_MPV if self._mpv_is_set_up() else IN_WEAVE

    def _mpv_is_set_up(self) -> bool:
        """Whether mpv here was set up for this rather than only installed:
        the wrapper Weave hands videos to, or a player written into the
        config by hand."""
        command = self._player.command or []
        if not command:
            return False
        configured = str(getattr(self._cfg, "player_command", "") or "")
        return configured not in ("", "auto") or Path(command[0]).name == WRAPPER_NAME

    mpvFound = Property(bool, lambda self: bool(self._player.command), notify=videosInChanged)

    @Slot(bool)
    def setVideosInWeave(self, wanted: bool) -> None:
        self._db.set_state(VIDEOS_IN_STATE, IN_WEAVE if wanted else IN_MPV)
        self.videosInChanged.emit()
        self.placesChanged.emit()

    videosInWeave = Property(bool, _get_videos_in_weave, notify=videosInChanged)

    def _plays_here(self, key: str) -> bool:
        """Whether this press plays in the window. The setting decides, unless
        the card was asked to go the other way, which it is told once."""
        if self._video is None:
            return False
        here = self._videos_in() == IN_WEAVE
        if key and key == self._elsewhere_key:
            self._elsewhere_key = ""
            here = not here
        return here

    @Slot(str)
    def playElsewhere(self, key: str) -> None:
        """The card menu's Play in the other place: this one video the other
        way, without changing where videos play. A video even where a press
        listens."""
        self._elsewhere_key = key
        self._play_card(key, listen=False)
        if self._elsewhere_key == key and not (
                self._at_it(self._stream_check)):
            # Nothing reached the hand over, so nothing is waiting for it.
            self._elsewhere_key = ""

    @Slot(str, bool)
    def queueVideo(self, key: str, play_next: bool) -> None:
        """The card menu's Play next and Add to queue, where videos play in the
        window: into its queue without stopping what plays. With nothing in
        the queue it plays at once, the way the music's does."""
        if self._video is None or not key:
            return
        row = self._card(key) or {}
        if row.get("isUpcoming"):
            self._set_notice("That stream has not started yet", clear_after_s=4)
            return
        login = key.split(":", 1)[1] if key.startswith("twitch:") else None
        live = bool(row.get("isLive")) or login is not None
        item = self._video_item(key, str(row.get("url") or ""), str(row.get("title") or ""),
                                login, live)
        if not self._video.hasQueue:
            self._play_items([item])
            return
        self._video.add_item(item, play_next)
        self._set_notice("Playing it next" if play_next else "Added to the video queue",
                         clear_after_s=4)
        self._set_status(f"queued {item['title']}")

    @Slot()
    def playBox(self) -> None:
        """A box's Play all: its videos in the order shown, from the first.

        A press on one card plays that one alone, since a box mostly holds
        videos still to be watched one at a time, and this is the way to have
        all of them. In the window they fill its queue. mpv is handed the
        first and the rest are put after it once it reports it, the way a
        turned round playlist is."""
        if self._view_kind != BOX:
            return
        rows = [self._model.row_at(index) for index in range(self._model.rowCount())]
        # Left out is what could only be refused or never end: a stream not on
        # air yet, a video behind a membership not held, and a Twitch channel.
        rows = [row for row in rows if row and not row.get("isUpcoming")
                and not row.get("isLocked") and not row["key"].startswith("twitch:")]
        if not rows:
            self._set_notice("Nothing in this box can be played", clear_after_s=4)
            return
        self._queue_on_start = None
        first = rows[0]
        if self._video is not None and self._videos_in() == IN_WEAVE:
            self._play_items([self._video_item(row["key"], row["url"], str(row.get("title") or ""),
                                               None, bool(row.get("isLive")))
                              for row in rows])
            return
        if len(rows) > 1:
            self._queue_on_start = (first["key"], [row["url"] for row in rows[1:]],
                                    time.monotonic(), [],
                                    {row["url"]: str(row.get("title") or "") for row in rows[1:]})
        if self._player.play(first["url"], live=bool(first.get("isLive"))):
            self._set_status(f"playing {first.get('title') or 'the box'}")
            self._set_starting(first["key"])

    def _video_item(self, key: str, url: str, title: str, login: str | None,
                    live: bool) -> dict:
        """One video as the window's player queues it, from what is stored
        about it where anything is."""
        row = (self._db.video(key) if self._db is not None and not login else None) or {}
        platform, _, ext_id = key.partition(":")
        channel_key = row.get("channel_key") or ""
        channel_id = channel_key.split(":", 1)[1] if channel_key.startswith("yt:") else ""
        return {
            "key": key,
            "title": title or row.get("title") or "",
            "channel": row.get("channel_title") or "",
            "channelId": channel_id,
            "channelKey": channel_key,
            "thumbnail": qml_source(row.get("thumbnail_url")) if row.get("thumbnail_url") else "",
            # The canonical address, never a playlist's: the window's own queue
            # holds the rest of a playlist, one video at a time.
            "url": ids.watch_url("twitch" if login else "youtube", login or ext_id)
                   if platform in ("yt", "twitch") or login else url,
            "live": bool(live),
            "login": login or "",
            "duration_s": row.get("duration_s"),
            "videoId": ext_id if platform == "yt" else "",
        }

    def _watch_here(self, key: str, url: str, title: str, login: str | None,
                    live: bool) -> None:
        item = self._video_item(key, url, title, login, live)
        items = [item]
        if self._view_kind == PLAYLIST and self._view_playlist and not login:
            # Pressed in a playlist, the rest of the playlist follows it, the
            # way mpv is handed the whole list.
            items += self._playlist_items_after(key)
        self._play_items(items)

    def _playlist_items_after(self, key: str) -> list[dict]:
        rows = self._db.playlist_items(self._view_playlist)
        keys = [row["key"] for row in rows]
        if key not in keys:
            return []
        out = []
        for row in rows[keys.index(key) + 1:]:
            if (row["members_only"] and not row["member_of"]) \
                    or row["title"] in flatlist.UNAVAILABLE_TITLES:
                continue
            ext_id = row["key"].split(":", 1)[1]
            # Built outside the entry: a video in the window's queue names its
            # channel rather than an artist, and the guard over the music's
            # entries reads any entry with an address written into it.
            address = ids.watch_url("youtube", ext_id)
            out.append({
                "key": row["key"], "title": row["title"] or "",
                "channel": row["channel_title"] or "",
                "channelId": (row["channel_key"] or "").removeprefix("yt:"),
                "channelKey": row["channel_key"] or "",
                "thumbnail": qml_source(row["thumbnail_url"]) if row["thumbnail_url"] else "",
                "url": address, "live": False, "login": "",
                "duration_s": row["duration_s"], "videoId": ext_id,
            })
        return out

    def _play_items(self, items: list[dict], at_s: float | None = None) -> None:
        if self._video is None or not items:
            return
        self._video.play_list(items, at_s)
        self._set_status(f"playing {items[0].get('title') or 'the video'}")
        self._set_view(WATCHING, -1)

    @Slot()
    def showWatching(self) -> None:
        if self._video is None or not self._video.hasQueue:
            return
        self._set_view(WATCHING, -1)

    @Slot()
    def closeWatching(self) -> None:
        """Leave the page. Walking back when this was the last place landed
        on, the feed otherwise, as the music page does."""
        if self._view_kind != WATCHING:
            return
        if self._nav.previous() is not None:
            self.goBack()
        else:
            self._set_view(ALL, -1)

    @Slot()
    def stopWatching(self) -> None:
        """The cross: the video stops, the queue goes, the page closes."""
        if self._video is not None:
            self._video.stop()
        self.closeWatching()

    def _on_video_started(self, key: str) -> None:
        # The music gives way to the video, as it does to mpv, and the card
        # stops saying it is on its way. The panel beside the feed follows it
        # the way it follows mpv.
        if self._audio is not None:
            self._audio.pause_for_video()
        self._set_starting("")
        self.openDetail(key)

    def _on_video_stopped(self) -> None:
        if self._handing_to_mpv:
            return
        if self._audio is not None:
            self._audio.resume_after_video()
        self._let_go_of_the_panel()

    def _let_go_of_the_panel(self) -> None:
        """Stopped for good rather than come to its end: the panel mirrored it,
        and mirrors nothing now, unless mpv is playing what it shows."""
        if (self._video is not None and not self._video.hasQueue
                and self._detail_key and self._detail_key != self._mpv_key):
            self._drop_detail()

    @Slot()
    def watchInMpv(self) -> None:
        """The page's own button: the video playing here goes to mpv from the
        second it is at, and stops here.

        The wrapper strips a time from the address, so the time is sent to mpv
        once it reports the video, the way the link card's play from a time
        does it."""
        if self._video is None:
            return
        entry = dict(self._video.track or {})
        key = entry.get("key") or ""
        if not key:
            return
        if self._video.waiting and self._can_wait() and self._keep_announced(key):
            # Not begun yet, so mpv is given the waiting rather than the stream.
            self.waitInMpv(key)
            return
        live = bool(entry.get("live"))
        seconds = 0 if live else int(self._video.seconds)
        if seconds > 5:
            self._seek_on_start = (key, seconds, time.monotonic())
        self._handing_to_mpv = True
        try:
            self._video.stop()
        finally:
            self._handing_to_mpv = False
        self.closeWatching()
        if self._player.play(entry.get("url") or "", twitch_login=entry.get("login") or None,
                             live=live):
            self._set_status(f"playing {entry.get('title') or 'the video'} in mpv")
            self._set_starting(key)

    # ---- the tabs of the video's page ---------------------------------------
    #
    # Recommended is the companion's engine aimed at the video playing here,
    # and Comments the panel's reader. While the panel follows the same video,
    # which it does unless somebody opened another one in it, the comments it
    # already read are taken rather than asked for a second time.

    def _watch_key(self) -> str:
        if self._video is None:
            return ""
        return str((self._video.track or {}).get("key") or "")

    def _watch_video_id(self) -> str:
        """The YouTube id of the video playing in the window. Nothing for a
        Twitch stream, beside which YouTube recommends nothing."""
        key = self._watch_key()
        return key.split(":", 1)[1] if key.startswith("yt:") else ""

    def _on_watch_track(self) -> None:
        """A different video, so the tabs are about the last one. Only when it
        really changed: the signal also comes with a stop and a refill."""
        key = self._watch_key()
        if key == self._watch_on:
            return
        self._watch_on = key
        self._watch_comments = []
        self._watch_threads = 5
        self._watch_busy = ""
        if self._at_it(self._watch_detail):
            self._watch_detail.cancel()
        self._watch_detail = None
        self.watchSideChanged.emit()
        self._read_watch_tab()

    def _on_video_queue_changed(self) -> None:
        # The tiles say which of them are queued.
        self.tilesQueuedChanged.emit()
        # And the way back to what is queued has a row of its own.
        self.placesChanged.emit()

    def _read_watch_tab(self) -> None:
        """Ask for what the open tab shows, while the page is open. Nothing is
        fetched for it while it is closed, and opening it asks then."""
        if self._view_kind != WATCHING:
            return
        if self._watch_tab == "comments":
            if not self._watch_comments:
                self.readWatchComments()
        elif self._watch_tab == "recommended":
            self._companion_follow()

    @Slot(str)
    def setWatchTab(self, name: str) -> None:
        self._watch_tab = name
        self._watch_rec_open = name == "recommended"
        if self._watch_rec_open:
            self._companion_follow()

    def _panel_reads_it(self, key: str) -> bool:
        """Whether the panel is reading, or has read, this video's comments."""
        return (key == self._detail_key and not self._detail_closed
                and self._video_for_detail(key) is not None)

    @Slot()
    def readWatchComments(self) -> None:
        key = self._watch_key()
        if not key.startswith("yt:") or self._watch_busy:
            return
        if self._panel_reads_it(key) and self._detail_threads >= self._watch_threads:
            if self._detail_loading:
                self._watch_busy = "comments"
            else:
                self._watch_comments = list(self._detail_comments)
                self._watch_threads = self._detail_threads
            self.watchSideChanged.emit()
            return
        ext_id = key.split(":", 1)[1]
        self._watch_busy = "comments"
        self.watchSideChanged.emit()
        self._watch_detail = DetailFetcher(self._db, self._cfg, key, ext_id,
                                           ids.watch_url("youtube", ext_id),
                                           self._watch_threads, parent=self)
        self._watch_detail.comments.connect(self._on_watch_comments)
        self._watch_detail.failed.connect(self._on_watch_detail_failed)
        if not self._launch(self._watch_detail):
            self._watch_detail = None
            self._watch_busy = ""
            self.watchSideChanged.emit()

    def _on_watch_comments(self, key: str, threads: list, extra: dict) -> None:
        if extra:
            self._keep_extra(key, extra)
        if self._stale(self._watch_detail) or key != self._watch_key():
            return
        self._watch_detail = None
        self._watch_busy = ""
        self._watch_comments = threads
        self.watchSideChanged.emit()

    def _on_watch_detail_failed(self, what: str, message: str) -> None:
        if self._stale(self._watch_detail) or what != "comments":
            return
        self._watch_detail = None
        self._watch_busy = ""
        self.watchSideChanged.emit()
        self._set_status(f"{what}, {message}")

    @Slot()
    def loadMoreWatchComments(self) -> None:
        if self._watch_busy or not self._watch_comments:
            return
        self._watch_threads += 10
        key = self._watch_key()
        if self._panel_reads_it(key) and not self._detail_loading:
            # The panel reads ten more for both of them.
            self._watch_busy = "comments"
            self.watchSideChanged.emit()
            self.loadMoreComments()
            return
        self.readWatchComments()

    def _get_watch_comments_more(self) -> bool:
        return bool(self._watch_comments) and len(self._watch_comments) >= self._watch_threads

    def _get_watch_comments(self) -> list:
        # A time in one goes to that point in the video playing.
        length = self._video.length if self._video is not None else 0
        return self._marked(self._watch_comments, times=True, within_s=length or None)

    watchComments = Property("QVariantList", _get_watch_comments, notify=watchSideChanged)
    watchCommentsMore = Property(bool, _get_watch_comments_more, notify=watchSideChanged)
    watchBusy = Property(str, lambda self: self._watch_busy, notify=watchSideChanged)

    def _video_queued(self) -> set:
        entries = self._video.queue if self._video is not None else []
        return {str(entry.get("key") or "").split(":", 1)[-1] for entry in entries}

    def _get_watch_recommended_note(self) -> str:
        if not self._watch_video_id():
            return "Recommendations come from YouTube, and this is not a YouTube video."
        return self._refusal_note()

    watchRecommended = Property(
        "QVariantList",
        lambda self: self._tiles(self._watch_video_id(), watching=True),
        notify=companionChanged)
    watchQueued = Property("QVariantList",
                           lambda self: self._queued_keys(self._video_queued()),
                           notify=tilesQueuedChanged)
    watchRecommendedChips = Property(
        "QVariantList", lambda self: self._chips(self._watch_video_id(), watching=True),
        notify=companionChanged)
    watchRecommendedNote = Property(str, _get_watch_recommended_note, notify=companionChanged)

    def _watch_recommended_item(self, index: int) -> dict | None:
        """A tile of the video page's Recommended tab, as its queue takes a
        video."""
        shown = self._companion_shown(self._watch_video_id(), watching=True)
        if not 0 <= index < len(shown):
            return None
        card = shown[index]
        # Built outside the entry, as every video entry of the window is.
        address = ids.watch_url("youtube", card["video_id"])
        channel = card["channel_id"] or ""
        return {"key": f"yt:{card['video_id']}", "title": card["title"],
                "channel": card["channel"], "channelId": channel,
                "channelKey": f"yt:{channel}" if channel else "",
                "thumbnail": qml_source(card["picture"]), "url": address,
                "live": False, "login": "", "duration_s": self._seconds(card["duration"]),
                "videoId": card["video_id"]}

    @Slot(int)
    def playWatchRecommended(self, index: int) -> None:
        """A tile pressed: straight after the video playing, and then at once,
        the way a card pressed while a video plays goes."""
        item = self._watch_recommended_item(index)
        if item is None or self._video is None:
            return
        self._video.play_now(item)

    @Slot(int, bool)
    def queueWatchRecommended(self, index: int, play_next: bool) -> None:
        item = self._watch_recommended_item(index)
        if item is None or self._video is None:
            return
        self._video.add_item(item, play_next)
        self._set_notice("Playing it next" if play_next else "Added to the video queue",
                         clear_after_s=3)

    def _on_video_watched(self, key: str, progress: float) -> None:
        self._db.set_watched(key, progress, "weave")
        self.reload()

    def _on_video_place(self, key: str, seconds: float, length: float) -> None:
        """How far the video in the window is, for the bar on its card."""
        self._model.note_progress(key, min(1.0, seconds / length))

    def _on_video_failed(self, said: str) -> None:
        self._set_status(said)
        self._set_notice(said, clear_after_s=8)

    def _on_video_gone(self, key: str) -> None:
        self._set_notice("That video is no longer on YouTube", clear_after_s=6)

    def _may_have_begun(self, key: str) -> bool:
        """Whether an announced stream's start has passed, or nothing says
        when it is."""
        found = self._db.video(key) if self._db is not None else None
        starts = (found or {}).get("scheduled_at")
        return not starts or int(starts) <= int(time.time())

    def _ask_whether_it_is_still_live(self, key: str, url: str, title: str,
                                      announced: bool = False) -> bool:
        """Make sure a stream is still on air before mpv is given it.

        A card says live because something said so when it was last asked, and
        a broadcast that ended hours ago goes on saying it until the next round
        reaches that video. mpv handed the address of a finished stream has
        nothing to play, so the press looks like nothing happened at all.

        Answers whether the press has been taken over. One at a time, since
        pressing twice while the first is in flight would ask the same
        question twice and play it twice when both come back.

        `announced` is a press on a card that says the stream has not begun,
        asked because its time has passed. One that has begun or ended plays,
        and one that still has not opens the panel, as such a press always did.
        """
        if self._at_it(self._stream_check):
            return True
        ext_id = key.split(":", 1)[1] if ":" in key else ""
        if not ext_id:
            return False
        self._pending_play = (key, url, title, announced)
        self._stream_check = StreamCheck(self._db, self._cfg, key, ext_id, self)
        self._stream_check.answered.connect(self._on_stream_checked)
        self._stream_check.failed.connect(self._on_stream_check_failed)
        if not self._launch(self._stream_check):
            self._pending_play = None
            return False
        # The card says the press landed while the question is out, which is
        # the same thing it says while mpv is starting.
        self._set_starting(key)
        self._set_status(f"checking whether {title} is still live")
        return True

    def _on_stream_checked(self, key: str, still_live: bool, upcoming: bool) -> None:
        pending = self._pending_play
        self._pending_play = None
        if pending is None or pending[0] != key:
            return
        _, url, title, announced = pending
        if still_live:
            if announced:
                self.reload()
                self.liveChanged.emit()
            self._hand_over(key, url, title, None, True)
            return
        self._set_starting("")
        if upcoming:
            # Nothing to play yet rather than nothing to play any more, and the
            # row is left saying what it says, since it is still true.
            if announced and self._sit_down_for(key):
                return
            self._elsewhere_key = ""
            self._set_notice("That stream has not started yet.", clear_after_s=6)
            self._set_status(f"{title} has not started yet")
            if announced:
                self.openDetail(key)
            return
        if announced:
            # It ran while the card still said it would. What is there now is
            # an ordinary video, and the press was a press to watch it.
            self.reload()
            self._hand_over(key, url, title, None, False)
            return
        # The worker has already written what it found, so the card only has to
        # be read again to stop saying live.
        self._set_notice("That stream has ended. Press it again to watch the "
                         "recording, if there is one.", clear_after_s=8)
        self._set_status(f"{title} has ended")
        self.reload()
        self.liveChanged.emit()

    def _on_stream_check_failed(self, key: str, why: str) -> None:
        """The question could not be asked. Play it anyway.

        The check is a safety net rather than a gate, and refusing to play
        something because a check about it did not answer would make a network
        hiccup look like a broken press.
        """
        pending = self._pending_play
        self._pending_play = None
        if pending is None or pending[0] != key:
            return
        _, url, title, announced = pending
        if announced:
            # Handing mpv an announcement it cannot open crashes it, so this
            # one is not played on a guess. The panel opens, as it always did.
            self._set_starting("")
            self._set_status(f"could not tell whether {title} has started, {why}")
            self.openDetail(key)
            return
        self._set_status(f"could not tell whether {title} is still live, {why}")
        self._hand_over(key, url, title, None, True)

    def _ask_about_the_membership(self, key: str, then: str) -> None:
        """Find out whether a card marked for members still is, then do what
        the press asked for or say why not. One at a time: a second press while
        the first is being answered is the same question."""
        if self._at_it(self._members_check):
            return
        row = self._card(key) or {}
        ext_id = key.split(":", 1)[1] if key.startswith("yt:") else ""
        if not ext_id:
            self._set_notice(MEMBERS_NOTICE, 6)
            return
        self._pending_members = (key, then)
        self._members_check = MembersCheck(self._db, self._cfg, key, ext_id,
                                           str(row.get("channelKey") or ""), self)
        self._members_check.answered.connect(self._on_membership_checked)
        self._members_check.failed.connect(self._on_membership_check_failed)
        if not self._launch(self._members_check):
            self._pending_members = None
            self._set_notice(MEMBERS_NOTICE, 6)
            return
        # A bound on the words, in case the answer never comes.
        self._set_card_note(key, CHECKING_MEMBERS_NOTE, clear_after_s=90, busy=True)
        self._set_status(f"checking whether {row.get('title') or 'that one'} "
                         "is still for members")

    def _on_membership_checked(self, key: str, verdict: str) -> None:
        pending = self._pending_members
        self._pending_members = None
        if self._card_note_key == key:
            self._set_card_note("", "")
        if pending is None or pending[0] != key:
            return
        if verdict == MembersCheck.STILL_LOCKED:
            self._set_notice(MEMBERS_NOTICE, 6)
            self._set_status("still for members of the channel")
            return
        # The worker has written what it found. A search is held here rather
        # than read back from the database, so its rows are told as well.
        row = next((one for one in self._web_results if one.get("key") == key), None)
        if verdict == MembersCheck.OPEN:
            if row is not None:
                row["members_only"] = 0
            self._set_status("open to everybody now")
        elif row is not None:
            for one in self._web_results:
                if one.get("channel_key") == row.get("channel_key"):
                    one["member_of"] = 1
        self.reload()
        # Carried out now it is known to be fine, past the mark once, which
        # the reload has usually taken off anyway.
        self._members_cleared = key
        try:
            if pending[1] == LISTEN:
                self.playAudio(key)
            else:
                self.play(key)
        finally:
            self._members_cleared = ""

    def _on_membership_check_failed(self, key: str, why: str) -> None:
        """The question could not be asked, so the mark is taken at its word."""
        pending = self._pending_members
        self._pending_members = None
        if self._card_note_key == key:
            self._set_card_note("", "")
        if pending is None or pending[0] != key:
            return
        self._set_notice(MEMBERS_NOTICE, 6)
        self._set_status(f"could not tell whether it is still for members, {why}")

    def _get_press_is_music(self) -> bool:
        """Whether a plain press in the open view already means listening.

        The headphone on a card reads as an offer of something else, so where
        it would do exactly what the press does it is not drawn at all.
        """
        if self._view_kind == HISTORY:
            return self._history_music
        return self._view_kind == PLAYLIST and self._playing_is_music()

    pressIsMusic = Property(bool, _get_press_is_music, notify=viewChanged)

    def _playing_is_music(self) -> bool:
        """Whether the open playlist is one that was marked as music."""
        if not self._view_playlist:
            return False
        found = self._db.playlist(self._view_playlist)
        return bool(found and found.get("is_music"))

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

    # ---- music -----------------------------------------------------------

    def attach_theme(self, theme) -> None:
        """Given after construction, like the player, since the window's own
        theme object is built beside the bridge rather than by it."""
        self._theme = theme

    def _get_own_themes(self) -> list:
        """The themes that were made here, by the name they were given.

        These are the ones that can be thrown away. What ships with the
        application cannot be, and a file is read for its name rather than
        having the file name shown, since one is a name and the other is where
        it happens to live.
        """
        found = []
        for path in sorted(themes.user_dir().glob("*.toml")):
            loaded = themes.load_file(path)
            if loaded is not None:
                found.append(loaded.name)
        return found

    ownThemes = Property("QVariantList", _get_own_themes, notify=themesChanged)

    @Slot(str, str, str)
    def previewTheme(self, ground: str, accent: str, second: str) -> None:
        """Paint the window with the dots as they are being moved.

        Nothing is written. The file is only made when it is saved, so a theme
        can be tried for as long as it takes without leaving anything behind.
        """
        if self._theme is None:
            return
        self._theme.show_draft(palette.from_dots(ground, accent, second or None))

    @Slot()
    def stopPreview(self) -> None:
        """Put the draft down and go back to the theme that was chosen."""
        if self._theme is not None:
            self._theme.show_draft(None)

    @Slot(str, str, str, str, result=bool)
    def saveTheme(self, name: str, ground: str, accent: str, second: str) -> bool:
        """Write the dots out as a theme of its own, and wear it.

        It lands in the same folder a hand written theme goes in and is read
        the same way, so there is nothing special about one made here.
        """
        name = name.strip()
        if not name or self._theme is None:
            self._set_notice("A theme needs a name", clear_after_s=4)
            return False
        made = palette.from_dots(ground, accent, second or None)
        target = themes.user_dir() / f"{themes.file_name(name)}.toml"
        try:
            themes.user_dir().mkdir(parents=True, exist_ok=True)
            target.write_text(palette.as_toml(name, made), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not save the theme, {exc}", clear_after_s=6)
            return False
        self._theme.show_draft(None)
        self._theme.reload()
        self._theme.select(name)
        self.themesChanged.emit()
        self._set_notice(f"Saved {name}", clear_after_s=4)
        return True

    @Slot(str, str, result=bool)
    def exportTheme(self, name: str, where: str) -> bool:
        """Copy a theme out, so it can be handed to somebody.

        A theme is a file with nothing in it but colours, so sharing one is
        copying it. Nothing is rewritten on the way out.
        """
        source = self._theme_file(name)
        if source is None:
            self._set_notice(f"Could not find {name}", clear_after_s=5)
            return False
        target = Path(self._local_path(where))
        if target.is_dir():
            # Named after the theme rather than after the file it happens to
            # live in, since what ships is not named after itself and nobody
            # receiving dark.toml would know it is called Weave Dark.
            target = target / f"{themes.file_name(name)}.toml"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not write it, {exc}", clear_after_s=6)
            return False
        self._set_notice(f"Copied {name} to {target}", clear_after_s=6)
        return True

    @staticmethod
    def _theme_file(name: str) -> Path | None:
        """The file a theme is written in, found by the name it goes by.

        Searched rather than worked out from the name. What ships is not named
        after itself on disk, Weave Dark being dark.toml, so building the file
        name from the theme name finds nothing for half the list.
        """
        for folder in (themes.user_dir(), themes.builtin_dir()):
            for path in sorted(folder.glob("*.toml")):
                loaded = themes.load_file(path)
                if loaded is not None and loaded.name == name:
                    return path
        return None

    @Slot(str, result=bool)
    def importTheme(self, where: str) -> bool:
        """Take a theme somebody else made and keep it with your own.

        It is read before it is kept, so a file that is not a theme is refused
        with what was wrong with it rather than landing in the folder and
        turning up broken in the list.
        """
        source = Path(self._local_path(where))
        loaded = themes.load_file(source) if source.is_file() else None
        if loaded is None:
            self._set_notice("That is not a theme file", clear_after_s=5)
            return False
        if loaded.problems:
            # A file that cannot be read at all comes back looking like a
            # theme, with every role filled in from the fallback, and only the
            # list of problems says otherwise. So anything with a problem is
            # refused rather than kept and shown as a theme that is mostly not
            # the one it claims to be.
            self._set_notice(f"That is not a theme file, {loaded.problems[0]}",
                             clear_after_s=6)
            return False
        target = themes.user_dir() / f"{themes.file_name(loaded.name)}.toml"
        try:
            themes.user_dir().mkdir(parents=True, exist_ok=True)
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        except OSError as exc:
            self._set_notice(f"Could not keep it, {exc}", clear_after_s=6)
            return False
        if self._theme is not None:
            self._theme.reload()
        self.themesChanged.emit()
        self._set_notice(f"Took in {loaded.name}", clear_after_s=5)
        return True

    @staticmethod
    def _local_path(where: str) -> str:
        """A path as typed, or as a file address dropped in from elsewhere."""
        where = (where or "").strip()
        if where.startswith("file://"):
            return QUrl(where).toLocalFile()
        return str(Path(where).expanduser())

    @Slot(str, result=bool)
    def deleteTheme(self, name: str) -> bool:
        """Throw away a theme that was made here. What ships is left alone."""
        target = themes.user_dir() / f"{themes.file_name(name)}.toml"
        if not target.exists():
            self._set_notice("That theme is not one of yours", clear_after_s=4)
            return False
        target.unlink()
        if self._theme is not None:
            self._theme.reload()
        self.themesChanged.emit()
        self._set_notice(f"Threw away {name}", clear_after_s=4)
        return True

    # ---- suggestions under a search box ------------------------------------

    def _get_suggest_from_account(self) -> bool:
        """Whether the suggestions are the account's own. Off until chosen,
        since every key pressed is then sent along with who is typing it."""
        return self._db.get_state(SUGGEST_STATE, "anonymous") == "account"

    suggestFromAccount = Property(bool, _get_suggest_from_account, notify=suggestionsChanged)
    suggestions = Property("QVariantList", lambda self: list(self._suggestions),
                           notify=suggestionsChanged)
    # Which box they belong to, youtube or music, so each box shows only its own.
    suggestionsFor = Property(str, lambda self: self._suggestions_for,
                              notify=suggestionsChanged)

    @Slot(bool)
    def setSuggestFromAccount(self, wanted: bool) -> None:
        self._db.set_state(SUGGEST_STATE, "account" if wanted else "anonymous")
        self.suggestionsChanged.emit()
        self._set_status("search suggestions come from your account" if wanted
                         else "search suggestions are asked for anonymously")

    @Slot(str, str)
    def suggest(self, where: str, words: str) -> None:
        """Ask what to suggest for the words in a box, youtube or music."""
        words = " ".join((words or "").split())
        if where not in ("youtube", "music") or not words:
            self.clearSuggestions()
            return
        self._suggest_wanted = (where, words)
        if self._at_it(self._suggester):
            return                  # asked for when the one in flight is done
        self._ask_for_suggestions()

    @Slot(str, "QVariantMap")
    def traceMark(self, event: str, fields: dict) -> None:
        """A step in the window worth a line in the trace, for what only the
        window sees, like where a carried row was taken and when its list
        began to scroll."""
        trace.mark(event, **{str(name): value for name, value in (fields or {}).items()})

    @Slot()
    def clearSuggestions(self) -> None:
        """Nothing to suggest any more, because the words were sent, emptied
        or left. An answer still on its way is dropped when it lands."""
        self._suggest_wanted = None
        if self._suggestions or self._suggestions_for:
            self._suggestions = []
            self._suggestions_for = ""
            self.suggestionsChanged.emit()

    def _ask_for_suggestions(self) -> None:
        wanted = self._suggest_wanted
        if wanted is None:
            return
        # What the one in flight was asked, held only while it runs.
        self._suggest_asked = wanted
        self._suggester = Suggester(self._db, self._cfg, wanted[0], wanted[1],
                                    self._get_suggest_from_account(), self)
        self._suggester.answered.connect(self._on_suggested)
        # Finished whether it answered or not, which is when the newest words,
        # if they moved on meanwhile, are asked about.
        self._suggester.finished.connect(self._after_suggesting)
        if not self._launch(self._suggester):
            self._suggester = None

    def _after_suggesting(self) -> None:
        asked, self._suggest_asked = self._suggest_asked, None
        if self._suggest_wanted not in (None, asked):
            self._ask_for_suggestions()

    def _on_suggested(self, where: str, words: str, found: list) -> None:
        if self._suggest_wanted != (where, words):
            return                  # the words moved on, or were sent
        self._suggestions = [str(text) for text in found]
        self._suggestions_for = where
        self.suggestionsChanged.emit()

    # ---- telling the music service what was heard -------------------------

    def _get_report_listens(self) -> bool:
        """Whether a song heard for long enough is told to YouTube Music.

        The one write Weave can make to an account, so it is off until it is
        switched on, and a copy that has never been told otherwise writes
        nothing at all.
        """
        return self._db.get_state(REPORT_LISTENS_STATE, "0") == "1"

    reportListens = Property(bool, _get_report_listens, notify=reportListensChanged)

    @Slot(bool)
    def setReportListens(self, wanted: bool) -> None:
        self._db.set_state(REPORT_LISTENS_STATE, "1" if wanted else "0")
        if not wanted:
            self._heard_waiting = []
        self.reportListensChanged.emit()
        self._set_status("YouTube Music is told what you listen to" if wanted
                         else "YouTube Music is told nothing")

    def _on_song_heard(self, entry: dict) -> None:
        """A song reached the point where it counts as listened to."""
        if not self._get_report_listens():
            return
        key = str(entry.get("key") or "")
        if not key.startswith("yt:"):
            return
        self._heard_waiting.append(key.split(":", 1)[1])
        self._report_next_listen()

    def _report_next_listen(self) -> None:
        if self._at_it(self._listen_reporter):
            return
        if not self._heard_waiting:
            return
        ext_id = self._heard_waiting.pop(0)
        self._listen_reporter = ListenReporter(self._cfg, ext_id, self)
        self._listen_reporter.reported.connect(self._on_listen_reported)
        self._listen_reporter.failed.connect(self._on_listen_report_failed)
        self._listen_reporter.finished.connect(self._report_next_listen)
        self._launch(self._listen_reporter)

    def _on_listen_reported(self, _ext_id: str) -> None:
        self._set_status("told YouTube Music what you listened to")

    def _on_listen_report_failed(self, _ext_id: str, why: str) -> None:
        """Said once, in the status line. A missed note is harmless, since the
        song is still in the history here, and asking again would repeat a
        write rather than a read."""
        self._set_status(f"could not tell YouTube Music what you listened to, {why}")

    def attach_audio(self, audio) -> None:
        """Given after construction, since the player needs the config the
        bridge already holds."""
        self._audio = audio
        # This signal has to reach something. Unconnected, a track that will
        # not play emits into nowhere and the window says the same thing for
        # a dead cookie, a missing solver and a broken sound card, which is
        # nothing at all.
        audio.failed.connect(self._on_audio_failed)
        audio.gone.connect(self._on_song_gone)
        audio.heard.connect(self._on_song_heard)
        # The music gives way when the video has really started to play, not
        # when mpv is handed it. Resolving takes seconds, a broadcast longer,
        # and stopping at the hand over left the room silent for all of them.
        # A stream that never starts never stops the music either.
        self._player.moving.connect(lambda *_a: self._audio.pause_for_video())
        # And comes back when the video is over. For mpv that is its window
        # going away; for the window's own player, its stopping.
        self._player.stopped.connect(audio.resume_after_video)
        # Whether the heart is lit depends on the song playing as much as on
        # which songs are kept, so a new song has to say so too. Without this
        # the heart kept whatever it read for the song before.
        audio.trackChanged.connect(self.favoritesChanged.emit)
        # Stopping the music takes the bar away, and the page is about what the
        # bar is playing, so it cannot outlive it. Without this the page sat
        # there describing a track that had stopped, with no way back to it.
        audio.trackChanged.connect(self._close_now_playing_if_silent)
        audio.trackChanged.connect(self._forget_now)
        # A tile on the Recommended tab says whether it is in the queue.
        audio.queueChanged.connect(self._on_music_queue_changed)
        # The line being sung follows the song, a seek included.
        audio.progressChanged.connect(self._follow_words)
        # The facts arrive a few seconds after the press, with the address, so
        # the page has to be told that what it drew under the picture has
        # grown. Its own signal and not trackChanged, which would read as a
        # different song and ask for the words and the comments all over again.
        audio.factsChanged.connect(self.nowChanged.emit)

    def _close_now_playing_if_silent(self) -> None:
        if self._view_kind != NOWPLAYING:
            return
        if self._audio is not None and self._audio.hasQueue:
            return
        self.closeNowPlaying()

    def _on_song_gone(self, key: str) -> None:
        """A song that is no longer on YouTube, found by pressing it or,
        far more often, by looking ahead at what the queue will play next.

        A playlist read from YouTube already arrives without its private and
        deleted entries: the listing says which of its rows nobody can resolve,
        those are dropped, and the foot of the page says how many. What that
        cannot catch is a video that went private or was deleted since the list
        was read, and until now such a row sat there looking playable and gave
        a failure every time it was pressed. This is the same act, done at the
        moment it is discovered, so the two agree.

        It leaves the queue in the player, it leaves every playlist that held
        it, and it is marked gone in the videos table as well, which is where
        the feed and the boxes read from. Marked rather than deleted there,
        because a video can sit in a box somebody built by hand and can carry a
        watched mark, and both of those are worth more than the row.
        """
        ext_id = key.split(":", 1)[1] if ":" in key else ""
        if not ext_id:
            return
        lists = self._db.forget_playlist_item(ext_id)
        self._db.mark_unavailable(ext_id)
        # Which song is being talked about. A press is about the song in front
        # of you and "that one" is clear. The look-ahead is about a song that
        # has not been reached, while the one playing carries on happily,
        # and "that one" there points at the wrong song. Worked out here rather
        # than passed in, because the player has not taken it out of the queue
        # yet when it says so, so this is exact for both ways in.
        playing = (self._audio is not None
                   and (self._audio.track or {}).get("key") == key)
        which = "That one" if playing else "The next one"
        self._set_notice(f"{which} is private or has been deleted. "
                         "It is out of the list now.", clear_after_s=8)
        self._set_status(f"{key} is gone from YouTube, and out of "
                         f"{lists} {'list' if lists == 1 else 'lists'}")
        self.playlistSkippedChanged.emit()
        self.playlistsChanged.emit()
        self.reload()

    def _on_audio_failed(self, message: str) -> None:
        """A track that would not play. It goes to the banner and not only to
        the status line, because the line is gone in a few seconds and the
        thing it says is usually a package that has to be installed."""
        if message not in self._problems:
            self._problems.append(message)
            self.problemsChanged.emit()
        self._set_status(message)

    @Slot()
    def showMusic(self) -> None:
        # Nothing else. Whatever a view needs on entry belongs to entering it,
        # not to one of the ways in, or the ways drift apart.
        self._set_view(MUSIC, -1)

    def _remembered_shelves(self) -> list:
        """What was on the shelves last time, so the view has something the
        moment it opens instead of a blank page for several seconds."""
        stored = self._db.get_state("music_shelves")
        if not stored:
            return []
        try:
            shelves = json.loads(stored)
        except ValueError:
            return []
        if not isinstance(shelves, list):
            return []
        # Kept before songs carried the address of whoever made them. Shown as
        # they are, every name on them would be dead until the next refresh, so
        # such a set is treated as nothing and fetched again.
        #
        # Only a SONG is asked, which is an item with a video behind it. A
        # shelf of playlists never had an artist to name, and neither has the
        # one built from the ordinary suggestions, so asking those meant every
        # set Weave wrote was thrown away on the next launch and the page
        # opened blank for as long as a fetch takes. Measured on a real
        # database: 23 shelves, 79 KB, and two of them with no such key, which
        # is every set there will ever be.
        for shelf in shelves:
            for item in (shelf.get("items") or []) if isinstance(shelf, dict) else []:
                if (isinstance(item, dict) and item.get("videoId")
                        and "artistId" not in item):
                    return []
        return shelves

    @Slot()
    def loadHome(self, force: bool = False) -> None:
        """What YouTube Music opens on, which is what fills this view before
        anything has been searched for.

        What was there last time is shown at once, and a fresh copy is fetched
        behind it, since the whole set takes several seconds to gather and
        barely changes between one evening and the next.
        """
        if not self._shelves:
            remembered = self._remembered_shelves()
            if remembered:
                self._shelves = remembered
                self.musicChanged.emit()
                self._shelves_age = self._db.get_int("music_shelves_at", 0)
        # Asked of the ones in hand as well. Asked only of the ones just read
        # back, every visit to the page after the first gathered them anew.
        if (not force and self._shelves
                and time.time() - self._shelves_age < SHELF_LIFETIME_S):
            return
        if self._at_it(self._home):
            return
        self._home = MusicHome(self._cfg, self)
        self._home.shelves.connect(self._on_shelves)
        self._home.failed.connect(
            lambda message: self._music_trouble(f"could not load the shelves, {message}"))
        self._launch(self._home)

    @Slot(str, int)
    def moveShelf(self, title: str, direction: int) -> None:
        """Shift one section up or down. Kept by name, so it survives the
        shelves themselves changing."""
        titles = [shelf["title"] for shelf in self._arranged_shelves()]
        if title not in titles:
            return
        at = titles.index(title)
        to = max(0, min(len(titles) - 1, at + (1 if direction > 0 else -1)))
        if to == at:
            return
        titles.insert(to, titles.pop(at))
        # Only what is actually on screen is kept, so an order cannot collect
        # names of sections that have gone.
        self._db.set_state("music_shelf_order", json.dumps(titles))
        self.musicChanged.emit()

    @Slot()
    def resetShelfOrder(self) -> None:
        self._db.set_state("music_shelf_order", "")
        self.musicChanged.emit()

    @Slot(str, str)
    def moveShelfTo(self, title: str, target: str) -> None:
        """Put a shelf where another one is, by the one it was dropped on.
        Hidden ones keep their place in the order, so showing one again puts
        it back where it was."""
        titles = [shelf["title"] for shelf in self._arranged_shelves()]
        if title not in titles or target not in titles or title == target:
            return
        titles.insert(titles.index(target), titles.pop(titles.index(title)))
        self._db.set_state("music_shelf_order", json.dumps(titles))
        self.musicChanged.emit()

    @Slot(str, bool)
    def setShelfHidden(self, title: str, hidden: bool) -> None:
        names = self._hidden_shelves()
        if hidden:
            names.add(title)
        else:
            names.discard(title)
        self._db.set_state("music_shelves_hidden", json.dumps(sorted(names)))
        self.musicChanged.emit()

    def _get_shelf_settings(self) -> list:
        """Every shelf, hidden ones too, in their order, for the music settings."""
        hidden = self._hidden_shelves()
        return [{"title": shelf["title"], "kind": shelf.get("kind", ""),
                 "count": len(shelf.get("items") or []), "hidden": shelf["title"] in hidden}
                for shelf in self._arranged_shelves()]

    shelfSettings = Property("QVariantList", _get_shelf_settings, notify=musicChanged)

    @Slot()
    def clearResults(self) -> None:
        """Back to the shelves, which the music view shows when there are no
        results. A place of its own, so the list left behind is still there to
        walk back to."""
        self._set_view(MUSIC, -1, "", "", None)

    @Slot()
    def playLiked(self) -> None:
        """Liked videos come from YouTube rather than YouTube Music. The two
        lists are separate and this is the one with anything in it."""
        self._open_music_list(MusicList(TrackList.LIKED, "", "Liked"))

    @Slot(int)
    def openShelf(self, shelf_index: int) -> None:
        """A whole shelf, rather than the one row of it the view has room for.

        Kept by name, so walking back onto it after the shelves were gathered
        again lands on the same section and not on whatever took its place.
        """
        try:
            shelf = self._get_shelves()[shelf_index]
        except (IndexError, KeyError, TypeError):
            return
        self._open_music_list(MusicList(MUSIC_SHELF, shelf["title"], shelf["title"]))

    @Slot(str, result=bool)
    def isFavorite(self, key: str) -> bool:
        """Whether a song is one of the kept ones."""
        return key.startswith("yt:") and self._db.is_music_favorite(key.split(":", 1)[1])

    def _get_playing_favorite(self) -> bool:
        track = self._audio.track if self._audio else {}
        key = str((track or {}).get("key") or "")
        return self.isFavorite(key)

    playingIsFavorite = Property(bool, _get_playing_favorite, notify=favoritesChanged)

    def _mark_favorite(self, key: str, title: str, artist: str | None,
                       thumbnail: str | None, keep: bool | None = None,
                       artist_id: str | None = None) -> None:
        """Keep a song or stop keeping it, and say which just happened."""
        if not key.startswith("yt:"):
            return
        ext_id = key.split(":", 1)[1]
        wanted = (not self._db.is_music_favorite(ext_id)) if keep is None else keep
        # Stored plain. What comes from the window has been wrapped for the
        # cache already, and wrapping it again would leave nothing at all.
        self._db.set_music_favorite(ext_id, wanted, title or "", artist,
                                    plain_source(thumbnail), artist_id=artist_id)
        if wanted and not artist_id:
            # Nothing said who made it, so it is looked for the way the old
            # ones are, rather than left with a name that leads nowhere.
            self._name_favourite_makers()
        self._set_notice("Added to favorites" if wanted else "Removed from favorites",
                         clear_after_s=4)
        self._set_status("added to favorites" if wanted else "removed from favorites")
        self.favoritesChanged.emit()
        self.musicBoxesChanged.emit()
        self.musicTabChanged.emit()
        self.musicChanged.emit()
        # Giving back the last one empties the section, and the whole page of
        # it with that. The window falls back to the sections on its own, so
        # the record of where it is follows rather than pointing at a page
        # that no longer exists.
        open_on = self._music_list
        if (not wanted and open_on is not None and open_on.what == MUSIC_SHELF
                and open_on.ident == FAVORITES
                and not self._db.music_favorite_count()):
            self._set_view(MUSIC, -1, "", "", None)

    @Slot()
    def toggleFavorite(self) -> None:
        """The heart beside what is playing."""
        track = (self._audio.track if self._audio else {}) or {}
        key = str(track.get("key") or "")
        self._mark_favorite(key, str(track.get("title") or ""),
                            track.get("artist"), track.get("thumbnail"),
                            artist_id=str(track.get("artistId") or "") or None)

    def _queue_track(self, track: dict | None, play_next: bool) -> None:
        """Put one song in the queue, and say so."""
        if not self._audio or not track:
            return
        if not self._audio.add_item(track, play_next=play_next):
            return
        self._set_notice("Playing it next" if play_next else "Added to the queue",
                         clear_after_s=4)
        self._set_status(f"queued {track.get('title', '')}")

    def _behind_the_rest(self, tracks: list) -> bool:
        """Songs pressed while the bar says to add them: on the end of the
        queue, with what plays left alone. Answers whether that is what was
        done, and where it was not the press goes on to play them.

        Only what was pressed, without the station or the rest of the list a
        press otherwise brings along, since those are there to have something
        to follow and here something does already.
        """
        if not self._audio or not self._audio.press_waits():
            return False
        tracks = [track for track in tracks if track]
        if len(tracks) == 1:
            self._queue_track(tracks[0], False)
        elif self._audio.extend(tracks):
            self._set_notice(f"Added {len(tracks)} songs to the queue", clear_after_s=4)
        return True

    @Slot(int, int, bool)
    def queueShelfItem(self, shelf_index: int, item_index: int,
                       play_next: bool = False) -> None:
        """From a tile. Only a song, since a list is not one thing to queue."""
        try:
            item = self._get_shelves()[shelf_index]["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return
        video = item.get("videoId")
        if not video:
            self._set_notice("Only a song can be queued, not a whole list",
                             clear_after_s=4)
            return
        self._queue_track({
            "key": f"yt:{video}", "title": item.get("title", ""),
            "artist": item.get("subtitle", ""), "thumbnail": item.get("thumbnail", ""),
            # Carried here as well. Built without it, a song queued from a tile
            # reached the bar and the queue with no address behind its name, so
            # the name sat there looking like every other one and did nothing.
            "artistId": item.get("artistId", ""),
            "live": False, "url": ids.watch_url("youtube", video),
        }, play_next)

    @Slot(int, bool)
    def queueResult(self, index: int, play_next: bool = False) -> None:
        """From a row in a list that was opened."""
        try:
            row = self._results[index]
        except (IndexError, TypeError):
            return
        found = self._track_items([row])
        self._queue_track(found[0] if found else None, play_next)

    @Slot(int, int)
    def watchShelfItem(self, shelf_index: int, item_index: int) -> None:
        """A song from a tile, handed to mpv as the video it is."""
        try:
            item = self._get_shelves()[shelf_index]["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return
        video = item.get("videoId")
        if not video:
            self._set_notice("Only a song can be watched, not a whole list",
                             clear_after_s=4)
            return
        self._watch_song(f"yt:{video}", str(item.get("title") or ""),
                         song={"key": f"yt:{video}", "title": item.get("title"),
                               "artist": item.get("subtitle"),
                               "thumbnail": item.get("thumbnail")})

    @Slot(int)
    def watchResult(self, index: int) -> None:
        """A song from a row in a list that was opened, handed to mpv."""
        try:
            row = self._results[index]
        except (IndexError, TypeError):
            return
        found = self._track_items([row])
        if found:
            self._watch_song(str(found[0].get("key") or ""), str(found[0].get("title") or ""),
                             bool(found[0].get("live")), song=found[0])

    def _watch_song(self, key: str, title: str, live: bool = False,
                    song: dict | None = None) -> None:
        """Play a song as a video, the way pressing a card does, wherever
        videos play. The music gives way to it once the video is really
        playing."""
        if not key.startswith("yt:"):
            return
        if song is not None and self._plays_here(key):
            # What the song carries is better than what is stored about a
            # video that was never in a feed, which is usually nothing.
            self._play_items(self._songs_as_videos([song]))
            return
        address = ids.watch_url("youtube", key.split(":", 1)[1])
        self._hand_over(key, address, title, None, live)

    def _songs_as_videos(self, songs: list[dict]) -> list[dict]:
        """Songs as the window's queue takes videos: the artist named where a
        video names its channel."""
        out = []
        for song in songs:
            ext_id = str(song.get("key") or "").removeprefix("yt:")
            if not ext_id:
                continue
            # Built outside the entry, as the playlist's are: a video in the
            # window's queue names a channel rather than an artist.
            address = ids.watch_url("youtube", ext_id)
            out.append({
                "key": f"yt:{ext_id}", "title": str(song.get("title") or ""),
                "channel": str(song.get("artist") or ""), "channelId": "", "channelKey": "",
                "thumbnail": song.get("thumbnail") or "", "url": address,
                "live": bool(song.get("live")), "login": "",
                "duration_s": song.get("duration_s") or self._seconds(song.get("duration")),
                "videoId": ext_id,
            })
        return out

    def _name_favourite_makers(self) -> None:
        """Find who made the favourites that do not say. No request for those
        what is stored already names, one music call each for the rest."""
        if self._at_it(self._favourite_makers):
            return
        self._favourite_makers = FavouriteMakers(self._db, self._cfg, self)
        self._favourite_makers.ready.connect(self._on_favourite_makers)
        self._launch(self._favourite_makers)

    def _on_favourite_makers(self, named: int) -> None:
        if named:
            self.favoritesChanged.emit()
            self.musicChanged.emit()

    @Slot(str)
    def openArtistChannel(self, artist_id: str) -> None:
        """Open whoever made this, on their channel's videos.

        The id on a song is the artist as the music service files them, and that
        is frequently a generated channel carrying the songs and nothing else,
        with no videos, no pictures and no streams. Standing there is worse than
        standing on the channel itself, so the real one is found first.

        A name is a channel name, so it opens the channel the way any other
        channel name in the window does, on its videos. Its music is one tab
        away and reads itself when that tab is opened.

        Free where it is already known, and otherwise one call to the artist
        page, which is what says which channel to stand on.
        """
        if not artist_id or not ids.CHANNEL_ID.match(artist_id):
            return
        known = self._db.channel_for_artist(artist_id)
        if known:
            self.openChannel(known)
            return
        # The id may be the channel itself, which is what a favourite made
        # from a card carries: the channel its video is on. One Weave already
        # knows is opened straight away.
        channel = self._db.channel(ids.channel_key(artist_id))
        if channel:
            self.openChannel(channel["key"])
            return
        if self._at_it(self._artist_open):
            return
        self._set_status("Looking for the channel")
        self._artist_open = ArtistMusic(self._cfg, "", artist_id, [], artist_id,
                                        parent=self, identify_only=True)
        self._artist_open.identified.connect(self._on_artist_identified)
        self._artist_open.failed.connect(
            lambda message, asked=artist_id: self._on_artist_open_failed(message, asked))
        self._start_channel_looking()
        if not self._launch(self._artist_open):
            self._stop_channel_looking()

    def _on_artist_identified(self, artist_id: str, channel_id: str, name: str) -> None:
        """The artist page answered, so there is somewhere to go.

        Only if the window is still where the name was pressed. Somebody who
        moved on in the meantime is left where they went, and the answer is
        kept, so pressing the name again goes there at once.
        """
        self._stop_channel_looking()
        target = channel_id if ids.CHANNEL_ID.match(channel_id) else artist_id
        if not ids.CHANNEL_ID.match(target):
            return
        key = ids.channel_key(target)
        if self._here() != self._looking_from:
            if not self._db.channel(key):
                self._db.remember_channel(key, "youtube", target)
            self._db.set_channel_music(key, artist_id, name)
            self._set_notice(CHANNEL_FOUND_LATE, clear_after_s=5)
            return
        self.openChannel(key)
        row = self._db.channel(key) or {}
        # Kept, so the music tab knows who this is without asking again, and
        # so the next press on the same name costs nothing.
        self._db.set_channel_music(key, artist_id, name or str(row.get("title") or ""))
        self._set_status("")

    def _on_artist_open_failed(self, message: str, asked: str = "") -> None:
        """The music service had no artist page for it. An ordinary channel
        is not an artist to the music service, and it is still a channel, so
        the name goes to that channel's own page rather than nowhere."""
        self._stop_channel_looking()
        self._set_status(message)
        if asked and ids.CHANNEL_ID.match(asked) and self._here() == self._looking_from:
            self.openChannel(ids.channel_key(asked))

    @Slot(int)
    def playChannelMusic(self, index: int) -> None:
        """A song off a channel's music tab, and the rest of the tab after it.

        Pressing one plays it as music, which is what the headphone does
        everywhere else. These are songs; there is nothing else a press could
        sensibly mean here.
        """
        if not self._audio or not self._channel_music:
            return
        items = self._track_items(self._channel_music)
        index = max(0, min(index, len(items) - 1))
        if not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index)

    def _group_song(self, group_index: int, index: int) -> tuple[dict, dict] | None:
        """One song of one record, and the record it is on."""
        try:
            group = self._channel_music_groups[group_index]
            return group, group["songs"][index]
        except (IndexError, KeyError, TypeError):
            return None

    @Slot(int, int)
    def playChannelGroupSong(self, group_index: int, index: int) -> None:
        """A song off a record, and the rest of that record behind it.

        The record decides the order rather than the press: an album is heard
        the way it was put together, and a shelf of singles is a bag, so it is
        heard in no order at all. That rule travels with the group rather than
        living here, so the window and the player cannot disagree about it.
        """
        found = self._group_song(group_index, index)
        if not self._audio or found is None:
            return
        group, _song = found
        items = self._track_items(group["songs"])
        if not items:
            return
        index = max(0, min(index, len(items) - 1))
        if not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index, shuffle_rest=bool(group.get("shuffled")))

    @Slot(int, int, bool)
    def queueChannelGroupSong(self, group_index: int, index: int,
                              play_next: bool = False) -> None:
        found = self._group_song(group_index, index)
        if found is None:
            return
        items = self._track_items([found[1]])
        self._queue_track(items[0] if items else None, play_next)

    @Slot(int, int)
    def watchChannelGroupSong(self, group_index: int, index: int) -> None:
        found = self._group_song(group_index, index)
        if found is None:
            return
        items = self._track_items([found[1]])
        if items:
            self._watch_song(str(items[0].get("key") or ""), str(items[0].get("title") or ""),
                             bool(items[0].get("live")), song=items[0])

    @Slot(int, int)
    def favoriteChannelGroupSong(self, group_index: int, index: int) -> None:
        found = self._group_song(group_index, index)
        if found is None:
            return
        song = found[1]
        self._mark_favorite(str(song.get("key") or ""), str(song.get("title") or ""),
                            song.get("artist"), song.get("thumbnail"))

    @Slot(int, int, result=bool)
    def channelGroupSongIsFavorite(self, group_index: int, index: int) -> bool:
        found = self._group_song(group_index, index)
        return False if found is None else self.isFavorite(str(found[1].get("key") or ""))

    @Slot(int, bool)
    def queueChannelMusic(self, index: int, play_next: bool = False) -> None:
        try:
            row = self._channel_music[index]
        except (IndexError, TypeError):
            return
        found = self._track_items([row])
        self._queue_track(found[0] if found else None, play_next)

    @Slot(int)
    def favoriteChannelMusic(self, index: int) -> None:
        try:
            row = self._channel_music[index]
        except (IndexError, TypeError):
            return
        self._mark_favorite(str(row.get("key") or ""), str(row.get("title") or ""),
                            row.get("artist"), row.get("thumbnail"))

    @Slot(int, result=bool)
    def channelMusicIsFavorite(self, index: int) -> bool:
        try:
            row = self._channel_music[index]
        except (IndexError, TypeError):
            return False
        return self.isFavorite(str(row.get("key") or ""))

    @Slot(int)
    def favoriteResult(self, index: int) -> None:
        """From a row in an opened list, a playlist or a station alike.

        The same act as the tile and the card, reached from the third place a
        song is drawn.
        """
        try:
            row = self._results[index]
        except (IndexError, TypeError):
            return
        self._mark_favorite(str(row.get("key") or ""), str(row.get("title") or ""),
                            row.get("artist"), row.get("thumbnail"))

    @Slot(int, result=bool)
    def resultIsFavorite(self, index: int) -> bool:
        try:
            row = self._results[index]
        except (IndexError, TypeError):
            return False
        return self.isFavorite(str(row.get("key") or ""))

    @Slot(int, int)
    def favoriteShelfItem(self, shelf_index: int, item_index: int) -> None:
        """From a tile in the music page.

        The index comes from the arranged list that is drawn, never the raw
        one, for the same reason pressing a tile does.
        """
        try:
            item = self._get_shelves()[shelf_index]["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return
        video = item.get("videoId")
        if not video:
            self._set_notice("Only a song can be kept, not a whole list",
                             clear_after_s=4)
            return
        self._mark_favorite(f"yt:{video}", item.get("title", ""),
                            item.get("subtitle"), item.get("thumbnail"))

    @Slot(int, int, result=bool)
    def shelfItemIsFavorite(self, shelf_index: int, item_index: int) -> bool:
        try:
            item = self._get_shelves()[shelf_index]["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return False
        video = item.get("videoId")
        return bool(video) and self._db.is_music_favorite(video)

    # ---- music boxes ------------------------------------------------------
    #
    # Songs thrown together by hand. The favourites are the first box and
    # cannot be thrown away; their songs live in the listening history where
    # everything else about a favourite is, so box 0 is answered from there.

    def _get_music_boxes(self) -> list:
        boxes = [{"id": FAVORITES_BOX, "name": FAVORITES,
                  "count": self._db.music_favorite_count(), "fixed": True}]
        boxes.extend({"id": int(row["id"]), "name": row["name"], "count": int(row["count"]),
                      "fixed": False}
                     for row in self._db.music_boxes())
        return boxes

    musicBoxes = Property("QVariantList", _get_music_boxes, notify=musicBoxesChanged)

    def _get_music_tab(self) -> int:
        return self._music_tab

    # The tab the music page is on: -1 for the shelves, otherwise a box.
    musicTab = Property(int, _get_music_tab, notify=musicTabChanged)

    def _get_music_tab_songs(self) -> list:
        """The box the music page is on, as tiles."""
        if self._music_tab < 0:
            return []
        return [{"title": row["title"], "subtitle": row["artist"], "thumbnail": row["thumbnail"],
                 "artistId": row["artistId"], "videoId": row["videoId"]}
                for row in self._box_rows(self._music_tab)]

    musicTabSongs = Property("QVariantList", _get_music_tab_songs, notify=musicTabChanged)

    @Slot(int)
    def showMusicTab(self, box_id: int) -> None:
        """The shelves, or one box. A tab of one page rather than a place,
        the way a channel's tabs are, so walking back does not step through
        them."""
        if box_id >= 0 and not self._box_name(box_id):
            box_id = -1
        if box_id != self._music_tab:
            self._music_tab = box_id
            self.musicTabChanged.emit()

    def _box_name(self, box_id: int) -> str:
        if box_id == FAVORITES_BOX:
            return FAVORITES
        found = self._db.music_box(box_id)
        return found["name"] if found else ""

    def _box_rows(self, box_id: int) -> list:
        """A box as the rows of an opened list, in the box's own order."""
        if box_id == FAVORITES_BOX:
            songs = [{"ext_id": row["ext_id"], "title": row["title"],
                      "artist": row["channel_title"], "artist_id": row["artist_id"],
                      "thumbnail_url": row["thumbnail_url"], "duration_s": row["duration_s"]}
                     for row in self._db.music_favorites()]
        else:
            songs = self._db.music_box_songs(box_id)
        return [{"key": f"yt:{song['ext_id']}", "videoId": song["ext_id"],
                 "title": song["title"], "artist": song["artist"] or "",
                 "artistId": song["artist_id"] or "", "album": "",
                 "thumbnail": qml_source(song["thumbnail_url"]),
                 "duration": fmt.duration_text(song["duration_s"])}
                for song in songs]

    @staticmethod
    def _seconds(text) -> int | None:
        """A duration as a list writes it, 3:25 or 1:02:03, in seconds."""
        try:
            total = 0
            for part in str(text or "").split(":"):
                total = total * 60 + int(part)
            return total or None
        except ValueError:
            return None

    def _song_from(self, where: str, first: int, second: int = -1) -> dict | None:
        """One song as a box keeps it, from wherever it was pressed: a tile on
        a shelf, a row in an opened list, the artist page, a record on it, or
        the song playing."""
        try:
            if where == "shelf":
                item = self._get_shelves()[first]["items"][second]
                if not item.get("videoId"):
                    return None
                row = {"key": f"yt:{item['videoId']}", "title": item.get("title"),
                       "artist": item.get("subtitle"), "artistId": item.get("artistId"),
                       "thumbnail": item.get("thumbnail")}
            elif where == "result":
                row = self._results[first]
            elif where == "channel":
                row = self._channel_music[first]
            elif where == "group":
                found = self._group_song(first, second)
                row = found[1] if found else None
            elif where == "playing":
                row = self._audio.track if self._audio else None
            elif where == "tab":
                row = self._box_rows(self._music_tab)[first] if self._music_tab >= 0 else None
            else:
                return None
        except (IndexError, KeyError, TypeError):
            return None
        key = str((row or {}).get("key") or "")
        if not key.startswith("yt:"):
            return None
        return {"key": key, "ext_id": key.split(":", 1)[1],
                "title": str(row.get("title") or ""),
                "artist": str(row.get("artist") or "") or None,
                "artist_id": str(row.get("artistId") or "") or None,
                "thumbnail_url": plain_source(row.get("thumbnail")) or None,
                "duration_s": self._seconds(row.get("duration"))}

    @Slot(int, result="QVariantList")
    def musicBoxSongs(self, box_id: int) -> list:
        """What is in a box, by title, for the question before it goes."""
        return [{"title": row["title"]} for row in self._box_rows(box_id)]

    @Slot(int, bool)
    def playMusicBox(self, box_id: int, shuffle: bool = False) -> None:
        """A whole box, from its first song or in no order at all."""
        if not self._audio:
            return
        items = self._track_items(self._box_rows(box_id))
        if not items:
            self._set_notice("There is nothing in that box yet", clear_after_s=4)
            return
        if self._audio.press_waits():
            # The box as a whole was asked for, so the whole of it is added.
            self._behind_the_rest(random.sample(items, len(items)) if shuffle else items)
            return
        start = random.randrange(len(items)) if shuffle else 0
        self._audio.play_items(items, start, shuffle_rest=shuffle)

    @Slot(int)
    def playMusicTabSong(self, index: int) -> None:
        """A tile of the box the page is on: the box from there, in its order."""
        if not self._audio or self._music_tab < 0:
            return
        items = self._track_items(self._box_rows(self._music_tab))
        index = max(0, min(index, len(items) - 1))
        if items and not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index)

    def _song_track(self, where: str, first: int, second: int) -> dict | None:
        """A song as the player wants it, from wherever it was pressed."""
        song = self._song_from(where, first, second)
        if song is None:
            return None
        return {"key": song["key"], "title": song["title"], "artist": song["artist"] or "",
                "thumbnail": qml_source(song["thumbnail_url"]), "live": False,
                "artistId": song["artist_id"] or "",
                "url": ids.watch_url("youtube", song["ext_id"])}

    @Slot(str, int, int, bool)
    def queueSong(self, where: str, first: int, second: int, play_next: bool = False) -> None:
        self._queue_track(self._song_track(where, first, second), play_next)

    @Slot(str, int, int)
    def watchSong(self, where: str, first: int, second: int) -> None:
        """A song as the video it is. From a box's tab, the whole box goes, as
        a playlist in the box's order starting on the one pressed: mpv is
        handed that one alone and the rest are put around it once it reports
        it, the way a turned round playlist is. In the window the box fills
        its queue from the one pressed on, as a playlist pressed in the middle
        does there."""
        song = self._song_from(where, first, second)
        if song is None:
            return
        self._queue_on_start = None
        if where == "tab" and self._music_tab >= 0:
            rows = self._box_rows(self._music_tab)
            if self._plays_here(song["key"]):
                if 0 <= first < len(rows):
                    self._play_items(self._songs_as_videos(rows[first:]))
                return
            urls = [ids.watch_url("youtube", row["videoId"]) for row in rows]
            if 0 <= first < len(urls):
                titles = {url: str(row.get("title") or "") for url, row in zip(urls, rows)}
                self._queue_on_start = (song["key"], urls[first + 1:], time.monotonic(),
                                        urls[:first], titles)
        picture = qml_source(song["thumbnail_url"]) if song["thumbnail_url"] else ""
        self._watch_song(song["key"], song["title"], song={**song, "thumbnail": picture})

    @Slot(str, int, int, result=bool)
    def songIsFavorite(self, where: str, first: int, second: int) -> bool:
        song = self._song_from(where, first, second)
        return song is not None and self._db.is_music_favorite(song["ext_id"])

    @Slot(str, result=int)
    def createMusicBox(self, name: str) -> int:
        made = self._db.create_music_box(name)
        if made is None:
            if (name or "").strip():
                self._set_notice("There is a box of that name already", clear_after_s=4)
            return -1
        self.musicBoxesChanged.emit()
        return made

    @Slot(int, str, result=bool)
    def renameMusicBox(self, box_id: int, name: str) -> bool:
        if box_id == FAVORITES_BOX:
            return False
        if not self._db.rename_music_box(box_id, name):
            if (name or "").strip():
                self._set_notice("There is a box of that name already", clear_after_s=4)
            return False
        self.musicBoxesChanged.emit()
        return True

    @Slot(int)
    def deleteMusicBox(self, box_id: int) -> None:
        if box_id == FAVORITES_BOX or not self._db.delete_music_box(box_id):
            return
        if self._music_tab == box_id:
            self._music_tab = -1
            self.musicTabChanged.emit()
        self.musicBoxesChanged.emit()

    @Slot(int, int)
    def moveMusicBoxTo(self, box_id: int, target_id: int) -> None:
        if self._db.move_music_box_to(box_id, target_id):
            self.musicBoxesChanged.emit()

    @Slot(str, int, int, result="QVariantList")
    def songBoxes(self, where: str, first: int, second: int) -> list:
        """Which boxes hold a song, for the ticks in the menu that files it."""
        return self._boxes_holding(self._song_from(where, first, second))

    @Slot(str, result="QVariantList")
    def cardSongBoxes(self, key: str) -> list:
        """The same ticks for a video card, whose video is taken as a song."""
        return self._boxes_holding(self._card_song(key))

    def _boxes_holding(self, song: dict | None) -> list:
        if song is None:
            return []
        held = self._db.music_boxes_holding(song["ext_id"])
        if self._db.is_music_favorite(song["ext_id"]):
            held.insert(0, FAVORITES_BOX)
        return held

    def _card_song(self, key: str) -> dict | None:
        """A video card as a box keeps a song. The channel it is on stands for
        whoever made it, which is all a card knows about that."""
        row = self._card(key) if key.startswith("yt:") else None
        if not row:
            return self._companion_song(key)
        channel = str(row.get("channelKey") or "")
        maker = channel.split(":", 1)[1] if channel.startswith("yt:") else ""
        return {"key": key, "ext_id": key.split(":", 1)[1],
                "title": str(row.get("title") or ""),
                "artist": str(row.get("channelTitle") or "") or None,
                "artist_id": maker if ids.CHANNEL_ID.match(maker) else None,
                "thumbnail_url": plain_source(row.get("thumbnail")) or None,
                "duration_s": self._seconds(row.get("durationText"))}

    @Slot(str, int, int, int)
    def putSongInBox(self, where: str, first: int, second: int, box_id: int) -> None:
        """Into a box, or out of it again when it is in there already, the way
        the ticks in the menu say."""
        self._put_song_in_box(self._song_from(where, first, second), box_id)

    @Slot(str, int)
    def putCardInMusicBox(self, key: str, box_id: int) -> None:
        """A video card's own way into a box of songs."""
        self._put_song_in_box(self._card_song(key), box_id)

    def _put_song_in_box(self, song: dict | None, box_id: int) -> None:
        if song is None:
            self._set_notice("Only a song can go in a box, not a whole list", clear_after_s=4)
            return
        if box_id == FAVORITES_BOX:
            self._mark_favorite(song["key"], song["title"], song["artist"],
                                song["thumbnail_url"], artist_id=song["artist_id"])
            return
        name = self._box_name(box_id)
        if not name:
            return
        if box_id in self._db.music_boxes_holding(song["ext_id"]):
            self._db.remove_from_music_box(box_id, song["ext_id"])
            self._set_notice(f"Taken out of {name}", clear_after_s=4)
        else:
            self._db.put_in_music_box(box_id, song)
            self._set_notice(f"Put in {name}", clear_after_s=4)
        self.musicBoxesChanged.emit()
        if self._music_tab == box_id:
            self.musicTabChanged.emit()

    @Slot(int, int)
    def moveMusicTabSong(self, index: int, before: int) -> None:
        """A tile dragged to another place on the tab of a box, favourites
        included. `before` is the tile it was put down in front of, the
        number of tiles when it went on the end."""
        if self._music_tab < 0:
            return
        order = [row["videoId"] for row in self._box_rows(self._music_tab)]
        if not (0 <= index < len(order)) or not (0 <= before <= len(order)):
            return
        if before in (index, index + 1):
            return
        moved = order.pop(index)
        order.insert(before - 1 if before > index else before, moved)
        if self._music_tab == FAVORITES_BOX:
            self._db.set_favourite_order(order)
        else:
            self._db.set_music_box_order(self._music_tab, order)
        self.musicTabChanged.emit()

    @Slot(int)
    def takeOutOfMusicTab(self, index: int) -> None:
        """A tile out of the box the page is on, favourites included."""
        if self._music_tab >= 0:
            self.putSongInBox("tab", index, -1, self._music_tab)

    # ---- boxes and playlists ---------------------------------------------
    #
    # A box can become a playlist on the account and a playlist can become a
    # box. Either way the one it came from stays as it was. Making a playlist
    # is a write to the account, done only on a press that asked for it.

    def _get_making_playlist(self) -> str:
        return self._making_playlist

    makingPlaylist = Property(str, _get_making_playlist, notify=musicBoxesChanged)

    @Slot(int, str, str)
    def makePlaylistFromBox(self, box_id: int, title: str, privacy: str) -> None:
        """Make a playlist on the account out of a box, in the box's order."""
        if self._at_it(self._playlist_maker):
            self._set_notice("A playlist is already being made", clear_after_s=4)
            return
        title = (title or "").strip()
        rows = self._box_rows(box_id)
        if not title or not rows:
            self._set_notice("There are no songs to make a playlist of" if title
                             else "A playlist needs a name", clear_after_s=4)
            return
        self._making_rows = [{
            "ext_id": row["videoId"], "title": row["title"], "channel_name": row["artist"] or None,
            "channel_ext_id": row["artistId"] if ids.CHANNEL_ID.match(row["artistId"]) else None,
            "duration_s": self._seconds(row["duration"]),
            "thumbnail_url": plain_source(row["thumbnail"]) or None,
        } for row in rows]
        self._making_playlist = self._box_name(box_id)
        self._playlist_maker = PlaylistMaker(self._cfg, title, privacy,
                                             [row["videoId"] for row in rows], self)
        self._playlist_maker.made.connect(self._on_playlist_made)
        self._playlist_maker.failed.connect(self._on_playlist_make_failed)
        if not self._launch(self._playlist_maker):
            self._making_playlist = ""
            return
        # Cleared by the answer, or by the timer should none come.
        self._set_notice(f"Making the playlist {title}", clear_after_s=120)
        self.musicBoxesChanged.emit()

    def _on_playlist_made(self, ext_id: str, title: str, count: int) -> None:
        self._db.add_made_playlist(ext_id, title, self._making_rows)
        self._making_playlist = ""
        self._making_rows = []
        self._set_notice(f"Made the playlist {title}, {count} "
                         + ("song" if count == 1 else "songs"), clear_after_s=6)
        self._set_status(f"made the playlist {title}")
        self.musicBoxesChanged.emit()
        self.playlistsChanged.emit()

    def _on_playlist_make_failed(self, why: str) -> None:
        self._making_playlist = ""
        self._making_rows = []
        self._set_notice(f"The playlist was not made, {why}", clear_after_s=8)
        self._set_status(f"the playlist was not made, {why}")
        self.musicBoxesChanged.emit()

    @Slot(result="QVariantList")
    def playlistsForBoxes(self) -> list:
        """Your playlists and the kept ones, for picking one to copy into a
        box. Asked when the chooser opens, so it holds still while it is open."""
        out = []
        for origin, linked in (("mine", False), ("channel", True)):
            for row in self._db.playlists(include_hidden=True, origin=origin):
                out.append({"id": row["ext_id"], "title": row["title"],
                            "count": int(row["items"] or 0), "read": bool(row["items_at"]),
                            "linked": linked, "music": bool(row["is_music"])})
        return out

    @Slot(str)
    def boxFromPlaylist(self, playlist_id: str) -> None:
        """Copy a playlist into a new box of the same name. One never read
        is read first, which is a single request."""
        found = self._db.playlist(playlist_id)
        if found is None:
            return
        if found["items_at"]:
            self._copy_playlist_into_box(playlist_id)
            return
        self._box_after_read = playlist_id
        if not self._read_playlist(playlist_id):
            self._box_after_read = ""
            return
        self._set_notice(f"Reading {found['title']} first", clear_after_s=120)

    def _copy_playlist_into_box(self, playlist_id: str) -> None:
        found = self._db.playlist(playlist_id)
        if found is None:
            return
        songs = []
        for row in self._db.playlist_items(playlist_id, limit=100000):
            if (row["members_only"] and not row["member_of"]) \
                    or row["title"] in flatlist.UNAVAILABLE_TITLES:
                continue
            channel = str(row["channel_key"] or "")
            maker = channel.split(":", 1)[1] if channel.startswith("yt:") else ""
            songs.append({"ext_id": row["ext_id"], "title": row["title"],
                          "artist": row["channel_title"] or None,
                          "artist_id": maker if ids.CHANNEL_ID.match(maker) else None,
                          "thumbnail_url": row["thumbnail_url"], "duration_s": row["duration_s"]})
        if not songs:
            self._set_notice(f"There is nothing in {found['title']} to copy", clear_after_s=6)
            return
        base = str(found["title"] or "Playlist").strip() or "Playlist"
        made, name, number = None, base, 1
        while made is None and number < 1000:
            made = self._db.create_music_box(name)
            if made is None:
                number += 1
                name = f"{base} {number}"
        if made is None:
            return
        count = self._db.put_many_in_music_box(made, songs)
        self._set_notice(f"Copied into the box {name}, {count} "
                         + ("song" if count == 1 else "songs"), clear_after_s=6)
        self._set_status(f"copied {base} into a box")
        self.musicBoxesChanged.emit()

    @Slot(str, result=int)
    def saveQueueAsBox(self, name: str) -> int:
        """Everything in the queue into a new box, in the order it plays."""
        if self._audio is None:
            return -1
        songs = [entry for entry in self._audio.queue_entries()
                 if str(entry.get("key") or "").startswith("yt:")]
        if not songs:
            self._set_notice("Nothing in the queue to keep", clear_after_s=4)
            return -1
        made = self.createMusicBox(name)
        if made < 0:
            return -1
        self._db.put_many_in_music_box(made, [{
            "ext_id": str(entry["key"]).split(":", 1)[1], "title": entry.get("title"),
            "artist": entry.get("artist") or None,
            "artist_id": entry.get("artistId") or None,
            "thumbnail_url": plain_source(entry.get("thumbnail")) or None,
            "duration_s": entry.get("duration_s") or self._seconds(entry.get("duration")),
        } for entry in songs])
        self._set_notice(f"The queue is kept as {name.strip()}", clear_after_s=4)
        self.musicBoxesChanged.emit()
        return made

    def _play_favorites(self, video_id: str) -> None:
        """Start on the song that was pressed and shuffle the rest behind it.

        The queue is built here rather than left to the player's own shuffle,
        so the one pressed is heard first and the order is decided once. It
        goes straight into the queue and opens nothing, like a station.
        """
        rows = self._db.music_favorites()
        if not rows:
            return
        tracks = [{
            "key": row["key"], "title": row["title"],
            "artist": row["channel_title"] or "",
            "thumbnail": qml_source(row["thumbnail_url"]),
            "artistId": row["artist_id"] or "",
            "duration_s": row["duration_s"],
            "live": False,
            "url": ids.watch_url("youtube", row["ext_id"]),
        } for row in rows]
        rest = [track for track in tracks if track["key"] != f"yt:{video_id}"]
        random.shuffle(rest)
        chosen = [track for track in tracks if track["key"] == f"yt:{video_id}"]
        queue = chosen + rest
        if not self._audio or not queue:
            return
        self._audio.play_items(queue, start=0)
        self._set_status(f"listening to your favorites from {queue[0]['title']}")

    @Slot(int, int)
    def playShelfItem(self, shelf_index: int, item_index: int) -> None:
        # The index comes from what is on screen, which is the arranged list
        # with the saved section in it, not the raw one. Reading the raw list
        # here meant a tile acted on some other section's entry as soon as an
        # order was kept or an address was saved.
        try:
            shelf = self._get_shelves()[shelf_index]
            item = shelf["items"][item_index]
        except (IndexError, KeyError, TypeError):
            return
        video = item.get("videoId")
        playlist = item.get("playlistId")

        if video and self._behind_the_rest([self._song_track("shelf", shelf_index, item_index)]):
            return

        # A kept song is heard among the others that were kept, in no
        # particular order, rather than starting a station of things like it.
        # That is the whole point of having kept them.
        if shelf.get("kind") == "favorites" and video:
            self._play_favorites(video)
            return

        # A song carries both its own id and the id of the station built from
        # it. Pressing it plays that song and then things like it, which is
        # what the music application does, so the station is what to fetch.
        # Into the queue and nowhere else. Pressing a song is asking to hear
        # it, not asking to read what follows, and the player already lists
        # what follows, so nothing is opened and nothing is walked onto.
        if video and playlist:
            self._play_station(video, item.get("title", ""), item)
            return
        # A playlist is opened to look at. Nothing starts until something in it
        # is chosen.
        if playlist:
            self._open_music_list(MusicList("playlist", playlist, item.get("title", "")))
            return
        if video and self._audio:
            self._audio.play_items([{
                "key": f"yt:{video}", "title": item.get("title", ""),
                "artist": item.get("subtitle", ""), "thumbnail": item.get("thumbnail", ""),
                "artistId": item.get("artistId", ""),
                "live": False, "url": ids.watch_url("youtube", video),
            }])

    def _open_music_list(self, target: MusicList) -> None:
        """A track list or a shelf was asked for. Landing on one is a step, so
        the back button returns to the shelves and forward opens it again."""
        if self._view_kind == MUSIC and self._music_list == target:
            # Already the place showing, so not a step. A list whose rows never
            # arrived is asked for again rather than sitting empty. A shelf has
            # no rows to ask for, since it is what the view already holds.
            if target.what != MUSIC_SHELF and target not in self._music_cache:
                self._fetch_music_list(target)
            return
        self._set_view(MUSIC, -1, "", "", target)

    def _show_music_list(self, target: MusicList | None) -> None:
        """Put the music view on one track list, or back on the shelves.

        Reached from _set_view alone, so pressing a tile, searching and
        walking back onto a list all arrive the same way.
        """
        if target is None or target.what == MUSIC_SHELF:
            # The shelves are what the view shows when there are no results,
            # so landing on them is emptying them. One shelf in full is the
            # same, with the shelf itself naming which of them to draw.
            self._results = []
            self._results_label = ""
            self.musicChanged.emit()
            return
        held = self._music_cache.get(target)
        if held is not None:
            self._results, self._results_label = held
            self._searching = False
            self.musicChanged.emit()
            return
        # Not held any more, so it has to be asked for again. What is on
        # screen stays there while that runs, which is what pressing a tile
        # has always looked like.
        self._fetch_music_list(target)

    def _fetch_music_list(self, target: MusicList) -> None:
        """Ask for a list that is not held in memory."""
        if target.what == MUSIC_SEARCH:
            self._start_music_search(target)
            return
        self._start_tracks(TrackList(self._cfg, target.what, target.ident,
                                     target.label, self), target)

    def _start_tracks(self, worker: TrackList, target: MusicList) -> None:
        if self._asking("_tracks", target):
            return
        self._searching = True
        self.musicChanged.emit()
        # The list the rows belong to travels with the worker, since the view
        # can have moved on by the time they arrive.
        worker.tracks.connect(self._while(
            "_tracks", worker, lambda rows, label: self._on_tracks(rows, label, target)))
        worker.failed.connect(self._while("_tracks", worker, self._on_search_failed))
        self._instead("_tracks", worker, target)

    def _play_station(self, video_id: str, label: str,
                      pressed: dict | None = None) -> None:
        """The station built from one song, into the player and nowhere else.

        The rows are handed to the queue as they arrive and are not kept, since
        what is not showing does not have to be walked back to. The view stays
        exactly where the press found it.

        The song pressed starts immediately, before the station is asked for.
        Measured, that call takes two to three seconds, and waiting for it meant
        two to three seconds of a press having done nothing visible at all: no
        bar, no song, no sign it had been heard. The rest of the station joins
        the queue behind it when it lands.
        """
        if self._asking("_station", video_id):
            return
        if pressed and self._audio:
            self._station_seed = f"yt:{video_id}"
            self._audio.play_items([{
                "key": self._station_seed,
                "title": pressed.get("title", ""),
                "artist": pressed.get("subtitle", ""),
                "thumbnail": pressed.get("thumbnail", ""),
                "artistId": pressed.get("artistId", ""),
                "live": False, "url": ids.watch_url("youtube", video_id),
            }])
        self._searching = True
        self.musicChanged.emit()
        self._set_status(f"starting {label}" if label else "starting a station")
        worker = TrackList(self._cfg, TrackList.RADIO, video_id, label, self)
        worker.tracks.connect(self._while(
            "_station", worker, lambda rows, _label: self._on_station(rows)))
        worker.failed.connect(self._while("_station", worker, self._on_search_failed))
        self._instead("_station", worker, video_id)

    def _on_station(self, rows: list) -> None:
        self._searching = False
        self.musicChanged.emit()
        if not rows or not self._audio:
            return
        items = self._track_items(rows)
        # The song that was pressed is already playing, and the station opens
        # with that same song, so the rest goes behind it rather than the whole
        # list replacing a queue that is under way. Replacing it would restart
        # the song a second or two after it began.
        seed = getattr(self, "_station_seed", "")
        if seed and (self._audio.track or {}).get("key") == seed:
            self._station_seed = ""
            rest = [item for item in items if item["key"] != seed]
            if rest:
                self._audio.extend(rest)
            return
        self._station_seed = ""
        self._audio.play_items(items)

    def _start_music_search(self, target: MusicList) -> None:
        if self._asking("_search", target):
            return
        self._searching = True
        self.musicChanged.emit()
        worker = MusicSearch(self._cfg, target.ident, self)
        worker.results.connect(self._while(
            "_search", worker, lambda rows: self._on_results(rows, target)))
        worker.failed.connect(self._while("_search", worker, self._on_search_failed))
        self._instead("_search", worker, target)

    def _on_shelves(self, shelves: list) -> None:
        self._shelves = shelves
        self._shelves_age = int(time.time())
        self._db.set_state("music_shelves", json.dumps(shelves))
        self._db.set_state("music_shelves_at", str(self._shelves_age))
        self.musicChanged.emit()

    @Slot()
    def refreshMusic(self) -> None:
        self.loadHome(force=True)

    def _on_tracks(self, rows: list, label: str, target: MusicList | None = None) -> None:
        """Rows for one list. The heading they arrive with is the one kept,
        since a playlist with removed videos says how many are still
        playable."""
        if target is None:
            target = self._music_list
        if target is not None:
            self._music_cache.put(target, rows, label)
        self._searching = False
        if target is not None and target != self._music_list:
            # Walked away while this was in flight, so it is held for the walk
            # back rather than dropped onto a view that asked for something
            # else.
            self.musicChanged.emit()
            return
        self._results = rows
        self._results_label = label
        self.musicChanged.emit()

    @Slot(str)
    def musicSearch(self, query: str) -> None:
        """Results that replace what the view was showing, so a search is a
        place like a list is. Asked for by pressing search rather than by
        typing, so this is once per search and never once per letter."""
        query = (query or "").strip()
        if not query:
            return
        self._open_music_list(MusicList(MUSIC_SEARCH, query, MUSIC_SEARCH_LABEL))

    @Slot(int)
    def playResult(self, index: int) -> None:
        """Plays from here to the end of the results, which is what a list of
        songs is for."""
        if not self._audio or not self._results:
            return
        items = self._track_items(self._results)
        index = max(0, min(index, len(items) - 1))
        if not self._behind_the_rest(items[index:index + 1]):
            self._audio.play_items(items, index)

    @staticmethod
    def _track_items(rows: list) -> list:
        """Track rows as the player wants them. One place, so the picture a
        row arrived with reaches the queue whichever list it came from."""
        return [{"key": row["key"], "title": row["title"], "artist": row["artist"],
                 "thumbnail": row["thumbnail"], "live": False,
                 # Carried so the name beside what is playing can be pressed.
                 # Absent from the lists that never had one, which is why it is
                 # read rather than indexed.
                 "artistId": row.get("artistId", ""),
                 # As the list wrote it, for the queue to show.
                 "duration": str(row.get("duration") or ""),
                 "url": ids.watch_url("youtube", row["videoId"])}
                for row in rows]

    @Slot(int)
    def playSource(self, source_id: int) -> None:
        if not self._audio:
            return
        found = next((s for s in self._db.sources() if s["id"] == source_id), None)
        if not found:
            return
        track = {
            "key": f"source:{found['id']}", "title": found["label"], "artist": "",
            "thumbnail": "", "live": bool(found["live"]), "url": found["url"],
        }
        if not self._behind_the_rest([track]):
            self._audio.play_items([track])

    @Slot(str)
    def playAudio(self, video_key: str) -> None:
        """The headphone button on a video card.

        The same rule as a press on a song: on the end of the queue while the
        music bar says to add, and played at once otherwise. Played in a
        playlist, the whole list is queued, starting on the video that was
        clicked, so listening to a playlist behaves like a playlist. Anywhere
        else it is the one video, since queueing a feed of several hundred is
        not what a headphone on one card means.
        """
        row = self._model.row_for_key(video_key) or {}
        if not self._audio or not row:
            return
        if row.get("isLocked") and video_key != self._members_cleared:
            # The headphone reaches the same address the card does, so it is
            # asked about in the same way.
            self._ask_about_the_membership(video_key, LISTEN)
            return
        if self._behind_the_rest([self._as_track(row)]):
            return
        if self._view_kind == PLAYLIST:
            # A members video in the list is left out rather than reached and
            # failed on, which would stop the listening at the song before it.
            rows = [self._model.row_at(index) for index in range(self._model.rowCount())]
            queue = [self._as_track(one) for one in rows
                     if one and not one.get("isLocked")]
            queue = [track for track in queue if track]
            start = next((i for i, track in enumerate(queue)
                          if track["key"] == video_key), 0)
            if queue:
                self._audio.play_items(queue, start=start)
                self._set_status(f"listening to this playlist from {row['title']}")
                return
        self._audio.play_items([self._as_track(row)])
        self._set_status(f"listening to {row['title']}")

    @staticmethod
    def _as_track(row) -> dict | None:
        """A card, as the music player wants it.

        The picture is asked for again in a shape that suits a square box.
        Every picture the music draws is square, from the tile on a shelf to
        the cover on the Now playing page, while this row came from a playlist
        of ordinary videos, where the picture is the widescreen frame inside a
        four by three plate. Cropped square that plate keeps its black bands,
        which is what made a song of this kind read as a postcard beside the
        square covers YouTube Music hands over.
        """
        if not row:
            return None
        return {
            "key": row["key"], "title": row["title"], "artist": row["channelTitle"],
            "thumbnail": square_source(row["thumbnail"]), "live": bool(row["isLive"]),
            "url": row["url"],
        }

    @Slot(str, str, bool)
    def addSource(self, label: str, url: str, live: bool) -> None:
        if not url.strip():
            return
        self._db.add_source(label, url.strip(), live)
        self.musicChanged.emit()
        # A name and a picture, so the row is worth looking at.
        worker = SourceDetails(self._db, self._cfg, url.strip(), self)
        worker.done.connect(self.musicChanged)
        self._source_details.append(worker)
        self._launch(worker)

    @Slot(int)
    def removeSource(self, source_id: int) -> None:
        self._db.remove_source(source_id)
        self.musicChanged.emit()

    def _on_results(self, rows: list, target: MusicList | None = None) -> None:
        # A search comes back as a list of tracks like any other, so it is
        # held and shown by the one path rather than a second copy of it.
        self._on_tracks(rows, target.label if target else MUSIC_SEARCH_LABEL, target)

    def _on_search_failed(self, message: str) -> None:
        self._searching = False
        self.musicChanged.emit()
        self._music_trouble(f"could not search, {message}")

    def _music_trouble(self, message: str) -> None:
        """Say it, and keep saying it when it is something to install.

        The status line is gone in a few seconds, which is right for a
        search that found nothing and wrong for a machine that is missing a
        package. A press can arrive by several routes and any of them can
        carry that, so they all come through here.
        """
        self._set_status(message)
        if any(mark in message for mark in ("yt-dlp-ejs", "JavaScript runtime")):
            if message not in self._problems:
                self._problems.append(message)
                self.problemsChanged.emit()

    # ---- the detail panel ------------------------------------------------

    @Slot(str)
    def openDetail(self, key: str) -> None:
        """Show one video. Reopens the panel if it was closed, since asking for
        a video is asking to see it."""
        if not key:
            return
        self._detail_closed = False
        if key == self._detail_key:
            self.detailChanged.emit()
            return
        self._detail_key = key
        self._detail_comments = []
        self._detail_threads = 5
        self.detailChanged.emit()
        self._start_detail()

    @Slot()
    def closeDetail(self) -> None:
        """Closed until the next video starts, rather than closed for good. It
        mirrors what is playing, so the next thing that plays brings it back."""
        self._detail_closed = True
        if self._at_it(self._detail):
            self._detail.cancel()
        self.detailChanged.emit()

    # ---- the Now playing page --------------------------------------------

    def _forget_now(self) -> None:
        """A different song means everything beside it is about the old one.

        Cleared rather than left to be overwritten, because a tab that was open
        would otherwise show the last song's answer until the new one landed,
        which reads as the page simply being wrong.

        Only when the song really did change. The player raises the same signal
        when a song is added to the queue, and reading that as a new song threw
        away whatever the song had just been added from.
        """
        song = self._now_key() or self._now_video_id()
        if song == self._now_song:
            return
        self._now_song = song
        self._now_words = {}
        self._set_now_lines([])
        self._now_comments = []
        self._now_threads = 5
        self._now_busy = ""
        self._now_read = set()
        for worker in (self._now_side, self._now_detail):
            if self._at_it(worker):
                worker.cancel()
        self.nowChanged.emit()
        self._read_now_tab()

    def _read_now_tab(self) -> None:
        """Ask for what the open tab shows, for the song playing now.

        Asked from here, after everything about the last song is gone, rather
        than by the page when it hears of the new song. The page heard first:
        it asked while the last song's words still counted as read, so nothing
        was asked, and then they were cleared, which left the tab empty on
        every other song until it was pressed again.

        Only while the page is open. Nothing is fetched for it while it is
        closed, and opening it asks then.
        """
        if self._view_kind != NOWPLAYING:
            return
        if self._now_tab == SongSide.WORDS:
            self.readNowSide(SongSide.WORDS)
        elif self._now_tab == "comments":
            # Pressing the tab asks again every time, but opening the page or
            # a new song only asks for what is not there yet.
            if not self._now_comments:
                self.readNowComments()
        elif self._now_tab == "recommended":
            self._companion_follow()

    def _now_video_id(self) -> str:
        """The id of the song playing, whichever list it was queued from.

        A queue entry is not obliged to carry one. The items the player is
        handed are built in several places and most of them keep only what the
        player itself needs, which is a title, a picture and an address. The
        address is the one field every one of them must have, because the
        player refuses an entry without it, so the id is read back out of that
        rather than from a field that is usually missing.
        """
        track = (self._audio.track if self._audio else {}) or {}
        named = str(track.get("videoId") or track.get("ext_id") or "")
        if named:
            return named
        return ids.youtube_video_id(str(track.get("url") or "")) or ""

    @Slot(str)
    def setNowTab(self, name: str) -> None:
        """Which tab the Now playing page is on. Only the Recommended tab is
        anything to this side: while it is open the song playing is followed
        the way the companion follows mpv."""
        self._now_tab = name
        self._now_rec_open = name == "recommended"
        if self._now_rec_open:
            self._companion_follow()

    @Slot(str)
    def readNowSide(self, what: str) -> None:
        """The words. Asked for when the tab is pressed and never before,
        since it is a request of its own."""
        video_id = self._now_video_id()
        if not video_id or what in self._now_read:
            return
        if self._now_busy:
            # One at a time, and nothing is remembered about a press that was
            # turned away, so pressing again once the other has landed works.
            return
        kept = self._now_ids.get(video_id) or {}
        self._now_busy = what
        self.nowChanged.emit()
        self._now_side = SongSide(self._cfg, what, video_id, kept.get("words", ""),
                                  kept.get("synced", True), parent=self)
        self._now_side.answered.connect(self._on_now_side)
        self._now_side.failed.connect(self._on_now_side_failed)
        if not self._launch(self._now_side):
            self._now_busy = ""

    def _on_now_side(self, answer: dict) -> None:
        if answer["videoId"] != self._now_video_id():
            # The words of a song skipped while they were on their way. Where
            # they are is still worth keeping, but they are not the words of
            # what plays, and taking them showed one song's words under the
            # next.
            self._now_ids[answer["videoId"]] = {"words": answer["wordsId"],
                                                "synced": answer["synced"]}
            return
        self._now_busy = ""
        # Answered, whatever the answer was. An empty one is a fact about the
        # song rather than a reason to ask again.
        self._now_read.add(answer["what"])
        self._now_ids[answer["videoId"]] = {"words": answer["wordsId"],
                                            "synced": answer["synced"]}
        lines = list(answer.get("lines") or [])
        # Timed words are followed under the picture. Words without timing
        # are read as one block, the way they always were.
        self._now_words = {"text": answer["text"], "source": answer["source"],
                           "read": True, "synced": bool(lines)}
        self.nowChanged.emit()
        self._set_now_lines(lines)

    def _stale(self, current) -> bool:
        """Whether the worker reporting is one that was replaced, a request
        for a song no longer playing, whose news is not about this one."""
        reporting = self.sender()
        return isinstance(reporting, QThread) and reporting is not current

    def _set_now_lines(self, lines: list) -> None:
        self._now_lines = lines
        self._now_starts = [line["at"] for line in lines]
        self._now_lyric = (sung_at(lines, self._now_starts, self._audio.seconds)
                           if lines and self._audio is not None else {})
        self.nowLyricChanged.emit()

    def _follow_words(self) -> None:
        """Move to the line the song is at, said only when that changes.

        Asked on every tenth of a second the player reports, so it does nothing
        at all for a song without timed words, and a lookup in a sorted list
        for one with them.
        """
        if not self._now_lines or self._audio is None:
            return
        sung = sung_at(self._now_lines, self._now_starts, self._audio.seconds)
        if sung != self._now_lyric:
            self._now_lyric = sung
            self.nowLyricChanged.emit()

    def _on_now_side_failed(self, message: str) -> None:
        if self._stale(self._now_side):
            return
        self._now_busy = ""
        self.nowChanged.emit()
        self._set_status(message)

    @Slot()
    def readNowComments(self) -> None:
        """Comments for the song, on the same call the panel uses. Its own
        worker, so that pressing the tab here never moves what the panel is
        following."""
        key = self._now_key()
        row = self._video_for_detail(key)
        if not row or self._now_busy == "comments":
            return
        self._now_busy = "comments"
        self.nowChanged.emit()
        worker = DetailFetcher(
            self._db, self._cfg, row["key"], row["ext_id"],
            ids.watch_url(row["platform"], row["ext_id"]),
            self._now_threads, parent=self)
        worker.comments.connect(self._while("_now_detail", worker, self._on_now_comments))
        worker.votes.connect(lambda *_a: self.nowChanged.emit())
        worker.failed.connect(self._while("_now_detail", worker, self._on_now_detail_failed))
        if not self._instead("_now_detail", worker):
            self._now_busy = ""

    def _on_now_comments(self, key: str, threads: list, extra: dict) -> None:
        # Likes, the exact view count and the date ride along with the comments
        # call, and the panel's own reader already knows how to find them.
        if extra:
            self._keep_extra(key, extra)
        if key != self._now_key():
            # A song skipped while its comments were on their way.
            return
        self._now_busy = ""
        self._now_comments = threads
        self.nowChanged.emit()

    def _on_now_detail_failed(self, what: str, message: str) -> None:
        self._now_busy = ""
        self.nowChanged.emit()
        self._set_status(f"{what}, {message}")

    # The Recommended tab: the companion's tiles for the song playing here,
    # pressed into Weave's own queue rather than mpv's.

    def _on_music_queue_changed(self) -> None:
        self.tilesQueuedChanged.emit()

    def _music_queued(self) -> set:
        entries = self._audio.queue_entries() if self._audio is not None else []
        return {str(entry.get("key") or "").split(":", 1)[-1] for entry in entries}

    def _get_now_recommended(self) -> list:
        return self._tiles(self._now_video_id())

    def _get_now_recommended_chips(self) -> list:
        return self._chips(self._now_video_id())

    def _get_now_recommended_note(self) -> str:
        if not self._now_video_id():
            return "Recommendations come from YouTube, and this is not a YouTube song."
        return self._refusal_note()

    # Notified with the companion's own signal: the answers, the asking and
    # the chip remembered are the same ones.
    nowRecommended = Property("QVariantList", _get_now_recommended, notify=companionChanged)
    nowQueued = Property("QVariantList", lambda self: self._queued_keys(self._music_queued()),
                         notify=tilesQueuedChanged)
    nowRecommendedChips = Property("QVariantList", _get_now_recommended_chips,
                                   notify=companionChanged)
    nowRecommendedNote = Property(str, _get_now_recommended_note, notify=companionChanged)

    def _recommended_song(self, index: int) -> dict | None:
        """A tile of the Recommended tab, as the player takes a song."""
        shown = self._companion_shown(self._now_video_id())
        if not 0 <= index < len(shown):
            return None
        card = shown[index]
        return {"key": f"yt:{card['video_id']}", "title": card["title"],
                "artist": card["channel"], "thumbnail": qml_source(card["picture"]),
                # A YouTube channel rather than an artist of the music service,
                # so the name on the row goes to the channel's page instead.
                "artistId": "", "channelId": card["channel_id"],
                "duration": card["duration"],
                "duration_s": self._seconds(card["duration"]), "live": False,
                "url": ids.watch_url("youtube", card["video_id"])}

    @Slot(int, bool)
    def queueNowRecommended(self, index: int, play_next: bool) -> None:
        """On the end of the queue, or straight after the song playing. Twice
        pressed is twice queued, like the companion."""
        song = self._recommended_song(index)
        if song is None or self._audio is None:
            return
        if self._audio.add_item(song, play_next=play_next):
            self._set_notice("Playing it next" if play_next else "Put on the end of the queue",
                             clear_after_s=3)

    @Slot(int)
    def pressNowRecommended(self, index: int) -> None:
        """A tile pressed: added while the music bar says to add, played now
        otherwise, like any other song."""
        song = self._recommended_song(index)
        if song is not None and not self._behind_the_rest([song]):
            self.playNowRecommended(index)

    @Slot(int)
    def playNowRecommended(self, index: int) -> None:
        """Straight after the song playing, and then at once."""
        song = self._recommended_song(index)
        if song is None or self._audio is None:
            return
        self._audio.play_item_now(song)

    @Slot()
    def loadMoreNowComments(self) -> None:
        if self._now_busy or not self._now_comments:
            return
        self._now_threads += 10
        self.readNowComments()

    @Slot()
    def loadMoreComments(self) -> None:
        if self._detail_loading or not self._detail_key:
            return
        self._detail_threads += 10
        self._start_detail()

    @Slot(int)
    def setPanelWidth(self, width: int) -> None:
        """Where the panel's edge was let go, kept for the next start.

        Said once at the end of a drag rather than at every step of it: the
        panel follows the pointer by itself, so a step costs no Python and no
        write, and nothing running beside the window can make it stutter.
        """
        width = max(300, min(560, int(width)))
        if width == self._panel_width:
            return
        self._panel_width = width
        self._db.set_state("panel_width", str(width))
        self.panelWidthChanged.emit()

    def _start_detail(self) -> None:
        # A stream has no comments and no likes to go and get, and the two
        # sources that would be asked are YouTube's.
        if self._detail_key.startswith("twitch:"):
            return
        # A video nothing here has met is read all the same, since the same
        # call says what it is. That is one handed to mpv from somewhere
        # else, the browser most often.
        key = self._detail_key
        ext_id = key.split(":", 1)[1] if key.startswith("yt:") else ""
        if not ids.VIDEO_ID.match(ext_id):
            return
        self._detail_loading = True
        self.detailChanged.emit()
        row = self._video_for_detail(key) or {}
        worker = DetailFetcher(self._db, self._cfg, key, ext_id,
                               ids.watch_url("youtube", ext_id),
                               self._detail_threads, self,
                               announced=row.get("live_status") == "is_upcoming")
        worker.votes.connect(self._while("_detail", worker, self._on_votes))
        worker.comments.connect(self._while("_detail", worker, self._on_comments))
        worker.failed.connect(self._while("_detail", worker, self._on_detail_failed))
        # Never waited for: the one it takes the place of can need seconds to
        # stop, and the window stood still for them.
        self._instead("_detail", worker)

    def _on_votes(self, key: str, count: int) -> None:
        self._detail_dislikes = (key, count)
        if key == self._detail_key:
            self.detailChanged.emit()

    def _on_comments(self, key: str, threads: list, details: dict | None = None) -> None:
        if details and details.get("title") and not self._video_for_detail(key):
            self._keep_met_video(key, details)
        if details:
            self._keep_extra(key, dict(details))
            self._keep_details(key, details)
        self._detail_loading = False
        if key == self._detail_key:
            self._detail_comments = threads
        self.detailChanged.emit()
        if key == self._watch_key() and self._watch_busy == "comments" \
                and self._watch_detail is None:
            # The video's page was waiting on these rather than asking twice.
            self._watch_comments = list(threads)
            self._watch_threads = self._detail_threads
            self._watch_busy = ""
            self.watchSideChanged.emit()

    def _keep_met_video(self, key: str, details: dict) -> None:
        """A video the panel read without knowing it, kept the way a link's
        card keeps one. A broadcast is not stored, having no length to keep,
        so the panel is lent what was read while mpv plays it."""
        video_id = key.split(":", 1)[1]
        self._keep_linked_video(video_id, details)
        if not details.get("live"):
            return
        channel = details.get("channel_id") or ""
        self._mpv_met = {
            "key": key, "platform": "youtube", "ext_id": video_id,
            "channel_key": ids.channel_key(channel) if ids.CHANNEL_ID.match(channel) else "",
            "title": details.get("title") or "", "channel_title": details.get("channel") or "",
            "avatar_url": None,
            "thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
            "published_at": None, "duration_s": None, "views": None, "likes": None,
            "dislikes": None, "watched": False, "live_status": "is_live", "scheduled_at": None,
        }

    def _keep_details(self, key: str, details: dict) -> None:
        """Write what the panel learned back onto the stored row.

        A card in the suggestions, the history or a playlist is drawn from a
        listing that carries almost nothing, while opening the same video
        fetches its metadata anyway. Keeping it means the card catches up
        instead of staying the poorer view of the same thing, and it costs no
        request of its own.
        """
        if not key.startswith("yt:"):
            return
        touched = self._db.fill_in_details(
            key.split(":", 1)[1],
            views=details.get("views"),
            published_at=details.get("published_at"),
            duration_s=details.get("duration_s"))
        if touched and self._view_kind in (RECOMMENDED, HISTORY, PLAYLIST):
            self.reload()

    def _on_detail_failed(self, source: str, message: str) -> None:
        self._detail_loading = False
        self.detailChanged.emit()
        if source == "comments" and self._watch_busy == "comments" \
                and self._watch_detail is None:
            self._watch_busy = ""
            self.watchSideChanged.emit()
        self._set_status(f"could not load the {source}, {message}")

    def _on_player_stopped(self) -> None:
        """Nothing is playing any more, so there is nothing for the panel to
        mirror. The next video brings it back."""
        self._mpv_key = ""
        self._mpv_met = None
        self._drop_detail()

    def _drop_detail(self) -> None:
        self._detail_key = ""
        self._detail_comments = []
        self._detail_closed = False
        if self._at_it(self._detail):
            self._detail.cancel()
        self.detailChanged.emit()

    def _on_now_playing(self, key: str, title: str) -> None:
        """The panel follows mpv, so whatever starts playing is what it shows,
        including a track mpv moved to on its own."""
        # mpv reports the file before its window is up, so the chip stays a
        # while longer rather than going while the screen is still empty. Six
        # seconds, which is what watching it happen settled on.
        if self._starting_key:
            self._set_starting(self._starting_key, clear_after_s=6)
        self._mpv_key = key
        self.openDetail(key)
        self._companion_heard(key, title)
        pending = self._seek_on_start
        if pending and pending[0] == key:
            self._seek_on_start = None
            # Asked for twice, once as the file opens and once when it has
            # surely loaded, since a seek sent before mpv can take it is lost.
            # The same absolute time twice changes nothing.
            if time.monotonic() - pending[2] < SEEK_ON_START_LIMIT_S:
                for delay in (800, 2500):
                    QTimer.singleShot(delay, lambda at=pending[1]: self._player.seek(at))
        following = self._queue_on_start
        if following and following[0] == key:
            self._queue_on_start = None
            if time.monotonic() - following[2] < SEEK_ON_START_LIMIT_S:
                self._player.queue_after(following[1], following[3], following[4])

    @Slot(int)
    def seekVideo(self, seconds: int) -> None:
        """A time pressed in the panel's description, handed to whichever is
        playing the video it belongs to, or the time would not be pressable."""
        if self._video is not None and self._detail_key \
                and self._watch_key() == self._detail_key:
            self._video.seekTo(seconds)
            return
        if not self._mpv_key or self._mpv_key != self._detail_key:
            return
        if not self._player.seek(seconds):
            self._set_status("mpv did not take the time")

    # ---- twitch ----------------------------------------------------------

    @Slot()
    def connectTwitch(self) -> None:
        if self._at_it(self._twitch):
            return
        self._twitch_status = "asking Twitch for a code"
        self.twitchChanged.emit()
        self._twitch = TwitchLogin(self._db, self._cfg, self)
        self._twitch.codeReady.connect(self._on_twitch_code)
        self._twitch.finished_login.connect(self._on_twitch_done)
        self._twitch.failed.connect(self._on_twitch_failed)
        self._launch(self._twitch)

    @Slot()
    def expectLiveCheck(self) -> None:
        """Say the bar is working before the first check has even begun.

        The first check is scheduled a moment after the window opens and a
        Twitch answer arrives in a fraction of a second, so a flag raised only
        while the request is in flight was on screen too briefly to read. This
        raises it at the point the check is promised instead. Every end of the
        check lowers it again, and a check that never starts at all is caught
        by the guard below.
        """
        self._set_live_checking(True)
        QTimer.singleShot(15000, self._live_check_gave_up)

    def _live_is_ready(self) -> None:
        """The first answer has landed, so the bar may show itself."""
        if not self._live_ready:
            self._live_ready = True
            self.liveChanged.emit()

    def _live_check_gave_up(self) -> None:
        """Nothing may leave the bar saying it is working for ever."""
        if not self._at_it(self._live):
            self._set_live_checking(False)

    @Slot()
    def refreshLive(self) -> None:
        if self._at_it(self._live):
            return
        self._live = LiveWatcher(self._db, self._cfg, self)
        self._live.updated.connect(self._on_live)
        self._live.needsLogin.connect(self._on_twitch_needs_login)
        self._live.failed.connect(self._on_live_failed)
        # A check ends three ways and can also be cancelled on the way out,
        # and only one of those three carries results. Lowering the flag on
        # finished covers every one of them, so the bar cannot be left saying
        # it is working when nothing is.
        self._live.finished.connect(self._on_live_done,
                                    Qt.ConnectionType.QueuedConnection)
        if self._launch(self._live):
            self._set_live_checking(True)

    @Slot(bool)
    def setLiveCollapsed(self, value: bool) -> None:
        if value == self._live_collapsed:
            return
        self._live_collapsed = value
        self._db.set_state("live_collapsed", "1" if value else "0")
        self.liveChanged.emit()

    @Slot(bool)
    def setLiveAll(self, value: bool) -> None:
        if value == self._live_all:
            return
        self._live_all = value
        self._db.set_state("live_all", "1" if value else "0")
        self.liveChanged.emit()

    @Slot(bool)
    def setLiveShowHidden(self, value: bool) -> None:
        if value == self._live_show_hidden:
            return
        self._live_show_hidden = value
        self.liveChanged.emit()

    @Slot(str)
    def hideStream(self, channel_key: str) -> None:
        """Keep a channel's streams out of the live bar, for good."""
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        self._db.hide_stream(channel_key, row["name"] if row else "")
        self.liveChanged.emit()

    @Slot(str)
    def showStream(self, channel_key: str) -> None:
        """Let a hidden channel's streams back into the bar."""
        if self._db.unhide_stream(channel_key):
            self.liveChanged.emit()

    @Slot(str)
    def copyLiveLink(self, channel_key: str) -> None:
        """Put the address of a stream on the clipboard, the one a press would
        hand to mpv: the broadcast itself on YouTube, the channel on Twitch."""
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        if not row:
            return
        QGuiApplication.clipboard().setText(ids.watch_url(row["platform"], row["login"]))
        self._set_status("address copied")
        self._set_card_note(channel_key, COPIED_LIVE_NOTE)

    @Slot(str)
    def playLive(self, channel_key: str) -> None:
        row = next((entry for entry in self._live_model.rows()
                    if entry["channelKey"] == channel_key), None)
        if not row:
            return
        if self._plays_here(channel_key):
            twitch = row["platform"] == "twitch"
            self._play_items([{
                "key": f"twitch:{row['login']}" if twitch else f"yt:{row['login']}",
                "title": row.get("title") or row.get("name") or "",
                "channel": row.get("name") or "",
                "channelId": "",
                "channelKey": channel_key,
                "thumbnail": row.get("thumbnail") or "",
                "url": ids.watch_url(row["platform"], row["login"]),
                "live": True,
                "login": row["login"] if twitch else "",
            }])
            return
        if row["platform"] == "twitch":
            url = ids.watch_url("twitch", row["login"])
            started = self._player.play(url, twitch_login=row["login"], live=True)
        else:
            started = self._player.play(ids.watch_url("youtube", row["login"]), live=True)
        self._set_status(f"playing {row['name']}")
        if started:
            # A live tile carries its channel rather than a video, so that is
            # what the chip is matched against there.
            self._set_starting(channel_key)

    @Slot()
    def importSubscriptions(self) -> None:
        if self._at_it(self._importer):
            return
        self._set_import("working", "reading the subscription list from YouTube")
        self._set_status("importing the subscription list")
        self._importer = SubsImporter(self._db, self._cfg, self)
        self._importer.imported.connect(self._on_imported)
        self._importer.failed.connect(self._on_import_failed)
        self._launch(self._importer)

    @Slot()
    def importHistory(self) -> None:
        self._fetch_history(force=True)

    def _fetch_history(self, force: bool = False, start: int = 1,
                       append: bool = False) -> None:
        if self._at_it(self._history):
            return
        age = self._db.cached_age_s(self._db.HISTORY)
        if (not force and age is not None and age < HISTORY_TRUST_S
                and self._db.cached_count(self._db.HISTORY)):
            return
        self._loading_more = append
        self._set_status("reading your YouTube history")
        if append:
            self._set_notice("Loading more", clear_after_s=120)
        else:
            self._set_page_reading(HISTORY, "videos", "Reading your history")
        self._history = HistoryImporter(self._db, self._cfg, PAGE * 2, start, append,
                                        parent=self)
        self._history.imported.connect(self._on_history)
        self._history.failed.connect(self._on_history_failed)
        self._launch(self._history)

    def _on_history_failed(self, message: str) -> None:
        """The same flag, for the same reason as the suggestions. Left up, the
        foot of the page never asks for anything again."""
        self._loading_more = False
        self._set_notice("")
        self._stop_page_reading(HISTORY)
        self._set_status(f"history, {message}")

    def _on_history(self, added: int, marked: int) -> None:
        self._loading_more = False
        self._set_notice("")
        self._stop_page_reading(HISTORY)
        total = self._db.cached_count(self._db.HISTORY)
        self._exhausted = added == 0 and total > 0
        note = f"{total} in your history"
        if marked:
            note += f", {marked} of them stored here and now marked watched"
        self._set_status(note)
        if self._view_kind == HISTORY:
            self.reload()
        self._name_the_strangers(self._db.HISTORY)

    def _name_the_strangers(self, kind: str) -> None:
        """Ask who made the videos in a listing that nothing here knows.

        The history says nothing about the channel, so a card from a channel
        nobody follows has no name and no face. Most answer from the videos
        table for nothing; this is the rest, a few at a time, once in the life
        of a video.
        """
        if self._at_it(self._owners):
            return
        self._owners = OwnerFetcher(self._db, self._cfg, kind, parent=self)
        self._owners.fetched.connect(self._on_owners)
        self._launch(self._owners)

    def _on_owners(self, named: int) -> None:
        if self._view_kind in (HISTORY, RECOMMENDED):
            self.reload()

    @Slot(str, result=bool)
    def addChannel(self, text: str) -> bool:
        """Accepts a channel id, an @handle, a legacy channel URL or a Twitch
        link. Returns whether the reference was understood at all. Resolving a
        handle then happens in the background.

        This is following a channel by name, so it goes into All, and it says
        so for a channel that was until now kept for one group alone."""
        return self._queue_channel(text, -1)

    @Slot(int, str, result=bool)
    def addChannelToGroupByRef(self, group_id: int, text: str) -> bool:
        """The same reference, wanted in one group and not in All.

        Reached from the window that manages a group. A channel already
        followed keeps its place in All, since being asked for by a group
        never takes one out.
        """
        # A negative id is All, where a reference means the same thing the
        # toolbar box means: follow it, and show it in All.
        return self._queue_channel(text, group_id)

    def _set_add(self, state: str, message: str) -> None:
        self._add_state = state
        self._add_message = message
        self.addChanged.emit()

    @Slot()
    def clearAddState(self) -> None:
        """Forget the last attempt. Called as a box is opened or typed into,
        so an answer about the last reference is not read as one about this."""
        if self._add_state or self._add_message:
            self._set_add("", "")

    def _queue_channel(self, text: str, group_id: int) -> bool:
        ref = ids.parse_channel_ref(text)
        if not ref:
            self._set_add("failed", "That is not a channel id, a handle, a channel address "
                                    "or a twitch.tv link")
            self._set_status("could not read that as a channel")
            return False
        self._set_add("working", f"Looking for {ref.value}")
        self._add_queue.append((ref, group_id))
        if self._at_it(self._adder):
            waiting = len(self._add_queue)
            self._set_status(f"{ref.value} is waiting, "
                             f"{waiting} to resolve after the one in flight"
                             if waiting > 1 else f"{ref.value} is waiting its turn")
            return True
        self._start_next_add()
        return True

    def _start_next_add(self) -> None:
        """Resolve the next queued reference, if any.

        A new worker is started from inside the previous one's own signal, by
        which point that one has finished resolving even though Qt may not
        have marked the thread done yet. The old one stays in `_threads` until
        it is reaped, so nothing is lost by pointing `_adder` at the new one.
        """
        if not self._add_queue:
            return
        ref, group_id = self._add_queue.pop(0)
        self._adding = group_id
        self._set_status(f"resolving {ref.value}")
        self._adder = ChannelAdder(ref, self._cfg, self)
        self._adder.added.connect(self._on_channel_added)
        self._adder.failed.connect(self._on_channel_failed)
        if not self._launch(self._adder):
            self._add_queue.clear()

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
            self._cache_working = False
            self.cacheChanged.emit()
        elif worker is self._twitch:
            self._twitch_status = f"Twitch login failed, {message}"
            self.twitchChanged.emit()
        elif worker in (self._checkup, self._playlists, self._reporter):
            self._set_notice("")
        elif worker in self._playlist_items.values():
            self._set_notice("")
            self._stop_page_reading(PLAYLIST)
            self._box_after_read = ""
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

    # ---- reactions -------------------------------------------------------

    def _on_channel_added(self, key: str, platform: str, ext_id: str, title: str) -> None:
        group_id = self._adding
        self._adding = -1
        # A reference typed into a group's own window is followed for that
        # group only, so it is added with in_all off. One typed into the
        # toolbar is a plain follow and goes into All, which also brings a
        # channel back that a group had been keeping on its own.
        self._db.add_channel(key, platform, ext_id, title or None, in_all=group_id < 0)
        if group_id < 0:
            # Following by name is the one thing that undoes having taken a
            # channel out of All, and it should, since it is the same person
            # asking for it back in the same words they first used.
            self._db.restore_to_all(key)
        label = title or ext_id
        self._set_add("added", f"Added {label}")
        # Whichever list it went into, the window that manages that list is
        # listening for this. Following into All only ever said so through the
        # feed, so a channel added in All's own window did not appear until the
        # window was closed and opened again.
        self.groupsChanged.emit()
        if group_id >= 0:
            self._db.add_to_group(group_id, key)
            self.groupsChanged.emit()
            self._set_status(f"added {label} to {self._group_name(group_id)}, "
                             f"which is the only place it shows")
            self.refresh()
        elif platform == "twitch":
            # Said plainly. A Twitch channel adding no rows to the feed looks
            # broken otherwise.
            self._set_status(f"added {label}, which will show in the live bar rather than the feed")
            self.reload()
        else:
            self._set_status(f"added {label}, fetching videos")
            self.refresh()
        self._start_next_add()

    def _on_channel_failed(self, message: str) -> None:
        self._adding = -1
        self._set_add("failed", f"Nothing came back for that one. {message}")
        self._set_status(f"could not add that channel, {message}")
        self._start_next_add()

    def _group_name(self, group_id: int) -> str:
        for row in self._db.groups():
            if int(row["id"]) == group_id:
                return str(row["name"])
        return "the group"

    def _set_import(self, state: str, message: str) -> None:
        self._import_state = state
        self._import_message = message
        self.importChanged.emit()

    def _on_imported(self, found: int, added: int) -> None:
        self._set_import("done", f"{found} subscriptions found, {added} newly tracked")
        self._set_status(f"{found} subscriptions found, {added} newly tracked")
        self.reload()
        if added:
            self.refresh()

    def _on_import_failed(self, message: str) -> None:
        self._set_import("failed", message)
        self._problems.append(f"subscription import, {message}")
        self.problemsChanged.emit()
        self._set_status(f"could not import the subscriptions, {message}")

    def _on_twitch_code(self, user_code: str, address: str) -> None:
        """The address already contains the code, so the browser lands on a
        page with nothing to type."""
        self._twitch_status = f"approve {user_code} in the browser"
        self.twitchChanged.emit()
        QDesktopServices.openUrl(QUrl(address))

    def _on_twitch_done(self, imported: int) -> None:
        self._twitch_needs_login = False
        self._twitch_status = (f"Twitch connected, {imported} followed channels added"
                               if imported else "Twitch connected")
        self.twitchChanged.emit()
        self._set_status(self._twitch_status)
        self.reload()
        self.refreshLive()

    def _on_twitch_failed(self, message: str) -> None:
        self._twitch_status = f"Twitch login failed, {message}"
        self.twitchChanged.emit()
        self._set_status(self._twitch_status)

    def _on_twitch_needs_login(self) -> None:
        if not self._twitch_needs_login:
            self._twitch_needs_login = True
            self._twitch_status = "not connected to Twitch"
            self.twitchChanged.emit()

    def _on_live(self, count: int) -> None:
        self._twitch_needs_login = False
        self._live_checking = False
        self._live_ready = True
        self.liveChanged.emit()
        self.twitchChanged.emit()
        # It asks about announced streams as well, so it can be the one that
        # finds a stream somebody waits for.
        if getattr(self, "_reminders", None) is not None:
            self._reminders.look()
            self._look_after_the_wait()

    def _on_live_failed(self, message: str) -> None:
        # A check that failed has still answered as far as the bar is
        # concerned. Waiting for a success that may never come would keep
        # whatever is live hidden for the rest of the evening.
        self._live_is_ready()
        self._set_live_checking(False)
        self._set_status(f"could not check Twitch, {message}")

    @Slot()
    def _on_live_done(self) -> None:
        """A check has stopped, whichever way it stopped.

        Delivered queued, so a check that started in the meantime would
        otherwise be cut short by the previous one ending. The sender is
        compared against the current worker for that reason.
        """
        worker = self.sender()
        if worker is not None and self._live is not None and self._live is not worker:
            return
        # Cancelled or finished with nothing to say, the bar has still waited
        # long enough. Anything else leaves it folded away for good.
        self._live_is_ready()
        self._set_live_checking(False)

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
