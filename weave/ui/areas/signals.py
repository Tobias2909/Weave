"""Everything the bridge can say has changed.

In one place because the areas share them: a property names the signal it is
told by while its class is being made, and most of these are sent from more
than one area.
"""

from __future__ import annotations

from PySide6.QtCore import Signal


class Signals:
    """Every signal of the bridge."""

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
