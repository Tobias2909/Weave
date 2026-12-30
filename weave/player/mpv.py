"""Handoff to mpv, and watched detection by observing its IPC socket.

Two decisions worth knowing before changing anything here.

Weave calls the existing mpv-ff2mpv-single.sh wrapper rather than building its
own mpv command line. The wrapper already canonicalizes URLs, strips the &t=
parameter that otherwise breaks mpv's resume, resolves Twitch through
streamlink, hands the channel login to the chat overlay, expands playlists,
caps mixes and reuses one instance. Duplicating that here would mean two
implementations of the same logic drifting apart.

Weave detects what was watched by connecting to the wrapper's IPC socket as a
second client, not by shipping an mpv Lua script. The wrapper builds its own
argument list and does not forward extra arguments, so a script cannot be
injected through it, and adding one to the mpv config repository would couple
two projects that are better left independent. Observing the socket needs
neither. mpv accepts several concurrent IPC clients.
"""

from __future__ import annotations

import json
import shlex
import shutil
import socket
import subprocess
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QThread, Signal

from .. import ids, paths, trace
from ..config import MOVING_ON, Config

WRAPPER_NAME = "mpv-ff2mpv-single.sh"
DEFAULT_SOCKET = "mpv-ff2mpv.sock"
# In the name of the picture mpv is given to wait for a stream in.
WAITING_MARK = "weave-waiting-"
# There while the wrapper queues what it is handed.
QUEUE_FLAG = "mpv-ff2mpv.queue"


# Property ids used with observe_property. Any stable integers would do.
_OBS_PATH = 1
_OBS_DURATION = 2
_OBS_TIME_POS = 3
_OBS_SEEKABLE = 4
_OBS_PLAYLIST = 5
_OBS_LOOP = 6
_OBS_EOF = 7


class PlayerNotFound(RuntimeError):
    pass


def find_wrapper() -> str | None:
    """The single instance wrapper, whether or not PATH mentions it.

    PATH is not the same everywhere Weave is started from. A shell has read a
    profile and has ~/.local/bin on it; a desktop entry is started from the
    session, whose PATH is the bare system one, so the wrapper is invisible
    there. Weave then fell back to plain mpv without a word, and every video
    opened a window of its own instead of being handed to the one already
    playing, with nothing on its IPC socket to watch, so nothing was ever
    marked watched either.

    So the usual place is looked in by name as well.
    """
    found = shutil.which(WRAPPER_NAME)
    if found:
        return found
    candidate = paths.bin_home() / WRAPPER_NAME
    if candidate.is_file():
        return str(candidate)
    return None


def resolve_command(cfg: Config) -> list[str]:
    """Prefer the wrapper, fall back to plain mpv.

    The fallback is what lets Weave work on a machine that has never seen the
    mpv config repository. Playback there loses the wrapper's extras, which
    includes reusing one window, so it is the second choice and not a quiet
    equal of the first.
    """
    configured = cfg.player_command
    if configured and configured != "auto":
        parts = shlex.split(configured)
        if parts and (shutil.which(parts[0]) or Path(parts[0]).expanduser().exists()):
            return [str(Path(parts[0]).expanduser()), *parts[1:]]
        raise PlayerNotFound(f"configured player not found: {configured}")

    wrapper = find_wrapper()
    if wrapper:
        return [wrapper]
    mpv = shutil.which("mpv")
    if mpv:
        return [mpv]
    raise PlayerNotFound("neither " + WRAPPER_NAME + " nor mpv is on PATH")


def resolve_socket(cfg: Config) -> Path:
    configured = cfg.ipc_socket
    if configured and configured != "auto":
        return paths.expand(configured)
    return paths.runtime_dir() / DEFAULT_SOCKET


