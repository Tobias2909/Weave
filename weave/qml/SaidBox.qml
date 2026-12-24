import QtQuick
import QtQuick.Controls

// A few words of a reminder over a picture that fills the screen, where the
// list under the bell cannot open. The box mpv is given, drawn here: dark, at
// the top left, two lines, gone after a few seconds or at a press on it.
Rectangle {
    id: box

    property string heading: ""
    property string words: ""
    // Placed on a sheet 1080 high, as large as the screen makes it.
    property real unit: 1

    function say(heading, words) {
        box.heading = heading
        box.words = words
        box.visible = true
        gone.restart()
    }
    function drop() {
        gone.stop()
        box.visible = false
    }

    visible: false
    x: 48 * unit
    y: 48 * unit
    width: 760 * unit
    height: 132 * unit
    color: Qt.rgba(0.04, 0.055, 0.08, 0.85)

    Timer {
        id: gone
        interval: 8000
        onTriggered: box.drop()
    }

    Rectangle {
        width: 8 * box.unit
        height: parent.height
        color: Theme.colors.accent
    }
    Column {
        x: 32 * box.unit
        width: parent.width - x - 20 * box.unit
        anchors.verticalCenter: parent.verticalCenter
        spacing: 4 * box.unit

        Label {
            objectName: "saidHeading"
            textFormat: Text.PlainText
            width: parent.width
            text: box.heading
            color: "#ffffff"
            font.pixelSize: Math.max(1, 30 * box.unit)
            font.weight: Font.Bold
            elide: Text.ElideRight
        }
        Label {
            objectName: "saidWords"
            textFormat: Text.PlainText
            width: parent.width
            text: box.words
            color: "#c8d0d8"
            font.pixelSize: Math.max(1, 26 * box.unit)
            elide: Text.ElideRight
        }
    }

    MouseArea {
        objectName: "saidPress"
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onClicked: box.drop()
    }
}
