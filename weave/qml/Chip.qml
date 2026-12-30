import QtQuick
import QtQuick.Controls

// One of a few words to pick from, as a pill that stands out once it is picked.
Rectangle {
    id: chip

    property string words: ""
    property bool chosen: false
    signal pressed()

    height: 30
    radius: 15
    width: chipWords.implicitWidth + 28
    color: chosen ? Theme.wash(Theme.colors.accent, 0.26)
           : (chipHover.hovered ? Theme.wash(Theme.colors.accent, 0.16)
                                : Theme.colors.surfaceRaised)
    border.width: 1
    border.color: chosen || chipHover.hovered ? Theme.wash(Theme.colors.accent, 0.6)
                                              : Theme.colors.border

    Label {
        id: chipWords
        textFormat: Text.PlainText
        anchors.centerIn: parent
        text: chip.words
        color: Theme.colors.text
        font.pixelSize: 12
        font.weight: chip.chosen ? Font.DemiBold : Font.Normal
    }

    HoverHandler { id: chipHover; cursorShape: Qt.PointingHandCursor }
    TapHandler { onTapped: chip.pressed() }
}
