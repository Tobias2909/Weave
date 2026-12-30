import QtQuick
import QtQuick.Controls

// What was written under a video, on the page that plays it. All of it, in
// room of its own from under the words to the foot of the page, scrolling
// there when there is more than fits. The picture, the title and the facts
// stand still while it scrolls, because none of them is inside it.
//
// In the same lighter box the panel beside the feed draws its description in,
// so the two read as one thing. As tall as the words and no taller, down to
// the foot of the page at most.
Rectangle {
    id: descriptionBox

    // What its parts are found by, "nowPlaying" or "watching".
    property string stem: ""
    property string writing: ""
    // Whether the words above it are up, which it goes with.
    property bool wanted: true
    // The height there is for it at most.
    property real room: 0

    readonly property real pad: 8
    readonly property real gap: 8
    // What the picture leaves for it however long it is: the gap above, the
    // box's own edges and two lines, which is what it always had at rest.
    readonly property real reserve: writing !== "" && wanted
        ? gap + 2 * pad + 2 * descriptionLines.lineSpacing : 0

    // A time in the text was pressed.
    signal seekRequested(int seconds)

    // Another one is read from the top rather than from wherever the last one
    // was left.
    function toTop() { descriptionArea.contentY = 0 }

    objectName: stem + "DescriptionBox"
    visible: writing !== "" && wanted
    height: Math.min(Math.max(0, room), description.height + 2 * pad)
    radius: 8
    color: Theme.wash(Theme.colors.text, 0.06)

    FontMetrics {
        id: descriptionLines
        font.pixelSize: description.font.pixelSize
    }

    // Three lines a notch. The page's own step is sized for a grid of cards
    // and sent a room this small past most of what it holds.
    SmoothScroll {
        flickable: descriptionArea
        step: Math.round(3 * descriptionLines.lineSpacing)
    }

    Flickable {
        id: descriptionArea
        objectName: descriptionBox.stem + "DescriptionArea"
        x: descriptionBox.pad
        y: descriptionBox.pad
        width: descriptionBox.width - 2 * descriptionBox.pad
        height: Math.max(0, descriptionBox.height - 2 * descriptionBox.pad)
        contentWidth: width
        contentHeight: description.height
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Label {
            id: description
            objectName: descriptionBox.stem + "Description"
            // Short of the scroll bar, so the last word of a line is never
            // under it.
            width: descriptionArea.width - 10
            text: descriptionBox.writing
            color: Theme.colors.text
            font.pixelSize: 12
            wrapMode: Text.Wrap
            // Already markup when it arrives, addresses and all, and always
            // markup even when there is nothing in it to press. Told once
            // rather than switched between two formats, which would lay the
            // page out again on every song.
            textFormat: Text.StyledText
            linkColor: Theme.colors.accent

            // An address opens in the browser and a time in the text goes to
            // that point, the way both do under a video on YouTube.
            MouseArea {
                anchors.fill: parent
                hoverEnabled: true
                acceptedButtons: Qt.LeftButton
                property string link: ""
                onPositionChanged: function (mouse) {
                    link = description.linkAt(mouse.x, mouse.y)
                }
                onExited: link = ""
                cursorShape: link !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor
                onClicked: function (mouse) {
                    var here = description.linkAt(mouse.x, mouse.y)
                    if (here.indexOf("weave-seek:") === 0)
                        descriptionBox.seekRequested(parseInt(here.slice(11)))
                    else if (here !== "")
                        App.openLink(here)
                }
            }
        }
    }
}