class _IpcWatcher(QThread):
    """Reads mpv's JSON IPC and reports what finished.

    Watched is decided here rather than by mpv, so the rule is Weave's own.
    Reaching the end always counts. Otherwise the highest playback position
    seen, divided by the duration, has to reach the configured threshold. A
    file gone on from to a later one of the playlist is let off a little
    earlier, since what is skipped then is an ending.

    A live stream is never marked, and guarding that needs care. mpv reports a
    duration for one, but it is the window that can be seeked rather than the
    length of the stream, and the position starts at the live edge, so a few
    seconds of watching already looks like all of the video. Three independent
    guards catch it. Weave says so when it starts one itself; mpv reports a
    stream with no rewind at all as not seekable; and a live stream's duration
    grows while it plays, which a recording's never does.

    The third is the one that matters in practice. YouTube gives a live stream
    a rewind window, so it is seekable, and a stream that went live since the
    last poll is pressed as an ordinary video, so neither of the first two
    fires. Growth takes a few seconds to show, which is why nothing is marked
    in the first seconds of a file at all.
    """

    # Nothing is marked before this much of a file has played. A live stream's
    # duration grows by a second a second, so a few seconds is enough to tell
    # it from a recording, and no ordinary video is decided in that time
    # either: reaching the end is a separate path and is not held back.
    GRACE_S = 20.0
    # Duration wobbles by a frame or two on some containers, so growth means
    # growth rather than any change at all.
    GROWTH_S = 3.0

    # How far a file has to have played before it counts as playing. mpv
    # says where a file starts before it plays it, and a file opened paused
    # says it once and stays there.
    MOVING_S = 0.25

    nowPlaying = Signal(str, str)     # key, media title
    moving = Signal(str)              # key, or "" for a file with none: it is starting
    watched = Signal(str, float)      # key, progress
    # key, seconds, length: where a file was when it was left. mpv writes a
    # place of its own down only when it quits, so a video moved on from
    # inside its playlist was left nowhere at all.
    left = Signal(str, float, float)
    connectionChanged = Signal(bool)
    stopped = Signal()                # mpv went away
    # mpv's own playlist, whole, every time it changes: each entry its
    # address, whether it is the one playing, and a title when mpv has one.
    playlistChanged = Signal("QVariantList")
    # Whether that playlist goes round again at its end, which is how the
    # queue mode bound to F9 shows itself.
    loopChanged = Signal(bool)

    def __init__(self, socket_path: Path, threshold: float, parent: QObject | None = None,
                 moving_on: float = MOVING_ON) -> None:
        super().__init__(parent)
        self._socket_path = socket_path
        self._threshold = threshold
        # What is enough of a file once the next one is gone on to.
        self._moving_on = min(moving_on, threshold)
        # mpv's playlist as the numbers it gives its entries, in order, and the
        # file just left until it is known what follows it.
        self._playlist_ids: list = []
        self._leaving: tuple[int, str, float] | None = None
        self._stop = threading.Event()
        # Set to end the wait between looks for a player early, when one has
        # just been handed something and is about to appear.
        self._poke = threading.Event()
        self._moving_said = False
        # Whether mpv has said what it has open, and whether it said it opened
        # something before that.
        self._named = False
        self._loaded_unnamed = False
        self._sock: socket.socket | None = None
        self._hint_lock = threading.Lock()
        self._twitch_hint: str | None = None

        self._key: str | None = None
        self._title = ""
        self._duration: float | None = None
        self._seekable: bool | None = None
        # Set before a handoff and used up by the file it was said about, so it
        # applies to what Weave started and not to whatever mpv moves on to by
        # itself in the meantime. None is a hand-over nothing is known of but
        # that it comes next.
        self._pending_live = False
        self._pending_key: str | None = None
        self._live_current = False
        self._max_pos = 0.0
        # Where the file is now, and None once that has been handed on, since
        # one file ending is reported more than once.
        self._last_pos: float | None = None
        self._reported: set[str] = set()
        self._last_whole_second = -1
        # The first duration this file reported and whether it has grown since.
        # A recording's is fixed; a live stream's climbs as it is broadcast.
        self._first_duration: float | None = None
        self._duration_grew = False
        # The first position seen in this file, so the grace below is time
        # played rather than time since mpv started.
        self._first_pos: float | None = None
        self._had_session = False

    def set_live_hint(self, live: bool, key: str | None = None) -> None:
        """Told by Weave when it hands over something it knows is live."""
        with self._hint_lock:
            self._pending_live = live
            self._pending_key = key

    def set_twitch_hint(self, login: str | None) -> None:
        """A resolved Twitch playlist names the channel nowhere, so the login
        Weave handed to mpv is the only way to identify it."""
        with self._hint_lock:
            self._twitch_hint = login

    def poke(self) -> None:
        """Look for the player now rather than at the next turn of the wait,
        which grows to five seconds while there is none."""
        self._poke.set()

    def _rest(self, seconds: float) -> bool:
        """Wait between looks. Says whether it was cut short by a poke."""
        poked = self._poke.wait(seconds)
        self._poke.clear()
        return poked

    def stop(self) -> None:
        self._stop.set()
        self._poke.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # ---- main loop -------------------------------------------------------

    def run(self) -> None:
        """Reconnects for as long as it is wanted.

        A player that has gone away is noticed by the reconnect being refused,
        not by the socket file disappearing. mpv leaves that file behind when
        it exits, so its presence proves nothing, while connecting to it raises
        a connection refused straight away.
        """
        backoff = 0.5
        while not self._stop.is_set():
            if not self._socket_path.exists():
                self._announce_gone()
                # A poke means a player is on its way, so it is looked for
                # often from then on until it is there.
                backoff = 0.25 if self._rest(backoff) else min(backoff * 1.5, 5.0)
                continue
            try:
                self._session()
                # A session that simply ended may be a hiccup, so the next
                # connection attempt is what decides.
                backoff = 0.5
            except OSError:
                self._announce_gone()
                backoff = 0.25 if self._rest(backoff) else min(backoff * 1.5, 5.0)

    def _announce_gone(self) -> None:
        if not self._had_session:
            return
        # A player that was killed said nothing on its way out.
        self._say_left()
        self._had_session = False
        self._key = None
        # The next player is another one, and what it is handed is named again.
        self.set_twitch_hint(None)
        self.playlistChanged.emit([])
        self.stopped.emit()

    def _session(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(5.0)
        sock.connect(str(self._socket_path))
        self._sock = sock
        self._had_session = True
        # Another player than before, perhaps, and one that was killed never
        # took back what it had open.
        self._named = self._loaded_unnamed = False
        self.connectionChanged.emit(True)
        try:
            self._send(sock, {"command": ["observe_property", _OBS_PATH, "path"]})
            self._send(sock, {"command": ["observe_property", _OBS_DURATION, "duration"]})
            self._send(sock, {"command": ["observe_property", _OBS_TIME_POS, "time-pos"]})
            self._send(sock, {"command": ["observe_property", _OBS_SEEKABLE, "seekable"]})
            self._send(sock, {"command": ["observe_property", _OBS_PLAYLIST, "playlist"]})
            self._send(sock, {"command": ["observe_property", _OBS_LOOP, "loop-playlist"]})
            self._send(sock, {"command": ["observe_property", _OBS_EOF, "eof-reached"]})
            self._read_forever(sock)
        finally:
            self.connectionChanged.emit(False)
            self._sock = None
            try:
                sock.close()
            except OSError:
                pass


    @staticmethod
    def _send(sock: socket.socket, payload: dict) -> None:
        sock.sendall(json.dumps(payload).encode() + b"\n")

    def _read_forever(self, sock: socket.socket) -> None:
        buffer = b""
        while not self._stop.is_set():
            try:
                chunk = sock.recv(65536)
            except TimeoutError:
                continue
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if line.strip():
                    try:
                        self._handle(json.loads(line))
                    except (ValueError, KeyError):
                        continue

    # ---- event handling --------------------------------------------------

    def _handle(self, message: dict) -> None:
        event = message.get("event")
        if event == "property-change":
            self._on_property(message.get("name"), message.get("data"))
        elif event == "file-loaded":
            # Opened, and about to sound. The earliest word that a video is
            # starting, a tenth of a second or less before it is heard, so the
            # music given way here is fading as the video comes in rather
            # than after the video has already covered it.
            if self._named:
                self._starting("file-loaded")
            else:
                # A player that only just came up can say this before it has
                # said what it opened, MEASURED. The name is right behind it,
                # and whether the music gives way depends on the name.
                self._loaded_unnamed = True
        elif event == "start-file":
            self._on_next_file(message.get("playlist_entry_id"))
        elif event == "end-file":
            self._leaving = self._as_left(message)
            self._flush(reached_end=message.get("reason") == "eof")
        elif event == "shutdown":
            # A clean exit says so. A killed one does not, which is what the
            # refused reconnect covers.
            self._flush(reached_end=False)
            self._announce_gone()
        elif event == "idle":
            self._flush(reached_end=False)
        elif event == "client-message":
            # The wrapper names the channel to mpv's own scripts just before
            # it hands a Twitch stream over, whoever pressed it.
            words = message.get("args") or []
            if len(words) == 2 and words[0] == "twitch-channel":
                self.set_twitch_hint(words[1] or None)

    def _on_property(self, name: str | None, data) -> None:
        if name == "path":
            self._on_new_path(data)
        elif name == "playlist":
            entries = data if isinstance(data, list) else []
            self._playlist_ids = [entry.get("id") for entry in entries
                                  if isinstance(entry, dict)]
            self.playlistChanged.emit(playlist_entries(data))
        elif name == "loop-playlist":
            self.loopChanged.emit(looping(data))
        elif name == "duration":
            self._duration = float(data) if isinstance(data, (int, float)) and data > 0 else None
            if self._duration is None:
                return
            if self._first_duration is None:
                self._first_duration = self._duration
            elif self._duration > self._first_duration + self.GROWTH_S:
                self._duration_grew = True
        elif name == "seekable":
            self._seekable = data if isinstance(data, bool) else None
        elif name == "eof-reached":
            # An mpv set to stay open holds the last picture of the last entry
            # rather than ending it, so nothing else says it was played out. A
            # recording was counted long before. A stream is decided by this.
            if data is True:
                self._flush(reached_end=True)
        elif name == "time-pos":
            if not isinstance(data, (int, float)):
                return
            # time-pos arrives around 24 times a second. Only act when the
            # whole second changes, so a two hour video costs a few thousand
            # cheap comparisons instead of a few hundred thousand.
            if self._first_pos is None:
                self._first_pos = float(data)
            elif not self._moving_said and float(data) - self._first_pos >= self.MOVING_S:
                # Moving without having been seen opening, which is a player
                # that was already playing when the watcher reached it.
                self._starting(f"moving at={float(data):.2f}")
            self._max_pos = max(self._max_pos, float(data))
            self._last_pos = float(data)
            whole = int(data)
            if whole == self._last_whole_second:
                return
            self._last_whole_second = whole
            self._check_threshold()

    def _starting(self, why: str) -> None:
        """Say once per file that what mpv opened is starting to play."""
        if self._moving_said:
            return
        self._moving_said = True
        trace.mark("mpv_starting", key=self._key or "-", why=why)
        self.moving.emit(self._key or "")

    def _on_new_path(self, path) -> None:
        self._flush(reached_end=False)
        self._duration = None
        self._seekable = None
        self._max_pos = 0.0
        self._last_pos = None
        self._last_whole_second = -1
        self._first_duration = None
        self._duration_grew = False
        self._first_pos = None
        self._moving_said = False
        loaded, self._loaded_unnamed = self._loaded_unnamed, False
        self._named = isinstance(path, str)
        if not self._named:
            self._key = None
            return
        if WAITING_MARK in path:
            # The picture a stream is waited for in. mpv plays it for a moment
            # before it is held, MEASURED, and that is nothing for the music to
            # make room for: it goes on until the stream itself is there.
            self._moving_said = True
        with self._hint_lock:
            self._key = ids.key_for_media_path(path, twitch_hint=self._twitch_hint)
            meant = self._pending_key in (None, self._key)
            self._live_current = self._pending_live and meant
            if meant:
                self._pending_live = False
        # Opened afresh, so it can be watched again. What was reported of it
        # was about the last time, and it may have been put back since.
        self._reported.discard(self._key)
        trace.mark("mpv_path", key=self._key or "-")
        if self._key:
            self.nowPlaying.emit(self._key, self._title or "")
        if loaded:
            self._starting("file-loaded")

    def _progress(self) -> float | None:
        if not self._duration:
            return None
        return min(1.0, self._max_pos / self._duration)

    def _is_live(self) -> bool:
        """Any one guard is enough. Weave knows what it started, mpv knows that
        a stream with no rewind cannot be seeked, and a duration that grows
        while the file plays belongs to something still being broadcast."""
        return self._live_current or self._seekable is False or self._duration_grew

    def _too_soon(self) -> bool:
        """Whether this file has played long enough to be judged.

        A live stream reads as finished within a second or two, and the guard
        that catches it needs a few seconds of duration to compare. Nothing is
        marked before then.
        """
        if self._first_pos is None:
            return True
        return (self._max_pos - self._first_pos) < self.GRACE_S

    def _check_threshold(self) -> None:
        if self._is_live() or self._too_soon():
            return
        progress = self._progress()
        if self._key and progress is not None and progress >= self._threshold:
            self._report(progress)

    def _as_left(self, message: dict) -> tuple[int, str, float] | None:
        """The file being left before its end: its entry in the playlist, its
        key and how far it had got. None where it cannot count as watched."""
        if (message.get("reason") != "stop" or not self._key or not self._duration
                or self._last_pos is None or self._is_live() or self._too_soon()):
            return None
        return (message.get("playlist_entry_id"), self._key,
                min(1.0, self._last_pos / self._duration))

    def _on_next_file(self, entry) -> None:
        """Another file opens. Where it stands further down the playlist than
        the one just left, that one was gone on from, and near its end is far
        enough. Going back to an earlier one is not that, and neither is
        something else altogether, which the playlist did not hold."""
        left, self._leaving = self._leaving, None
        order = self._playlist_ids
        if left is None or left[0] not in order or entry not in order:
            return
        was, key, share = left
        if order.index(entry) > order.index(was) and share >= self._moving_on:
            self._report(share, key)

    def _say_left(self) -> None:
        """Hand on where the file was when it was left, once per file."""
        at, self._last_pos = self._last_pos, None
        if at is None or not self._key or not self._key.startswith("yt:"):
            return
        if self._duration and not self._is_live():
            self.left.emit(self._key, at, self._duration)

    def _flush(self, reached_end: bool) -> None:
        if not self._key:
            return
        if reached_end:
            # From here on it is at its end, whatever was reported last.
            self._last_pos = self._duration
        self._say_left()
        progress = self._progress()
        if reached_end and (not self._is_live() or self._key.startswith("yt:")):
            # Not held back by the grace, and for a stream not by the live
            # guard either. A file short enough to end inside the grace was
            # watched from beginning to end, and a live stream that reaches
            # its end while somebody is watching was left at the end, which is
            # what decides a stream: where you stopped, not when you joined.
            #
            # A Twitch entry is a channel rather than a video, so it is left
            # alone. Marking one would answer for every broadcast that channel
            # ever makes.
            self._report(progress if progress is not None else 1.0)
            return
        if reached_end:
            return
        if self._is_live() or self._too_soon():
            # Where it stopped is remembered by mpv either way, in the resume
            # file that draws the bar under the card. A stream is judged
            # against a real length once it has ended, not against the rewind
            # window while it is running.
            return
        if progress is not None and progress >= self._threshold:
            self._report(progress)

    def _report(self, progress: float, key: str | None = None) -> None:
        key = key or self._key
        if key in self._reported:
            return
        self._reported.add(key)
        self.watched.emit(key, progress)


def playlist_entries(data) -> list[dict]:
    """mpv's playlist as the window wants it, whatever shape it arrived in."""
    entries = []
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("filename"), str):
            entries.append({"url": entry["filename"],
                            "current": bool(entry.get("current") or entry.get("playing")),
                            "title": str(entry.get("title") or "")})
    return entries


