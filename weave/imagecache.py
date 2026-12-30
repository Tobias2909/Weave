"""On disk caching for thumbnails, avatars and banners.

Without this every picture is downloaded again on every launch and on every
trip back to a view, because Qt's own image cache is memory only and does not
survive the process.

Two things were measured on the way to this design and are worth not repeating.

A QML Image does not use the engine's network manager. Setting a disk cache on
that manager looks right, changes nothing, and fails silently. The picture
loads, the manager sees no request at all, and the cache directory stays empty.
Images are fetched by a manager the engine builds from its network manager
factory, and subclassing that factory from Python crashes inside
QQmlTypeLoader::createNetworkAccessManager. So neither route is usable here.

What works is an image provider, which is also the only one of the three that
puts the retention rule in our hands rather than the server's. A thumbnail
arrives with a cache lifetime of a few minutes, so an HTTP cache would go back
to the network on nearly every visit even though the picture never changes.

Measured sizes on a real subscription list. A thumbnail averages 17.5 KB, so
every visible video would come to about 81 MB, and 456 channel avatars come to
about 5 MB. The default ceiling leaves room for that plus banners.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
from collections.abc import Iterable, Iterator
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path

import requests
from PySide6.QtCore import (QBuffer, QIODevice, QMetaObject, QObject, QRect,
                            QRunnable, QSize, Qt, QThreadPool, Signal)
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtQuick import QQuickAsyncImageProvider, QQuickImageResponse, QQuickTextureFactory

from requests.adapters import HTTPAdapter

from .net import USER_AGENT

PROVIDER_ID = "cached"
SECONDS_PER_DAY = 86400

# Pictures come from an image CDN rather than an endpoint that rate limits, so
# they do not go through the request throttle. This cap is about not opening
# fifty sockets at once while scrolling.
MAX_PARALLEL = 6
REQUEST_TIMEOUT_S = 20.0

# A picture that will not load is a picture that does not appear, which the eye
# already reports. Saying so once per picture as well turns a bad minute on the
# network into hundreds of console lines saying the same thing, so failures are
# counted and written down instead, and read back with the cache subcommand.
FAILURE_LOG = "failures.log"
MAX_LOGGED = 200
RETRY_AFTER_S = 1.5

# A picture that is gone stays gone, and nothing here ever learns otherwise on
# its own, so asking again on every visit to a view is pure waste. One dead
# thumbnail was fetched fifty times in three days that way. A failure leaves a
# marker beside where the picture would have been cached, and the marker is
# read before anything is asked for. It lives in the cache directory, so the
# pruning and the ceiling already sweep it up, and clearing the cache or
# forgetting the failures gives a picture another chance ahead of time.
FAIL_SUFFIX = ".fail"

# How long a marker is believed, by what went wrong. A picture that is really
# gone is trusted for a week; anything else may well be a bad minute, this
# machine's or the CDN's, and is retried soon.
MISSING_AGAIN_S = 7 * SECONDS_PER_DAY
FAILED_AGAIN_S = 600

# How many 404s in a row before a thumbnail counts as gone. ONE IS NOT ENOUGH,
# measured: a thumbnail of a video that is public and playable answered 404
# once and 200 a minute later. Believing that one answer would have blanked a
# live picture for a week and, worse, marked a video nobody can get back as
# gone. So a 404 is retried at the same distance as any other failure, and only
# the second one in a row is an answer. The channel feeds count strikes for
# exactly this reason, and for the same endpoint behaviour.
MISSING_STRIKES = 2

# YouTube's stand in for a playlist entry that is private or deleted. It is a
# 404 itself, measured, so there is nothing to fetch and nothing to draw.
NO_THUMBNAIL = "https://i.ytimg.com/img/no_thumbnail.jpg"

# A listing, a search and the history hand over the thumbnail with a signature
# on the address, and that signature EXPIRES: the same picture 404s some days
# later while the bare address beside it still answers. Often it is a crop as
# well, which is the smaller picture, measured at 336x188 against 480x360; and
# every card is drawn with PreserveAspectCrop, which takes off exactly the
# letterbox the full frame carries. So the bare address is the better picture
# as well as the durable one, and nothing signed is ever kept.
#
# The size in the name is left as it was found. Checked against 131 of the
# signed addresses in a real database, covering every shape in it: all of them
# answer 200 with the signature and the crop taken off, hq720 included.
_SIGNED_CROP = re.compile(
    r"(/vi/[A-Za-z0-9_-]{11}/(?:hq720|(?:hq|mq|sd|maxres|oar)?default))"
    r"(?:_custom_\d+)?\.jpg\?\S*$")

# The video behind a thumbnail address. The picture host is spelled i.ytimg.com
# and i1 through i4 alike, all of them the same pictures.
_VIDEO_ID = re.compile(r"^https://i\d?\.ytimg\.com/vi/([A-Za-z0-9_-]{11})/")

# Qt refuses outright to decode a picture whose pixels would need more than its
# 256 MB allocation limit, and says so on the console once per attempt. Nothing
# here is meant to be that big, but a channel avatar asked for at its original
# size can be: one measured 8334 square, which is 265 MB of pixels for
# something drawn 44 across, so it was rejected, never cached, and downloaded
# again on every single visit to the view. Reading the header first and asking
# for a smaller decode fixes it for good, whatever the source. The jpeg and
# webp readers scale while they decode and never allocate the full frame.
# 2048 is above the widest thing Weave draws, which is a channel banner.
MAX_EDGE = 2048

# A Twitch stream's picture is a frame of the stream, made again every five
# minutes under the same address for as long as it runs, and the same address
# again the next time that channel goes live. MEASURED: Cache-Control
# max-age=300, and all eight streams sampled showed a new frame within four
# minutes. Kept like any other picture, a card showed the frame from whenever
# its address was first fetched, for up to a week, which is how the opening
# screen most streams begin on stayed up for the whole broadcast.
#
# So a frame is handed to the window with the five minutes it belongs to
# behind a mark, which is cut off here before anything is asked. The next five
# minutes are a new address to the window, which asks again, and the cache
# keeps one copy per stream, fetched once in each five minutes.
#
# A YouTube stream is not marked. Its live pictures were sampled every minute
# for a quarter of an hour on three streams and never changed, so asking again
# would only fetch the same picture.
LIVE_PICTURE_S = 300
LIVE_MARK = "#live="

# What the settings page offers as a ceiling, in megabytes. The default is in
# the config, since it is a number a person may want to read there; these are
# the sizes it can be moved to from the window. The low end is about what a
# full subscription list needs, and the high end is for a machine with room to
# spare that would rather never fetch a picture twice.
CEILING_STEPS_MB: tuple[int, ...] = (200, 300, 500, 1024, 2048, 5120, 10240)


def ceiling_label(megabytes: int) -> str:
    """A size as it is offered and reported. Whole thousands of megabytes read
    as gigabytes, because 10240 MB is not how anybody says ten gigabytes."""
    if megabytes >= 1024 and megabytes % 1024 == 0:
        return f"{megabytes // 1024} GB"
    return f"{megabytes} MB"


# YouTube has no wide picture of a song it only knows as a record, so it makes
# one: the square cover in the middle and a plain colour painted either side of
# it. Drawn in a wide tile that is a small cover between two bars, and a film
# keeps its black strips above and below. A tile that wants neither says so
# with this behind the address.
COVER_MARK = "#cover"
# How far a painted bar strays from its own colour, and how far the cover has
# to be from it where the two meet. MEASURED on 118 pictures of a real music
# page: 23 had bars, none straying by more than a few steps, and the plainest
# side of any other picture strayed five times as far. A drawing on a plain
# ground has sides as even, but nothing begins where a cover would.
BAR_STRAYS = 14
COVER_BEGINS = 24
# A film's own black strips above and below, as a share of the picture. The
# widest films leave an eighth at either end; a scene that is dark further in
# than this is a dark scene.
STRIP_AT_MOST = 0.2
STRIP_AT_LEAST = 0.02
STRIP_BLACK = 20


def _apart(one: int, other: int) -> int:
    """How far two pixels are from each other, on whichever of red, green and
    blue differs most."""
    return max(abs((one >> 16 & 255) - (other >> 16 & 255)),
               abs((one >> 8 & 255) - (other >> 8 & 255)), abs((one & 255) - (other & 255)))


def _cover_in(image: QImage) -> QRect | None:
    """What there is to see in a picture with painted edges: the square cover
    between two bars, or a film between two black strips. None for any other
    picture."""
    wide, high = image.width(), image.height()
    if wide < high * 1.3:
        return None
    # The four by three size carries the same frame between two black bands.
    tall = min(high, round(wide * 9 / 16))
    top = (high - tall) // 2
    return _between_bars(image, top, tall) or _between_strips(image, top, tall)


def _between_strips(image: QImage, top: int, tall: int) -> QRect | None:
    wide = image.width()
    across = [round(wide * (step + 0.5) / 24) for step in range(24)]

    def strip(row: int, down: int) -> int:
        """How many rows from here on have nothing in them."""
        for seen in range(round(tall * STRIP_AT_MOST) + 1):
            if any(_apart(image.pixel(x, row + down * seen), 0) > STRIP_BLACK
                   for x in across):
                return seen
        return tall

    above, below = strip(top, 1), strip(top + tall - 1, -1)
    if (min(above, below) < tall * STRIP_AT_LEAST or max(above, below) > tall * STRIP_AT_MOST
            or abs(above - below) > max(2, tall * STRIP_AT_LEAST)):
        return None
    # A row more, since the edge of a strip is blurred into the film.
    cut = max(above, below) + 1
    return QRect(0, top + cut, wide, tall - 2 * cut)


def _between_bars(image: QImage, top: int, tall: int) -> QRect | None:
    wide = image.width()
    side = (wide - tall) // 2
    rows = [top + round(tall * (step + 0.5) / 16) for step in range(1, 15)]
    bar = image.pixel(side // 2, rows[0])
    for share in (0.1, 0.35, 0.6, 0.85):
        for x in (round(side * share), wide - 1 - round(side * share)):
            if any(_apart(image.pixel(x, y), bar) > BAR_STRAYS for y in rows):
                return None
    inside = max(2, round(tall * 0.03))
    for x in (side + inside, wide - 1 - side - inside):
        begins = sum(_apart(image.pixel(x, y), bar) > COVER_BEGINS for y in rows)
        if begins * 2 >= len(rows):
            return QRect(side, top, tall, tall)
    return None


def _read(reader: QImageReader, wanted: QSize | None = None, cover: bool = False) -> QImage:
    """Decode, shrinking anything bigger than Weave has any use for.

    `wanted` is the box the picture is drawn in, when it was said. A cover is
    1280 across and a tile a tenth of that, and decoded whole it costs 3.7 MB
    twice over, once here and once on the graphics card, for a picture the
    size of a stamp. So it comes out just big enough to cover the box, in its
    own shape, and never bigger than it is.

    `cover` asks for a picture without its painted edges. Those are only seen
    once it is decoded, so a wide one is decoded big enough for its middle to
    cover the box, and made smaller again where that was more than it needed.
    """
    size = reader.size()
    boxed = wanted is not None and wanted.width() > 0 and wanted.height() > 0
    share = 1.0
    if size.isValid() and not size.isEmpty():
        share = min(1.0, MAX_EDGE / max(size.width(), size.height()))
        if boxed:
            across, down = size.width(), size.height()
            if cover and across >= down * 1.3:
                across = down = min(down, across * 9 / 16)
            share = min(share, max(wanted.width() / across, wanted.height() / down))
        if share < 1.0:
            reader.setScaledSize(QSize(max(1, round(size.width() * share)),
                                       max(1, round(size.height() * share))))
    image = reader.read()
    if not cover or image.isNull():
        return image
    found = _cover_in(image)
    if found is not None:
        image = image.copy(found)
    if boxed and image.width() > wanted.width() and image.height() > wanted.height():
        image = image.scaled(wanted, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                             Qt.TransformationMode.SmoothTransformation)
    return image


# Pictures are fetched on a pool of threads, and a bad minute on the network
# fails many at once. The log is read, added to and written back whole, so two
# of them doing that together lost one of the two lines.
_record_lock = threading.Lock()


def _record(directory: Path, url: str, reason: str) -> None:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / FAILURE_LOG
        with _record_lock:
            lines = path.read_text().splitlines() if path.exists() else []
            lines.append(f"{int(time.time())}\t{reason}\t{url}")
            path.write_text("\n".join(lines[-MAX_LOGGED:]) + "\n")
    except OSError:
        pass


def failures(directory: Path) -> list[tuple[int, str, str]]:
    path = directory / FAILURE_LOG
    try:
        rows = []
        for line in path.read_text().splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[0].isdigit():
                rows.append((int(parts[0]), parts[1], parts[2]))
        return rows
    except OSError:
        return []


def normalise(url: str | None) -> str:
    """The address a picture is worth keeping under.

    Two rewrites, both of them about a picture that would otherwise be asked
    for and refused. The sentinel for a private or deleted entry becomes no
    picture at all, and a signed address loses its signature and its crop while
    keeping the size it named. Done here rather than at every source, so one
    place knows the rules and the addresses already in the database are fixed
    on the way out without a migration.
    """
    url = (url or "").strip()
    if not url:
        return ""
    if url.split("?")[0] == NO_THUMBNAIL:
        return ""
    return _SIGNED_CROP.sub(r"\1.jpg", url)


# The sizes YouTube makes for every video, and the ones it makes only when the
# upload was big enough. Measured: default, mqdefault and hqdefault always
# answer; hq720, sddefault and maxresdefault are made from the source and can
# be missing, and a 404 on one of those says nothing whatever about the video.
_ALWAYS_MADE = ("default", "mqdefault", "hqdefault")
_SIZE_IN_NAME = re.compile(r"/vi/[A-Za-z0-9_-]{11}/([a-z0-9]+)\.jpg")

# The letterboxed size, and the same frame without the bands.
_LETTERBOXED = re.compile(r"(/vi/[A-Za-z0-9_-]{11}/)hqdefault\.jpg$")
# And the way back, for a video too small to have the bigger one.
_LETTERBOXED_BACK = re.compile(r"(/vi/[A-Za-z0-9_-]{11}/)[a-z0-9]+\.jpg$")


def always_made(url: str | None) -> bool:
    """Whether this address names a size YouTube makes for every video.

    What it is for: a 404 is how a video that has been taken down is found,
    since the picture is asked for anyway. That only holds for an address that
    would exist if the video did. A missing hq720 is a small upload, not a
    dead one, and believing otherwise would mark living videos gone.
    """
    found = _SIZE_IN_NAME.search((url or "").strip())
    return found is None or found.group(1) in _ALWAYS_MADE


def unletterboxed(url: str | None) -> str:
    """The same frame without the bands hqdefault bakes into it.

    `hqdefault.jpg` is 480x360 and a widescreen upload is fitted inside that
    with a black band above and below, measured at 44 rows each. A card is
    drawn 16 by 9 and crops exactly those off, which is why the bare address is
    the right one there. A music tile is SQUARE: it crops the sides instead and
    keeps both bands, and the picture reads as a 4 by 3 postcard beside the
    square covers YouTube Music hands over for a song it knows.

    `hq720.jpg` is the same frame at 1280x720 with no bands at all, and it is
    what YouTube Music itself gives for a video it knows, so this is the music
    half agreeing with the rest rather than a taste of its own. A video too
    small to have one falls back while it is fetched.
    """
    url = normalise(url)
    return _LETTERBOXED.sub(r"\1hq720.jpg", url) if url else ""


def square_source(url: str | None) -> str:
    """A picture for a square box, wrapped for the cache."""
    return qml_source(unletterboxed(plain_source(url)))


def video_id(url: str | None) -> str:
    """The video a thumbnail belongs to, or an empty string when the picture is
    not a thumbnail at all. An avatar and a banner have no video behind them."""
    match = _VIDEO_ID.match((url or "").strip())
    return match.group(1) if match else ""


def qml_source(url: str | None) -> str:
    """Wrap a picture URL so QML fetches it through the cache.

    Built here rather than in QML so there is one place that knows about the
    provider, and so a missing picture stays an empty string.
    """
    url = normalise(url)
    if not url.startswith("http"):
        return ""
    return f"image://{PROVIDER_ID}/{url}"


def live_source(url: str | None, now: float | None = None) -> str:
    """A stream's frame wrapped for the cache, marked with the five minutes
    it belongs to, so the window asks again once they are up."""
    wrapped = qml_source(url)
    if not wrapped:
        return ""
    when = time.time() if now is None else now
    return f"{wrapped}{LIVE_MARK}{int(when // LIVE_PICTURE_S)}"


def _unmarked(image_id: str) -> tuple[str, int | None]:
    """The address to fetch, and the five minutes a frame was asked for, or
    None for any other picture."""
    url, mark, slot = image_id.partition(LIVE_MARK)
    if mark and slot.isdigit():
        return url, int(slot)
    return image_id, None


def plain_source(value: str | None) -> str:
    """The picture address without the wrapper, whether it had one or not.

    Anything read back out of the window has already been wrapped for the
    cache, and wrapping it a second time throws it away, since a wrapped
    address does not begin with http. So whatever is stored is stored plain.
    """
    value = (value or "").strip()
    prefix = f"image://{PROVIDER_ID}/"
    return value[len(prefix):] if value.startswith(prefix) else value


def path_for(directory: Path, url: str) -> Path:
    """Where a picture is kept. Hashed, because a URL is not a filename, and
    spread over a first byte of the digest so no directory holds thousands of
    entries."""
    digest = hashlib.sha1(url.encode()).hexdigest()
    return directory / digest[:2] / digest


class Reporter(QObject):
    """Carries word of a thumbnail that is gone for good out of the pool
    threads the pictures are fetched on.

    A 404 on a thumbnail means the video itself is gone, measured: the one dead
    video in a real database answered 404 on every picture host while yt dlp
    said Video unavailable, and five members only videos, the one thing that
    could be mistaken for it, all answered 200. So this is a free reading of
    something no other part of the app looks for, and it is worth passing on.

    A plain signal rather than a database write, because this runs on a pool
    thread and the window is what owns the writing.
    """

    missing = Signal(str)


# One for every picture, so they come over connections already open. A request
# on its own opens one of its own. MEASURED on 24 pictures, one after another:
# 4.8 ms of work and 39 ms of waiting each that way, 0.8 and 16 this way. The
# pool under it is made for several threads at once. Nothing a picture host
# sets is kept or sent back.
_session: requests.Session | None = None
_session_lock = threading.Lock()


def _get(url: str) -> requests.Response:
    global _session
    with _session_lock:
        if _session is None:
            made = requests.Session()
            made.headers["User-Agent"] = USER_AGENT
            made.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
            made.mount("https://", HTTPAdapter(pool_connections=MAX_PARALLEL,
                                               pool_maxsize=MAX_PARALLEL))
            _session = made
    return _session.get(url, timeout=REQUEST_TIMEOUT_S)


class _Response(QQuickImageResponse, QRunnable):
    """Serves one picture, from disk when it is there and from the network
    otherwise."""

    def __init__(self, url: str, directory: Path, ttl_seconds: int,
                 reporter: Reporter | None = None, wanted: QSize | None = None) -> None:
        QQuickImageResponse.__init__(self)
        QRunnable.__init__(self)
        self._cover = url.endswith(COVER_MARK)
        url, self._slot = _unmarked(url.removesuffix(COVER_MARK))
        self._url = url
        self._directory = directory
        self._path = path_for(directory, url)
        self._fail_path = self._path.with_suffix(FAIL_SUFFIX)
        self._reporter = reporter
        self._ttl = ttl_seconds
        # A copy, since the one handed over is only good while Qt is asking.
        self._wanted = QSize(wanted) if wanted is not None else None
        self._image = QImage()
        self._error = ""
        # The engine owns the response and deletes it once it has finished, so
        # the thread pool must not delete it as well.
        self.setAutoDelete(False)
        # Qt's picture reader calls cancel() on a response that is no longer
        # wanted while it holds its own lock. The first time that happens to an
        # object, PySide looks for a Python cancel() to call instead, and that
        # takes Python's lock. If the window is meanwhile in Python and asks for
        # another picture, it holds Python's lock and waits for Qt's, the reader
        # holds Qt's and waits for Python's, and the window freezes for good.
        # Calling Qt's own cancel(), which does nothing, once here, where no
        # lock of Qt's is held, gets the looking done early: PySide remembers
        # that there is no Python cancel() and never asks again. So this class
        # must not grow a cancel() of its own, which would need Python's lock
        # under Qt's on every call.
        QMetaObject.invokeMethod(self, "cancel", Qt.ConnectionType.DirectConnection)

    def run(self) -> None:
        try:
            if not self._load_from_disk() and not self._gave_up_recently():
                self._download()
            # A stream's frame from five minutes ago beats a hole while the
            # new one cannot be had.
            if self._image.isNull() and self._slot is not None:
                self._load_from_disk(any_age=True)
        except Exception as exc:
            self._remember(type(exc).__name__)
        # No error string on purpose. Qt logs one line per failed picture, and
        # a view full of them during a bad minute buries everything else.
        self.finished.emit()

    def _fresh(self) -> bool:
        try:
            kept_at = self._path.stat().st_mtime
        except OSError:
            return False
        # A frame is good for the five minutes it was asked for, and one kept
        # in any earlier five minutes is the frame being replaced.
        if self._slot is not None:
            return kept_at >= self._slot * LIVE_PICTURE_S
        return time.time() - kept_at < self._ttl

    def _marked(self) -> tuple[str, int]:
        """What was written down last time this picture was asked for, as the
        reason and how many times in a row it has now given that answer."""
        try:
            held = self._fail_path.read_text().strip().split("\t")
        except OSError:
            return "", 0
        strikes = int(held[1]) if len(held) > 1 and held[1].isdigit() else 1
        return held[0], strikes

    def _gave_up_recently(self) -> bool:
        """Whether this picture was already asked for and refused lately.

        A 404 that has struck often enough to be believed is left alone for a
        week. Everything else, a first 404 included, is tried again soon.
        """
        try:
            age = time.time() - self._fail_path.stat().st_mtime
        except OSError:
            return False
        reason, strikes = self._marked()
        settled = reason == "HTTP 404" and strikes >= MISSING_STRIKES
        return age < (MISSING_AGAIN_S if settled else FAILED_AGAIN_S)

    def _remember(self, reason: str) -> None:
        """Write the failure down twice over: once in the log a person reads,
        and once as the marker that stops it being asked for again.

        A run of the same answer is counted, since one 404 is not an answer.
        Any other answer starts the count over, because the two failures have
        nothing to say about each other.
        """
        _record(self._directory, self._url, reason)
        was, strikes = self._marked()
        strikes = strikes + 1 if was == reason else 1
        try:
            self._fail_path.parent.mkdir(parents=True, exist_ok=True)
            self._fail_path.write_text(f"{reason}\t{strikes}\n")
        except OSError:
            pass
        if (reason == "HTTP 404" and strikes >= MISSING_STRIKES
                and self._reporter is not None and always_made(self._url)):
            gone = video_id(self._url)
            if gone:
                self._reporter.missing.emit(gone)

    def _load_from_disk(self, any_age: bool = False) -> bool:
        if not any_age and not self._fresh():
            return False
        image = _read(QImageReader(str(self._path)), self._wanted, self._cover)
        if image.isNull():
            return False
        self._image = image
        return True

    def _download(self) -> bool:
        """One retry, because a picture that failed on a bad connection will
        usually load a moment later, and giving up leaves a hole until the view
        is visited again."""
        reason = ""
        for attempt in (0, 1):
            if attempt:
                time.sleep(RETRY_AFTER_S)
            try:
                response = _get(self._url)
            except requests.RequestException as exc:
                reason = type(exc).__name__
                continue
            if response.status_code != 200:
                reason = f"HTTP {response.status_code}"
                # A size YouTube did not make for this upload. The one it makes
                # for every video is asked for instead, so a small upload shows
                # its picture rather than a hole. Once, and only downwards.
                if response.status_code == 404 and not always_made(self._url):
                    self._url = _LETTERBOXED_BACK.sub(r"\1hqdefault.jpg", self._url)
                    continue
                # Only a server that is struggling is worth asking twice.
                if response.status_code not in (429, 500, 502, 503, 504):
                    break
                continue
            payload = response.content
            # Read through a buffer rather than with loadFromData, so an
            # oversized picture is decoded smaller instead of refused.
            buffer = QBuffer()
            # setData rather than the constructor: a QByteArray handed to
            # QBuffer is not owned by it, so a temporary one is freed while the
            # reader still points at it, and the process dies in bad_alloc on
            # a length read out of freed memory. setData copies.
            buffer.setData(payload)
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            image = _read(QImageReader(buffer), self._wanted, self._cover)
            if image.isNull():
                reason = "unreadable"
                break
            self._image = image
            # The original bytes are what is kept, so the cache stays a copy
            # of what the server sent and the shrinking happens on the way out.
            self._store(payload)
            return True

        self._remember(reason or "failed")
        return False

    def _store(self, payload: bytes) -> None:
        """Write through a temporary file in the same directory, so a picture
        interrupted halfway never becomes a corrupt cache entry."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._fail_path.unlink(missing_ok=True)
            handle, temporary = tempfile.mkstemp(dir=self._path.parent)
            with os.fdopen(handle, "wb") as sink:
                sink.write(payload)
            os.replace(temporary, self._path)
        except OSError:
            # A cache that cannot be written is not a reason to fail the
            # picture, it just means it is fetched again next time.
            pass

    def textureFactory(self) -> QQuickTextureFactory:
        return QQuickTextureFactory.textureFactoryForImage(self._image)

    def errorString(self) -> str:
        return self._error


