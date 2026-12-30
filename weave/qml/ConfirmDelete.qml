import QtQuick
import QtQuick.Controls

// Asks before a group or a box goes, and shows what is in it.
//
// Neither takes anything with it. A group keeps its channels and a box keeps
// its videos, so what this really answers is "which one was that again",
// which is why it lists what is inside rather than only warning.
Popup {
    id: root
    objectName: "confirmDelete"

    // group or box, and which one
    property string kind: "group"
    property int itemId: -1
    property string itemName: ""
    property var members: []

    readonly property bool isGroup: kind === "group"
    // A box of songs rather than of videos. Its songs are not kept anywhere
    // else unless another box holds them, so it says that instead.
    readonly property bool isMusic: kind === "musicbox"

    anchors.centerIn: parent
    width: Math.min(420, (parent ? parent.width : 500) - 80)
    height: Math.min((parent ? parent.height : 500) - 80,
                     Math.max(3, Math.min(6, members.length)) * 24 + 190)
    padding: 16
    modal: true
    focus: true
    closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutside

    background: Rectangle {
        radius: 8
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border
    }

    function ask(which, id, name) {
        kind = which
        itemId = id
        itemName = name
        members = which === "group" ? App.groupChannels(id)
                : which === "musicbox" ? App.musicBoxSongs(id) : App.boxVideos(id)
        open()
    }

    Column {
        anchors.fill: parent
        spacing: 10

        Label {
            objectName: "confirmTitle"
            textFormat: Text.PlainText
            width: parent.width
            text: root.isGroup ? "Delete this group?"
                  : root.isMusic ? "Delete this box of songs?" : "Delete this box?"
            color: Theme.colors.text
            font.pixelSize: 15
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }

        Label {
            objectName: "confirmName"
            textFormat: Text.PlainText
            width: parent.width
            text: root.itemName
            color: Theme.colors.accent
            font.pixelSize: 13
            elide: Text.ElideRight
        }

        Label {
            textFormat: Text.PlainText
            width: parent.width
            text: root.isMusic
                  ? (root.members.length === 0
                     ? "There are no songs in it."
                     : root.members.length + " song" + (root.members.length === 1 ? " is" : "s are")
                       + " in it. They go with the box, unless another box holds them too.")
                  : root.members.length === 0
                  ? (root.isGroup ? "There are no channels in it."
                                  : "There are no videos in it.")
                  : (root.isGroup
                     ? root.members.length
                       + (root.members.length === 1 ? " channel is" : " channels are")
                       + " in it, and every one of them is kept."
                     : root.members.length
                       + (root.members.length === 1 ? " video is" : " videos are")
                       + " in it, and every one of them is kept.")
            color: Theme.colors.textMuted
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }

        // What is inside, so the right one is the one that goes.
        ListView {
            objectName: "confirmMembers"
            width: parent.width
            height: Math.max(0, parent.height - 150)
            clip: true
            model: root.members
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            delegate: Label {
                textFormat: Text.PlainText
                required property var modelData
                width: ListView.view.width
                height: 24
                text: modelData.title !== undefined && modelData.title !== ""
                      ? modelData.title
                      : (modelData.name !== undefined ? modelData.name : "")
                color: Theme.colors.text
                font.pixelSize: 12
                elide: Text.ElideRight
                verticalAlignment: Text.AlignVCenter
            }
        }

        Row {
            anchors.right: parent.right
            spacing: 8

            FlatButton {
                objectName: "confirmCancel"
                text: "Keep it"
                onClicked: root.close()
            }

            FlatButton {
                objectName: "confirmDeleteButton"
                text: root.isGroup ? "Delete the group" : "Delete the box"
                accent: true
                onClicked: {
                    if (root.isGroup)
                        App.deleteGroup(root.itemId)
                    else if (root.isMusic)
                        App.deleteMusicBox(root.itemId)
                    else
                        App.deleteBox(root.itemId)
                    root.close()
                }
            }
        }
    }
}
