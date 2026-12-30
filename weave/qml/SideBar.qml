import QtQuick
import QtQuick.Controls

// The panel at the side: the window's own pages at the top, then the groups,
// the boxes and the playlists, and what is about Weave itself at the foot.
Rectangle {
    id: sidebar
    width: 214
    // Over the content rather than under it. Nothing overlaps at rest,
    // but a page walking between two tabs travels sideways, and it has to
    // pass behind this panel rather than across it. Still under the Now
    // playing page, which covers the panel on purpose when the picture
    // fills the screen.
    z: 1

    // Taken hold of where there is nothing to press, to move the window.
    signal moveRequested()
    // A name for a new box.
    signal boxRequested()
    // What a heading offers, and the window the kept lists are put in order
    // in.
    signal channelsRequested(Item heading)
    signal playlistsRequested()
    signal keptRequested()
    // The menu of one row.
    signal groupAsked(int id, string name)
    signal boxAsked(int id, string name)
    signal playlistAsked(string id, string name, bool music)
    signal keptAsked(string id, string name)

    // Each read is a question to the database, so each is asked once.
    readonly property var groups: App.groups
    readonly property var boxes: App.boxes
    readonly property var playlists: App.playlists
    readonly property var keptPlaylists: App.keptPlaylists

    // The key that opens one of the pages at the top.
    function keyOf(kind) {
        var at = App.places.indexOf(kind)
        return at >= 0 ? "Ctrl+" + (at + 1) : ""
    }

    // Keeps a newly selected row on screen once the list is longer than the
    // panel.
    function revealRow(item) {
        var top = item.mapToItem(sidebarColumn, 0, 0).y
        var bottom = top + item.height
        if (top < sidebarFlick.contentY)
            sidebarFlick.contentY = Math.max(0, top)
        else if (bottom > sidebarFlick.contentY + sidebarFlick.height)
            sidebarFlick.contentY = bottom - sidebarFlick.height
    }

    // The panel moves the window as well, from the room its list does
    // not use, so a window with no bar of its own can be taken hold of on
    // either side of it.
    //
    // The surface is exactly that room: it begins where the list ends and
    // runs to the bottom of the panel. Keeping a row, a heading and a
    // plus out of a drag has to be done by shape like this rather than by
    // covering the panel and asking what was under the press, because a
    // press that lands on a row never arrives here to be asked about --
    // the row takes it -- while the handler below is offered it all the
    // same and would answer for it.
    //
    // First in the panel, so the list is drawn over it. The panel is a
    // plain rectangle, so a child of it is offered input at all: a
    // control would have kept its background out of reach.
    MouseArea {
        id: sidebarDrag
        objectName: "sidebarDrag"
        width: parent.width
        y: Math.min(parent.height,
                    sidebarFlick.y + sidebarColumn.height - sidebarFlick.contentY)
        // Stops above the update line, so pressing that opens the release
        // page rather than taking hold of the window.
        height: Math.max(0, parent.height - y - sidebarFoot.height
                            - (updateLine.visible ? updateLine.height : 0))
        acceptedButtons: Qt.LeftButton

        // The compositor does the moving, exactly as it does from the
        // toolbar. A move rolled by hand out of pointer deltas cannot
        // snap to a screen edge, and under Wayland a window may not place
        // itself at all. The handler only says when to ask, on a drag
        // rather than on a press.
        DragHandler {
            objectName: "sidebarDragHandler"
            target: null
            onActiveChanged: if (active) sidebar.moveRequested()
        }
    }

    Rectangle {
        anchors.right: parent.right
        width: 1
        height: parent.height
        color: Theme.colors.border
    }

    // A wheel over the sidebar moves the selection rather than scrolling
    // the list, which is what makes stepping through the boxes and back to
    // All a single gesture. Small touchpad deltas are accumulated so one
    // flick does not jump several entries. The mark goes with the wheel
    // and the page follows once it rests, see `Bridge.stepSelection`.
    WheelHandler {
        property real carried: 0
        acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
        onWheel: function (event) {
            carried += event.angleDelta.y
            while (carried >= 120) {
                carried -= 120
                App.stepSelection(-1)
            }
            while (carried <= -120) {
                carried += 120
                App.stepSelection(1)
            }
        }
    }

    // A newer release than the one running. At the foot of the panel
    // rather than in the toolbar, since it is news rather than a control,
    // and it is drawn only while there is something to say.
    Rectangle {
        id: updateLine
        objectName: "updateLine"
        visible: App.updateVersion !== ""
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: visible ? updateColumn.height + 16 : 0
        color: updateHover.hovered ? Theme.wash(Theme.colors.accent, 0.12)
                                   : "transparent"
        z: 2

        HoverHandler { id: updateHover }
        TapHandler { onTapped: App.openRelease() }

        Rectangle {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.top: parent.top
            height: 1
            color: Theme.colors.border
        }

        Column {
            id: updateColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 14
            anchors.rightMargin: 14
            spacing: 2

            Label {
                objectName: "updateHeadline"
                textFormat: Text.PlainText
                width: parent.width
                text: "A new version is available"
                color: Theme.colors.accent
                font.pixelSize: 12
                elide: Text.ElideRight
            }

            Label {
                textFormat: Text.PlainText
                width: parent.width
                text: App.updateVersion + ", this one is " + App.version
                color: Theme.colors.textMuted
                font.pixelSize: 11
                elide: Text.ElideRight
            }
        }
    }

    // The two pages that are about the application rather than about
    // anything of yours. Pinned to the foot, where a program keeps its
    // settings, so the list above holds only what is yours and a long
    // list of playlists can never push these out of reach.
    Column {
        id: sidebarFoot
        objectName: "sidebarFoot"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: updateLine.visible ? updateLine.top : parent.bottom
        anchors.bottomMargin: 8
        spacing: 2
        z: 1

        Rectangle {
            width: parent.width
            height: 1
            color: Theme.colors.border
        }

        Item { width: 1; height: 6 }

        SidebarRow {
            objectName: "debugRow"
            width: sidebarFoot.width
            label: "How things are"
            count: 0
            // A feed that did not answer is said here rather than on the
            // banner, since waiting is the whole of what can be done
            // about it.
            marked: App.feedTrouble
            selected: App.sidebarKind === "debug"
            onActivated: App.showDebug()
        }

        SidebarRow {
            objectName: "settingsRow"
            width: sidebarFoot.width
            label: "Settings"
            count: 0
            selected: App.sidebarKind === "settings"
            onActivated: App.showSettings()
        }
    }

    // The window's own pages. Fixed at the top and out of the list's
    // scrolling, so each is always in the one spot: between the boxes and
    // the playlists they moved with every group and box made, and looked
    // like every row around them. The order is `Bridge._places`, which is
    // what the wheel and the keys go by.
    Column {
        id: sidebarPlaces
        objectName: "sidebarPlaces"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: 8
        spacing: 2

        SidebarRow {
            objectName: "feedRow"
            width: sidebarPlaces.width
            icon: "feed"
            label: sidebar.groups.length > 0 ? sidebar.groups[0].name : ""
            count: sidebar.groups.length > 0 ? sidebar.groups[0].unwatched : 0
            hint: sidebar.keyOf("all")
            selected: App.sidebarKind === "all"
            onActivated: App.selectGroup(-1)
            // Not a group anyone made, so all its menu has is who is in it.
            onContextRequested: sidebar.groupAsked(-1, label)
        }

        SidebarRow {
            objectName: "recommendedRow"
            width: sidebarPlaces.width
            icon: "recommended"
            label: "Recommended"
            hint: sidebar.keyOf("recommended")
            selected: App.sidebarKind === "recommended"
            onActivated: App.showRecommended()
        }

        // mpv's own queue beside YouTube's suggestions. With videos
        // played in the window there is no mpv queue to show, and the
        // video page carries the suggestions itself.
        SidebarRow {
            objectName: "companionRow"
            width: sidebarPlaces.width
            visible: !App.videosInWeave
            icon: "companion"
            label: "Companion"
            hint: sidebar.keyOf("companion")
            selected: App.sidebarKind === "companion"
            onActivated: App.showCompanion()
        }

        SidebarRow {
            objectName: "historyRow"
            width: sidebarPlaces.width
            icon: "history"
            label: "History"
            hint: sidebar.keyOf("history")
            selected: App.sidebarKind === "history"
            onActivated: App.showHistory()
        }

        SidebarRow {
            objectName: "musicRow"
            width: sidebarPlaces.width
            icon: "music"
            label: "Music"
            hint: sidebar.keyOf("music")
            selected: App.sidebarKind === "music" || App.sidebarKind === "musicSettings"
            // Its settings, the same dots the playlists heading has.
            actionText: "\u22ef"
            onActivated: App.showMusic()
            onActionRequested: App.showMusicSettings()
        }

        // The way back to the video playing in the window, for as long as
        // something is queued there. Last, so the others stay where they
        // are when it comes and goes.
        SidebarRow {
            objectName: "watchingRow"
            width: sidebarPlaces.width
            visible: Video.hasQueue
            icon: "watching"
            label: "Now watching"
            hint: sidebar.keyOf("watching")
            selected: App.sidebarKind === "watching"
            onActivated: App.showWatching()
        }

        Item { width: 1; height: 4 }

        Rectangle {
            x: 14
            width: parent.width - 28
            height: 1
            color: Theme.colors.border
        }
    }

    Flickable {
        id: sidebarFlick
        anchors.fill: parent
        anchors.topMargin: sidebarPlaces.y + sidebarPlaces.height + 6
        anchors.bottomMargin: 8 + sidebarFoot.height
                              + (updateLine.visible ? updateLine.height : 0)
        contentHeight: sidebarColumn.height
        clip: true
        interactive: false
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
            id: sidebarColumn
            objectName: "sidebarColumn"
            width: parent.width
            spacing: 2

            SidebarHeading {
                id: channelsHeading
                text: "Channels"
                actionText: "+"
                // Both of the things it could mean, since it sits above a
                // list of groups of channels. Following a channel
                // was a box in the toolbar until it turned out to read as
                // a second search box.
                onAction: sidebar.channelsRequested(channelsHeading)
            }

            Repeater {
                // Without the first, which is the feed and has its row at
                // the top of the panel.
                model: sidebar.groups.filter(group => group.id >= 0)
                SidebarRow {
                    width: sidebarColumn.width
                    label: modelData.name
                    count: modelData.unwatched
                    selected: App.sidebarKind === "group" && App.sidebarId === modelData.id
                    onActivated: App.selectGroup(modelData.id)
                    onRevealRequested: sidebar.revealRow(this)
                    onContextRequested: sidebar.groupAsked(modelData.id, modelData.name)
                }
            }

            Label {
                textFormat: Text.PlainText
                visible: sidebar.groups.length <= 1
                width: sidebarColumn.width - 28
                x: 14
                text: "A group holds channels you pick, and shows only their videos. Make one with the plus above."
                color: Theme.colors.textMuted
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }

            Item { width: 1; height: 10 }

            SidebarHeading {
                objectName: "boxesHeading"
                text: "Boxes"
                actionText: "+"
                onAction: sidebar.boxRequested()
            }

            Repeater {
                model: sidebar.boxes
                SidebarRow {
                    width: sidebarColumn.width
                    label: modelData.name
                    count: modelData.items
                    selected: App.sidebarKind === "box" && App.sidebarId === modelData.id
                    onActivated: App.selectBox(modelData.id)
                    onRevealRequested: sidebar.revealRow(this)
                    onContextRequested: sidebar.boxAsked(modelData.id, modelData.name)
                }
            }

            Label {
                textFormat: Text.PlainText
                visible: sidebar.boxes.length === 0
                width: sidebarColumn.width - 28
                x: 14
                text: "A box holds videos you pick yourself. Make one with the plus above."
                color: Theme.colors.textMuted
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }

            Item { width: 1; height: 10 }

            SidebarHeading {
                text: "Playlists"
                // Read on request rather than at launch. These are
                // YouTube's own lists and asking for them is a request,
                // so it happens when you want it to.
                // One action, two things to do with a list this long,
                // so it opens a menu rather than doing one of them.
                actionText: "\u22ef"
                onAction: sidebar.playlistsRequested()
            }

            Repeater {
                model: sidebar.playlists
                SidebarRow {
                    width: sidebarColumn.width
                    label: modelData.title
                    count: modelData.items
                    selected: App.sidebarKind === "playlist" && App.sidebarPlaylist === modelData.ext_id
                    onActivated: App.selectPlaylist(modelData.ext_id)
                    onRevealRequested: sidebar.revealRow(this)
                    onContextRequested: sidebar.playlistAsked(modelData.ext_id, modelData.title, modelData.is_music === 1)
                }
            }

            Label {
                textFormat: Text.PlainText
                visible: sidebar.playlists.length === 0
                width: sidebarColumn.width - 28
                x: 14
                text: "Your YouTube playlists appear here. Read them from the menu above."
                color: Theme.colors.textMuted
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }

            // Somebody else's lists, kept off their channel page. Apart
            // from your own, because they are not yours and are not in
            // the feed that reads yours.
            Item { width: 1; height: sidebar.keptPlaylists.length > 0 ? 10 : 0 }

            SidebarHeading {
                id: keptHeading
                objectName: "keptHeading"
                visible: sidebar.keptPlaylists.length > 0
                height: visible ? implicitHeight : 0
                text: "Linked playlists"
                // The same one action as your own list above, and for the
                // same reason: a list is ordered and pruned somewhere
                // other than in a menu of every entry.
                actionText: "\u22ef"
                onAction: sidebar.keptRequested()
            }

            Repeater {
                model: sidebar.keptPlaylists
                SidebarRow {
                    width: sidebarColumn.width
                    label: modelData.title
                    count: modelData.items
                    selected: App.sidebarKind === "playlist"
                              && App.sidebarPlaylist === modelData.ext_id
                    onActivated: App.selectPlaylist(modelData.ext_id)
                    onRevealRequested: sidebar.revealRow(this)
                    onContextRequested: sidebar.keptAsked(modelData.ext_id, modelData.title)
                }
            }

        }
    }
}
