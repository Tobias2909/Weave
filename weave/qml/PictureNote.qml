import QtQuick
import QtQuick.Controls

// A word over a picture about what was just done to its video, in the place
// the eye already is: that it is on its way to mpv, or that its address was
// copied. Fills the picture it is put on and is there only while it has
// something to say.
Rectangle {
    id: wash

    property string words: ""
    // Still going on, with a mark that turns. Done otherwise, with one that
    // stands still.
    property bool busy: false

    visible: wash.words !== ""
    color: Qt.rgba(0, 0, 0, 0.55)

    Rectangle {
        anchors.centerIn: parent
        width: Math.min(parent.width - 12, line.implicitWidth + 20)
        height: 26
        radius: 13
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border

        Row {
            id: line
            anchors.centerIn: parent
            spacing: 6

            Rectangle {
                visible: wash.busy
                anchors.verticalCenter: parent.verticalCenter
                width: 9
                height: 9
                radius: 2
                color: Theme.colors.accent
                RotationAnimator on rotation {
                    running: wash.visible && wash.busy
                    loops: Animation.Infinite
                    from: 0
                    to: 360
                    duration: 1400
                }
            }

            Label {
                textFormat: Text.PlainText
                visible: !wash.busy
                anchors.verticalCenter: parent.verticalCenter
                text: "\u2713"
                color: Theme.colors.accent
                font.pixelSize: 12
                font.weight: Font.DemiBold
            }

            Label {
                objectName: "startingWord"
                textFormat: Text.PlainText
                anchors.verticalCenter: parent.verticalCenter
                text: wash.words
                color: Theme.colors.text
                font.pixelSize: 11
            }
        }
    }
}
