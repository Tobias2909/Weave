import QtQuick
import QtQuick.Controls

// The three words over the cards of a group: all of them, its videos or its
// streams. Out of the way while reading down, and back on turning round.
Item {
    id: groupBarClip
    objectName: "groupBarClip"
    visible: App.viewKind === "group"
    clip: true
    z: 3
    height: barHeight + gap

    // The cards it lies over, and the window's own ground.
    required property Flickable cards
    required property Item ground

    // One of the three was asked for.
    signal chosen(string key)

    readonly property int barHeight: 42
    readonly property int gap: 8
    // How far the grid has been scrolled past its own top. Zero at rest,
    // whatever the content margin is.
    readonly property real past: Math.max(0, groupBarClip.cards.contentY + groupBarClip.cards.topMargin)
    // Pushed out of the way. Set from movement rather than bound to it, so
    // it survives the scroll stopping halfway.
    property bool away: false
    property real lastY: 0

    onVisibleChanged: { away = false; lastY = groupBarClip.cards.contentY }

    // Arriving on another group is a fresh page, so the buttons are back
    // whatever the last one was scrolled to.
    Connections {
        target: App
        function onViewChanged() {
            groupBarClip.away = false
            groupBarClip.lastY = groupBarClip.cards.contentY
        }
    }

    Connections {
        target: groupBarClip.cards
        function onContentYChanged() {
            if (!groupBarClip.visible)
                return
            var moved = groupBarClip.cards.contentY - groupBarClip.lastY
            groupBarClip.lastY = groupBarClip.cards.contentY
            // A few pixels of slack, or the settling of a glide counts as
            // a direction of its own.
            if (moved > 3 && groupBarClip.past > groupBarClip.barHeight)
                groupBarClip.away = true
            else if (moved < -3)
                groupBarClip.away = false
            if (groupBarClip.past <= 0)
                groupBarClip.away = false
        }
    }

    Item {
        id: groupBar
        objectName: "groupBar"
        anchors.left: parent.left
        anchors.right: parent.right
        height: parent.barHeight + parent.gap
        // Its own y rather than an anchor, since an anchor cannot be
        // animated and the point of it is that it slides.
        y: groupBarClip.away ? -height : 0
        // The ground below is the whole window and is held still against
        // it, so without this it stayed behind when the buttons left and
        // went on painting a strip of empty window over the top of the
        // grid, hiding whatever card was passing under. Clipped to the
        // strip, it goes exactly where the strip goes and stays lined up
        // with the window while it is there.
        clip: true
        // Out of the way means out of reach as well, so a press cannot
        // land on a button that is not on the screen.
        enabled: !groupBarClip.away
        Behavior on y { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }

        // The window's own ground, held still against the window while
        // the buttons over it slide, so the strip they sit in is painted
        // exactly what the window is painted at that height and a card
        // passing under them is hidden without a seam.
        //
        // A flat Theme.colors.background here was wrong and looked it.
        // That role is the base colour UNDER the gradient wash, and on a
        // washed theme, which is twelve of the fourteen shipped, the
        // window at this height is a colour the wash decides and not that
        // one. It only showed once the grid had been scrolled and the
        // ground came in, which is how it was found.
        //
        // Sized and placed off the window's own ground rather than off the
        // window, because inside an ApplicationWindow a child's parent is
        // the content item and the toolbar is the window's header, so the
        // two differ by the height of that bar.
        ThemeBackground {
            objectName: "groupBarGround"
            x: -(groupBarClip.x + groupBar.x)
            y: -(groupBarClip.y + groupBar.y)
            width: groupBarClip.ground.width
            height: groupBarClip.ground.height
        }

        // A line under the buttons once there is a card behind them, so
        // the row reads as something over the grid rather than a gap in
        // it. Nothing to divide while the strip above the first card is
        // empty, which is what it is at rest.
        Rectangle {
            objectName: "groupBarEdge"
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 1
            color: Theme.colors.border
            opacity: groupBarClip.past > 0 ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
        }

        Row {
            objectName: "groupHeader"
            anchors.left: parent.left
            anchors.leftMargin: 6
            anchors.top: parent.top
            anchors.topMargin: (groupBarClip.barHeight - height) / 2
            spacing: 2

            Tab {
                objectName: "groupAll"
                text: "All"
                selected: App.groupShows === "all"
                onClicked: groupBarClip.chosen("all")
            }
            Tab {
                objectName: "groupVideos"
                text: "Videos"
                selected: App.groupShows === "videos"
                onClicked: groupBarClip.chosen("videos")
            }
            Tab {
                objectName: "groupStreams"
                text: "Streams"
                selected: App.groupShows === "streams"
                onClicked: groupBarClip.chosen("streams")
            }
        }
    }
}
