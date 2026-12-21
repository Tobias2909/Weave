import QtQuick
import QtQuick.Controls

// The look of a tile: a picture with its name across the bottom, and under it
// whoever made it. What a press does is for the tile this is the face of.
Item {
    id: face

    property string title: ""
    property string line: ""
    property string picture: ""
    property bool hovered: false
    // Whether the second line goes somewhere when pressed. Only where there is
    // somewhere behind it, since a name with no address is just words.
    property bool lineLeads: false
    // A tile much narrower than usual takes smaller words, or a name is cut
    // after two of them.
    readonly property bool small: width < 180

    signal lineChosen()

    // What a picture still on its way, or one that is gone, leaves to look at.
    Rectangle {
        anchors.fill: parent
        radius: 8
        color: Theme.colors.surface
    }

    RoundedImage {
        anchors.fill: parent
        radius: 8
        source: face.picture
    }

    // A wash under the words, so a bright picture cannot swallow them.
    Rectangle {
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: face.line === "" ? (face.small ? 34 : 36) : (face.small ? 46 : 52)
        bottomLeftRadius: 8
        bottomRightRadius: 8
        gradient: Gradient {
            GradientStop { position: 0.0; color: "#00000000" }
            GradientStop { position: 0.45; color: "#b0000000" }
            GradientStop { position: 1.0; color: "#e6000000" }
        }

        Column {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.margins: face.small ? 7 : 8
            spacing: 1

            Label {
                textFormat: Text.PlainText
                width: parent.width
                text: face.title
                color: "#ffffff"
                font.pixelSize: face.small ? 11 : 13
                font.weight: Font.DemiBold
                elide: Text.ElideRight
                maximumLineCount: 1
            }

            Label {
                id: lineLabel
                objectName: "tileLine"
                textFormat: Text.PlainText
                width: parent.width
                visible: face.line !== ""
                text: face.line
                color: face.lineLeads && lineHover.hovered ? "#ffffff" : "#d0ffffff"
                font.pixelSize: face.small ? 10 : 11
                font.underline: face.lineLeads && lineHover.hovered
                elide: Text.ElideRight
                maximumLineCount: 1

                // Only as wide as the words, so the rest of the line still
                // belongs to the tile. An area rather than a handler, since
                // the tile's own press sits underneath and a handler would
                // not keep this one from it.
                MouseArea {
                    enabled: face.lineLeads
                    width: Math.min(lineLabel.implicitWidth, lineLabel.width)
                    height: parent.height
                    cursorShape: Qt.PointingHandCursor
                    onClicked: face.lineChosen()

                    HoverHandler { id: lineHover }
                }
            }
        }
    }

    Rectangle {
        anchors.fill: parent
        radius: 8
        color: "transparent"
        border.width: face.hovered ? 2 : 1
        border.color: face.hovered ? Theme.colors.accent : Theme.colors.border
    }
}
