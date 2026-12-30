import QtQuick
import QtQuick.Controls

// A line that has to be read, on a raised ground of its own, since a muted
// line over the bright corner of a gradient theme cannot be.
Rectangle {
    id: note

    property string text: ""

    visible: text !== ""
    implicitHeight: noteWords.implicitHeight + 16
    height: visible ? implicitHeight : 0
    radius: 6
    color: Theme.colors.surfaceRaised
    border.width: 1
    border.color: Theme.colors.border

    Label {
        id: noteWords
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.margins: 10
        text: note.text
        color: Theme.colors.text
        font.pixelSize: 12
        wrapMode: Text.Wrap
    }
}
