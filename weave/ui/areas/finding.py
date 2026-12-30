"""Searching, the suggestions under a search box, recommendations, history."""

from __future__ import annotations

import time

from PySide6.QtCore import Property, QTimer, Slot

from ... import format as fmt
from ...poller import (
    ChannelAvatarsFetcher, HistoryImporter, MusicHistoryReader, OwnerFetcher,
    RecommendationsFetcher, SearchFetcher, Suggester,
)
from ...sources import search as search_source
from ..names import ALL, HISTORY, RECOMMENDED, SEARCH
from .signals import Signals

# How long a set of recommendations is worth showing before asking for another,
# and how long a playlist's contents are trusted before reading them again.
RECOMMENDED_TRUST_S = 6 * 3600

# Shorter, because a history changes every time something is played.
HISTORY_TRUST_S = 30 * 60

# How long a set of search results is worth showing before asking again, and
# how long the words are kept at all. Searching for the same thing twice is
# something a person does all the time, and it used to cost a request every
# time; the second ask is now free for most of a day. Kept far longer than
# that so the page has something to draw at once while a fresh set arrives,
# and so a search repeated next week is one request rather than one per page
# scrolled. What is not repeated in a month goes.
SEARCH_TRUST_S = 20 * 3600
SEARCH_KEEP_S = 30 * 86400

# How many results one page of a YouTube search or one more helping of
# recommendations asks for. Small enough to arrive quickly, since scrolling to
# the bottom is what asks for it.
PAGE = 24

# Whether the suggestions under a search box come from the account or from
# nobody. Anything but "account" is anonymous, which is what a fresh copy does.
SUGGEST_STATE = "search_suggestions"


class FindingArea(Signals):
    """Finding something to watch."""

    def _set_up_finding(self) -> None:
        self._history: HistoryImporter | None = None
        self._recommended: RecommendationsFetcher | None = None
        self._avatars: ChannelAvatarsFetcher | None = None
        # The one that asks who made a video nothing here knows the owner of.
        self._owners = None
        # Where the next page of a YouTube search starts. Counted in the rows
        # YouTube sent, not the ones shown, since a filtered page loses a few.
        self._search_next = 1
        # Suggestions under a search box. Only the newest words typed are ever
        # asked about: while one answer is on its way the latest words wait,
        # and whatever was typed in between is never asked at all.
        self._suggester: Suggester | None = None
        self._suggest_wanted: tuple[str, str] | None = None
        self._suggest_asked: tuple[str, str] | None = None
        self._suggestions: list[str] = []
        self._suggestions_for = ""
        self._loading_more = False
        # Where the next helping of suggestions starts, and how many slices in
        # a row have come back with nothing. One empty slice is not the end of
        # the list, so it takes two.
        self._recommended_next = 1
        self._empty_slices = 0
        # Where a search started, so emptying the box goes back there.
        self._before_search: tuple[str, int, str, str] = (ALL, -1, "", "")
        self._music_history: MusicHistoryReader | None = None

    recommendedText = Property(str, lambda self: self._recommended_line(),
                               notify=Signals.recommendedChanged)
    searchScope = Property(str, lambda self: self._search_scope, notify=Signals.viewChanged)
    searchFilters = Property("QVariantMap", lambda self: {
        "sort": self._search_filters.sort, "when": self._search_filters.when,
        "length": self._search_filters.length}, notify=Signals.viewChanged)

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

    historyShowsMusic = Property(bool, _get_history_music, notify=Signals.viewChanged)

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

    # ---- suggestions under a search box ------------------------------------

    def _get_suggest_from_account(self) -> bool:
        """Whether the suggestions are the account's own. Off until chosen,
        since every key pressed is then sent along with who is typing it."""
        return self._db.get_state(SUGGEST_STATE, "anonymous") == "account"

    suggestFromAccount = Property(bool, _get_suggest_from_account, notify=Signals.suggestionsChanged)
    suggestions = Property("QVariantList", lambda self: list(self._suggestions),
                           notify=Signals.suggestionsChanged)
    # Which box they belong to, youtube or music, so each box shows only its own.
    suggestionsFor = Property(str, lambda self: self._suggestions_for,
                              notify=Signals.suggestionsChanged)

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
