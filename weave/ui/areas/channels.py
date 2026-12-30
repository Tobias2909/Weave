"""The page of a channel: its videos, playlists, music and members' videos."""

from __future__ import annotations

import json
import time

from PySide6.QtCore import Property, Slot

from ... import format as fmt, ids
from ...db import GROUP_SHOWS, GROUP_SHOWS_ALL
from ...imagecache import qml_source
from ...poller import (
    ArtistMusic, ChannelDetailsFetcher, ChannelFeedFetcher, ChannelMembersFetcher,
    ChannelPlaylistsFetcher,
)
from ...sources import playlists as playlist_source
from ..names import CHANNEL, GROUP, LOOKING_WORDS
from .signals import Signals

# What an artist has released changes about as often as a playlist does, and
# reading it costs a call per record, measured at eight seconds for a channel
# with fifteen of them. So what was read last time is drawn at once whatever
# its age, and only asked for again behind it once it is older than this.
# There is no ceiling on the showing: a catalogue from a week ago is a better
# answer than an empty page while sixteen calls are made.
CHANNEL_MUSIC_TRUST_S = 6 * 3600

# How many channels may be waiting for their details at once. A page fetch each
# against the same budget as everything else, so opening a group of a hundred
# channels asks for the first of them and not for all hundred.
DETAILS_WAITING = 25
LOOKING_LIMIT_S = 30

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

# How recently a channel must have been asked for opening its page to ask
# again. The feed itself is cached for fifteen minutes on the other end, so
# anything shorter would spend a request to be told the same thing.
CHANNEL_FEED_TRUST_S = 15 * 60

# How long a channel's playlists tab is trusted. A day: a channel does not
# make a playlist every hour and reading the tab is a request.
CHANNEL_PLAYLISTS_TRUST_S = 24 * 60 * 60


class ChannelsArea(Signals):
    """The page of one channel."""

    def _set_up_channels(self) -> None:
        self._details: ChannelDetailsFetcher | None = None
        # Channels whose details are wanted and whose turn has not come, as
        # (key, ext id). A group can hold more channels than anyone would want
        # fetched at once, so the list is capped.
        self._details_queue: list[tuple[str, str]] = []
        self._channel_feed: ChannelFeedFetcher | None = None
        self._channel_playlists_busy = False
        self._channel_members: ChannelMembersFetcher | None = None
        # The channel that read is about, which need not be the one on screen
        # by the time it answers.
        self._members_channel = ""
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
        # The music belonging to the channel being looked at. Held here rather
        # than stored, because only the identity is worth keeping and the songs
        # themselves go stale.
        self._artist_music: ArtistMusic | None = None
        self._channel_music: list = []
        # Whether what is on the page came off the disk. While it did, a
        # reading that is still arriving is not drawn over it: records that
        # are already there would go away and come back one by one.
        self._channel_music_from_cache = False
        self._channel_music_name = ""
        self._channel_music_busy = False
        self._channel_music_key = ""
        # A name pressed whose channel has to be looked up first, which takes a
        # second or two. Said beside the pointer rather than in the corner.
        self._channel_looking = ""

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

    channelLooking = Property(str, lambda self: self._channel_looking,
                              notify=Signals.channelLookingChanged)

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

    channelInfo = Property("QVariantMap", _get_channel_info, notify=Signals.viewChanged)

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

    channelTab = Property(str, lambda self: self._channel_tab, notify=Signals.channelTabChanged)
    channelPlaylists = Property("QVariantList", lambda self: self._channel_playlists(),
                                notify=Signals.channelTabChanged)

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

    groupShows = Property(str, _get_group_shows, notify=Signals.groupShowsChanged)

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

    # The same songs, arranged as the records they came out on. The flat list
    # above is what the queue and the favourites are built from; this is what
    # the page draws.
    channelMusicGroups = Property("QVariantList", _get_channel_music_groups,
                                  notify=Signals.channelTabChanged)
    channelMusicBy = Property(str, _get_channel_music_by, notify=Signals.channelTabChanged)
    channelMusicBusy = Property(bool, lambda self: self._channel_music_busy,
                                notify=Signals.channelTabChanged)
    channelPlaylistsBusy = Property(bool, lambda self: self._channel_playlists_busy,
                                    notify=Signals.channelTabChanged)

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
