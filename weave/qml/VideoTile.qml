import QtQuick
import QtQuick.Controls

// A video as a wide picture with its name across the bottom: smaller than a
// card, for a page that is mostly pictures to pick from rather than rows to
// read.
Item {
    id: tile

    // Which video this is, for the word about something just done to it.
    property string key: ""
    property string title: ""
    property string channel: ""
    property string picture: ""
    property string duration: ""
    // Already in mpv's playlist, which a press would add to again.
    property bool queued: false
    // Whether the channel's name goes somewhere when pressed. Only where its
    // channel is known, since a name with nowhere behind it is just words.
    property bool channelLeads: false

    signal chosen()
    signal askedFor()
    signal channelChosen()

    HoverHandler { id: tileHover; cursorShape: Qt.PointingHandCursor }

    // The press on the picture. First, so the channel's name above it takes
    // a press of its own.
    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: function (mouse) {
            if (mouse.button === Qt.RightButton)
                tile.askedFor()
            else
                tile.chosen()
        }
    }

    TileFace {
        anchors.fill: parent
        title: tile.title
        line: tile.channel
        picture: tile.picture
        hovered: tileHover.hovered
        lineLeads: tile.channelLeads
        onLineChosen: tile.channelChosen()
    }

    Rectangle {
        visible: tile.duration !== ""
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.margins: 6
        width: durationWords.implicitWidth + 10
        height: 18
        radius: 4
        color: "#c0000000"

        Label {
            id: durationWords
            textFormat: Text.PlainText
            anchors.centerIn: parent
            text: tile.duration
            color: "#ffffff"
            font.pixelSize: 11
        }
    }

    Rectangle {
        objectName: "videoTileQueued"
        visible: tile.queued
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.margins: 6
        width: queuedWords.implicitWidth + 12
        height: 18
        radius: 4
        color: Theme.colors.accent

        Label {
            id: queuedWords
            textFormat: Text.PlainText
            anchors.centerIn: parent
            text: "In queue"
            color: "#ffffff"
            font.pixelSize: 10
            font.weight: Font.DemiBold
        }
    }

    PictureNote {
        objectName: "tileNote"
        anchors.fill: parent
        radius: 8
        words: tile.key !== "" && App.cardNoteKey === tile.key ? App.cardNote : ""
        busy: App.cardNoteBusy
    }
}
