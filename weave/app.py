"""Application wiring.

Startup order matters. The window is shown against the cached database first
and the refresh starts behind it, so launching never waits on the network.

run() takes an optional on_ready hook, called once with the engine, the bridge
and the window. It exists so an offscreen script can drive the real interface,
which is the only way to check things a clean startup never touches, such as
whether a menu closes when an entry is chosen.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle

from . import awake, config, desktop, imagecache, mpris, notify, paths, trace
from .audio import AudioPlayer, WindowWatch
from .chat import ChatRoom
from .video import ScreenWatch, VideoPlayer
from .db import Database
from .engine_libmpv import OPTIONS as PLAYER_OPTIONS
from .player.mpv import Player
from .reminders import Reminders
from .sources import ytmusic
from .sources.progress import default_dir as default_watch_later
from .ui import navigation, videoitem
from .ui.bridge import Bridge
from .ui.feed_model import FeedModel
from .ui.theme import Theme

QML_DIR = Path(__file__).parent / "qml"


def _app_icon() -> QIcon:
    """The window icon, built from the shipped pictures.

    Each size is added by hand rather than handing Qt the drawing, so the icon
    needs no SVG plugin and the small sizes are the ones that were rendered
    rather than ones Qt shrank.
    """
    icon = QIcon()
    for size in desktop.PNG_SIZES:
        picture = desktop.SHARE_DIR / f"weave-{size}.png"
        if picture.exists():
            icon.addFile(str(picture))
    return icon


def _effects_available() -> bool:
    """Whether a shader effect will actually draw.

    The software scene graph cannot run one, and reports nothing rather than
    failing, so a masked picture would simply be missing. The backend name is
    empty until the scene graph starts, which is after QML has to be loaded, so
    the environment is read first and the answer is corrected once the window
    exists.
    """
    forced = (os.environ.get("QT_QUICK_BACKEND")
              or os.environ.get("QMLSCENE_DEVICE") or "").lower()
    if forced in ("software", "softwarecontext"):
        return False
    return QQuickWindow.sceneGraphBackend() != "software"


def _restore_geometry(window, db: Database) -> None:
    for name, setter in (("win_w", "setWidth"), ("win_h", "setHeight"),
                         ("win_x", "setX"), ("win_y", "setY")):
        raw = db.get_state(name)
        if raw and raw.lstrip("-").isdigit():
            getattr(window, setter)(int(raw))


def _save_geometry(window, db: Database) -> None:
    for name, prop in (("win_w", "width"), ("win_h", "height"),
                       ("win_x", "x"), ("win_y", "y")):
        db.set_state(name, str(int(getattr(window, prop)())))


def run(argv: list[str], on_ready: Callable | None = None) -> int:
    paths.ensure_dirs()
    if paths.forget_old_songs():
        trace.mark("old_songs_forgotten")
    cfg = config.load()
    db = Database(paths.DB_FILE)

    # Pinned on purpose. A system wide desktop style would need QtWidgets and
    # would fight the theme role map.
    QQuickStyle.setStyle("Basic")
    app = QGuiApplication(argv)
    app.setApplicationName("Weave")
    app.setOrganizationName("Weave")
    # Wayland has no window class to match on. The compositor identifies a
    # window by the desktop entry it names, and that is what a task bar reads
    # the icon and the title from, so this line is the icon on Wayland. The
    # window icon below is what X11 and the window list use instead.
    app.setDesktopFileName(desktop.ICON_NAME)
    app.setWindowIcon(_app_icon())

    configured = cfg.watch_later_dir
    watch_later = (default_watch_later() if configured == "auto"
                   else paths.expand(configured))

    # Parented to the application so Qt owns their lifetime. Without an owner
    # the interpreter can free a context property while the QML engine still
    # holds a pointer to it, which crashes during teardown rather than during
    # the run, so it is easy to miss.
    # A Google account can carry more than one YouTube identity, and requests
    # have to say which. Auto follows the browser.
    ytmusic.configure(cfg.music_identity)

    theme = Theme(db, parent=app)
    model = FeedModel(db, watch_later_dir=watch_later, parent=app)
    player = Player(cfg, parent=app)
    bridge = Bridge(db, cfg, model, player, parent=app)
    audio = AudioPlayer(cfg, db, parent=app)
    # The videos played in the window rather than in mpv. A second player of
    # its own, with its own picture, beside the music's.
    video = VideoPlayer(cfg, db, parent=app)
    # The chat beside a broadcast played there.
    chat = ChatRoom(cfg, db, parent=app)
    bridge.attach_theme(theme)
    bridge.attach_audio(audio)
    bridge.attach_video(video)
    bridge.attach_chat(chat)
    reminders = Reminders(db, cfg, bridge._launch, notify.Notifier(app), notify.Chime(app),
                          parent=app)
    bridge.attach_reminders(reminders)
    # Which player the video surface draws. One music player exists, and
    # the surface is built by QML rather than here, so it is told once
    # rather than handed down through the window.
    videoitem.attach(audio.engine)
    videoitem.attach(video.engine, videoitem.VIDEO)
    engine = QQmlApplicationEngine()
    # Installed before anything loads, so the very first images already go
    # through it.
    pictures = imagecache.install(engine, paths.IMAGE_CACHE, cfg.image_days)
    # A thumbnail that answers 404 is a video that is gone, and the picture is
    # the only part of the app that ever finds that out. The reporter emits
    # from a pool thread, so this crosses to the window queued.
    pictures.reporter.missing.connect(bridge.pictureMissing)
    context = engine.rootContext()
    context.setContextProperty("App", bridge)
    context.setContextProperty("Theme", theme)
    context.setContextProperty("feedModel", model)
    context.setContextProperty("Audio", audio)
    context.setContextProperty("Video", video)
    context.setContextProperty("Chat", chat)
    context.setContextProperty("Reminders", reminders)
    # Rounding a picture needs a shader, and the software scene graph cannot
    # run one. Told to QML so it can fall back to square pictures rather than
    # drawing nothing at all.
    context.setContextProperty("EffectsAvailable", _effects_available())
    # The surface the picture is drawn on, reachable from QML as a type
    # rather than as a context property, because the page makes one.
    videoitem.register()
    engine.addImportPath(str(QML_DIR))
    engine.load(QUrl.fromLocalFile(str(QML_DIR / "Main.qml")))
    if not engine.rootObjects():
        print("failed to load the interface", file=sys.stderr)
        return 1

    window = engine.rootObjects()[0]
    # Evidence for the page catching, on request only. Armed here because the
    # watchdog on the window's thread needs the application and the screen's
    # rate is the number every other one is read against.
    if trace.start(app) is not None:
        screen = window.screen()
        trace.mark("screen", hz=f"{screen.refreshRate():.2f}" if screen else "?",
                   mpv_options=",".join(f"{k}={v}" for k, v in PLAYER_OPTIONS.items()))
        print(f"tracing to {trace.LOG}", file=sys.stderr)
    # The backend is known for certain now, so correct the guess. Re-setting a
    # context property re-evaluates the bindings that read it.
    context.setContextProperty("EffectsAvailable", _effects_available())
    _restore_geometry(window, db)
    # The mouse back and forward buttons are not delivered to any one item, so
    # they are read at the window before anything in it sees them.
    navigation.install(window, bridge, parent=app)
    # How big a picture Auto fetches follows the screen the window is on.
    ScreenWatch(window, video, parent=app)
    # And the music is told when the window is not being drawn, minimized or
    # on a screen gone dark, so no picture is changed while nothing collects
    # its frames.
    WindowWatch(window, audio, parent=app)
    # The media keys reach a player over MPRIS. Installed once the window
    # exists, so the panel can raise it. A machine with no session bus gets
    # no adapter and everything else still runs.
    mpris.install(audio, parent=app, on_raise=window.requestActivate,
                  video_player=video, on_video_stop=bridge.stopWatching)
    # The screen stays on while a video plays in the window, the same way.
    awake.install(video, parent=app)

    player.start()
    reminders.start()

    live_timer = QTimer()
    live_timer.setInterval(cfg.live_interval_s * 1000)
    live_timer.timeout.connect(bridge.refreshLive)
    live_timer.start()

    # A short tick taking whatever is due, rather than a long one taking
    # everything at once. Same volume, spread out, and a channel that just
    # became due waits a minute instead of a quarter of an hour.
    feed_timer = QTimer()
    feed_timer.setInterval(cfg.tick_interval_s * 1000)
    feed_timer.timeout.connect(bridge.poll)
    feed_timer.start()

    # Refresh once the window has actually painted.
    QTimer.singleShot(400, bridge.poll)
    # The bar says it is working from the first frame, rather than from
    # the moment the request goes out a breath later.
    bridge.expectLiveCheck()
    QTimer.singleShot(600, bridge.refreshLive)
    # Last of the three, and the least important. One request a day, and the
    # answer from the last time is already on screen before it is made.
    QTimer.singleShot(1500, bridge.checkForUpdate)
    # After the window has drawn once, so the pages open over a window that
    # already looks like something rather than over an empty one.
    QTimer.singleShot(900, bridge.showWizardIfNeeded)
    # Old pictures go once everything above has been drawn. It walks the whole
    # cache, which held the window back by a tenth of a second and more.
    QTimer.singleShot(5000, bridge.tidyPictures)

    def shutdown() -> None:
        feed_timer.stop()
        live_timer.stop()
        _save_geometry(window, db)
        # Order matters. The picture first, because mpv closing while a
        # render context still points at it takes the process with it, and it
        # does so at the exit rather than at the fault. Then the background
        # threads, the watcher and the engine, so nothing is destroyed while it
        # is still running.
        videoitem.shutdown()
        bridge.shutdown()
        player.stop()

    app.aboutToQuit.connect(shutdown)
    if on_ready is not None:
        on_ready(engine, bridge, window)
    exit_code = app.exec()

    # Tear the engine down while the objects it referenced are still alive.
    # Letting both go out of scope together leaves the order to the
    # interpreter, and the wrong order segfaults after a clean exit.
    engine.clearComponentCache()
    del engine
    return exit_code
