import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// What is playing, beside the feed. It follows mpv rather than the grid, so it
// shows whatever is on screen even when mpv moved on by itself.
Rectangle {
    id: panel

    // A right press on the picture, for the menu the video's card has.
    signal cardMenuRequested()

    // Read once here. Every read off App runs the getter again, and that asks
    // the database.
    readonly property var detail: App.detail
    readonly property var comments: App.detailComments

    // Read as a colour first. The roles are handed over as text, and asking
    // a piece of text for its red gives nothing, which builds a black bar.
    //
    // Named ground rather than panel. A property that shares the name of an
    // id loses to the id, so panel.r read the item rather than the colour and
    // came back undefined, which Qt.rgba paints black. On a dark theme that
    // looked plausible. On a light one the whole bar was black with dark text
    // on it.
    readonly property color ground: Qt.color(Theme.colors.surface)

    // How much bigger everything in here is drawn than it is at the narrowest
    // the panel goes. The panel is dragged wider to read the comments, and a
    // wider panel that keeps eleven pixel text only fits more of the same
    // squint, so the words grow with the room. Narrow is the size it has
    // always been, deliberately: what is there now is right for that width and
    // only the widening needed an answer.
    //
    // The ceiling is a third bigger rather than the full width ratio. The
    // panel can be dragged to nearly twice its narrowest, and text at twice
    // the size reads as a different application rather than as the same one
    // with more room.
    readonly property int narrowest: 300
    readonly property int widest: 560
    readonly property real biggest: 1.35
    readonly property real textScale: {
        var along = (Math.max(narrowest, Math.min(widest, width)) - narrowest)
                    / (widest - narrowest)
        return 1 + along * (biggest - 1)
    }

    // Rounded once here rather than at every use, so two labels asked for the
    // same size can never land a pixel apart.
    function sized(pixels) { return Math.round(pixels * panel.textScale) }
    color: Qt.rgba(ground.r, ground.g, ground.b,
                   // A pale bar keeps more of itself, or the gradient behind
                   // it shows through and the dark text on it stops being
                   // readable.
                   Theme.washed ? (Theme.light ? 0.9 : 0.62) : 1.0)

    Rectangle {
        anchors.left: parent.left
        width: 1
        height: parent.height
        color: Theme.colors.border
    }

    // Drag the left edge to resize. The width is remembered.
    //
    // While the edge is held the panel follows the pointer by itself, and
    // the width is handed over once, when it is let go. Telling the window at
    // every step put Python and a write to the database behind each one, and
    // anything else busy in the application at the time made the edge drag
    // behind the pointer in jerks.
    //
    // The edge is placed from where the pointer is, not from how far it has
    // come: it stays under the spot it was taken by, however the steps fall.
    property real restingWidth: narrowest
    property real heldWidth: narrowest
    width: edgeDrag.active ? heldWidth : restingWidth

    Item {
        anchors.left: parent.left
        anchors.leftMargin: -3
        width: 7
        height: parent.height
        z: 2

        HoverHandler { cursorShape: Qt.SizeHorCursor }
        DragHandler {
            id: edgeDrag
            objectName: "panelEdgeDrag"
            target: null
            yAxis.enabled: false
            // Where the right edge is, and how far into the panel the
            // pointer took hold, both fixed for the length of one drag.
            property real rightEdge: 0
            property real takenAt: 0
            onActiveChanged: {
                if (active) {
                    rightEdge = panel.mapToItem(null, panel.width, 0).x
                    takenAt = centroid.scenePressPosition.x - panel.mapToItem(null, 0, 0).x
                    panel.heldWidth = panel.width
                } else {
                    App.setPanelWidth(Math.round(panel.heldWidth))
                }
            }
            onCentroidChanged: {
                if (active)
                    panel.heldWidth = Math.max(panel.narrowest, Math.min(panel.widest,
                        rightEdge - (centroid.scenePosition.x - takenAt)))
            }
        }
    }

    RowLayout {
        id: panelHead
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.leftMargin: 14
        anchors.rightMargin: 8
        height: 34

        Label {
            textFormat: Text.PlainText
            text: "Now playing"
            color: Theme.colors.textMuted
            font.pixelSize: panel.sized(11)
            font.letterSpacing: 1.1
            font.weight: Font.DemiBold
        }

        Item { Layout.fillWidth: true }

        FlatButton {
            text: "✕"
            onClicked: App.closeDetail()
        }
    }

    SmoothScroll { flickable: panelBody }

    Flickable {
        id: panelBody
        anchors.top: panelHead.bottom
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 12
        anchors.topMargin: 0
        contentHeight: body.height
        clip: true
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        Column {
            id: body
            width: parent.width
            spacing: 10

            RoundedImage {
                objectName: "detailPicture"
                width: parent.width
                height: width * 9 / 16
                radius: 8
                source: panel.detail.thumbnail ? panel.detail.thumbnail : ""

                TapHandler {
                    acceptedButtons: Qt.RightButton
                    onTapped: if (panel.detail.key) panel.cardMenuRequested()
                }

                // What the menu did, said here as well: its card may be
                // scrolled away, or on another page.
                PictureNote {
                    objectName: "detailNote"
                    anchors.fill: parent
                    radius: 8
                    words: panel.detail.key && App.cardNoteKey === panel.detail.key
                           ? App.cardNote : ""
                    busy: App.cardNoteBusy
                }
            }

            Label {
                id: detailTitle
                objectName: "detailTitle"
                // Markup only when a channel's handle in it can be pressed.
                readonly property string plain: panel.detail.title ? panel.detail.title : ""
                readonly property string marked: App.titleLinks(plain)
                width: parent.width
                text: marked !== "" ? marked : plain
                textFormat: marked !== "" ? Text.StyledText : Text.PlainText
                linkColor: Theme.colors.accent
                color: Theme.colors.text
                font.pixelSize: panel.sized(15)
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
                onLinkActivated: function (link) { App.openLink(link) }

                HoverHandler {
                    enabled: detailTitle.marked !== ""
                    cursorShape: detailTitle.linkAt(point.position.x, point.position.y) !== ""
                                 ? Qt.PointingHandCursor : Qt.ArrowCursor
                }
            }

            Row {
                width: parent.width
                spacing: 8

                HoverHandler { id: channelHover }
                TapHandler { onTapped: App.openChannel(panel.detail.channelKey) }

                RoundedImage {
                    width: panel.sized(28)
                    height: panel.sized(28)
                    circle: true
                    visible: panel.detail.channelAvatar !== ""
                    source: panel.detail.channelAvatar ? panel.detail.channelAvatar : ""
                }

                Label {
                    textFormat: Text.PlainText
                    anchors.verticalCenter: parent.verticalCenter
                    text: panel.detail.channelTitle ? panel.detail.channelTitle : ""
                    color: channelHover.hovered ? Theme.colors.text : Theme.colors.textMuted
                    font.pixelSize: panel.sized(13)
                    font.underline: channelHover.hovered
                    elide: Text.ElideRight
                    width: Math.max(0, parent.width - panel.sized(28) - 8)
                }
            }

            // One line of facts, divided the way a card divides them. They
            // were laid out in a Flow with a wide gap between them, so the
            // panel and the card under the pointer said the same things in
            // two different hands.
            Label {
                textFormat: Text.PlainText
                width: parent.width
                readonly property var facts: [
                    panel.detail.startsText ? "Starts " + panel.detail.startsText : "",
                    panel.detail.watchingText ? panel.detail.watchingText + " watching now" : "",
                    panel.detail.gameText || "",
                    panel.detail.viewsText ? panel.detail.viewsText + " views" : "",
                    panel.detail.likesText ? panel.detail.likesText + " likes" : "",
                    panel.detail.dislikesText
                        ? panel.detail.dislikesText + " dislikes, estimated" : "",
                    panel.detail.durationText || "",
                    panel.detail.ageText || "",
                ].filter(function (one) { return one !== "" })
                visible: facts.length > 0
                text: facts.join("  \u00b7  ")
                color: Theme.colors.textMuted
                font.pixelSize: panel.sized(11)
                wrapMode: Text.Wrap
            }

            // The bell of its card, in words, since there is room for them.
            FlatButton {
                objectName: "detailReminder"
                readonly property string key: panel.detail.key ? panel.detail.key : ""
                // Asked again whenever the reminders change.
                readonly property bool isSet: Reminders.count > 0 && Reminders.isSet(key)
                visible: panel.detail.isUpcoming === true || isSet
                accent: isSet
                text: isSet ? "Reminder set" : "Remind me"
                hint: isSet ? "Press to remove it" : ""
                onClicked: Reminders.toggle(key)
            }

            // What was written under the video, which the call that brings the
            // comments carries whole, so it costs nothing of its own. Three
            // lines at rest and all of it when asked, the way YouTube shows it,
            // in a box of its own so where it ends and the comments begin is
            // plain. An address opens in the browser, and a time goes to that
            // point in the video mpv is playing.
            Rectangle {
                id: descriptionBox
                objectName: "detailDescriptionBox"
                readonly property string said: panel.detail.descriptionText
                                               ? panel.detail.descriptionText : ""
                // Another video is another description, which starts closed.
                readonly property string forKey: panel.detail.key ? panel.detail.key : ""
                property bool open: false
                onForKeyChanged: descriptionBox.open = false
                visible: said !== ""
                width: parent.width
                height: descriptionColumn.implicitHeight + 16
                radius: 8
                color: Theme.wash(Theme.colors.text, 0.06)

                Column {
                    id: descriptionColumn
                    x: 8
                    y: 8
                    width: parent.width - 16
                    spacing: 4

                    Label {
                        id: descriptionWords
                        objectName: "detailDescription"
                        width: parent.width
                        text: descriptionBox.said
                        color: Theme.colors.text
                        font.pixelSize: panel.sized(12)
                        wrapMode: Text.Wrap
                        maximumLineCount: descriptionBox.open ? 100000 : 3
                        elide: Text.ElideRight
                        // Already markup when it arrives, and always markup,
                        // so the format is told once rather than switched.
                        textFormat: Text.StyledText
                        linkColor: Theme.colors.accent

                        // One handler for both things the words do, because
                        // two would fight over the press. An address or a time
                        // under the pointer wins, and anywhere else opens the
                        // rest or closes it, as the box does on YouTube.
                        MouseArea {
                            anchors.fill: parent
                            hoverEnabled: true
                            property string link: ""
                            onPositionChanged: function (mouse) {
                                link = descriptionWords.linkAt(mouse.x, mouse.y)
                            }
                            onExited: link = ""
                            cursorShape: (link !== "" || descriptionMore.visible)
                                         ? Qt.PointingHandCursor : Qt.ArrowCursor
                            onClicked: function (mouse) {
                                var here = descriptionWords.linkAt(mouse.x, mouse.y)
                                if (here.indexOf("weave-seek:") === 0)
                                    App.seekVideo(parseInt(here.slice(11)))
                                else if (here !== "")
                                    App.openLink(here)
                                else if (descriptionMore.visible)
                                    descriptionBox.open = !descriptionBox.open
                            }
                        }
                    }

                    Label {
                        id: descriptionMore
                        objectName: "detailDescriptionMore"
                        textFormat: Text.PlainText
                        visible: descriptionWords.truncated || descriptionBox.open
                        text: descriptionBox.open ? "Show less" : "…more"
                        color: moreHover.hovered ? Theme.colors.text : Theme.colors.textMuted
                        font.pixelSize: panel.sized(12)
                        font.weight: Font.DemiBold

                        HoverHandler {
                            id: moreHover
                            cursorShape: Qt.PointingHandCursor
                        }
                        TapHandler { onTapped: descriptionBox.open = !descriptionBox.open }
                    }
                }
            }

            Rectangle { width: parent.width; height: 1; color: Theme.colors.border }

            Label {
                objectName: "detailCommentsHeading"
                textFormat: Text.PlainText
                // The description arrives in the same call as the comments, so
                // until it has, both are being waited for. More comments asked
                // for under a description already shown are the comments alone.
                text: App.detailLoading
                      ? (descriptionBox.visible ? "Loading comments"
                                                : "Loading description and comments")
                      : "Comments"
                color: Theme.colors.textMuted
                font.pixelSize: panel.sized(11)
                font.letterSpacing: 1.1
                font.weight: Font.DemiBold
            }

            Label {
                textFormat: Text.PlainText
                width: parent.width
                visible: !App.detailLoading && panel.comments.length === 0
                text: "No comments to show."
                color: Theme.colors.textMuted
                font.pixelSize: panel.sized(12)
            }

            Repeater {
                model: panel.comments
                CommentThread {
                    required property var modelData
                    width: body.width
                    comment: modelData
                    // Handed down rather than reached for. A component in
                    // another file cannot see an id declared in this one.
                    textScale: panel.textScale
                }
            }

            FlatButton {
                visible: panel.comments.length > 0
                enabled: !App.detailLoading
                text: App.detailLoading ? "Loading" : "Show more"
                onClicked: App.loadMoreComments()
            }

            Item { width: 1; height: 4 }
        }
    }
}
