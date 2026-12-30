"""Faults in single QML files that can be shown without the whole window.

Each component is loaded on its own against stand-ins for what the window hands
it. Making a QtQuick item needs a QGuiApplication, and the rest of the suite
holds a QCoreApplication, so they are asked in a process of their own.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ASK = """
import json, sys
from pathlib import Path
from PySide6.QtCore import Property, QObject, QUrl, Signal, Slot
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtQml import QQmlComponent, QQmlEngine, QQmlExpression
app = QGuiApplication([])
QML = Path(sys.argv[1])

class StubApp(QObject):
    viewChanged = Signal()
    listsChanged = Signal()

    def __init__(self):
        super().__init__()
        self.channel = "yt:one"
        self.theme = None

    @Slot(str, "QVariantMap")
    def traceMark(self, event, fields):
        pass

    @Slot(str, str, str)
    def previewTheme(self, ground, accent, second):
        self.theme.put(dict(self.theme.map, background=ground, accent=accent))

    @Slot(int, result="QVariantList")
    def groupChannels(self, group):
        return [{"name": "one"}] * group

    channelInfo = Property("QVariantMap", lambda s: {"key": s.channel} if s.channel else {},
                           notify=viewChanged)
    channelPlaylists = Property(
        "QVariantList",
        lambda s: [{"key": str(n), "title": "list %d" % n, "thumbnail": "", "itemsText": "",
                    "kept": False} for n in range(12)],
        notify=listsChanged)
    channelPlaylistsBusy = Property(bool, lambda s: False, notify=listsChanged)

