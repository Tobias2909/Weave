"""The names several parts of the bridge share.

What each view is called, and the numbers and words more than one area needs.
Something only one area uses is written down in that area instead.
"""

from __future__ import annotations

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

# A search of YouTube Music is a track list like any other, so it is a place
# with the same shape as one. Its own kind, since it is not one of the fetches
# TrackList knows.
MUSIC_SEARCH = "search"
LISTEN = "listen"

# Said beside the pointer while the channel behind a pressed name is looked up,
# and for how long at most.
LOOKING_WORDS = "Opening the channel"

# One shelf shown in full, which is where the tile at the end of a shelf goes.
# A place with the same shape as a track list, so the mouse buttons walk on and
# off it, but nothing is fetched for it. It is the shelf that is already held.
MUSIC_SHELF = "shelf"

# What the section of kept songs is called, in one place, because the
# arrangement of the sections is stored by title.
FAVORITES = "Favorites"
