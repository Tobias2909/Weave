import QtQuick
import QtQuick.Controls

// Asks for a name. It serves boxes, groups, boxes of songs and a queue that
// is to be kept, for a new one as well as for one that has a name.
Popup {
    id: namePopup
    objectName: "namePopup"
    anchors.centerIn: parent
    width: 340
    padding: 16
    modal: true
    focus: true
    background: Rectangle {
        radius: 8
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border
    }

    // What is being named, and which one when it has a name already.
    property string kind: "box"
    property int target: -1
    // What goes straight into it once it is made: the video for a box, the
    // channel for a group. Empty when it was asked for on its own.
    property string key: ""
    // The same for a box of songs, as where it was pressed and which one,
    // {where, first, second}, or a card's {key}.
    property var song: null

    readonly property bool aGroup: kind === "group"
    readonly property bool songs: kind === "musicbox"
    // Weave's own queue, or the playlist mpv holds.
    readonly property bool aQueue: kind === "queuebox" || kind === "mpvbox"
    readonly property bool renaming: target >= 0

    function ask(kind, target, key, current, song) {
        namePopup.kind = kind
        namePopup.target = target
        namePopup.key = key
        namePopup.song = song
        nameField.text = current
        namePopup.open()
        nameField.forceActiveFocus()
        nameField.selectAll()
    }

    function commit() {
        var name = nameField.text.trim()
        if (name === "") {
            namePopup.close()
            return
        }
        if (namePopup.aQueue) {
            if (namePopup.kind === "mpvbox")
                App.companionSaveQueue(name)
            else
                App.saveQueueAsBox(name)
            namePopup.close()
            return
        }
        if (namePopup.songs) {
            if (namePopup.renaming) {
                App.renameMusicBox(namePopup.target, name)
            } else {
                var made = App.createMusicBox(name)
                var song = namePopup.song
                if (made >= 0 && song && song.key)
                    App.putCardInMusicBox(song.key, made)
                else if (made >= 0 && song)
                    App.putSongInBox(song.where, song.first, song.second, made)
            }
            namePopup.close()
            return
        }
        if (namePopup.renaming) {
            if (namePopup.aGroup)
                App.renameGroup(namePopup.target, name)
            else
                App.renameBox(namePopup.target, name)
        } else if (namePopup.aGroup) {
            var group = App.createGroup(name)
            if (group >= 0 && namePopup.key !== "")
                App.addChannelToGroup(group, namePopup.key)
        } else {
            var box = App.createBox(name)
            if (box >= 0 && namePopup.key !== "")
                App.addToBox(box, namePopup.key)
        }
        namePopup.close()
    }

    Column {
        width: parent.width
        spacing: 10

        Label {
            textFormat: Text.PlainText
            text: namePopup.aQueue ? "Keep the queue as a box"
                  : namePopup.renaming
                  ? (namePopup.aGroup ? "Rename the group" : "Rename the box")
                  : (namePopup.aGroup ? "Name the new group" : "Name the new box")
            color: Theme.colors.text
            font.pixelSize: 14
            font.weight: Font.DemiBold
        }

        TextField {
            id: nameField
            objectName: "nameField"
            width: parent.width
            color: Theme.colors.text
            placeholderText: namePopup.aGroup ? "Music"
                             : namePopup.songs ? "Road trip"
                             : namePopup.aQueue ? "Tonight" : "Watch tonight"
            placeholderTextColor: Theme.colors.textMuted
            background: Rectangle {
                radius: 6
                color: Theme.colors.background
                border.width: 1
                border.color: nameField.activeFocus ? Theme.colors.accent : Theme.colors.border
            }
            onAccepted: namePopup.commit()
        }

        Row {
            spacing: 8
            anchors.right: parent.right
            FlatButton {
                text: "Cancel"
                onClicked: namePopup.close()
            }
            FlatButton {
                text: namePopup.renaming ? "Rename" : namePopup.aQueue ? "Keep it" : "Create"
                accent: true
                onClicked: namePopup.commit()
            }
        }
    }
}
