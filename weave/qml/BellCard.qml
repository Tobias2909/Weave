import QtQuick
import QtQuick.Controls

// One stream in the list under the bell.
Item {
    id: card
    objectName: "bellCard"

    property string title: ""
    property string channelTitle: ""
    property string thumbnail: ""
    property string whenText: ""
    // How long there is to wait, or nothing once the time is up.
    property string countdown: ""
    property bool ringing: false
    property bool isLive: false
    property bool starting: false
    property string note: ""
    property bool noteBusy: false

    signal playRequested()
    signal menuRequested()
    signal answered()
    signal removed()

    // A matter of minutes is told in seconds, and then the hour it starts at
    // is no longer what anybody looks for.
    readonly property bool soon: card.countdown.indexOf(":") > 0

    Rectangle {
        anchors.fill: parent
        anchors.topMargin: 2
        anchors.bottomMargin: 2
        radius: 8
        color: card.ringing ? Theme.wash(Theme.colors.accent, 0.20)
               : hover.hovered ? Theme.colors.surfaceRaised : "transparent"
        border.width: card.ringing ? 1 : 0
        border.color: Theme.colors.accent

        HoverHandler { id: hover }

        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            onClicked: function (mouse) {
                if (mouse.button === Qt.RightButton)
                    card.menuRequested()
                else
                    card.playRequested()
            }
        }

        Rectangle {
            id: frame
            x: 7
            anchors.verticalCenter: parent.verticalCenter
            width: 96
            height: 54
            radius: 6
            color: Theme.colors.background

            RoundedImage {
                anchors.fill: parent
                radius: parent.radius
                source: card.thumbnail
            }
            PictureNote {
                objectName: "bellCardNote"
                anchors.fill: parent
                radius: parent.radius
                // The first words of it, since the picture is a quarter the
                // width of the one a note is written for.
                words: card.starting ? "Starting" : card.note.split(",")[0]
                busy: card.starting || card.noteBusy
            }
        }

        Column {
            anchors.left: frame.right
            anchors.leftMargin: 10
            anchors.right: buttons.left
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2

            Label {
                textFormat: Text.PlainText
                width: parent.width
                text: card.title
                color: Theme.colors.text
                font.pixelSize: 12
                font.weight: Font.DemiBold
                elide: Text.ElideRight
            }
            Label {
                textFormat: Text.PlainText
                width: parent.width
                text: card.channelTitle
                color: Theme.colors.textMuted
                font.pixelSize: 11
                elide: Text.ElideRight
            }
            Row {
                width: parent.width
                spacing: 5

                Label {
                    objectName: "bellCardWhen"
                    textFormat: Text.PlainText
                    width: Math.min(implicitWidth, parent.width - remaining.width - 5)
                    text: card.soon ? "Starts in" : card.whenText
                    color: card.isLive ? Theme.colors.live : Theme.colors.textMuted
                    font.pixelSize: 11
                    elide: Text.ElideRight
                }
                Label {
                    id: remaining
                    objectName: "bellCardCountdown"
                    textFormat: Text.PlainText
                    text: card.countdown
                    color: Theme.colors.accent
                    font.pixelSize: 11
                    font.weight: Font.DemiBold
                }
            }
        }

        Row {
            id: buttons
            anchors.right: parent.right
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            spacing: 6

            FlatButton {
                objectName: "bellCardGotIt"
                visible: card.ringing
                accent: true
                text: "Got it"
                onClicked: card.answered()
            }
            FlatButton {
                objectName: "bellCardRemove"
                width: 34
                text: "✕"
                hint: "Remove the reminder"
                onClicked: card.removed()
            }
        }
    }
}
