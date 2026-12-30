import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window

// The bar at the top, which is the window's title bar as well: the search,
// what the open page can do, the reminders, and the window's own buttons.
ToolBar {
    id: toolBar
    objectName: "toolBar"
    // The one piece of chrome the page cannot simply cover, because a
    // window's header is not inside its content. Hidden gives the room
    // back rather than leaving a band of nothing.
    //
    // The window this is the title bar of: it is moved, sized and closed from
    // here, and what fits in the bar goes by its width.
    required property var host
    property color ground: Theme.colors.surface
    // A playlist off a channel page has a row of its own that says what the
    // bar would.
    property bool playlistHasRow: false
    readonly property alias bells: bellList

    visible: !host.cinema
    background: Rectangle {
        color: toolBar.ground
        Rectangle {
            anchors.bottom: parent.bottom
            width: parent.width
            height: 1
            color: Theme.colors.border
        }
    }

    // The row, and behind it the surface that moves the window.
    //
    // Wrapped in one item rather than sitting in the bar side by side,
    // because a bar holding more than one thing takes its height from
    // neither of them and would collapse to nothing. The bar's own
    // background is no place for it either, since a control's background
    // is never offered any input.
    Item {
        id: titleArea
        objectName: "titleArea"
        anchors.fill: parent
        // The window's own buttons are no longer a cell of the row, so
        // the bar asks for room for the two of them side by side, and for
        // the three margins between and around them.
        implicitWidth: barRow.implicitWidth + windowControls.implicitWidth + 36
        implicitHeight: Math.max(barRow.implicitHeight, windowControls.implicitHeight)

        // Behind the row, so a press reaches it only where the row is
        // empty and the search boxes and the buttons above are untouched.
        // It takes the press itself rather than letting it fall through,
        // because the bar accepts every button it is offered and would
        // swallow it, which cancels both handlers below.
        MouseArea {
            id: titleDrag
            objectName: "titleDrag"
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton

            // The compositor does the moving. A move rolled by hand out of
            // pointer deltas cannot snap to a screen edge, and under
            // Wayland a window may not place itself at all. The handler
            // only says when to ask, on a drag rather than on a press, so
            // a double click still gets through.
            DragHandler {
                objectName: "titleDragHandler"
                target: null
                onActiveChanged: if (active) toolBar.host.startSystemMove()
            }

            TapHandler {
                objectName: "titleTapHandler"
                gesturePolicy: TapHandler.DragThreshold
                onDoubleTapped: toolBar.host.toggleMaximised()
            }
        }

        // Everything except the window's own buttons, in a strip that
        // stops short of them and is clipped at its edge. A row that
        // cannot fit its cells does not squeeze them: each cell keeps the
        // width it asks for, and what does not fit hangs off the right
        // end. Clipping is what keeps that overhang off the three buttons
        // whatever the row is asked to hold.
        // The press watch over the bar, which is not inside the page the
        // window's own watch covers. Only looks, like that one.
        Item {
            objectName: "barPressWatch"
            anchors.fill: parent
            z: 1000
            PointHandler {
                acceptedButtons: Qt.AllButtons
                onActiveChanged: if (active) toolBar.host.letGoOfTyping(point.scenePosition)
            }
        }

        RowLayout {
            id: barRow
            objectName: "barRow"
            anchors.left: parent.left
            anchors.top: parent.top
            anchors.bottom: parent.bottom
            anchors.right: windowControls.left
            anchors.leftMargin: 14
            anchors.rightMargin: 8
            clip: true
            spacing: 12

            // What goes as the window narrows, and in what order, is
            // decided here rather than left to the row, because a row
            // holds every cell at the width it asks for and simply
            // overflows. Only the two fields and the status below are
            // told they may be smaller than that, so everything else has
            // to be given up outright, and each width below is where what
            // remains stops fitting even once those three have shrunk as
            // far as they may.
            //
            // Two buttons left this row for the settings page, which gave
            // the rest 257 pixels back. The two widths that were measured
            // with those buttons in the way came down by what they took,
            // so each cell goes at the same squeeze it went at before,
            // and the order is unchanged.
            Label {
                objectName: "wordmark"
                textFormat: Text.PlainText
                // First to go. The name is decoration, and the task
                // switcher says it anyway.
                visible: toolBar.host.width >= 1013
                text: "Weave"
                color: Theme.colors.text
                font.pixelSize: 18
                font.weight: Font.Bold
            }

            TextField {
                id: searchField
                objectName: "searchField"
                // Last of the row to go, and long past the narrowest
                // window anyone can drag to. The only box in the bar now,
                // so it needs no telling apart from anything.
                visible: toolBar.host.width >= 400
                // Wide enough for what it says, measured rather than
                // guessed at, and only where the bar can spare it. The 220
                // it used to ask for cut its own placeholder in half.
                TextMetrics {
                    id: searchHint
                    font: searchField.font
                    text: searchField.placeholderText
                }
                Layout.fillWidth: true
                Layout.preferredWidth: Math.ceil(searchHint.width) + 24
                Layout.maximumWidth: Math.ceil(searchHint.width) + 24
                Layout.minimumWidth: 150
                placeholderText: "Search yours, or YouTube with return"
                color: Theme.colors.text
                placeholderTextColor: Theme.colors.textMuted
                background: Rectangle {
                    radius: 6
                    color: Theme.colors.background
                    border.width: 1
                    border.color: searchField.activeFocus ? Theme.colors.accent
                                                          : Theme.colors.border
                }
                // Live, because the whole search is one query over the local
                // database and costs nothing. Emptying it goes back to
                // wherever the search started.
                onTextChanged: App.search(text)
                // Emptied from the outside when the search view is left, so
                // the box never describes somewhere you are no longer.
                Connections {
                    target: App
                    function onSearchEnded() { searchField.text = "" }
                    // Walked back onto a search, which put its results
                    // back. The box says which words they answer. The
                    // bridge drops the search this retypes, so the kept
                    // results survive it.
                    function onSearchRestored(words) { searchField.text = words }
                }
                // Typing searches what is stored, which costs nothing.
                // Pressing return asks YouTube itself, which costs a request,
                // for the suggestion the arrows are on if they are on one.
                onAccepted: {
                    if (!webSuggestions.takePicked()) {
                        App.clearSuggestions()
                        App.searchYouTube()
                    }
                }
                // The list goes first, the words only after it.
                Keys.onEscapePressed: {
                    if (webSuggestions.opened) App.clearSuggestions()
                    else text = ""
                }
                Keys.onDownPressed: (event) => { event.accepted = webSuggestions.move(1) }
                Keys.onUpPressed: (event) => { event.accepted = webSuggestions.move(-1) }
                // Asked after a pause in the typing rather than at every
                // key, and only for what was typed, never for words the
                // box was given.
                onTextEdited: webSuggestTimer.restart()
                onActiveFocusChanged: if (!activeFocus) webSuggestLeave.restart()

                Timer {
                    id: webSuggestTimer
                    interval: 150
                    onTriggered: App.suggest("youtube", searchField.text)
                }
                // Leaving the box puts the list away, a moment later, so a
                // press on one of its rows lands first.
                Timer {
                    id: webSuggestLeave
                    interval: 200
                    onTriggered: if (!searchField.activeFocus) App.clearSuggestions()
                }

                SuggestionList {
                    id: webSuggestions
                    objectName: "webSuggestions"
                    field: searchField
                    where: "youtube"
                    onChosen: (words) => {
                        webSuggestTimer.stop()
                        App.clearSuggestions()
                        searchField.text = words
                        App.searchYouTube()
                    }
                }
            }

            Item { Layout.fillWidth: true }

            Label {
                id: statusLine
                objectName: "status"
                textFormat: Text.PlainText
                // Second to go, and the one thing here allowed to be
                // narrower than its text, so it is down to a sliver of a
                // line by the time it goes at all.
                visible: toolBar.host.width >= 943
                // News rather than a fact about the window, so it goes
                // once it has been read. It used to sit there for the
                // whole evening saying how many channels are followed,
                // which reads as something the bar is for.
                opacity: 0
                Behavior on opacity { NumberAnimation { duration: 400 } }
                // Named through the id. A bare `text` in a changed
                // handler reads as the signal's own injected parameter,
                // which Qt warns about and is on its way out.
                onTextChanged: {
                    if (statusLine.text !== "") {
                        statusLine.opacity = 1
                        statusRest.restart()
                    }
                }
                Timer {
                    id: statusRest
                    interval: 8000
                    onTriggered: statusLine.opacity = 0
                }
                text: App.status
                color: Theme.colors.textMuted
                font.pixelSize: 12
                elide: Text.ElideRight
                // The width owes nothing to the text. It used to be capped
                // at the label's own implicit width, which is a loop: the
                // cell is sized from the text, the text is elided to the
                // cell, and a pass that runs while those two disagree
                // leaves a line cut short with half the bar empty beside
                // it. A constant ceiling and a right edge cannot do that.
                horizontalAlignment: Text.AlignRight
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.maximumWidth: 460
            }

            Switch {
                objectName: "hideWatched"
                // Third to go.
                visible: toolBar.host.width >= 913
                text: "Hide watched"
                checked: App.hideWatched
                onToggled: App.setHideWatched(checked)
                contentItem: Label {
                    textFormat: Text.PlainText
                    text: parent.text
                    color: Theme.colors.textMuted
                    font.pixelSize: 12
                    leftPadding: parent.indicator.width + 6
                    verticalAlignment: Text.AlignVCenter
                }
            }

            // One button for whatever the open view can do, kept beside
            // Refresh so it is always in the same place rather than buried in
            // the middle of the bar.
            // A playlist being read again, beside the button that asked.
            // Only a playlist puts words here: the suggestions and the
            // history say it on their own row, beside their own button.
            // A playlist off a channel says it on its own row instead,
            // beside its Reverse and Keep.
            BusyWord {
                objectName: "viewActionReading"
                text: App.viewKind === "playlist" && !toolBar.playlistHasRow
                      && toolBar.host.width >= 568 ? App.pageReading : ""
            }

            // And while it is not being read, when it was and when opening
            // it reads it again by itself, so a press that reads nothing
            // says so rather than looking like one that has not got there.
            Label {
                objectName: "viewActionReadAt"
                textFormat: Text.PlainText
                visible: App.viewKind === "playlist" && !toolBar.playlistHasRow
                         && toolBar.host.width >= 568 && App.pageReading === "" && text !== ""
                text: App.playlistReadText
                color: Theme.colors.textMuted
                font.pixelSize: 12
            }

            // The age goes on with the clock while the page stays open,
            // in whichever row it is said.
            Timer {
                interval: 60000
                repeat: true
                running: App.viewKind === "playlist"
                onTriggered: App.tickPageReading()
            }

            FlatButton {
                objectName: "viewAction"
                // Fourth to go, and only below the narrowest window
                // anyone can drag to.
                visible: toolBar.host.viewActionText !== "" && toolBar.host.width >= 568
                text: toolBar.host.viewActionText
                onClicked: toolBar.host.doViewAction()
            }

            // The reminders, always here with or without one set, so what
            // stands beside it never moves.
            Item {
                id: bell
                objectName: "bell"
                implicitWidth: 28
                implicitHeight: 28

                Rectangle {
                    anchors.fill: parent
                    radius: 6
                    color: bellList.visible ? Theme.wash(Theme.colors.accent, 0.34)
                           : bellHover.hovered ? Theme.wash(Theme.colors.accent, 0.20)
                           : "transparent"
                }
                PlaceIcon {
                    anchors.centerIn: parent
                    name: "bell"
                    size: 19
                    filled: Reminders.count > 0
                    colour: Reminders.count > 0 ? Theme.colors.accent
                                                : Theme.colors.textMuted
                }
                Rectangle {
                    objectName: "bellCount"
                    // Only for something not seen yet. That any are
                    // set shows in the bell itself, which is filled.
                    visible: Reminders.news > 0
                    x: 15
                    y: -3
                    width: Math.max(15, howMany.implicitWidth + 8)
                    height: 15
                    radius: 7.5
                    color: Theme.colors.accent
                    border.width: 1
                    border.color: Theme.colors.surface

                    Text {
                        id: howMany
                        textFormat: Text.PlainText
                        anchors.centerIn: parent
                        text: Reminders.news
                        color: Theme.colors.badgeText
                        font.pixelSize: 9
                        font.bold: true
                    }
                }
                HoverHandler { id: bellHover }
                MouseArea {
                    objectName: "bellPress"
                    anchors.fill: parent
                    onClicked: {
                        if (bellList.visible) {
                            bellList.close()
                            return
                        }
                        bellList.open()
                        Reminders.looked()
                    }
                }

                BellList {
                    id: bellList
                    y: bell.height + 10
                    // Its right edge under that of Refresh, the end of the
                    // row.
                    x: refreshButton.x + refreshButton.width - bell.x - width
                    // It may have opened by itself, and been read then.
                    onClosed: Reminders.looked()
                    // Pressing the one that rings answers it as well.
                    onPlayRequested: (key) => {
                        bellList.close()
                        Reminders.gotIt(key)
                        App.watchCard(key)
                    }
                    onMenuRequested: (key, channelKey) => toolBar.host.askAboutCard(
                        key, channelKey, App.isWatched(key))
                }
            }

            FlatButton {
                id: refreshButton
                objectName: "refresh"
                // The one thing in the row that never goes.
                text: App.busy ? "Refreshing" : "Refresh"
                accent: true
                enabled: !App.busy
                onClicked: App.refresh()
            }
        }

        // Not a cell of the row but anchored to the right edge of the
        // bar, with the row stopping short of them.
        //
        // As the last cell they were the first thing lost: a row given
        // less width than its cells ask for holds them at that width all
        // the same and lets the remainder hang off its right end, which
        // for the last cell means off the edge of the window. Anchored
        // here their room is not the row's to spend.
        WindowControls {
            id: windowControls
            objectName: "windowControls"
            anchors.right: parent.right
            anchors.rightMargin: 14
            anchors.verticalCenter: parent.verticalCenter
            maximised: toolBar.host.visibility === Window.Maximized
            onMinimiseRequested: toolBar.host.showMinimized()
            onMaximiseRequested: toolBar.host.toggleMaximised()
            onCloseRequested: toolBar.host.close()
        }
    }
}