class CachedImageProvider(QQuickAsyncImageProvider):
    def __init__(self, directory: Path, ttl_seconds: int) -> None:
        super().__init__()
        self._directory = directory
        self._ttl = ttl_seconds
        # An image provider is not itself a QObject, so what the window
        # connects to is this rather than the provider.
        self.reporter = Reporter()
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(MAX_PARALLEL)

    def requestImageResponse(self, image_id: str, requested_size):
        response = _Response(image_id, self._directory, self._ttl, self.reporter,
                             requested_size)
        self._pool.start(response)
        return response


def grouped(rows: list[tuple[int, str, str]]) -> list[tuple[int, str, str, int]]:
    """The failures as one line per picture, newest last.

    A picture that will not load is asked for again on every visit to the view
    it is on, so a handful of dead addresses reads as a hundred failures. The
    count is the thing worth seeing, not the repetition.
    """
    seen: dict[tuple[str, str], list[int]] = {}
    for when, reason, url in rows:
        seen.setdefault((reason, url), [0, when])[0] += 1
        seen[(reason, url)][1] = when
    out = [(when, reason, url, count)
           for (reason, url), (count, when) in seen.items()]
    out.sort(key=lambda row: row[0])
    return out


def forget(directory: Path) -> tuple[int, int]:
    """Empty the failure log and drop every marker, returning how many of each
    there were. What gives a picture another try before its window is up."""
    log = directory / FAILURE_LOG
    counted = len(failures(directory))
    try:
        log.unlink(missing_ok=True)
    except OSError:
        counted = 0
    dropped = 0
    if directory.exists():
        for path in directory.rglob(f"*{FAIL_SUFFIX}"):
            try:
                path.unlink()
                dropped += 1
            except OSError:
                continue
    return counted, dropped