def looping(value) -> bool:
    """Whether a value of loop-playlist goes round again: inf, force or a
    count do, no and nothing do not."""
    return value not in (False, None, "no", 0, "0")


def _named_list(urls, titles: dict[str, str] | None = None) -> str:
    """Addresses as one playlist mpv reads straight from the address itself,
    each under its title where one is known: the shape mpv's own yt-dlp hook
    hands it a playlist in. A title is kept to one line, so nothing in it can
    start an entry of its own."""
    lines = ["#EXTM3U"]
    for url in urls:
        title = " ".join(str((titles or {}).get(url) or "").split())
        if title:
            lines.append(f"#EXTINF:0,{title}")
        lines.append(url)
    return "memory://" + "\n".join(lines) + "\n"


def _ask(sock: socket.socket, name: str):
    """One property of a player, over a socket that also carries its events.
    None when it did not answer in time."""
    sock.sendall(json.dumps({"command": ["get_property", name],
                             "request_id": 4107}).encode() + b"\n")
    buffer = b""
    while True:
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            return None
        if not chunk:
            return None
        buffer += chunk
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("request_id") == 4107:
                return message.get("data") if message.get("error") == "success" else None


class Player(QObject):
    """Public playback surface. Owns the handoff and the watcher."""

    nowPlaying = Signal(str, str)
    # What mpv opened has started to play. What the music waits for.
    moving = Signal(str)
    watched = Signal(str, float)
    # Where a video was when mpv moved on from it or closed.
    left = Signal(str, float, float)
    connectionChanged = Signal(bool)
    stopped = Signal()
    failed = Signal(str)
    playlistChanged = Signal("QVariantList")
    loopChanged = Signal(bool)

    def __init__(self, cfg: Config, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = cfg
        self._command: list[str] | None = None
        self._error: str | None = None
        try:
            self._command = resolve_command(cfg)
        except PlayerNotFound as exc:
            self._error = str(exc)

        # Every mpv this handed a video to and has not yet seen exit. mpv is
        # started detached and is meant to outlive this window, so nothing
        # waits on it, but a child nobody ever polls stays a zombie in the
        # process table once it does exit. Polled on the next handoff.
        self._children: list[subprocess.Popen] = []
        self._watcher = _IpcWatcher(resolve_socket(cfg), cfg.watched_threshold, self,
                                    moving_on=cfg.watched_moving_on)
        self._watcher.nowPlaying.connect(self.nowPlaying)
        self._watcher.moving.connect(self.moving)
        self._watcher.watched.connect(self.watched)
        self._watcher.left.connect(self.left)
        self._watcher.connectionChanged.connect(self.connectionChanged)
        self._watcher.stopped.connect(self.stopped)
        self._watcher.playlistChanged.connect(self.playlistChanged)
        self._watcher.loopChanged.connect(self.loopChanged)

    @property
    def command(self) -> list[str] | None:
        return self._command

    @property
    def error(self) -> str | None:
        return self._error

    def start(self) -> None:
        self._watcher.start()

    def stop(self) -> None:
        self._watcher.stop()
        self._watcher.wait(3000)
        self._sweep_children()

    def _sweep_children(self) -> None:
        """Collect the players that have exited since the last look."""
        self._children = [child for child in self._children if child.poll() is None]

    def seek(self, seconds: float) -> bool:
        """Send the playing mpv to a time in what it is playing.

        Over its own socket, as a second client beside the watcher, which mpv
        takes without complaint. One short connection that says one thing and
        goes, so nothing about the watcher's own reading has to change.
        """
        return self._tell(lambda sock: self._say(sock, "seek", max(0.0, float(seconds)),
                                                 "absolute"))

    def queue_after(self, urls: list[str], before: list[str] | tuple = (),
                    titles: dict[str, str] | None = None) -> bool:
        """Put these after what mpv is playing, in this order, and `before`
        ahead of it, so a list handed over from its middle is the whole list
        with the pressed one in its place. Says whether they went.

        Each goes in under the title given for its address, the way the entries
        of a playlist mpv expanded itself are named, so its own list reads as
        names rather than as addresses until each is reached.

        Not while its queue mode is on, which it shows by looping the playlist
        for ever: there a press adds the one video it was for and nothing else,
        and a list poured in after it is not what anybody pressed for. Over a
        short second client, like a seek.
        """
        if not urls and not before:
            return False
        def steps(sock):
            if _ask(sock, "loop-playlist") not in (False, "no", 0):
                return False
            # Put on the end and moved to the front, rather than inserted
            # where they go, since inserting at a place is newer than the
            # mpv many a distribution ships.
            count = _ask(sock, "playlist-count") if before else 0
            if before and not isinstance(count, int):
                return False
            if before:
                self._say(sock, "loadlist", _named_list(before, titles), "append")
                for place in range(len(before)):
                    self._say(sock, "playlist-move", count + place, place)
            if urls:
                self._say(sock, "loadlist", _named_list(urls, titles), "append")
            return True
        return self._tell(steps)

    # ---- the playlist, for the companion page -----------------------------
    #
    # Each of these is one short second client, like a seek, and says whether
    # mpv took it. False is a player that is not there.

    def _tell(self, steps) -> bool:
        """Run `steps(sock)` against the playing mpv, then wait until mpv
        has taken everything sent, since closing at once can lose the last."""
        path = resolve_socket(self._cfg)
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(1.0)
                sock.connect(str(path))
                if steps(sock) is False:
                    return False
                _ask(sock, "playlist-count")
            return True
        except OSError:
            return False

    @staticmethod
    def _say(sock: socket.socket, *words) -> None:
        sock.sendall(json.dumps({"command": list(words)}).encode() + b"\n")

    def append(self, url: str) -> bool:
        """On the end of mpv's playlist, played straight away only when mpv
        has nothing playing."""
        return self._tell(lambda sock: self._say(sock, "loadfile", url, "append-play"))

    def insert_next(self, url: str, play: bool = False) -> bool:
        """Right after the one playing, and played at once when asked.

        Put on the end and then moved, rather than inserted where it goes,
        since inserting at a place is newer than many a distribution's mpv.
        """
        def steps(sock):
            count = _ask(sock, "playlist-count")
            playing = _ask(sock, "playlist-pos")
            if not isinstance(count, int):
                return False
            self._say(sock, "loadfile", url, "append-play")
            if isinstance(playing, int) and playing >= 0:
                # Already right after it when the one playing is the last.
                if playing + 1 < count:
                    self._say(sock, "playlist-move", count, playing + 1)
                if play:
                    self._say(sock, "playlist-play-index", playing + 1)
                    # Paused is kept from one entry to the next, and a press
                    # that says play means it.
                    self._say(sock, "set_property", "pause", False)
            return True
        return self._tell(steps)

    def jump(self, index: int) -> bool:
        return self._tell(lambda sock: self._say(sock, "playlist-play-index", int(index)))

    def remove(self, index: int) -> bool:
        return self._tell(lambda sock: self._say(sock, "playlist-remove", int(index)))

    def clear(self) -> bool:
        """Everything but the one playing, before it as well as after. mpv's
        own command does exactly that, and empties a list with nothing
        playing."""
        return self._tell(lambda sock: self._say(sock, "playlist-clear"))

    def move(self, index: int, before: int) -> bool:
        """mpv's own sense of a move: the entry goes in front of the one now
        at `before`, the end when that is the length of the list."""
        return self._tell(lambda sock: self._say(sock, "playlist-move", int(index),
                                                     int(before)))

    @property
    def socket_path(self) -> Path:
        return resolve_socket(self._cfg)

    @property
    def can_wait(self) -> bool:
        """Whether mpv can be handed something and talked to about it. A plain
        mpv opens no socket, so what it shows could never be changed."""
        if not self._command:
            return False
        named = str(self._cfg.ipc_socket or "auto") != "auto"
        return named or Path(self._command[0]).name == WRAPPER_NAME

    def adds_instead(self) -> bool:
        """Whether a video handed over now is put beside or behind the one
        playing rather than in its place. Two modes of the mpv setup the
        wrapper belongs to do that, and it says so in two places."""
        if (paths.runtime_dir() / QUEUE_FLAG).exists():
            return True
        said: list = []
        self._tell(lambda sock: said.append(_ask(sock, "user-data/pov_sync/adding")))
        return said == [True]

    def expect(self, live: bool) -> None:
        """What comes next was put on by a hand other than `play`."""
        self._watcher.set_twitch_hint(None)
        self._watcher.set_live_hint(live)

    def play(self, url: str, twitch_login: str | None = None, live: bool = False) -> bool:
        if not self._command:
            self.failed.emit(self._error or "no player configured")
            return False
        if url.startswith("-"):
            # Read on the command line as an option rather than as something
            # to play. No address starts this way, and the wrapper in front of
            # mpv need not know the marker that ends the options.
            self.failed.emit(f"not something to play: {url}")
            return False
        self._watcher.set_twitch_hint(twitch_login)
        self._watcher.set_live_hint(live, ids.key_for_media_path(url, twitch_hint=twitch_login))
        self._sweep_children()
        try:
            self._children.append(subprocess.Popen(
                [*self._command, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            ))
            # A player is on its way, or already there and about to change
            # what it plays. Either way the watcher should be looking.
            self._watcher.poke()
            return True
        except OSError as exc:
            self.failed.emit(f"could not start the player: {exc}")
            return False
