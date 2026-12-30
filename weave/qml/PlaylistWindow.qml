import QtQuick
import QtQuick.Controls

// The playlists in a window, to put them in order and say how each is shown
// and played. A list rather than a menu, because a menu of a hundred playlists
// is not something anyone can find anything in.
//
// Two windows open from this. One holds your own, where a tick says which are
// in the sidebar; the other the ones kept off somebody else's channel, which
// are let go of rather than hidden.
Popup {
    id: chooser

    // The kept ones rather than your own.
    property bool kept: false
    // What the parts are found by, "chooserList" and "keptList" and so on.
    readonly property string stem: kept ? "kept" : "chooser"
    // The button at the end of a kept one needs a little more.
    readonly property int rowHeight: kept ? 34 : 30

    anchors.centerIn: parent
    // Measured against the whole window. What it is centred in ends below the
    // top bar, and a low window has no height to give away.
    readonly property Item room: Overlay.overlay
    width: Math.min(560, (room ? room.width : 640) - 80)
    height: Math.min(520, (room ? room.height : 600) - 80)
    padding: 16
    modal: true
    focus: true
    onOpened: {
        reload()
        if (!kept) {
            filter.text = ""
            filter.forceActiveFocus()
        }
    }
    background: Rectangle {
        radius: 8
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border
    }

    // A snapshot taken when it opens, not a live binding. Ticking a box
    // changes the playlists, and a model that rebuilds itself sends the
    // list back to the top under the hand that just ticked it.
    property var all: []
    // Which are hidden, kept here so a tick does not have to rebuild the
    // model to be seen.
    property var away: ({})

    // Also called after a move, so the rows redraw in the new order
    // without the list being rebuilt underneath the pointer by a binding.
    function reload() {
        all = kept ? App.keptPlaylists : App.allPlaylists
        var map = {}
        for (var i = 0; i < all.length; i++)
            map[all[i].ext_id] = !!all[i].hidden
        away = map
    }

    // A fresh object every time. Putting the same one back changes
    // nothing as far as QML is concerned, so the boxes went on showing
    // what they showed before. It was invisible for a single tick, where
    // the box had already flipped itself under the pointer, and obvious
    // for Show every one, where nothing was clicked at all.
    function toggle(id, hidden) {
        var map = {}
        for (var key in away)
            map[key] = away[key]
        map[id] = hidden
        away = map
        App.setPlaylistHidden(id, hidden)
    }

    function setEveryOne(hidden) {
        var map = {}
        for (var i = 0; i < all.length; i++) {
            map[all[i].ext_id] = hidden
            if (!!away[all[i].ext_id] !== hidden)
                App.setPlaylistHidden(all[i].ext_id, hidden)
        }
        away = map
    }

    function matching() {
        var text = filter.text.trim().toLowerCase()
        if (text === "")
            return all
        return all.filter(function (p) {
            return p.title.toLowerCase().indexOf(text) >= 0
        })
    }

    // A row carried from one place in the rows shown to another. The move
    // is made in the whole list, next to the playlist it was dropped on,
    // so it lands in the right place even while the list is filtered down
    // to a few. Where the list was scrolled to is kept, since reading it
    // again would otherwise jump it back to the top.
    function moveShown(from, to) {
        var shown = rows.model
        var scrolled = rows.contentY
        App.movePlaylistTo(shown[from].ext_id, shown[to].ext_id)
        reload()
        Qt.callLater(function () { rows.contentY = scrolled })
    }

    // A word with a box behind it, at the end of a row. The word is a label
    // of its own rather than the box's own text, which this style draws in a
    // colour of its choosing.
    component TickWord: Item {
        id: tick
        property string word: ""
        property string hint: ""
        property bool ticked: false
        property string boxName: ""
        signal toggled(bool on)

        implicitWidth: label.implicitWidth + 2 + tickBox.width
        implicitHeight: tickBox.height
        width: implicitWidth
        height: implicitHeight

        Label {
            id: label
            textFormat: Text.PlainText
            anchors.verticalCenter: parent.verticalCenter
            text: tick.word
            color: tickBox.checked ? Theme.colors.accent : Theme.colors.textMuted
            font.pixelSize: 11
        }

        CheckBox {
            id: tickBox
            objectName: tick.boxName
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            checked: tick.ticked
            onToggled: tick.toggled(checked)

            HintBubble {
                parent: tickBox
                shown: tickBox.hovered
                words: tick.hint
            }
        }
    }

    Column {
        anchors.fill: parent
        spacing: 10

        Label {
            textFormat: Text.PlainText
            text: chooser.kept ? "Linked playlists" : "Which playlists to show"
            color: Theme.colors.text
            font.pixelSize: 14
            font.weight: Font.DemiBold
        }

        Label {
            textFormat: Text.PlainText
            visible: chooser.kept
            width: parent.width
            text: "Playlists you kept from somebody else's channel."
            color: Theme.colors.textMuted
            font.pixelSize: 11
            wrapMode: Text.Wrap
        }

        TextField {
            id: filter
            objectName: "chooserFilter"
            visible: !chooser.kept
            width: parent.width
            placeholderText: "Filter by name"
            color: Theme.colors.text
            placeholderTextColor: Theme.colors.textMuted
            background: Rectangle {
                radius: 6
                color: Theme.colors.background
                border.width: 1
                border.color: filter.activeFocus ? Theme.colors.accent : Theme.colors.border
            }
        }

        ListView {
            id: rows
            objectName: chooser.stem + "List"
            width: parent.width
            height: parent.height - y - closeRow.height - 20
            clip: true
            model: chooser.matching()
            // Every row built and kept, so the one being carried is never
            // thrown away when it scrolls out of sight while held.
            cacheBuffer: 100000
            // Scrolled by the wheel, the bar, or by carrying a row to an
            // edge, never by dragging. A drag that started a little off
            // the row it was meant for scrolled the list instead, which
            // looked like the page moving rather than the playlist.
            acceptedButtons: Qt.NoButton
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            DragOrder {
                id: order
                objectName: chooser.stem + "Order"
                parent: rows
                list: rows
                rowHeight: chooser.rowHeight
                rowCount: rows.count
                onDropped: (from, to) => chooser.moveShown(from, to)
            }

            // Laid out here rather than left to the control. A CheckBox
            // with its own contentItem draws the box after the text, so a
            // long name ran straight into it.
            delegate: Item {
                id: entry
                objectName: chooser.stem + "Row"
                required property var modelData
                required property int index
                width: rows.width - 12
                height: chooser.rowHeight
                // Left where it is while it is carried, faded, so the eye
                // knows which one is on the move.
                opacity: order.from === entry.index ? 0.35 : 1.0

                DragGrip {
                    id: grip
                    objectName: chooser.stem + "Grip"
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    onBegan: (y, pressY) => order.begin(entry.index, entry.modelData.title, y, pressY)
                    onCarried: (y) => order.carry(y)
                    onEnded: order.finish()
                }

                CheckBox {
                    id: showBox
                    objectName: "chooserShowBox"
                    visible: !chooser.kept
                    width: visible ? implicitWidth : 0
                    anchors.left: grip.right
                    anchors.verticalCenter: parent.verticalCenter
                    checked: !chooser.away[entry.modelData.ext_id]
                    onToggled: chooser.toggle(entry.modelData.ext_id, !checked)

                    HintBubble {
                        parent: showBox
                        shown: showBox.hovered
                        words: "Show it in the sidebar. Unticked, it is kept but out of sight"
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    anchors.left: showBox.right
                    anchors.leftMargin: 4
                    anchors.right: ends.left
                    anchors.rightMargin: 10
                    anchors.verticalCenter: parent.verticalCenter
                    text: entry.modelData.title
                    color: Theme.colors.text
                    font.pixelSize: 12
                    elide: Text.ElideRight
                }

                Row {
                    id: ends
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 10

                    Label {
                        id: howMany
                        textFormat: Text.PlainText
                        anchors.verticalCenter: parent.verticalCenter
                        text: entry.modelData.items ? entry.modelData.items + " videos" : ""
                        color: Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    // A tick here sends a press on one of this playlist's
                    // videos to the music player instead of mpv.
                    TickWord {
                        anchors.verticalCenter: parent.verticalCenter
                        word: "Music"
                        boxName: chooser.stem + "MusicBox"
                        hint: "Play its videos in the music player rather than "
                              + (App.videosInWeave ? "as videos" : "in mpv")
                        ticked: entry.modelData.is_music === 1
                        onToggled: (on) => {
                            App.setPlaylistMusic(entry.modelData.ext_id, on)
                            chooser.reload()
                        }
                    }

                    // Drawn and played from its end, for a list that grows at
                    // the bottom and is wanted newest first, or the other way.
                    // The same as the Reverse button above the playlist itself.
                    TickWord {
                        anchors.verticalCenter: parent.verticalCenter
                        word: "Reversed"
                        boxName: chooser.stem + "ReverseBox"
                        hint: "Show and play it from its last video to its first"
                        ticked: !!entry.modelData.reversed
                        onToggled: (on) => {
                            App.setPlaylistReversed(entry.modelData.ext_id, on)
                            chooser.reload()
                        }
                    }

                    FlatButton {
                        objectName: "keptDrop"
                        visible: chooser.kept
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Let it go"
                        onClicked: {
                            App.keepPlaylist(entry.modelData.ext_id, false)
                            chooser.reload()
                        }
                    }
                }

                // The whole row is the target, not just the box, but not
                // the boxes at the end, which do their own thing.
                MouseArea {
                    visible: !chooser.kept
                    anchors.left: showBox.right
                    anchors.right: ends.left
                    anchors.rightMargin: -howMany.width
                    anchors.top: parent.top
                    anchors.bottom: parent.bottom
                    onClicked: chooser.toggle(entry.modelData.ext_id,
                                              !chooser.away[entry.modelData.ext_id])
                }
            }
        }

        Label {
            textFormat: Text.PlainText
            visible: chooser.kept && chooser.all.length === 0
            width: parent.width
            text: "Nothing kept. A playlist on a channel page has a Keep button."
            color: Theme.colors.textMuted
            font.pixelSize: 12
            wrapMode: Text.Wrap
        }

        Row {
            id: closeRow
            spacing: 8
            anchors.right: parent.right
            FlatButton {
                visible: !chooser.kept
                text: "Hide every one"
                onClicked: chooser.setEveryOne(true)
            }
            FlatButton {
                visible: !chooser.kept
                text: "Show every one"
                onClicked: chooser.setEveryOne(false)
            }
            FlatButton {
                text: "Done"
                accent: true
                onClicked: chooser.close()
            }
        }
    }
}