def _held(directory: Path) -> Iterator[tuple[float, int, str]]:
    """Every picture kept, as when, how many bytes and where.

    The log is kept in the same directory and is not one, so neither the
    pruning nor the ceiling is allowed to take it. Read off the directory
    listing rather than file by file: a full cache is tens of thousands.
    """
    log = str(directory / FAILURE_LOG)
    waiting = [str(directory)]
    while waiting:
        try:
            with os.scandir(waiting.pop()) as found:
                for entry in found:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            waiting.append(entry.path)
                        elif entry.is_file() and entry.path != log:
                            stat = entry.stat()
                            yield stat.st_mtime, stat.st_size, entry.path
                    except OSError:
                        continue
        except OSError:
            continue


def _drop(files: Iterable[tuple[float, int, str]]) -> tuple[int, int]:
    """Delete these, and say how many went and the bytes freed."""
    removed = freed = 0
    for _when, size, path in files:
        try:
            os.unlink(path)
        except OSError:
            continue
        removed += 1
        freed += size
    return removed, freed


def size_bytes(directory: Path) -> int:
    return sum(size for _when, size, _path in _held(directory))


def prune(directory: Path, ttl_seconds: int) -> tuple[int, int]:
    """Delete pictures past the retention window. Returns the file count and
    the bytes freed."""
    cutoff = time.time() - max(0, ttl_seconds)
    return _drop([one for one in _held(directory) if one[0] < cutoff])


def enforce_ceiling(directory: Path, max_bytes: int) -> tuple[int, int]:
    """Drop the oldest pictures until the cache fits. Age alone cannot bound
    the size, since a week of heavy use could exceed any ceiling."""
    files = sorted(_held(directory))
    over = sum(size for _when, size, _path in files) - max_bytes
    going = []
    for one in files:
        if over <= 0:
            break
        going.append(one)
        over -= one[1]
    return _drop(going)


def install(engine, directory: Path, ttl_days: int) -> CachedImageProvider:
    """Register the provider. What has aged out or spilled over since the last
    run is cleared out later, once the window is up."""
    directory.mkdir(parents=True, exist_ok=True)
    provider = CachedImageProvider(directory, max(1, ttl_days) * SECONDS_PER_DAY)
    engine.addImageProvider(PROVIDER_ID, provider)
    return provider
