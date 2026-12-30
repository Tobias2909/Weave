import QtQuick
import QtQuick.Controls

// What stands beside the small picture on the tabs of a player's page: what
// the tab is about, whose it is, and on Recommended the chips to pick from.
Column {
    id: heading

    // What its parts are found by, "nowPlaying" or "watching".
    property string stem: ""
    // "Comments on", and the thing they are on.
    property string about: ""
    property string title: ""
    property string by: ""
    // Said while the tab is being asked for, empty otherwise.
    property string asking: ""
    // The chips YouTube offers beside the video, the mix first. The one picked
    // is remembered, the same one the companion page remembers.
    property bool offers: false
    property var chips: []

    spacing: 6

    Row {
        spacing: 10

        Label {
            textFormat: Text.PlainText
            text: heading.about
            color: Theme.colors.textMuted
            font.pixelSize: 12
        }

        BusyWord {
            objectName: heading.stem + "Busy"
            text: heading.asking
        }
    }

    Label {
        textFormat: Text.PlainText
        width: parent.width
        text: heading.title
        color: Theme.colors.text
        font.pixelSize: 19
        font.weight: Font.DemiBold
        elide: Text.ElideRight
    }

    Label {
        textFormat: Text.PlainText
        width: parent.width
        visible: text !== ""
        text: heading.by
        color: Theme.colors.textMuted
        font.pixelSize: 13
        elide: Text.ElideRight
    }

    Item { width: 1; height: 6; visible: heading.offers }

    Flow {
        objectName: heading.stem + "Chips"
        visible: heading.offers
        width: parent.width
        spacing: 8

        Repeater {
            model: heading.chips
            Chip {
                required property var modelData
                words: modelData.label
                chosen: modelData.chosen === true
                onPressed: App.chooseCompanionChip(modelData.label)
            }
        }

        FlatButton {
            objectName: heading.stem + "Refresh"
            visible: heading.chips.length > 1
            height: 30
            text: "Refresh"
            onClicked: App.refreshCompanion()
        }
    }
}
