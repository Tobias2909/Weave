import QtQuick
import QtQuick.Controls

// The comments on what is playing.
//
// A column rather than a list view, the way the panel beside the feed draws
// them. More comments arrive as a whole new answer, and a list view handed a
// new answer goes back to the top, away from the button that was just pressed
// at the bottom. A column only grows.
Flickable {
    id: commentArea

    property var comments: []
    // Being asked for: nothing, "comments", or something else beside them.
    property string busy: ""
    // Whether there are more. Gone once an answer brings fewer than were asked
    // for, which is all of them.
    property bool more: false
    property string moreName: ""
    // Which player a time in a comment goes to.
    property bool song: false
    property bool watching: false

    signal moreRequested()

    width: Math.min(parent.width, 860)
    height: parent.height
    clip: true
    contentWidth: width
    contentHeight: commentColumn.height
    boundsBehavior: Flickable.StopAtBounds
    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

    Column {
        id: commentColumn
        width: commentArea.width - 14
        spacing: 12

        Label {
            textFormat: Text.PlainText
            visible: commentArea.comments.length === 0 && commentArea.busy === ""
            text: "Nothing here"
            color: Theme.colors.textMuted
            font.pixelSize: 12
        }

        Repeater {
            model: commentArea.comments
            CommentThread {
                required property var modelData
                width: commentColumn.width
                comment: modelData
                song: commentArea.song
                watching: commentArea.watching
            }
        }

        // Ten more threads a press.
        FlatButton {
            objectName: commentArea.moreName
            visible: commentArea.more
            enabled: commentArea.busy === ""
            text: commentArea.busy === "comments" ? "Loading" : "Show more"
            onClicked: commentArea.moreRequested()
        }

        Item { width: 1; height: 4 }
    }
}
