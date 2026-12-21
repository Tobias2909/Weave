import QtQuick
import QtQuick.Controls

// A song or a list as a picture with its name across the bottom, for anything
// picked rather than read. The same face as a video's tile, in whatever shape
// the page gives it.
Item {
    id: tile
    property string title: ""
    property string subtitle: ""
    property string picture: ""
    property bool removable: false

    signal chosen()
    signal removeRequested()
    // Pressing the name under a song goes to whoever made it. Only offered
    // where the caller has somewhere to go, since most lists carry a name with
    // no address behind it.
    property bool subtitleLeads: false
    signal subtitleChosen()
    // Right pressing a song offers to keep it. What that means is the caller's
    // business, since a tile does not know a favourite from a playlist.
    signal askedFor(int x, int y)
    // Whether the tile can be picked up and carried to another place, where
    // the order is somebody's own. Positions are in the window, and a carry
    // begins a little way from the press, so where the press was comes too.
    property bool carriable: false
    signal carryBegan(real sceneX, real sceneY, real pressSceneY)
    signal carried(real sceneX, real sceneY)
    signal carryEnded()

    // A default, so the tile stands on its own. Whatever lays a row of them out
    // says how big they are.
    width: 132
    height: 132

    HoverHandler { id: tileHover }

    TileFace {
        anchors.fill: parent
        title: tile.title
        line: tile.subtitle
        // A wide tile takes a picture without its painted edges, so a cover
        // between two bars or a film between two strips fills it like any other.
        picture: tile.width > tile.height * 1.2 && tile.picture.startsWith("image://")
                 ? tile.picture + "#cover" : tile.picture
        hovered: tileHover.hovered
        lineLeads: tile.subtitleLeads
        onLineChosen: tile.subtitleChosen()
    }

    Rectangle {
        visible: tile.removable && tileHover.hovered
        anchors.top: parent.top
        anchors.right: parent.right
        anchors.margins: 5
        width: 20
        height: 20
        radius: 10
        color: Theme.colors.badgeBackground
        Label {
            textFormat: Text.PlainText
            anchors.centerIn: parent
            text: "✕"
            color: "#ffffff"
            font.pixelSize: 10
        }
        MouseArea {
            anchors.fill: parent
            onClicked: tile.removeRequested()
        }
    }

    // The press, the carry and the menu in one place. A pointer handler on
    // the tile for the carry heard the press before this did, since this sits
    // under the tile, and no press ever became a click again.
    MouseArea {
        id: press
        anchors.fill: parent
        z: -1
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        // Once carrying, the page underneath may not take the pointer away.
        preventStealing: press.carrying
        cursorShape: press.carrying ? Qt.ClosedHandCursor : Qt.ArrowCursor
        property point pressedAt: Qt.point(0, 0)
        property bool carrying: false
        // Let go after a carry is not a press on the tile it ended over.
        property bool carriedOff: false

        onPressed: function (mouse) {
            press.pressedAt = Qt.point(mouse.x, mouse.y)
            press.carriedOff = false
        }
        onPositionChanged: function (mouse) {
            if (!tile.carriable || !(mouse.buttons & Qt.LeftButton))
                return
            var scene = press.mapToItem(null, mouse.x, mouse.y)
            if (press.carrying) {
                tile.carried(scene.x, scene.y)
                return
            }
            var moved = Math.max(Math.abs(mouse.x - press.pressedAt.x),
                                 Math.abs(mouse.y - press.pressedAt.y))
            if (moved < Application.styleHints.startDragDistance)
                return
            press.carrying = true
            var from = press.mapToItem(null, press.pressedAt.x, press.pressedAt.y)
            tile.carryBegan(scene.x, scene.y, from.y)
        }
        onReleased: press.letGo()
        onCanceled: press.letGo()
        function letGo() {
            if (!press.carrying)
                return
            press.carrying = false
            press.carriedOff = true
            tile.carryEnded()
        }
        onClicked: function (mouse) {
            if (press.carriedOff) {
                press.carriedOff = false
                return
            }
            if (mouse.button === Qt.RightButton)
                tile.askedFor(mouse.x, mouse.y)
            else
                tile.chosen()
        }
    }
}