class StubTheme(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.map = {role: "#202020" for role in (
            "background", "surface", "surfaceRaised", "border", "text", "textMuted",
            "accent", "live", "error", "badgeText", "badgeBackground")}

    def put(self, made):
        self.map = made
        self.changed.emit()

    colors = Property("QVariantMap", lambda s: dict(s.map), notify=changed)
    gradient = Property("QVariantMap", lambda s: {}, notify=changed)

    @Slot(str, float, result="QColor")
    def wash(self, colour, alpha):
        return QColor(colour)

engine = QQmlEngine()
stub_app, stub_theme = StubApp(), StubTheme()
stub_app.theme = stub_theme
engine.rootContext().setContextProperty("App", stub_app)
engine.rootContext().setContextProperty("Theme", stub_theme)
kept = []

def load(name, text=None):
    component = QQmlComponent(engine)
    if text is None:
        component.loadUrl(QUrl.fromLocalFile(str(QML / name)))
    else:
        component.setData(text.encode(), QUrl.fromLocalFile(str(QML / name)))
    made = component.create()
    if made is None:
        raise SystemExit(component.errorString())
    kept.append((component, made))
    return made

def call(item, text):
    value, _ = QQmlExpression(engine.contextForObject(item), item, text).evaluate()
    app.processEvents()
    return value

answers = {}

# A list and a grid that are handed a new model while something is carried.
rows = load("Carrying.qml", '''import QtQuick
Item {
    width: 500; height: 400
    property var rows: [1, 2, 3]
    ListView { id: list; anchors.fill: parent; model: rows; delegate: Item { height: 30; width: 10 } }
    DragOrder { id: order; parent: list; list: list; rowCount: 3 }
    Flickable {
        id: page; anchors.fill: parent
        Flow { id: flow; width: 500; Repeater { id: built; model: rows; Item { width: 10; height: 10 } } }
    }
    TileOrder { id: tiles; parent: page; list: page; grid: flow; tiles: built; count: 3 }
    function take() { order.begin(1, "b", 50, 50); tiles.begin(1, "b", "", "", 20, 20, 20) }
    function held() { return [order.carrying, tiles.carrying] }
}''')
call(rows, "take()")
taken = [call(rows, "order.carrying"), call(rows, "tiles.carrying")]
call(rows, "rows = [3, 1, 2]")
answers["carry"] = [taken, [call(rows, "order.carrying"), call(rows, "tiles.carrying")]]

page = load("ChannelPlaylists.qml")
field = page.findChild(QObject, "playlistSearchField")
said = []
def typed():
    said.append([page.property("query"), field.property("text")])
def go(channel):
    stub_app.channel = channel
    stub_app.viewChanged.emit()
    app.processEvents()
field.setProperty("text", "list 1")
go("yt:one"); typed()
go(""); go("yt:one"); typed()
go("yt:two"); typed()
answers["playlists"] = said

maker = load("ThemeMaker.qml")
def hue():
    return round(maker.property("accentHue"), 2)
maker.setProperty("accentHue", 0.25)
maker.setProperty("accentSpread", 0.5)
call(maker, "settle.stop()")
before = hue()
call(maker, "settle.triggered()")
own = hue()
stub_theme.put(dict(stub_theme.map))
reread = hue()
stub_theme.put(dict(stub_theme.map, accent="#0000ff"))
answers["dots"] = [before, own, reread, hue()]

confirm = load("ConfirmDelete.qml")
words = []
for count in (1, 2):
    call(confirm, 'kind = "group"')
    call(confirm, "members = App.groupChannels(%d)" % count)
    words.append(call(confirm, "contentItem.children[0].children[2].text"))
answers["confirm"] = words

# The entry says what the ticks of its menu say, every time they are asked.
for name, boxes, entry in (("MusicView.qml", "songBoxMenu", "songFavoriteEntry"),
                           ("ChannelMusic.qml", "channelMusicBoxes", "channelMusicFavorite")):
    page = load(name)
    ticks, line = page.findChild(QObject, boxes), page.findChild(QObject, entry)
    read = []
    for held in ([], [0], [2], []):
        ticks.setProperty("holding", held)
        read.append(line.property("text").split()[0])
    answers[name] = read

view = load("CompanionView.qml")
widths = []
for width in (546, 1186, 2400):
    view.setProperty("width", width)
    widths.append(view.property("queueWidth"))
answers["queue"] = widths
print(json.dumps(answers))
"""


class TheParts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as home:
            env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software",
                       XDG_CACHE_HOME=home, XDG_DATA_HOME=home)
            done = subprocess.run(
                [sys.executable, "-c", ASK, str(ROOT / "weave" / "qml")],
                capture_output=True, text=True, timeout=60, cwd=ROOT, env=env)
        lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
        if not lines:
            raise AssertionError(f"no answer: {done.stdout}\n{done.stderr}")
        cls.said = json.loads(lines[-1])

    def test_a_new_model_puts_a_carried_row_and_tile_down(self):
        taken, after = self.said["carry"]
        self.assertEqual(taken, [True, True])
        self.assertEqual(after, [False, False])

    def test_words_typed_for_a_channel_do_not_follow_to_the_next(self):
        same, back, other = self.said["playlists"]
        self.assertEqual(same, ["list 1", "list 1"])
        self.assertEqual(back, ["list 1", "list 1"], "into a playlist and back")
        self.assertEqual(other, ["", ""])

    def test_the_dots_follow_a_theme_picked_elsewhere_and_not_their_own_draft(self):
        before, own, reread, picked = self.said["dots"]
        self.assertEqual(own, before)
        self.assertEqual(reread, before, "the files read again while a draft is worn")
        self.assertEqual(picked, 0.67)

    def test_the_favorites_entry_follows_the_ticks(self):
        wanted = ["Add", "Remove", "Add", "Add"]
        self.assertEqual(self.said["MusicView.qml"], wanted)
        self.assertEqual(self.said["ChannelMusic.qml"], wanted)

    def test_one_channel_is_and_two_are(self):
        one, two = self.said["confirm"]
        self.assertIn("1 channel is in it", one)
        self.assertIn("2 channels are in it", two)

    def test_the_queue_takes_no_more_than_half(self):
        self.assertEqual(self.said["queue"], [273, 420, 500])


if __name__ == "__main__":
    unittest.main()
