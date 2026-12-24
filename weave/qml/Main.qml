import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Window

ApplicationWindow {
    id: root
    visible: true
    width: 1400
    height: 900
    minimumWidth: 760
    minimumHeight: 520
    title: App.viewKind === "channel" && App.channelInfo.title
           ? "Weave  ·  " + App.channelInfo.title : "Weave"
    color: Theme.colors.background

    // No bar from the system. The toolbar row below is the title bar, it
    // carries the window's own buttons, and the window is no taller for them.
    // The border goes with the bar, so the edges are drawn back in by
    // ResizeGrips.
    flags: Qt.Window | Qt.FramelessWindowHint

    ThemeBackground {
        id: windowGround
        objectName: "windowGround"
        anchors.fill: parent
        z: -1
    }

    // What the open view can do, if anything, shown as one button beside
    // Refresh.
    readonly property string viewActionText: {
        // Neither recommended nor history is here. Both have a button on the
        // page itself, where what it acts on is, since nobody read a button in
        // the bar as belonging to the page under it.
        if (App.viewKind === "playlist") return "Read it again"
        if (App.viewKind === "search") return App.searchScope === "youtube"
                                              ? "Search again" : "Search YouTube"
        // A press on a card in a box plays that one alone. This is all of it.
        if (App.viewKind === "box") return grid.count > 0 ? "Play all" : ""
        return ""
    }

    function doViewAction() {
        if (App.viewKind === "playlist") App.refreshPlaylist()
        else if (App.viewKind === "search") App.searchYouTube()
        else if (App.viewKind === "box") App.playBox()
    }

    // ---- walking between the halves of a page ----------------------------
    //
    // A tab that swaps the content in place gives no sense of having moved.
    // The page leaves the way you came from and the new one arrives from the
    // side you pressed, which is what the eye reads as a step sideways rather
    // than as the window blinking.
    //
    // Carried as a transform rather than as a margin or an anchor: a
    // translate costs nothing, while moving an anchored item re-lays out a
    // grid of cards on every frame of it.
    property real tabSlide: 0
    property real tabFade: 1
    // Held until the page is off the screen. The switch itself happens in the
    // middle of the animation, where nothing of either half is visible, so a
    // model being rebuilt is never seen.
    property var tabAct: null
    // How far the page travels. Measured against the window rather than
    // guessed: at 48 the movement read as a flicker, at 72 it reads as a step
    // sideways, and past about 100 it reads as slow.
    property real tabFrom: 72

    function switchTab(forward, act) {
        // A second press while one is running would leave the page parked off
        // to the side, so the first is finished before the second begins.
        if (tabWalk.running)
            tabWalk.complete()
        root.tabAct = act
        root.tabFrom = forward ? 72 : -72
        tabWalk.restart()
    }

    function chooseChannelTab(key) {
        if (key === App.channelTab)
            return
        var order = ["videos", "streams", "members", "playlists", "music"]
        root.switchTab(order.indexOf(key) > order.indexOf(App.channelTab),
                       function () { App.showChannelTab(key) })
    }

    function chooseGroupShows(key) {
        if (key === App.groupShows)
            return
        var order = ["all", "videos", "streams"]
        root.switchTab(order.indexOf(key) > order.indexOf(App.groupShows),
                       function () { App.showInGroup(key) })
    }

    // The shelves first, then the boxes in their order.
    function chooseMusicTab(boxId) {
        if (boxId === App.musicTab)
            return
        var order = [-1]
        var boxes = App.musicBoxes
        for (var i = 0; i < boxes.length; i++)
            order.push(boxes[i].id)
        root.switchTab(order.indexOf(boxId) > order.indexOf(App.musicTab),
                       function () { App.showMusicTab(boxId) })
    }

    function chooseHistoryHalf(music) {
        if (music === App.historyShowsMusic)
            return
        root.switchTab(music, function () { App.showMusicInHistory(music) })
    }

    // ---- arriving on another page ---------------------------------------
    //
    // Walking between the halves of one page is a step sideways. Arriving
    // somewhere else is not: the page you asked for comes up from below and
    // settles, which is what every window does that wants a change of place
    // to read as one.
    //
    // Driven by the bridge's own arrival rather than by the presses that
    // cause it, so every way of getting somewhere is carried, including the
    // ones nothing in this file knows about.
    property real pageRise: 0
    property real pageFade: 1

    Connections {
        target: App
        function onViewArrived() { pageWalk.restart() }
    }

    SequentialAnimation {
        id: pageWalk

        PropertyAction { target: root; property: "pageRise"; value: 26 }
        PropertyAction { target: root; property: "pageFade"; value: 0 }

        ParallelAnimation {
            NumberAnimation {
                target: root; property: "pageRise"; to: 0
                duration: 190; easing.type: Easing.OutCubic
            }
            NumberAnimation { target: root; property: "pageFade"; to: 1; duration: 190 }
        }
    }

    SequentialAnimation {
        id: tabWalk

        ParallelAnimation {
            NumberAnimation {
                target: root; property: "tabSlide"; to: -root.tabFrom
                duration: 140; easing.type: Easing.InCubic
            }
            NumberAnimation { target: root; property: "tabFade"; to: 0; duration: 140 }
        }

        ScriptAction {
            script: {
                if (root.tabAct)
                    root.tabAct()
                root.tabAct = null
                // Put down on the far side, ready to be carried in.
                root.tabSlide = root.tabFrom
            }
        }

        ParallelAnimation {
            NumberAnimation {
                target: root; property: "tabSlide"; to: 0
                duration: 190; easing.type: Easing.OutCubic
            }
            NumberAnimation { target: root; property: "tabFade"; to: 1; duration: 190 }
        }
    }

    // Which video the context menu is acting on.
    property string menuKey: ""
    property string menuChannelKey: ""
    property bool menuWatched: false
    // A stream that has not begun, and one a reminder is set on.
    property bool menuAnnounced: false
    property bool menuReminded: false

    // The menu of a card, from the card itself or from the picture of what is
    // playing in the panel, which is the same video.
    function askAboutCard(key, channelKey, watched) {
        root.menuKey = key
        root.menuChannelKey = channelKey
        root.menuWatched = watched
        root.menuAnnounced = App.isAnnounced(key)
        root.menuReminded = Reminders.isSet(key)
        cardMusicBoxMenu.holding = App.cardSongBoxes(key)
        cardVideoBoxMenu.holding = App.boxesHolding(key)
        cardGroupMenu.holding = App.groupsHolding(channelKey)
        videoMenu.popup()
    }

    // The name popup serves boxes and groups alike, so it carries which of
    // the two it is acting on. The key is the video for a box and the channel
    // for a group, and is empty when the popup was opened from the sidebar
    // rather than from something being filed.
    property string namingKind: "box"
    property int namingId: -1
    property string namingKey: ""
    // A song waiting for the box being named, as where it was pressed and
    // which one: {where, first, second}. Null for a box made empty.
    property var namingSong: null

    // The key that opens one of the pages at the top of the sidebar.
    function keyOf(kind) {
        var at = App.places.indexOf(kind)
        return at >= 0 ? "Ctrl+" + (at + 1) : ""
    }

    // Keeps a newly selected sidebar row on screen once the list is longer
    // than the sidebar.
    function revealRow(item) {
        var top = item.mapToItem(sidebarColumn, 0, 0).y
        var bottom = top + item.height
        if (top < sidebarFlick.contentY)
            sidebarFlick.contentY = Math.max(0, top)
        else if (bottom > sidebarFlick.contentY + sidebarFlick.height)
            sidebarFlick.contentY = bottom - sidebarFlick.height
    }

    function askForName(kind, id, key, current) {
        root.namingSong = null
        root.namingKind = kind
        root.namingId = id
        root.namingKey = key
        nameField.text = current
        namePopup.open()
        nameField.forceActiveFocus()
        nameField.selectAll()
    }

    // A new box of songs, with the song it was asked for from going straight
    // into it, or empty when it was asked for on its own.
    function askForMusicBox(song) {
        root.askForName("musicbox", -1, "", "")
        root.namingSong = song
    }

    // Opens the tick list of groups for one channel, from wherever a channel
    // is on screen.
    function askForGroups(channelKey) {
        if (!channelKey)
            return
        channelGroupMenu.key = channelKey
        channelGroupMenu.holding = App.groupsHolding(channelKey)
        channelGroupMenu.popup()
    }

    // A panel over a gradient is translucent, otherwise the bars would cover
    // the corner the light comes from and the wash would never be seen.
    // A pale bar keeps more of itself, or the colour of the gradient
    // shows through it and the dark text on it stops being readable.
    readonly property real panelOpacity: Theme.washed ? (Theme.light ? 0.9 : 0.62) : 1.0
    // The role arrives as text, so it is read as a colour before its parts
    // are asked for. Reading r, g and b off the text gives nothing, and a
    // colour built from nothing is black, which is what every translucent bar
    // in a theme with a gradient had quietly become.
    function panelColour(role) {
        var colour = Qt.color(role)
        return Qt.rgba(colour.r, colour.g, colour.b, root.panelOpacity)
    }

    // ---- the window itself -----------------------------------------------

    // Maximised and full screen are the two states whose size is the screen's
    // rather than the window's own. Anything else, including the moment
    // before the window is first shown, counts as the ordinary state whose
    // shape is worth remembering.
    readonly property bool windowed: visibility !== Window.Maximized
                                     && visibility !== Window.FullScreen
                                     && visibility !== Window.Minimized

    // ---- the picture, filling the screen ---------------------------------
    //
    // The SAME window, made bigger. Not a second one: a fullscreen Window of
    // its own is a new scene with a new graphics context, which destroys the
    // video surface's renderer and asks mpv for a second render context, and
    // mpv refuses a second one. Here the surface never moves and never hides,
    // and the whole cost at the toggle is one framebuffer built at the new
    // size, which is what an ordinary window resize already does.
    //
    // Nothing is hidden to make room either. The page is over every view
    // already, so filling the window covers the sidebar, the live bar and the
    // banner without touching any of them. Only the toolbar is outside the
    // window's content and has to be told, and only the bar stays over the
    // page, which is what it is for.
    readonly property bool cinema: (App.viewKind === "nowplaying" || App.viewKind === "watching")
                                   && visibility === Window.FullScreen
    // Which of the two pages fills it. Each page and its slot follow their
    // own, so the one that is away never lays itself out for a screen it is
    // not on.
    readonly property bool musicCinema: cinema && App.viewKind === "nowplaying"
    readonly property bool watchCinema: cinema && App.viewKind === "watching"

    // What to go back to. A window that was maximised before must not come
    // back merely normal, and the compositor does not remember it for us.
    property int shapeBefore: Window.Windowed

    function enterCinema() {
        if ((App.viewKind !== "nowplaying" && App.viewKind !== "watching")
                || root.visibility === Window.FullScreen)
            return
        root.shapeBefore = root.visibility
        root.showFullScreen()
    }

    function leaveCinema() {
        if (root.visibility !== Window.FullScreen)
            return
        if (root.shapeBefore === Window.Maximized)
            root.showMaximized()
        else
            root.showNormal()
    }

    function toggleCinema() {
        if (root.visibility === Window.FullScreen)
            root.leaveCinema()
        else
            root.enterCinema()
    }

    // Leaving the page leaves the screen. Otherwise Escape would close the
    // page behind a window still filling the screen with the feed in it.
    onCinemaChanged: root.wakeChrome()
    Connections {
        target: App
        // viewKind is reported by viewChanged, which every view change raises.
        function onViewChanged() {
            if (App.viewKind !== "nowplaying" && App.viewKind !== "watching")
                root.leaveCinema()
        }
    }

    // Whether the bar and the corner button are up. Movement brings them
    // back and stillness takes them away again, which is what every player
    // does, and what makes a picture filling the screen a picture rather than
    // a picture with a bar across it.
    property bool chromeAwake: true

    function wakeChrome() {
        root.chromeAwake = true
        if (root.cinema)
            chromeNap.restart()
        else
            chromeNap.stop()
    }

    Timer {
        id: chromeNap
        objectName: "chromeNap"
        interval: 2600
        // Never while the pointer is resting on the bar itself. Taking it
        // away from under the hand is the one time it is certainly wanted.
        running: false
        onTriggered: {
            if (barHover.hovered)
                chromeNap.restart()
            else
                root.chromeAwake = false
        }
    }

    // The shape to come back to. The geometry is stored on the way out by
    // reading the window, so a window closed while maximised would be
    // remembered as the size of the screen and could never be got back to its
    // own shape again. These follow the window only while it has its own
    // shape, and are put back before the window is read.
    property int restoredWidth: 0
    property int restoredHeight: 0
    property int restoredX: 0
    property int restoredY: 0

    function rememberShape() {
        if (!root.windowed)
            return
        root.restoredWidth = root.width
        root.restoredHeight = root.height
        root.restoredX = root.x
        root.restoredY = root.y
    }

    onWidthChanged: root.rememberShape()
    onHeightChanged: root.rememberShape()
    onXChanged: root.rememberShape()
    onYChanged: root.rememberShape()
    Component.onCompleted: root.rememberShape()

    function toggleMaximised() {
        if (root.visibility === Window.Maximized) {
            root.showNormal()
        } else {
            // Taken here rather than left to the change above, because the
            // order in which a compositor reports the new state and the new
            // size is its own business, and a size that arrives first would
            // be remembered as the shape to come back to.
            root.rememberShape()
            root.showMaximized()
        }
    }

    // Set once the window is on its way out, so stepping out of maximised
    // does not turn into a loop of refused closes.
    property bool leaving: false

    // Closing while maximised is refused once. The window steps back to its
    // own shape first, the compositor is given a moment to hand that shape
    // back, and only then does the close go through, so what is stored is the
    // shape to come back to and not the screen.
    onClosing: function (close) {
        if (root.windowed || root.leaving)
            return
        close.accepted = false
        root.leaving = true
        root.showNormal()
        leaveTimer.start()
    }

    Timer {
        id: leaveTimer
        objectName: "leaveTimer"
        interval: 120
        onTriggered: root.close()
    }

    // A quit that never went through the window at all, such as the last
    // window closing from elsewhere, leaves no chance to wait for the
    // compositor. The remembered shape is written straight back instead,
    // which is right wherever a geometry change takes effect at once.
    Connections {
        target: Qt.application
        function onAboutToQuit() {
            if (root.windowed)
                return
            root.showNormal()
            root.x = root.restoredX
            root.y = root.restoredY
            root.width = root.restoredWidth
            root.height = root.restoredHeight
        }
    }

    // The window's edges, over everything, so a corner is a corner whatever
    // happens to be drawn under it.
    ResizeGrips {
        id: resizeGrips
        objectName: "resizeGrips"
        target: root
        parent: Overlay.overlay
        anchors.fill: parent
        // A screen has no edges to take hold of, and these sit over
        // everything, so they would take the presses meant for the picture.
        visible: !root.cinema
    }

    header: ToolBar {
        id: toolBar
        objectName: "toolBar"
        // The one piece of chrome the page cannot simply cover, because a
        // window's header is not inside its content. Hidden gives the room
        // back rather than leaving a band of nothing.
        visible: !root.cinema
        background: Rectangle {
            color: root.panelColour(Theme.colors.surface)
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
                    onActiveChanged: if (active) root.startSystemMove()
                }

                TapHandler {
                    objectName: "titleTapHandler"
                    gesturePolicy: TapHandler.DragThreshold
                    onDoubleTapped: root.toggleMaximised()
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
                    onActiveChanged: if (active) root.letGoOfTyping(point.scenePosition)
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
                    visible: root.width >= 1013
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
                    visible: root.width >= 400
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
                    visible: root.width >= 943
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
                    visible: root.width >= 913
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
                    text: App.viewKind === "playlist" && !viewBar.onPlaylist
                          && root.width >= 568 ? App.pageReading : ""
                }

                // And while it is not being read, when it was and when opening
                // it reads it again by itself, so a press that reads nothing
                // says so rather than looking like one that has not got there.
                Label {
                    objectName: "viewActionReadAt"
                    textFormat: Text.PlainText
                    visible: App.viewKind === "playlist" && !viewBar.onPlaylist
                             && root.width >= 568 && App.pageReading === "" && text !== ""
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
                    visible: root.viewActionText !== "" && root.width >= 568
                    text: root.viewActionText
                    onClicked: root.doViewAction()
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
                        onMenuRequested: (key, channelKey) => root.askAboutCard(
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
                maximised: root.visibility === Window.Maximized
                onMinimiseRequested: root.showMinimized()
                onMaximiseRequested: root.toggleMaximised()
                onCloseRequested: root.close()
            }
        }
    }

    // A source that fails silently is the failure mode this whole application
    // has to guard against, so problems are visible here rather than only in
    // the settings.
    Rectangle {
        id: banner
        // What is on the banner is what somebody can act on. A feed that did
        // not answer is not that, and it says so on How things are instead,
        // with a dot beside that row in the panel.
        visible: App.loudProblems.length > 0
        anchors.top: parent.top
        width: parent.width
        height: visible ? 32 : 0
        color: Theme.colors.surfaceRaised
        z: 3

        Label {
            textFormat: Text.PlainText
            anchors.fill: parent
            anchors.leftMargin: 14
            anchors.rightMargin: 12
            verticalAlignment: Text.AlignVCenter
            text: App.loudProblems.length + " problem"
                  + (App.loudProblems.length === 1 ? "" : "s") + "  ·  "
                  + App.loudProblems[App.loudProblems.length - 1]
            color: Theme.colors.error
            font.pixelSize: 12
            elide: Text.ElideRight
        }
    }

    MiniPlayer {
        id: miniPlayer
        objectName: "miniPlayer"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        // Over the Now playing page, which is what makes that page come out
        // from behind the bar rather than over it. It shares this with
        // nothing: the banner is at the other end of the window and the
        // notices and the menus are higher still.
        z: 4
        // The same bar, over the picture, when the picture fills the screen.
        // Not a second one built for the occasion: everything wanted there is
        // already here, the timeline, the volume and the queue among it, and
        // two of them would have drifted apart the first time either grew.
        //
        // Asked for by name rather than by writing this item's visible from
        // out here. Whether the bar is there at all is the bar's own rule --
        // it is there once something is queued -- and setting visible here
        // replaced that rule outright, which put a bar across the bottom of
        // every view with nothing playing.
        dimmed: root.watchCinema || (root.musicCinema && !root.chromeAwake)

        // Keeps itself up while the pointer is on it. Asked by the timer
        // rather than acted on here, so resting on the bar and moving over it
        // come to the same thing.
        HoverHandler { id: barHover }
        onSaveQueueRequested: root.askForName("queuebox", -1, "", "")
    }

    // ---- sidebar ---------------------------------------------------------

    Rectangle {
        id: sidebar
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: miniPlayer.top
        anchors.topMargin: banner.height
        width: 214
        // Over the content rather than under it. Nothing overlaps at rest,
        // but a page walking between two tabs travels sideways, and it has to
        // pass behind this panel rather than across it. Still under the Now
        // playing page, which covers the panel on purpose when the picture
        // fills the screen.
        z: 1
        color: root.panelColour(Theme.colors.surface)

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
                onActiveChanged: if (active) root.startSystemMove()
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
                label: App.groups.length > 0 ? App.groups[0].name : ""
                count: App.groups.length > 0 ? App.groups[0].unwatched : 0
                hint: root.keyOf("all")
                selected: App.sidebarKind === "all"
                onActivated: App.selectGroup(-1)
                // Not a group anyone made, so all its menu has is who is in it.
                onContextRequested: {
                    groupMenu.groupId = -1
                    groupMenu.groupName = label
                    groupMenu.popup()
                }
            }

            SidebarRow {
                objectName: "recommendedRow"
                width: sidebarPlaces.width
                icon: "recommended"
                label: "Recommended"
                hint: root.keyOf("recommended")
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
                hint: root.keyOf("companion")
                selected: App.sidebarKind === "companion"
                onActivated: App.showCompanion()
            }

            SidebarRow {
                objectName: "historyRow"
                width: sidebarPlaces.width
                icon: "history"
                label: "History"
                hint: root.keyOf("history")
                selected: App.sidebarKind === "history"
                onActivated: App.showHistory()
            }

            SidebarRow {
                objectName: "musicRow"
                width: sidebarPlaces.width
                icon: "music"
                label: "Music"
                hint: root.keyOf("music")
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
                hint: root.keyOf("watching")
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
                    onAction: channelsMenu.popup(channelsHeading, 0, channelsHeading.height)
                }

                Repeater {
                    // Without the first, which is the feed and has its row at
                    // the top of the panel.
                    model: App.groups.filter(group => group.id >= 0)
                    SidebarRow {
                        width: sidebarColumn.width
                        label: modelData.name
                        count: modelData.unwatched
                        selected: App.sidebarKind === "group" && App.sidebarId === modelData.id
                        onActivated: App.selectGroup(modelData.id)
                        onRevealRequested: root.revealRow(this)
                        onContextRequested: {
                            groupMenu.groupId = modelData.id
                            groupMenu.groupName = modelData.name
                            groupMenu.popup()
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    visible: App.groups.length <= 1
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
                    onAction: root.askForName("box", -1, "", "")
                }

                Repeater {
                    model: App.boxes
                    SidebarRow {
                        width: sidebarColumn.width
                        label: modelData.name
                        count: modelData.items
                        selected: App.sidebarKind === "box" && App.sidebarId === modelData.id
                        onActivated: App.selectBox(modelData.id)
                        onRevealRequested: root.revealRow(this)
                        onContextRequested: {
                            boxMenu.boxId = modelData.id
                            boxMenu.boxName = modelData.name
                            boxMenu.popup()
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    visible: App.boxes.length === 0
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
                    onAction: playlistMenu.popup()
                }

                Repeater {
                    model: App.playlists
                    SidebarRow {
                        width: sidebarColumn.width
                        label: modelData.title
                        count: modelData.items
                        selected: App.sidebarKind === "playlist" && App.sidebarPlaylist === modelData.ext_id
                        onActivated: App.selectPlaylist(modelData.ext_id)
                        onRevealRequested: root.revealRow(this)
                        onContextRequested: {
                            playlistRowMenu.playlistId = modelData.ext_id
                            playlistRowMenu.playlistName = modelData.title
                            playlistRowMenu.isMusic = modelData.is_music === 1
                            playlistRowMenu.popup()
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    visible: App.playlists.length === 0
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
                Item { width: 1; height: App.keptPlaylists.length > 0 ? 10 : 0 }

                SidebarHeading {
                    id: keptHeading
                    objectName: "keptHeading"
                    visible: App.keptPlaylists.length > 0
                    height: visible ? implicitHeight : 0
                    text: "Linked playlists"
                    // The same one action as your own list above, and for the
                    // same reason: a list is ordered and pruned somewhere
                    // other than in a menu of every entry.
                    actionText: "\u22ef"
                    onAction: keptChooser.open()
                }

                Repeater {
                    model: App.keptPlaylists
                    SidebarRow {
                        width: sidebarColumn.width
                        label: modelData.title
                        count: modelData.items
                        selected: App.sidebarKind === "playlist"
                                  && App.sidebarPlaylist === modelData.ext_id
                        onActivated: App.selectPlaylist(modelData.ext_id)
                        onRevealRequested: root.revealRow(this)
                        onContextRequested: {
                            keptPlaylistMenu.playlistId = modelData.ext_id
                            keptPlaylistMenu.playlistName = modelData.title
                            keptPlaylistMenu.popup()
                        }
                    }
                }

            }
        }
    }

    // ---- content ---------------------------------------------------------

    LiveBar {
        id: liveBar
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: banner.height
    }

    ChannelHeader {
        id: channelHeader
        objectName: "channelHeader"
        anchors.left: sidebar.right
        // The panel is drawn over this view, so step aside for it the way the
        // grid does rather than running underneath it. The banner is the
        // widest thing in the window and it was the one piece still doing so.
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        info: App.channelInfo
        visible: App.viewKind === "channel"
        // Walk the history if there is any, so the button does what its
        // label promises. Falling back to the feed keeps it working on the
        // very first view, where there is nothing behind it yet.
        onCloseRequested: App.canGoBack ? App.goBack() : App.selectGroup(-1)
        onGroupsRequested: root.askForGroups(App.channelInfo.key)
    }

    DetailPanel {
        id: detailPanel
        objectName: "detailPanel"
        // The other edge a page walks past. See the sidebar above.
        z: 1
        anchors.right: parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
        restingWidth: App.panelWidth
        // A stream has a card in the bar rather than in the grid, and the menu
        // that goes with it.
        onCardMenuRequested: {
            var shown = App.detail
            if (shown.key.startsWith("twitch:"))
                liveBar.askAboutStream(shown.key, shown.isHidden === true)
            else
                root.askAboutCard(shown.key, shown.channelKey, shown.watched)
        }
        visible: App.detailOpen && App.viewKind !== "music"
                 && App.viewKind !== "nowplaying" && App.viewKind !== "watching"
                 && App.viewKind !== "companion"
    }

    MusicView {
        id: musicView
        // Arrives like every other page. What moves is the body it lends,
        // inside a page that clips, so nothing reaches the bars.
        Translate { id: musicShift; y: root.pageRise }
        Component.onCompleted: musicView.body.transform = [musicShift]
        opacity: root.pageFade
        objectName: "musicView"
        visible: App.viewKind === "music"
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
        onNewBoxRequested: (song) => root.askForMusicBox(song)
        slide: root.tabSlide
        fade: root.tabFade
        onTabRequested: (boxId) => root.chooseMusicTab(boxId)
    }

    CompanionView {
        id: companionView
        objectName: "companionView"
        Translate { id: companionShift; y: root.pageRise }
        Component.onCompleted: companionView.body.transform = [companionShift]
        opacity: root.pageFade
        visible: App.viewKind === "companion"
        clip: true
        anchors.left: sidebar.right
        anchors.right: parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
        onCardMenuRequested: (index, key) => root.askAboutTile("mpv", index, key)
        onQueueMenuRequested: (key) => root.askAboutQueueEntry(key)
        onSaveQueueRequested: root.askForName("mpvbox", -1, "", "")
    }

    DebugView {
        id: debugView
        Translate { id: debugShift; y: root.pageRise }
        Component.onCompleted: debugView.scrolls.contentItem.transform = [debugShift]
        opacity: root.pageFade
        objectName: "debugView"
        visible: App.viewKind === "debug"
        anchors.left: sidebar.right
        // The panel is drawn over this view, so step aside for it the way the
        // grid does rather than running underneath it.
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
    }

    // Both pages are a column of rows rather than a grid of cards, and both
    // scrolled at whatever a Flickable does by itself, which is a third of
    // what a notch moves anywhere else in the window.
    SmoothScroll {
        flickable: debugView.scrolls
        step: grid.cellHeight * App.scrollRowsPerNotch
    }

    SettingsView {
        id: settingsView
        objectName: "settingsView"
        Translate { id: settingsShift; y: root.pageRise }
        Component.onCompleted: settingsView.scrolls.contentItem.transform = [settingsShift]
        opacity: root.pageFade
        visible: App.viewKind === "settings"
        anchors.left: sidebar.right
        // The panel is drawn over this view, so step aside for it the way the
        // grid does rather than running underneath it.
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
        onPlaylistsRequested: playlistChooser.open()
        onHiddenRequested: hiddenVideosWindow.open()
    }

    SmoothScroll {
        flickable: settingsView.scrolls
        step: grid.cellHeight * App.scrollRowsPerNotch
    }

    MusicSettingsView {
        id: musicSettingsView
        objectName: "musicSettingsView"
        Translate { id: musicSettingsShift; y: root.pageRise }
        Component.onCompleted: musicSettingsView.scrolls.contentItem.transform = [musicSettingsShift]
        opacity: root.pageFade
        visible: App.viewKind === "musicSettings"
        anchors.left: sidebar.right
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        anchors.top: liveBar.visible ? liveBar.bottom : parent.top
        anchors.topMargin: liveBar.visible ? 0 : banner.height
        anchors.bottom: miniPlayer.top
        onNewBoxRequested: root.askForMusicBox(null)
        onRenameRequested: (boxId, name) => root.askForName("musicbox", boxId, "", name)
        onDeleteRequested: (boxId, name) => confirmDelete.ask("musicbox", boxId, name)
        onPlaylistRequested: (boxId, name, count) => makePlaylist.ask(boxId, name, count)
        onFromPlaylistRequested: playlistToBox.pick()
    }

    SmoothScroll {
        flickable: musicSettingsView.scrolls
        step: grid.cellHeight * App.scrollRowsPerNotch
    }

    // The page slides up out of the music bar and drops back into it. The
    // sliding is done with a transform rather than by moving the item, so
    // nothing is laid out again on the way and whatever is drawn inside it,
    // a video among other things later, is only offset while it travels.
    //
    // This wrapper is what clips it. Without one the page is drawn over the
    // music bar and past the bottom of the window for the length of the
    // animation, which is the opposite of coming out from behind the bar.
    Item {
        id: nowPlayingSlot
        objectName: "nowPlayingSlot"
        clip: true
        // Over every view and over the detail panel, under the music bar.
        //
        // Stated rather than left to the order these are written in, which is
        // what it used to rest on and got wrong: the grid, a channel's
        // playlists and a channel's music are all written after this, so they
        // were drawn over the page. It showed on the way down, where the view
        // underneath is visible again from the first frame of the movement
        // while the page is still travelling, so the page slid away behind
        // the cards and only landed in front of them. The panel would have
        // done the same on the right, for the same reason.
        z: 3
        // Out of the scene only until the page has been opened for the first
        // time. Before then the page has no height yet and would be drawn at
        // the top of the window for a frame; after then it stays, because
        // taking it out again destroys the video surface's renderer and
        // rebuilding that is what the movement was catching on.
        visible: nowPlayingPage.everShown
        // Left visible always, and empty when the page is away. Binding this
        // to the page's own visible deadlocks the two of them, because a Qt
        // Quick child of an invisible parent reports itself invisible as well,
        // so each one held the other down and the page never appeared.
        // The whole window when the screen is filled, which is what covers
        // the sidebar, the live bar and the banner without any of them being
        // told anything. The bar is the one thing left over it, on purpose.
        anchors.left: root.musicCinema ? parent.left : sidebar.right
        anchors.right: parent.right
        anchors.top: root.musicCinema || !liveBar.visible ? parent.top : liveBar.bottom
        anchors.topMargin: root.musicCinema || liveBar.visible ? 0 : banner.height
        anchors.bottom: root.musicCinema ? parent.bottom : miniPlayer.top

        // Movement anywhere over the picture brings the bar back. A handler
        // rather than a covering area, because an area over the whole page
        // would take the presses that belong to the picture under it.
        //
        // Movement means the POINTER moved, which is not what the signal
        // means. It is raised whenever anything about the point changes, and
        // the point is reported relative to this item as well, so a layout
        // settling under a pointer that has not stirred raises it too and the
        // bar would never go away. The place on the screen is the only part
        // of it that says the hand moved.
        HoverHandler {
            id: pointerWatch
            enabled: root.musicCinema
            property point wasAt: Qt.point(-1, -1)
            onPointChanged: {
                if (point.scenePosition.x === pointerWatch.wasAt.x
                        && point.scenePosition.y === pointerWatch.wasAt.y)
                    return
                pointerWatch.wasAt = point.scenePosition
                root.wakeChrome()
            }
        }

        // The panel is hidden while this is open, so the page takes the width
        // rather than leaving a band for something that is not drawn.
        NowPlaying {
            id: nowPlayingPage
            objectName: "nowPlayingPage"
            anchors.fill: parent
            // Handed down. A component in its own file cannot see an id
            // declared in this one.
            cinema: root.musicCinema
            chromeAwake: root.chromeAwake
            barRoom: miniPlayer.visible ? miniPlayer.height : 0
            // The page paints the window's own ground under itself, held
            // still against the window while it travels, so it needs to know
            // where in the window it sits and how big that ground is.
            groundX: nowPlayingSlot.x
            groundY: nowPlayingSlot.y
            groundWidth: windowGround.width
            groundHeight: windowGround.height
            onFullscreenToggled: root.toggleCinema()
            onSaveQueueRequested: root.askForName("queuebox", -1, "", "")
            onCardMenuRequested: (index, key) => root.askAboutTile("music", index, key)
            onQueueMenuRequested: (key) => root.askAboutQueueEntry(key)
        }
    }

    // The page a video plays on, when videos play in the window. Placed and
    // layered exactly as the music page is, for the same reasons; when the
    // screen is filled the music bar goes away rather than lying over it, since
    // the video has controls of its own.
    Item {
        id: watchSlot
        objectName: "watchSlot"
        clip: true
        z: 3
        visible: watchPage.everShown
        anchors.left: root.watchCinema ? parent.left : sidebar.right
        anchors.right: parent.right
        anchors.top: root.watchCinema || !liveBar.visible ? parent.top : liveBar.bottom
        anchors.topMargin: root.watchCinema || liveBar.visible ? 0 : banner.height
        anchors.bottom: root.watchCinema || !miniPlayer.visible ? parent.bottom : miniPlayer.top

        HoverHandler {
            id: watchPointer
            enabled: root.watchCinema
            property point wasAt: Qt.point(-1, -1)
            onPointChanged: {
                if (point.scenePosition.x === watchPointer.wasAt.x
                        && point.scenePosition.y === watchPointer.wasAt.y)
                    return
                watchPointer.wasAt = point.scenePosition
                root.wakeChrome()
            }
        }

        WatchPage {
            id: watchPage
            objectName: "watchPage"
            anchors.fill: parent
            cinema: root.watchCinema
            chromeAwake: root.chromeAwake
            barRoom: 0
            groundX: watchSlot.x
            groundY: watchSlot.y
            groundWidth: windowGround.width
            groundHeight: windowGround.height
            onFullscreenToggled: root.toggleCinema()
            onCardMenuRequested: (key) => root.askAboutQueueEntry(key)
            onQueueMenuRequested: (key) => root.askAboutQueueEntry(key)
            onTileMenuRequested: (index, key) => root.askAboutTile("watch", index, key)
            cornerHolder: videoCorner
        }
    }

    // Where the picture of the video playing waits while the rest of the
    // window is browsed: small in the bottom right of the middle, over every
    // view and page and beside the panel, above the bar. The page lends its
    // own picture to it rather than a second one being made.
    Item {
        id: videoCorner
        objectName: "videoCorner"
        // Over the pages, which are at 3, and under the bar, which is at 4.
        z: 3.5
        readonly property bool wanted: Video.hasQueue && !Video.ended
                                       && App.viewKind !== "watching" && !root.cinema
        visible: wanted
        // As wide as it was last made, by its edges, and smaller where the
        // middle has no room for that, down to a size still worth watching.
        // Always the shape of a picture.
        readonly property real room: (detailPanel.visible ? detailPanel.x : parent.width)
                                     - (sidebar.x + sidebar.width) - 46
        readonly property real tallRoom: (miniPlayer.visible ? miniPlayer.y : parent.height)
                                         - watchSlot.y - 32
        function fit(wanted) {
            return Math.round(Math.max(144, Math.min(wanted, room, tallRoom * 16 / 9)))
        }
        width: fit(Video.cornerWidth)
        height: Math.round(width * 9 / 16)
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        anchors.bottom: miniPlayer.visible ? miniPlayer.top : parent.bottom
        // Clear of the scroll bar of the view beside the panel.
        anchors.rightMargin: 30
        anchors.bottomMargin: 16
    }

    // Ctrl and a number for each of the pages at the top of the sidebar, in the
    // order they are drawn. Not over a picture that fills the screen, where
    // the panel they belong to is not there either.
    Instantiator {
        model: 6
        delegate: Shortcut {
            required property int index
            sequence: "Ctrl+" + (index + 1)
            enabled: !root.cinema
            onActivated: App.openPlace(index + 1)
        }
    }

    // The keys of a player, on the page a video plays on. Not while something
    // is being typed into, where every one of them is a letter or a caret.
    Shortcut {
        sequence: "Escape"
        enabled: App.viewKind === "watching"
        onActivated: {
            if (root.cinema)
                root.leaveCinema()
            else
                App.closeWatching()
        }
    }
    Shortcut {
        sequence: "F"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: root.toggleCinema()
    }
    Shortcut {
        sequence: "Space"
        enabled: App.viewKind === "watching" && Video.hasQueue && !Video.waiting
                 && !root.typingSomewhere
        onActivated: Video.toggle()
    }
    Shortcut {
        sequence: "Left"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.nudgeSeek(-1)
    }
    Shortcut {
        sequence: "Right"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.nudgeSeek(1)
    }
    Shortcut {
        sequence: "Up"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.nudgeVolume(1)
    }
    Shortcut {
        sequence: "Down"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.nudgeVolume(-1)
    }
    Shortcut {
        sequence: "M"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.toggleMute()
    }
    // A reminder that rings opens its list by itself. Not over a video that
    // fills the screen: a small box says it there, and the desktop, and the
    // list is waiting when the screen is left. The window is never pulled to
    // the front.
    property bool bellWaiting: false
    function showBell() {
        if (root.visibility === Window.FullScreen) {
            root.bellWaiting = true
            return
        }
        root.bellWaiting = false
        bellList.open()
        bellList.showFirst()
    }
    onVisibilityChanged: {
        if (root.visibility === Window.FullScreen)
            return
        saidBox.drop()
        if (root.bellWaiting)
            root.showBell()
    }
    SaidBox {
        id: saidBox
        objectName: "saidBox"
        // Over the page that fills the screen and everything on it.
        z: 60
        unit: parent.height / 1080
    }
    Connections {
        target: App
        function onSaidOverPicture(heading, words) {
            if (root.visibility === Window.FullScreen)
                saidBox.say(heading, words)
        }
    }
    Connections {
        target: Reminders
        function onRang() { root.showBell() }
        // Answered from the desktop, and then there is nothing left to show
        // for it once the screen is left.
        function onChanged() { if (!Reminders.ringing) root.bellWaiting = false }
    }
    // The list stays while a menu opened from it is up, and a moment longer,
    // since the press that closes the menu is a press outside the list too.
    Binding { target: bellList; property: "menuOpen"; value: videoMenu.visible || bellHeld.running }
    Timer { id: bellHeld; interval: 250 }
    Connections {
        target: videoMenu
        function onVisibleChanged() { if (!videoMenu.visible) bellHeld.restart() }
    }

    Shortcut {
        sequence: "N"
        enabled: App.viewKind === "watching" && !root.typingSomewhere
        onActivated: Video.next()
    }
    // Where the chat shows while the picture fills the screen.
    Shortcut {
        sequence: "F10"
        enabled: App.viewKind === "watching" && Chat.available
        onActivated: Chat.cycleFullMode()
    }

    // Out of the page and back where you were, with the music still playing.
    // Bound to the page alone, so that everywhere else Escape still belongs to
    // whatever popup is open.
    Shortcut {
        sequence: "Escape"
        enabled: App.viewKind === "nowplaying"
        // One step at a time. Escape out of a filled screen straight out of
        // the page would leave a window still filling the screen with the
        // feed in it.
        onActivated: {
            if (root.cinema)
                root.leaveCinema()
            else
                App.closeNowPlaying()
        }
    }

    // The key every player uses for it, and the one somebody tries first.
    // Not while something is being typed into, where an f is an f.
    Shortcut {
        sequence: "F"
        enabled: App.viewKind === "nowplaying" && !root.typingSomewhere
        onActivated: root.toggleCinema()
    }

    // Whether the focus is in something being typed into. Asked of the item
    // that holds the focus rather than by naming every box in the window:
    // there are boxes on the settings page, in the music view, over a group
    // and in the theme maker, and a list of them is a list that goes stale.
    // A text field is anything carrying a caret and a selection, which is
    // true of every one of them and of nothing else here.
    readonly property bool typingSomewhere: {
        var item = root.activeFocusItem
        return item !== null && item !== undefined
               && item.hasOwnProperty("cursorPosition")
               && item.hasOwnProperty("selectedText")
    }

    // Space stops and starts the music wherever you are. Reaching for the bar
    // is the one thing done often enough to be worth a key of its own, and it
    // is the key every player uses for it.
    //
    // Not while something is being typed into, where the space bar is a space,
    // and not while there is no music, where it would swallow the key from
    // whatever else might want it and do nothing visible in return.
    Shortcut {
        sequence: "Space"
        enabled: Audio.hasQueue && !root.typingSomewhere
                 && (App.viewKind !== "watching" || Video.waiting)
        onActivated: Audio.toggle()
    }

    // The row above the cards, for the two views that have one. Outside the
    // grid rather than its header: a view builds and drops its header as it
    // scrolls, and a header whose height is decided by a binding comes back
    // measured at nothing, which is how it went missing on the way back up.
    // Out here it is also simply always there, which is what it is for.
    Item {
        id: viewBar
        objectName: "gridHeader"
        readonly property bool onHistory: App.viewKind === "history"
        readonly property bool onSuggestions: App.viewKind === "recommended"
        readonly property bool onChannel: App.viewKind === "channel"
        // Only a playlist opened off a channel page. Your own were not opened
        // from anywhere and have nowhere to go back to.
        readonly property bool onPlaylist: App.viewKind === "playlist"
                                           && App.playlistView.channel_key !== undefined
        // What YouTube answered for a search, which can be narrowed.
        readonly property bool onWebSearch: App.viewKind === "search"
                                            && App.searchScope === "youtube"

        visible: onHistory || onSuggestions || onChannel || onPlaylist || onWebSearch
        height: visible ? 42 : 0
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: channelHeader.visible ? channelHeader.bottom
                                           : (liveBar.visible ? liveBar.bottom : parent.top)
        anchors.topMargin: channelHeader.visible ? 8
                                                 : (liveBar.visible ? 10 : banner.height + 10)

        // YouTube's own filters, on the page they narrow rather than in the
        // bar at the top. Each names what is in force and opens the rest.
        Row {
            objectName: "searchFilters"
            visible: viewBar.onWebSearch
            anchors.left: parent.left
            anchors.leftMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            spacing: 8

            ChoiceButton {
                objectName: "searchSort"
                choices: [{ value: "relevance", label: "Relevance" },
                          { value: "views", label: "Most viewed" },
                          { value: "newest", label: "Newest first" }]
                current: App.searchFilters.sort || "relevance"
                usual: "relevance"
                // YouTube stopped sorting by date, so newest first is done over
                // what has arrived, and saying so keeps it honest.
                hint: current === "newest"
                      ? "YouTube no longer sorts by date, so this sorts the results loaded so far"
                      : ""
                onChosen: (value) => App.setSearchFilter("sort", value)
            }

            ChoiceButton {
                objectName: "searchWhen"
                choices: [{ value: "any", label: "Any time" },
                          { value: "hour", label: "Last hour" },
                          { value: "today", label: "Today" },
                          { value: "week", label: "This week" },
                          { value: "month", label: "This month" },
                          { value: "year", label: "This year" }]
                current: App.searchFilters.when || "any"
                usual: "any"
                onChosen: (value) => App.setSearchFilter("when", value)
            }

            ChoiceButton {
                objectName: "searchLength"
                choices: [{ value: "any", label: "Any length" },
                          { value: "short", label: "Under 4 minutes" },
                          { value: "medium", label: "4 to 20 minutes" },
                          { value: "long", label: "Over 20 minutes" }]
                current: App.searchFilters.length || "any"
                usual: "any"
                onChosen: (value) => App.setSearchFilter("length", value)
            }
        }

        Row {
            objectName: "historyHeader"
            visible: viewBar.onHistory
            anchors.left: parent.left
            anchors.leftMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2

            Tab {
                objectName: "historyVideos"
                text: "Videos"
                selected: !App.historyShowsMusic
                onClicked: root.chooseHistoryHalf(false)
            }
            Tab {
                objectName: "historyMusic"
                text: "Music"
                selected: App.historyShowsMusic
                onClicked: root.chooseHistoryHalf(true)
            }
        }

        // Reading the history again acts on the page under it, not on the
        // feed, so it sits at this end of the page's own row the way the
        // suggestions button does. It was in the bar at the top, where a
        // button reads as belonging to the window rather than to the view.
        // Said beside the button while either half is being read again.
        BusyWord {
            objectName: "historyReading"
            anchors.right: historyAgain.left
            anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            text: viewBar.onHistory ? App.pageReading : ""
        }

        FlatButton {
            id: historyAgain
            objectName: "historyRefresh"
            visible: viewBar.onHistory
            anchors.right: parent.right
            anchors.rightMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            text: App.historyShowsMusic ? "Read the listening again" : "Read it again"
            onClicked: {
                if (App.historyShowsMusic) App.readMusicHistory()
                else App.importHistory()
            }
        }

        // A channel has several halves. Walking between them is not walking
        // anywhere, so it is a row of tabs rather than a view of its own.
        Row {
            objectName: "channelTabs"
            visible: viewBar.onChannel
            anchors.left: parent.left
            anchors.leftMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            spacing: 2

            Tab {
                objectName: "channelVideos"
                text: "Videos"
                selected: App.channelTab === "videos"
                onClicked: root.chooseChannelTab("videos")
            }
            // Only for a channel with a stream stored. Most channels have
            // never streamed, and a tab onto an empty half is worse than no
            // tab.
            Tab {
                objectName: "channelStreamsTab"
                visible: App.channelInfo.streams > 0
                text: "Streams"
                selected: App.channelTab === "streams"
                onClicked: root.chooseChannelTab("streams")
            }
            // Only once something has actually been read. A channel nobody
            // pressed the button on has no such half, and neither has one
            // whose tab answered with nothing, so this never appears as an
            // empty page. Switching the button off again leaves it here, with
            // what was read before still in it.
            Tab {
                objectName: "channelMembersTab"
                visible: App.channelInfo.members > 0
                text: "Members"
                selected: App.channelTab === "members"
                onClicked: root.chooseChannelTab("members")
            }
            Tab {
                objectName: "channelPlaylistsTab"
                text: "Playlists"
                selected: App.channelTab === "playlists"
                onClicked: root.chooseChannelTab("playlists")
            }
            // Always offered, unlike Streams and Members, because whether a
            // channel has a music side cannot be known without asking and
            // asking costs a request. So the question is put when the tab is
            // pressed, and the answer is kept, an empty one included.
            Tab {
                objectName: "channelMusicTab"
                text: "Music"
                selected: App.channelTab === "music"
                onClicked: root.chooseChannelTab("music")
            }
        }

        // Somebody else's playlist, which was reached from their page and can
        // be kept or left. The mouse has a button for going back and not
        // every mouse does, so the way back is on the screen as well.
        Item {
            objectName: "playlistHeader"
            visible: viewBar.onPlaylist
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: 6
            anchors.rightMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            height: 28

            FlatButton {
                id: backToChannel
                objectName: "playlistBack"
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                text: "\u2190 " + (App.playlistView.channel_title || "channel")
                onClicked: App.openChannelPlaylists(App.playlistView.channel_key)
            }

            Label {
                objectName: "playlistHeaderTitle"
                textFormat: Text.PlainText
                anchors.left: backToChannel.right
                anchors.leftMargin: 12
                anchors.right: playlistReadAt.left
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                text: App.playlistView.title || ""
                color: Theme.colors.text
                font.pixelSize: 13
                elide: Text.ElideRight
            }

            // When it was read and when opening it reads it again, or the
            // pill while it is being read, beside what can be done to it.
            Item {
                id: playlistReadAt
                anchors.right: reverseThis.left
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                width: playlistReading.visible ? playlistReading.width
                                               : playlistReadWords.implicitWidth
                height: playlistReading.height

                BusyWord {
                    id: playlistReading
                    objectName: "playlistReading"
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    text: App.pageReading
                }

                Label {
                    id: playlistReadWords
                    objectName: "playlistReadAt"
                    textFormat: Text.PlainText
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    visible: App.pageReading === ""
                    text: App.playlistReadText
                    color: Theme.colors.textMuted
                    font.pixelSize: 12
                }
            }

            // Drawn and played from its end, whether or not it is kept.
            FlatButton {
                id: reverseThis
                objectName: "playlistReverse"
                anchors.right: keepThis.left
                anchors.rightMargin: 8
                anchors.verticalCenter: parent.verticalCenter
                text: App.playlistView.reversed ? "Reversed" : "Reverse"
                accent: App.playlistView.reversed === true
                hint: "Show and play this playlist from its last video to its first"
                onClicked: App.setPlaylistReversed(App.playlistView.ext_id,
                                                   !App.playlistView.reversed)
            }

            FlatButton {
                id: keepThis
                objectName: "playlistKeep"
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: App.playlistView.kept ? "Kept" : "Keep"
                accent: App.playlistView.kept === true
                onClicked: App.keepPlaylist(App.playlistView.ext_id,
                                            !App.playlistView.kept)
            }
        }

        // The suggestions say where they came from and how old they
        // are, and the one thing that can be done about that sits
        // beside them rather than in the bar.
        Item {
            objectName: "recommendedHeader"
            visible: viewBar.onSuggestions
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.leftMargin: 6
            anchors.rightMargin: 6
            anchors.verticalCenter: parent.verticalCenter
            height: 28

            // While they are being asked for again, that is said beside the
            // button, and how old the ones on screen are is not said at all,
            // since it is about to stop being true.
            BusyWord {
                objectName: "recommendedReading"
                anchors.right: askAgain.left
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                text: App.pageReading
            }

            Label {
                objectName: "recommendedState"
                textFormat: Text.PlainText
                visible: App.pageReading === ""
                anchors.left: parent.left
                anchors.right: askAgain.left
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                text: App.recommendedText
                color: Theme.colors.textMuted
                font.pixelSize: 12
                elide: Text.ElideRight
            }

            FlatButton {
                id: askAgain
                objectName: "recommendedRefresh"
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                text: "Fresh recommendations"
                // Not tied to App.busy. That flag belongs to the feed
                // poll, which has nothing to do with this page, and a
                // button that greys out once a minute for no visible
                // reason reads as broken.
                onClicked: App.refreshRecommended()
            }
        }
    }

    // The same row of buttons a group gets, which is not the bar above.
    //
    // History keeps its bar in place because the two words there are the whole
    // page: which history you are reading. A group's three are a filter over a
    // grid that is scrolled, so they go with the reading and come back the
    // moment you turn round. They are drawn over the top of the grid, and the
    // grid holds the same first row offset history has by carrying it as a
    // content margin instead, so the cards start in exactly the same place in
    // both. Nothing ever passes under the buttons at rest, since the margin is
    // as tall as they are; the ground under them appears only once the grid
    // has been scrolled and there is a card behind them to cover.
    Item {
        id: groupBarClip
        objectName: "groupBarClip"
        visible: App.viewKind === "group"
        clip: true
        z: 3
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: grid.top
        height: barHeight + gap

        readonly property int barHeight: 42
        readonly property int gap: 8
        // How far the grid has been scrolled past its own top. Zero at rest,
        // whatever the content margin is.
        readonly property real past: Math.max(0, grid.contentY + grid.topMargin)
        // Pushed out of the way. Set from movement rather than bound to it, so
        // it survives the scroll stopping halfway.
        property bool away: false
        property real lastY: 0

        onVisibleChanged: { away = false; lastY = grid.contentY }

        // Arriving on another group is a fresh page, so the buttons are back
        // whatever the last one was scrolled to.
        Connections {
            target: App
            function onViewChanged() {
                groupBarClip.away = false
                groupBarClip.lastY = grid.contentY
            }
        }

        Connections {
            target: grid
            function onContentYChanged() {
                if (!groupBarClip.visible)
                    return
                var moved = grid.contentY - groupBarClip.lastY
                groupBarClip.lastY = grid.contentY
                // A few pixels of slack, or the settling of a glide counts as
                // a direction of its own.
                if (moved > 3 && groupBarClip.past > groupBarClip.barHeight)
                    groupBarClip.away = true
                else if (moved < -3)
                    groupBarClip.away = false
                if (groupBarClip.past <= 0)
                    groupBarClip.away = false
            }
        }

        Item {
            id: groupBar
            objectName: "groupBar"
            anchors.left: parent.left
            anchors.right: parent.right
            height: parent.barHeight + parent.gap
            // Its own y rather than an anchor, since an anchor cannot be
            // animated and the point of it is that it slides.
            y: groupBarClip.away ? -height : 0
            // The ground below is the whole window and is held still against
            // it, so without this it stayed behind when the buttons left and
            // went on painting a strip of empty window over the top of the
            // grid, hiding whatever card was passing under. Clipped to the
            // strip, it goes exactly where the strip goes and stays lined up
            // with the window while it is there.
            clip: true
            // Out of the way means out of reach as well, so a press cannot
            // land on a button that is not on the screen.
            enabled: !groupBarClip.away
            Behavior on y { NumberAnimation { duration: 160; easing.type: Easing.OutCubic } }

            // The window's own ground, held still against the window while
            // the buttons over it slide, so the strip they sit in is painted
            // exactly what the window is painted at that height and a card
            // passing under them is hidden without a seam.
            //
            // A flat Theme.colors.background here was wrong and looked it.
            // That role is the base colour UNDER the gradient wash, and on a
            // washed theme, which is twelve of the fourteen shipped, the
            // window at this height is a colour the wash decides and not that
            // one. It only showed once the grid had been scrolled and the
            // ground came in, which is how it was found.
            //
            // Sized and placed off the window's own ground rather than off the
            // window, because inside an ApplicationWindow a child's parent is
            // the content item and the toolbar is the window's header, so the
            // two differ by the height of that bar.
            ThemeBackground {
                objectName: "groupBarGround"
                x: -(groupBarClip.x + groupBar.x)
                y: -(groupBarClip.y + groupBar.y)
                width: windowGround.width
                height: windowGround.height
            }

            // A line under the buttons once there is a card behind them, so
            // the row reads as something over the grid rather than a gap in
            // it. Nothing to divide while the strip above the first card is
            // empty, which is what it is at rest.
            Rectangle {
                objectName: "groupBarEdge"
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                height: 1
                color: Theme.colors.border
                opacity: groupBarClip.past > 0 ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 120 } }
            }

            Row {
                objectName: "groupHeader"
                anchors.left: parent.left
                anchors.leftMargin: 6
                anchors.top: parent.top
                anchors.topMargin: (groupBarClip.barHeight - height) / 2
                spacing: 2

                Tab {
                    objectName: "groupAll"
                    text: "All"
                    selected: App.groupShows === "all"
                    onClicked: root.chooseGroupShows("all")
                }
                Tab {
                    objectName: "groupVideos"
                    text: "Videos"
                    selected: App.groupShows === "videos"
                    onClicked: root.chooseGroupShows("videos")
                }
                Tab {
                    objectName: "groupStreams"
                    text: "Streams"
                    selected: App.groupShows === "streams"
                    onClicked: root.chooseGroupShows("streams")
                }
            }
        }
    }

    ChannelPlaylists {
        id: channelPlaylistsView
        objectName: "channelPlaylistsView"
        // The same as the grid above: the content moves, the view does not.
        Translate { id: playlistsShift; x: root.tabSlide; y: root.pageRise }
        Component.onCompleted: channelPlaylistsView.walkItem.transform = [playlistsShift]
        opacity: root.tabFade * root.pageFade
        visible: App.viewKind === "channel" && App.channelTab === "playlists"
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: grid.top
        anchors.bottom: grid.bottom
    }

    // The same distance a notch moves the videos. Beside the view rather than
    // inside it, since a child of a Flickable rides in the content.
    SmoothScroll {
        flickable: channelPlaylistsView.flick
        step: channelPlaylistsView.rowHeight * App.scrollRowsPerNotch
    }

    ChannelMusic {
        id: channelMusicView
        objectName: "channelMusicView"
        Translate { id: channelMusicShift; x: root.tabSlide; y: root.pageRise }
        Component.onCompleted: channelMusicView.contentItem.transform = [channelMusicShift]
        opacity: root.tabFade * root.pageFade
        visible: App.viewKind === "channel" && App.channelTab === "music"
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: grid.top
        anchors.bottom: grid.bottom
        onNewBoxRequested: (song) => root.askForMusicBox(song)
    }

    SmoothScroll {
        flickable: channelMusicView
        step: channelMusicView.rowHeight * App.scrollRowsPerNotch
    }

    // A page that moves while one of the windows over it is open, for the
    // trace. Pressing a row's handle in those windows once moved the page
    // behind them instead of the row.
    Connections {
        target: grid
        enabled: keptChooser.opened || playlistChooser.opened
        function onContentYChanged() {
            App.traceMark("page_moves", { "y": Math.round(grid.contentY),
                                          "dragging": grid.dragging, "moving": grid.moving })
        }
    }

    GridView {
        id: grid
        objectName: "grid"
        // The page walks by moving what the view HOLDS, never the view
        // itself. A view that moves carries its own edges with it and paints
        // across the panels either side of it, and on a theme with a gradient
        // those panels are translucent, so passing behind them still showed
        // through. What the view holds is clipped to the view, so nothing can
        // reach an edge at all.
        Translate { id: gridShift; x: root.tabSlide; y: root.pageRise }
        Component.onCompleted: grid.contentItem.transform = [gridShift]
        opacity: root.tabFade * root.pageFade
        visible: App.viewKind !== "music" && App.viewKind !== "debug"
                 && App.viewKind !== "nowplaying" && App.viewKind !== "watching"
                 && !(App.viewKind === "channel" && App.channelTab === "music")
                 && App.viewKind !== "settings"
                 && App.viewKind !== "musicSettings"
                 && App.viewKind !== "companion"
                 && !(App.viewKind === "channel" && App.channelTab === "playlists")
        anchors.left: sidebar.right
        anchors.right: detailPanel.visible ? detailPanel.left : parent.right
        // Under the row above, which holds the place the grid used to take
        // even when it has nothing to show, so nothing moves when it does.
        anchors.top: viewBar.bottom
        anchors.bottom: miniPlayer.top
        anchors.topMargin: viewBar.visible ? 8 : 0
        anchors.leftMargin: 10
        anchors.rightMargin: 10
        clip: true
        // A group has its buttons drawn over the grid rather than above it, so
        // the room they take is content margin here instead. Same number
        // either way, so the first row of a group and the first row of the
        // history start at the same height.
        topMargin: groupBarClip.visible ? groupBarClip.height : 0
        // Never dragged while a window over it is open. A carry in one of
        // those that lost its hold went on as a drag of this instead.
        interactive: !(keptChooser.opened || playlistChooser.opened)

        // Cards grow with the window instead of snapping between sizes, so a
        // row always fills the width. Two is the fewest columns worth showing,
        // since one card a row reads as a list and wastes the width. The lower
        // bound on a cell only keeps a card from collapsing, and at any width
        // where three or more columns fit it never applies.
        readonly property int columnCount: Math.max(2, Math.floor(width / 330))
        cellWidth: Math.max(200, Math.floor(width / columnCount))
        cellHeight: cellWidth * 9 / 16 + 108
        model: feedModel
        cacheBuffer: 800
        // No card is ever the current one. Nothing here moves between cards
        // with the keys, but a current card Qt keeps on its own was carried
        // down by every video arriving at the top and outlived a reset, which
        // then scrolled to it, so a view changed after a few polls opened
        // part way down the page instead of at its first row.
        currentIndex: -1
        keyNavigationEnabled: false

        // A private or a deleted entry never reaches the grid as a card, so
        // this is the only place either is mentioned at all. It sits after
        // the last row rather than always on screen, since it only matters
        // once you have scrolled far enough to wonder where a video went.
        // The history answers two questions with one view, so it says which
        // one it is answering and lets the other be asked. It rides above the
        // first row rather than sitting in the toolbar, which is already full
        // and has nothing to do with this view.
        footer: Component {
            Item {
                width: grid.width
                height: App.playlistSkippedText.length > 0 ? 34 : 0
                visible: App.playlistSkippedText.length > 0

                Label {
                    textFormat: Text.PlainText
                    anchors.centerIn: parent
                    horizontalAlignment: Text.AlignHCenter
                    color: Theme.colors.textMuted
                    font.pixelSize: 13
                    text: App.playlistSkippedText
                }
            }
        }

        // Asking only once the bottom is reached leaves the reader sitting at
        // the end while the next page is fetched, so ask about two rows early
        // and the rows are usually in place before they are reached. The bound
        // value changes only when the view crosses into or out of that band,
        // which is what keeps this from asking again on every pixel of
        // movement. Which views can answer at all is the bridge's business, so
        // this does not have to know.
        readonly property bool nearEnd: count > 0 && contentHeight > height
                                        && contentY + height >= contentHeight - cellHeight * 2
        onNearEndChanged: if (nearEnd) App.loadMore()

        // A backstop for what the band cannot cover, such as a feed short
        // enough to fit on screen whole.
        onAtYEndChanged: if (atYEnd && count > 0) App.loadMore()

        // Always on rather than only while moving. Knowing how much is above
        // and below is most of what a scroll bar is for, and a bar that only
        // appears once you are already moving cannot say it.
        ScrollBar.vertical: ScrollBar {
            id: gridBar
            policy: ScrollBar.AlwaysOn
            width: 10
            contentItem: Rectangle {
                implicitWidth: 6
                radius: 3
                color: gridBar.pressed ? Theme.colors.accent : Theme.colors.textMuted
                opacity: gridBar.hovered || gridBar.pressed ? 1.0 : 0.8
                Behavior on opacity { NumberAnimation { duration: 120 } }
            }
            background: Rectangle {
                color: Theme.colors.surface
                opacity: 0.35
            }
        }

        // Sized in card rows and set in the config, since how far a notch
        // should move is taste.
        SmoothScroll {
            flickable: grid
            step: grid.cellHeight * App.scrollRowsPerNotch
        }

        delegate: Item {
            width: grid.cellWidth
            height: grid.cellHeight

            VideoCard {
                anchors.fill: parent
                anchors.margins: 6
                title: model.title
                channelTitle: model.channelTitle
                channelAvatar: model.channelAvatar
                thumbnail: model.thumbnail
                ageText: model.ageText
                durationText: model.durationText
                viewsText: model.viewsText
                likesText: model.likesText
                watched: model.watched
                isLive: model.isLive
                wasLive: model.wasLive
                isMembers: model.isMembers
                isUpcoming: model.isUpcoming
                scheduledText: model.scheduledText
                startsText: model.startsText
                // Where a press already listens, the headphone offers nothing.
                canListen: !App.pressIsMusic
                progress: model.progress
                starting: App.startingKey === model.key
                note: App.cardNoteKey === model.key ? App.cardNote : ""
                noteBusy: App.cardNoteKey === model.key && App.cardNoteBusy
                onPlayRequested: App.play(model.key)
                // Asked again whenever the reminders change.
                reminderSet: model.isUpcoming && Reminders.count > 0
                             && Reminders.isSet(model.key)
                onListenRequested: App.playAudio(model.key)
                onReminderRequested: Reminders.toggle(model.key)
                onChannelRequested: App.openChannel(model.channelKey)
                onMenuRequested: root.askAboutCard(model.key, model.channelKey,
                                                   model.watched)
            }
        }

        // An empty page says what is wrong, and carries the one thing there
        // is to do about it. The sentence named that act already and left it
        // to be found somewhere in the window.
        Column {
            id: emptyHere
            objectName: "emptyHere"
            anchors.centerIn: parent
            width: Math.min(420, grid.width - 80)
            visible: grid.count === 0 && App.viewKind !== "music"
                     && App.viewKind !== "nowplaying" && App.viewKind !== "watching"
            spacing: 10

            // The first line is what happened, the rest is why or what to do
            // about it. They were one grey paragraph before.
            readonly property var lines: App.emptyHint.split("\n")

            Label {
                textFormat: Text.PlainText
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: emptyHere.lines.length > 0 ? emptyHere.lines[0] : ""
                color: Theme.colors.text
                font.pixelSize: 15
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }

            Label {
                textFormat: Text.PlainText
                width: parent.width
                visible: text !== ""
                horizontalAlignment: Text.AlignHCenter
                text: emptyHere.lines.slice(1).join(" ")
                color: Theme.colors.textMuted
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }

            FlatButton {
                objectName: "emptyAction"
                anchors.horizontalCenter: parent.horizontalCenter
                visible: App.emptyActionText !== ""
                accent: true
                text: App.emptyActionText
                onClicked: {
                    var act = App.emptyAction
                    if (act === "import") App.importSubscriptions()
                    else if (act === "recommend") App.refreshRecommended()
                    else if (act === "youtube") App.searchYouTube()
                    else if (act === "history") App.importHistory()
                    else if (act === "group") {
                        // The window names it from the group list, since
                        // the group being read is the one this page is.
                        var named = App.groups.filter(function (g) {
                            return g.id === App.viewId
                        })
                        manageGroup.groupId = App.viewId
                        manageGroup.groupName = named.length > 0 ? named[0].name : ""
                        manageGroup.open()
                    }
                    else App.refresh()
                }
            }
        }
    }

    // Where the last press landed, anywhere in the window. Watched from an
    // item over everything with a handler that only looks: it takes no grab
    // that stops the press, so whatever is underneath gets it exactly as it
    // would without this. Read by the words that belong beside the pointer.
    property point lastPress: Qt.point(width / 2, height / 2)
    Item {
        objectName: "pressWatch"
        anchors.fill: parent
        z: 1000
        PointHandler {
            acceptedButtons: Qt.AllButtons
            onActiveChanged: {
                if (active) {
                    root.lastPress = point.scenePosition
                    root.letGoOfTyping(point.scenePosition)
                }
            }
        }
    }

    // A press anywhere but the box being typed into takes the typing away
    // from it, the way a press on a button always has. A card, a row of the
    // sidebar or a tab takes no focus of its own, so the search box kept it
    // through all of them and the space bar meant for the music went on
    // typing spaces into it. Left alone is a press on the box itself, and one
    // on anything drawn over the page: the box's own suggestions are there,
    // and so is any window with a box of its own.
    function letGoOfTyping(scenePoint) {
        if (!root.typingSomewhere)
            return
        if (root.pressIsOn(root.activeFocusItem, scenePoint))
            return
        var over = root.Overlay.overlay.children
        for (var i = 0; i < over.length; ++i) {
            if (over[i] !== resizeGrips && over[i].visible
                    && root.pressIsOn(over[i], scenePoint))
                return
        }
        restingFocus.forceActiveFocus(Qt.MouseFocusReason)
    }

    function pressIsOn(item, scenePoint) {
        return item.contains(item.mapFromItem(null, scenePoint.x, scenePoint.y))
    }

    // Where the focus goes when it leaves a box, holding nothing: the keys of
    // the window are shortcuts, and they answer wherever the focus is.
    Item {
        id: restingFocus
        objectName: "restingFocus"
    }

    // A name was pressed and the channel behind it has to be looked up, which
    // takes a second or two. Said beside the pointer, where the eye is after
    // the press, because the line in the corner went unseen and the press
    // read as having done nothing. Below and to the right of it like a tip,
    // and above it where that would leave the window.
    BusyWord {
        id: lookingPill
        objectName: "lookingPill"
        z: 70
        text: App.channelLooking
        // Where the press was, in the coordinates this sits in. A press is
        // read in the window's own, which begin above the bar at the top.
        property point at: Qt.point(0, 0)
        x: Math.round(Math.max(8, Math.min(parent.width - width - 8, at.x + 14)))
        y: Math.round(at.y + 18 + height > parent.height - 8
                      ? Math.max(8, at.y - height - 10) : at.y + 18)

        // Placed when it appears and then left alone, so it does not follow
        // the pointer around while the lookup runs.
        Connections {
            target: App
            function onChannelLookingChanged() {
                if (App.channelLooking === "")
                    return
                var here = lookingPill.parent.mapFromItem(null, root.lastPress.x,
                                                          root.lastPress.y)
                lookingPill.at = Qt.point(here.x, here.y)
            }
        }
    }

    // A video behind a link pressed in a description, shown rather than
    // opened. Most of the time what is wanted is to know what it is before
    // deciding to watch it, so it comes up on a card beside the press with
    // what it is and what can be done with it. A press anywhere else, or
    // Escape, puts it away.
    MouseArea {
        objectName: "linkPreviewDismiss"
        anchors.fill: parent
        z: 68
        visible: linkCard.visible
        acceptedButtons: Qt.AllButtons
        onPressed: App.closePreview()
    }

    Rectangle {
        id: linkCard
        objectName: "linkPreview"
        readonly property var card: App.linkPreview
        readonly property bool open: card.key !== undefined && card.key !== ""
        // Which card was placed, so a card that fills in after its lookup
        // answers stays where it came up rather than jumping.
        property string placedFor: ""
        property point at: Qt.point(0, 0)
        visible: open
        z: 69
        width: 410
        height: cardBody.implicitHeight + 20
        radius: 10
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border
        x: Math.round(Math.max(8, Math.min(parent.width - width - 8, at.x - 24)))
        y: Math.round(at.y + 16 + height > parent.height - 8
                      ? Math.max(8, at.y - height - 12) : at.y + 16)
        focus: open
        Keys.onEscapePressed: App.closePreview()

        Connections {
            target: App
            function onLinkPreviewChanged() {
                var key = App.linkPreview.key ? App.linkPreview.key : ""
                if (key === "" || key === linkCard.placedFor) {
                    if (key === "")
                        linkCard.placedFor = ""
                    return
                }
                linkCard.placedFor = key
                var here = linkCard.parent.mapFromItem(null, root.lastPress.x,
                                                       root.lastPress.y)
                linkCard.at = Qt.point(here.x, here.y)
                linkCard.forceActiveFocus()
            }
        }

        // A press on the card itself is the card's, not a press elsewhere.
        MouseArea { anchors.fill: parent; acceptedButtons: Qt.AllButtons }

        Column {
            id: cardBody
            x: 10
            y: 10
            width: parent.width - 20
            spacing: 10

            Row {
                width: parent.width
                spacing: 10

                Item {
                    id: cardPicture
                    width: 150
                    height: 84

                    RoundedImage {
                        anchors.fill: parent
                        radius: 6
                        source: linkCard.card.thumbnail ? linkCard.card.thumbnail : ""
                    }

                    Rectangle {
                        visible: (linkCard.card.durationText || "") !== ""
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        anchors.margins: 5
                        radius: 3
                        color: "#b0000000"
                        width: cardLength.implicitWidth + 8
                        height: cardLength.implicitHeight + 3
                        Label {
                            id: cardLength
                            textFormat: Text.PlainText
                            anchors.centerIn: parent
                            text: linkCard.card.durationText || ""
                            color: "white"
                            font.pixelSize: 10
                            font.weight: Font.DemiBold
                        }
                    }

                    // Where the link's time falls along the video, drawn the way
                    // a card draws how far a video was watched, in the accent
                    // so the two are not taken for one another.
                    Item {
                        objectName: "linkPreviewMark"
                        visible: (linkCard.card.startAt || -1) >= 0
                        anchors.left: parent.left
                        anchors.right: parent.right
                        anchors.bottom: parent.bottom
                        height: 3
                        clip: true
                        Rectangle {
                            width: parent.width * Math.max(0, linkCard.card.startAt || 0)
                            height: parent.height
                            color: Theme.colors.accent
                        }
                    }
                }

                Column {
                    width: parent.width - cardPicture.width - parent.spacing
                    spacing: 3

                    Label {
                        objectName: "linkPreviewTitle"
                        textFormat: Text.PlainText
                        width: parent.width
                        text: linkCard.card.title || ""
                        color: Theme.colors.text
                        font.pixelSize: 13
                        font.weight: Font.DemiBold
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }

                    Label {
                        textFormat: Text.PlainText
                        width: parent.width
                        visible: text !== ""
                        text: linkCard.card.channel || ""
                        color: cardChannelHover.hovered && (linkCard.card.channelKey || "") !== ""
                               ? Theme.colors.text : Theme.colors.textMuted
                        font.pixelSize: 12
                        elide: Text.ElideRight
                        HoverHandler { id: cardChannelHover }
                        TapHandler {
                            enabled: (linkCard.card.channelKey || "") !== ""
                            onTapped: {
                                var key = linkCard.card.channelKey
                                App.closePreview()
                                App.openChannel(key)
                            }
                        }
                    }

                    Label {
                        textFormat: Text.PlainText
                        width: parent.width
                        visible: text !== ""
                        text: linkCard.card.loading ? "Looking it up"
                              : [linkCard.card.durationText || "",
                                 linkCard.card.viewsText ? linkCard.card.viewsText + " views" : ""]
                                .filter(function (one) { return one !== "" }).join("  \u00b7  ")
                        color: Theme.colors.textMuted
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }

                    Label {
                        objectName: "linkPreviewStart"
                        textFormat: Text.PlainText
                        visible: text !== ""
                        text: linkCard.card.startText ? "The link starts at " + linkCard.card.startText
                                                      : ""
                        color: Theme.colors.accent
                        font.pixelSize: 11
                    }
                }
            }

            Item {
                width: parent.width
                height: cardButtons.height

            Row {
                id: cardButtons
                spacing: 6

                FlatButton {
                    objectName: "linkPreviewPlay"
                    text: linkCard.card.startText ? "\u25b6  Play from " + linkCard.card.startText
                                                  : "\u25b6  Play"
                    accent: true
                    onClicked: App.previewPlay()
                }
                FlatButton {
                    objectName: "linkPreviewListen"
                    text: "Listen"
                    onClicked: App.previewListen()
                }
                FlatButton {
                    id: cardBoxButton
                    objectName: "linkPreviewBox"
                    visible: App.boxes.length > 0
                    text: "Box  \u25be"
                    onClicked: cardBoxMenu.popup(cardBoxButton, 0, cardBoxButton.height + 2)

                    ThemedMenu {
                        id: cardBoxMenu
                        Repeater {
                            model: App.boxes
                            ThemedMenuItem {
                                required property var modelData
                                text: modelData.name
                                onTriggered: {
                                    cardBoxMenu.dismiss()
                                    App.previewToBox(modelData.id)
                                }
                            }
                        }
                    }
                }
                FlatButton {
                    objectName: "linkPreviewBrowser"
                    text: "Browser  \u2197"
                    onClicked: App.previewInBrowser()
                }
            }

            // Its address on the clipboard, with the link's time if it had
            // one. A mark rather than a word, since the row has no room for
            // another word, and a word for a moment once it has been done.
            FlatButton {
                id: cardShare
                objectName: "linkPreviewShare"
                readonly property bool copied: linkCard.card.copied === true
                anchors.right: parent.right
                width: copied ? implicitWidth : 34
                text: copied ? "\u2713  Copied" : ""
                accent: copied
                hint: copied ? "" : "Copy the address"
                onClicked: App.previewShare()

                Canvas {
                    id: shareMark
                    visible: !cardShare.copied
                    anchors.centerIn: parent
                    width: 16
                    height: 16
                    readonly property color ink: Theme.colors.text
                    onInkChanged: requestPaint()
                    onPaint: {
                        var g = getContext("2d")
                        g.reset()
                        var dots = [[12.5, 3.5], [3.5, 8], [12.5, 12.5]]
                        g.strokeStyle = ink
                        g.lineWidth = 1.4
                        g.beginPath()
                        g.moveTo(dots[1][0], dots[1][1])
                        g.lineTo(dots[0][0], dots[0][1])
                        g.moveTo(dots[1][0], dots[1][1])
                        g.lineTo(dots[2][0], dots[2][1])
                        g.stroke()
                        g.fillStyle = ink
                        for (var i = 0; i < dots.length; ++i) {
                            g.beginPath()
                            g.arc(dots[i][0], dots[i][1], 2.4, 0, 2 * Math.PI)
                            g.fill()
                        }
                    }
                }
            }
            }
        }
    }

    // Something is happening and there is nothing else on screen to say so.
    // Handing a video to mpv takes several seconds, and so does a search.
    Rectangle {
        id: noticeBar
        objectName: "noticeBar"
        visible: opacity > 0
        opacity: App.notice !== "" ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: 140 } }
        anchors.horizontalCenter: grid.horizontalCenter
        anchors.bottom: miniPlayer.top
        anchors.bottomMargin: 16
        z: 50
        radius: 16
        height: 32
        width: noticeRow.implicitWidth + 28
        color: Theme.colors.surfaceRaised
        border.width: 1
        border.color: Theme.colors.border

        Row {
            id: noticeRow
            anchors.centerIn: parent
            spacing: 8

            // A plain turning mark rather than a control, so it needs no
            // style and cannot be mistaken for something to press.
            Rectangle {
                anchors.verticalCenter: parent.verticalCenter
                width: 10
                height: 10
                radius: 2
                color: Theme.colors.accent
                RotationAnimator on rotation {
                    running: noticeBar.visible
                    loops: Animation.Infinite
                    from: 0
                    to: 360
                    duration: 1400
                }
            }

            Label {
                id: noticeText
                textFormat: Text.PlainText
                anchors.verticalCenter: parent.verticalCenter
                text: App.notice
                color: Theme.colors.text
                font.pixelSize: 12
            }
        }
    }

    // ---- menus and the name popup ---------------------------------------

    ThemedMenu {
        id: videoMenu
        objectName: "videoMenu"

        // Every entry dismisses the menu itself. A Menu is supposed to close
        // on its own when an item fires, and it did not here, so it is done
        // explicitly rather than left to chance.
        // Where a press listens, in the music history and in a playlist marked
        // as music, the video is played from here, where videos play, with the
        // other place straight under it. The two read the same in either mode.
        ThemedMenuItem {
            objectName: "playHereEntry"
            visible: App.pressIsMusic
            text: App.videosInWeave ? "Play in Weave" : "Play in mpv"
            onTriggered: { App.watchCard(root.menuKey); videoMenu.dismiss() }
        }
        // Where videos play in the window, a video can wait its turn in the
        // window's queue as a song waits in the music's, and that comes first.
        // mpv keeps its own. Not where a press listens: the queue a press uses
        // there is the music's, and the same words would read as that one.
        ThemedMenuItem {
            objectName: "playNextEntry"
            visible: App.videosInWeave && !App.pressIsMusic && !root.menuAnnounced
            text: "Play next"
            onTriggered: { App.queueVideo(root.menuKey, true); videoMenu.dismiss() }
        }
        ThemedMenuItem {
            objectName: "addToQueueEntry"
            visible: App.videosInWeave && !App.pressIsMusic && !root.menuAnnounced
            text: "Add to queue"
            onTriggered: { App.queueVideo(root.menuKey, false); videoMenu.dismiss() }
        }
        // A press plays it wherever videos play, or the entry at the top does,
        // so this is the other place, for this one video, without changing
        // that.
        ThemedMenuItem {
            objectName: "playElsewhereEntry"
            // Never mpv on a machine without one, and never a stream that has
            // nothing to play yet, which can only be waited for.
            visible: !root.menuAnnounced && (!App.videosInWeave || App.mpvFound)
            text: App.videosInWeave ? "Play in mpv" : "Play in Weave"
            onTriggered: { App.playElsewhere(root.menuKey); videoMenu.dismiss() }
        }
        // Waiting for a stream not begun, where videos play and then in the
        // other place. At any time, unlike a plain press, which only does it
        // shortly before the start and only where videos play.
        ThemedMenuItem {
            objectName: "waitEntry"
            visible: root.menuAnnounced && (App.videosInWeave || App.mpvWaits)
            text: App.videosInWeave ? "Open in Weave and wait" : "Open in mpv and wait"
            onTriggered: {
                if (App.videosInWeave)
                    App.waitInWeave(root.menuKey)
                else
                    App.waitInMpv(root.menuKey)
                videoMenu.dismiss()
            }
        }
        ThemedMenuItem {
            objectName: "waitElsewhereEntry"
            visible: root.menuAnnounced && (!App.videosInWeave || App.mpvWaits)
            text: App.videosInWeave ? "Open in mpv and wait" : "Open in Weave and wait"
            onTriggered: {
                if (App.videosInWeave)
                    App.waitInMpv(root.menuKey)
                else
                    App.waitInWeave(root.menuKey)
                videoMenu.dismiss()
            }
        }
        ThemedMenuItem {
            objectName: "reminderEntry"
            visible: root.menuAnnounced || root.menuReminded
            text: root.menuReminded ? "Remove the reminder" : "Remind me before it starts"
            onTriggered: { Reminders.toggle(root.menuKey); videoMenu.dismiss() }
        }
        ThemedMenuItem {
            objectName: "hideVideoEntry"
            // Out of sight rather than gone. A card can spoil something or
            // simply be unpleasant to keep meeting, and what it stays in is a
            // box, which was picked video by video.
            text: "Hide this video"
            onTriggered: { App.hideVideo(root.menuKey); videoMenu.dismiss() }
        }
        ThemedMenuItem {
            text: root.menuWatched ? "Mark as not watched" : "Mark as watched"
            onTriggered: {
                if (root.menuWatched)
                    App.markUnwatched(root.menuKey)
                else
                    App.markWatched(root.menuKey)
                videoMenu.dismiss()
            }
        }
        // The channel's groups, then the boxes of videos, then the boxes of
        // songs, each a menu of its own drawn the same way, ticked where it
        // is already.
        GroupMenu {
            id: cardGroupMenu
            objectName: "cardGroupMenu"
            owner: videoMenu
            key: root.menuChannelKey
            offered: root.menuChannelKey !== ""
            onNewGroupWanted: (key) => root.askForName("group", -1, key, "")
        }
        VideoBoxMenu {
            id: cardVideoBoxMenu
            objectName: "cardVideoBoxMenu"
            owner: videoMenu
            key: root.menuKey
            onNewBoxWanted: (key) => root.askForName("box", -1, key, "")
        }
        // On any card that is a video, which goes in as a song: the
        // favourites first, then every box of songs. This is how a song
        // reaches them without being in a playlist marked as music first.
        BoxMenu {
            id: cardMusicBoxMenu
            objectName: "cardMusicBoxMenu"
            title: "Put in a music box"
            owner: videoMenu
            key: root.menuKey
            offered: root.menuKey !== "" && !root.menuKey.startsWith("twitch:")
            onNewBoxWanted: (song) => root.askForMusicBox(song)
        }

        ThemedMenuItem {
            objectName: "copyLinkEntry"
            text: "Share"
            onTriggered: { App.copyLink(root.menuKey); videoMenu.dismiss() }
        }
    }

    // A tile of recommendations, on the companion page or on the Recommended
    // tab of Now playing or of the video's page: which queue it is for, mpv's,
    // the music's or the window's videos'.
    function askAboutTile(where, index, key) {
        companionMenu.where = where
        companionMenu.index = index
        companionMenu.key = key
        companionMusicBoxes.holding = App.cardSongBoxes(key)
        companionBoxes.holding = App.boxesHolding(key)
        companionMenu.popup()
    }

    function askAboutQueueEntry(key) {
        queueEntryMenu.key = key
        queueEntryMusicBoxes.holding = App.cardSongBoxes(key)
        queueEntryBoxes.holding = App.boxesHolding(key)
        queueEntryMenu.popup()
    }

    // A tile of recommendations. Where it goes in the queue first, then the
    // boxes, the way the menu of any other video has them.
    ThemedMenu {
        id: companionMenu
        objectName: "companionMenu"
        // "mpv" on the companion page, "music" on the Now playing page and
        // "watch" on the video's page.
        property string where: "mpv"
        property int index: -1
        property string key: ""

        ThemedMenuItem {
            text: "Play next"
            onTriggered: {
                if (companionMenu.where === "music")
                    App.queueNowRecommended(companionMenu.index, true)
                else if (companionMenu.where === "watch")
                    App.queueWatchRecommended(companionMenu.index, true)
                else
                    App.companionPlayNext(companionMenu.index)
                companionMenu.dismiss()
            }
        }
        // The window's queue alone has an end worth putting a video on: a
        // tile pressed there already plays at once.
        ThemedMenuItem {
            objectName: "companionAddToQueue"
            visible: companionMenu.where === "watch"
            text: "Add to queue"
            onTriggered: {
                App.queueWatchRecommended(companionMenu.index, false)
                companionMenu.dismiss()
            }
        }
        ThemedMenuItem {
            text: "Play now"
            onTriggered: {
                if (companionMenu.where === "music")
                    App.playNowRecommended(companionMenu.index)
                else if (companionMenu.where === "watch")
                    App.playWatchRecommended(companionMenu.index)
                else
                    App.companionPlayNow(companionMenu.index)
                companionMenu.dismiss()
            }
        }

        ThemedMenuSeparator {}

        VideoBoxMenu {
            id: companionBoxes
            objectName: "companionVideoBoxMenu"
            owner: companionMenu
            key: companionMenu.key
            onNewBoxWanted: (key) => root.askForName("box", -1, key, "")
        }

        BoxMenu {
            id: companionMusicBoxes
            objectName: "companionMusicBoxMenu"
            title: "Put in a music box"
            owner: companionMenu
            key: companionMenu.key
            onNewBoxWanted: (song) => root.askForMusicBox(song)
        }

        ThemedMenuItem {
            text: "Share"
            onTriggered: { App.copyLink(companionMenu.key); companionMenu.dismiss() }
        }
    }

    // An entry of a queue, mpv's on the companion page or the music's: its
    // boxes and its address, the same menus every other video has.
    ThemedMenu {
        id: queueEntryMenu
        objectName: "queueEntryMenu"
        property string key: ""

        VideoBoxMenu {
            id: queueEntryBoxes
            objectName: "queueEntryVideoBoxMenu"
            owner: queueEntryMenu
            key: queueEntryMenu.key
            onNewBoxWanted: (key) => root.askForName("box", -1, key, "")
        }

        BoxMenu {
            id: queueEntryMusicBoxes
            objectName: "queueEntryMusicBoxMenu"
            title: "Put in a music box"
            owner: queueEntryMenu
            key: queueEntryMenu.key
            onNewBoxWanted: (song) => root.askForMusicBox(song)
        }

        ThemedMenuItem {
            text: "Share"
            onTriggered: { App.copyLink(queueEntryMenu.key); queueEntryMenu.dismiss() }
        }
    }

    // The groups one channel is in, ticked, so one menu both adds and removes.
    // The same menu a video's own menu holds, opened here on its own from the
    // channel page.
    GroupMenu {
        id: channelGroupMenu
        objectName: "channelGroupMenu"
        onNewGroupWanted: (key) => root.askForName("group", -1, key, "")
    }

    ThemedMenu {
        id: playlistMenu
        objectName: "playlistMenu"

        ThemedMenuItem {
            text: "Read the list again"
            onTriggered: { App.refreshPlaylists(); playlistMenu.dismiss() }
        }
        ThemedMenuItem {
            text: "Playlist settings"
            onTriggered: { playlistMenu.dismiss(); playlistChooser.open() }
        }
    }

    ThemedMenu {
        id: playlistRowMenu
        objectName: "playlistRowMenu"
        property string playlistId: ""
        property string playlistName: ""
        property bool isMusic: false

        ThemedMenuItem {
            objectName: "playlistMusicEntry"
            // A playlist of music is listened to rather than watched, so a
            // press on one of its videos goes where the headphone goes.
            text: playlistRowMenu.isMusic ? "Stop treating it as music"
                                          : "Treat it as music"
            onTriggered: {
                App.setPlaylistMusic(playlistRowMenu.playlistId, !playlistRowMenu.isMusic)
                playlistRowMenu.dismiss()
            }
        }
        ThemedMenuItem {
            text: "Read it again"
            onTriggered: {
                var id = playlistRowMenu.playlistId
                playlistRowMenu.dismiss()
                App.selectPlaylist(id)
                App.refreshPlaylist()
            }
        }
        ThemedMenuItem {
            // Hiding is not forgetting. It keeps its contents and comes back
            // from the chooser.
            text: "Hide it"
            onTriggered: {
                App.setPlaylistHidden(playlistRowMenu.playlistId, true)
                playlistRowMenu.dismiss()
            }
        }
    }

    ThemedMenu {
        id: channelsMenu
        objectName: "channelsMenu"
        implicitWidth: 190

        ThemedMenuItem {
            text: "Follow a channel"
            onTriggered: { channelsMenu.dismiss(); followChannel.open() }
        }
        ThemedMenuItem {
            text: "New group"
            onTriggered: { channelsMenu.dismiss(); root.askForName("group", -1, "", "") }
        }
    }

    ThemedMenu {
        id: keptPlaylistMenu
        objectName: "keptPlaylistMenu"
        property string playlistId: ""
        property string playlistName: ""

        ThemedMenuItem {
            text: "Read it again"
            onTriggered: {
                var id = keptPlaylistMenu.playlistId
                keptPlaylistMenu.dismiss()
                App.selectPlaylist(id)
                App.refreshPlaylist()
            }
        }
        ThemedMenuItem {
            // The playlist itself is untouched. This is only whether it is
            // kept here, the way a group keeps its channels.
            text: "Let it go"
            onTriggered: {
                var id = keptPlaylistMenu.playlistId
                keptPlaylistMenu.dismiss()
                App.keepPlaylist(id, false)
            }
        }
    }

    ThemedMenu {
        id: groupMenu
        objectName: "groupMenu"
        property int groupId: -1
        property string groupName: ""
        readonly property bool isAll: groupId < 0

        // All is not a group anybody made. It cannot be renamed, moved or
        // deleted, and the one thing it shares with a group is who is in it.
        ThemedMenuItem {
            visible: !groupMenu.isAll
            height: visible ? implicitHeight : 0
            text: "Rename"
            onTriggered: {
                var id = groupMenu.groupId, name = groupMenu.groupName
                groupMenu.dismiss()
                root.askForName("group", id, "", name)
            }
        }
        ThemedMenuItem {
            visible: !groupMenu.isAll
            height: visible ? implicitHeight : 0
            text: "Move up"
            onTriggered: { App.moveGroup(groupMenu.groupId, -1); groupMenu.dismiss() }
        }
        ThemedMenuItem {
            visible: !groupMenu.isAll
            height: visible ? implicitHeight : 0
            text: "Move down"
            onTriggered: { App.moveGroup(groupMenu.groupId, 1); groupMenu.dismiss() }
        }
        ThemedMenuItem {
            text: groupMenu.isAll ? "Manage the feed" : "Manage the group"
            onTriggered: {
                var id = groupMenu.groupId, name = groupMenu.groupName
                groupMenu.dismiss()
                manageGroup.groupId = id
                manageGroup.groupName = name
                manageGroup.open()
            }
        }
        ThemedMenuItem {
            // The channels themselves are untouched, as with a box and its
            // videos.
            visible: !groupMenu.isAll
            height: visible ? implicitHeight : 0
            text: "Delete the group"
            onTriggered: {
                var id = groupMenu.groupId, name = groupMenu.groupName
                groupMenu.dismiss()
                confirmDelete.ask("group", id, name)
            }
        }
    }

    ThemedMenu {
        id: boxMenu
        objectName: "boxMenu"
        property int boxId: -1
        property string boxName: ""

        ThemedMenuItem {
            text: "Rename"
            onTriggered: {
                var id = boxMenu.boxId, name = boxMenu.boxName
                boxMenu.dismiss()
                root.askForName("box", id, "", name)
            }
        }
        ThemedMenuItem {
            text: "Move up"
            onTriggered: { App.moveBox(boxMenu.boxId, -1); boxMenu.dismiss() }
        }
        ThemedMenuItem {
            text: "Move down"
            onTriggered: { App.moveBox(boxMenu.boxId, 1); boxMenu.dismiss() }
        }
        ThemedMenuItem {
            // The videos themselves are untouched, as with a group and its
            // channels.
            text: "Delete the box"
            onTriggered: {
                var id = boxMenu.boxId, name = boxMenu.boxName
                boxMenu.dismiss()
                confirmDelete.ask("box", id, name)
            }
        }
    }

    ManageGroup {
        id: manageGroup
    }

    HiddenVideos {
        id: hiddenVideosWindow
    }

    ConfirmDelete {
        id: confirmDelete
    }

    MakePlaylist {
        id: makePlaylist
    }

    PlaylistToBox {
        id: playlistToBox
    }

    FollowChannel {
        id: followChannel
    }

    // The ground behind the getting started pages. Drawn here rather than by
    // the popup, because the overlay a modal popup brings swallows every press
    // in the window, and this window has no frame of its own, so that takes
    // away moving and resizing it while the pages are open.
    //
    // So the dimming is a plain rectangle, which accepts nothing, and an area
    // inside it swallows what would otherwise reach a card. Both live in the
    // window's content, which is what makes this work: the toolbar is the
    // window's header and the resize grips are in the overlay, so neither is
    // covered by either of them. The bar can still be taken hold of, the
    // window buttons still work, the edges still resize, and a press anywhere
    // else stops here instead of playing something behind the pages.
    Rectangle {
        objectName: "wizardDim"
        anchors.fill: parent
        visible: App.wizardOpen
        color: Qt.rgba(0, 0, 0, 0.45)
        z: 60

        MouseArea {
            objectName: "wizardShield"
            anchors.fill: parent
            acceptedButtons: Qt.AllButtons
            hoverEnabled: true
            // Nothing at all. The point is that the press stops here rather
            // than reaching a card and playing something behind the pages.
            onWheel: function (event) { event.accepted = true }
        }
    }

    // Shown on a fresh install and never again once there is something to
    // show. Last of the popups, so it is drawn over the rest of them.
    Wizard {
        id: wizard
    }

    // A checklist rather than a menu, because a menu of a hundred playlists is
    // not something anyone can find anything in.
    Popup {
        id: playlistChooser
        objectName: "playlistChooser"
        anchors.centerIn: parent
        // The same size as the one for the linked playlists below. Two
        // windows that do the same thing to two lists are one window as far
        // as the eye is concerned, and a step in size between them reads as a
        // step in importance.
        width: Math.min(560, root.width - 80)
        height: Math.min(520, root.height - 80)
        padding: 16
        modal: true
        focus: true
        onOpened: {
            reload()
            chooserFilter.text = ""
            chooserFilter.forceActiveFocus()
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
            all = App.allPlaylists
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
            var text = chooserFilter.text.trim().toLowerCase()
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
            var shown = chooserList.model
            var scrolled = chooserList.contentY
            App.movePlaylistTo(shown[from].ext_id, shown[to].ext_id)
            reload()
            Qt.callLater(function () { chooserList.contentY = scrolled })
        }

        Column {
            anchors.fill: parent
            spacing: 10

            Label {
                textFormat: Text.PlainText
                text: "Which playlists to show"
                color: Theme.colors.text
                font.pixelSize: 14
                font.weight: Font.DemiBold
            }

            TextField {
                id: chooserFilter
                objectName: "chooserFilter"
                width: parent.width
                placeholderText: "Filter by name"
                color: Theme.colors.text
                placeholderTextColor: Theme.colors.textMuted
                background: Rectangle {
                    radius: 6
                    color: Theme.colors.background
                    border.width: 1
                    border.color: chooserFilter.activeFocus ? Theme.colors.accent
                                                            : Theme.colors.border
                }
            }

            ListView {
                id: chooserList
                objectName: "chooserList"
                width: parent.width
                height: parent.height - y - closeRow.height - 20
                clip: true
                model: playlistChooser.matching()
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
                    id: chooserOrder
                    objectName: "chooserOrder"
                    parent: chooserList
                    list: chooserList
                    rowHeight: 30
                    rowCount: chooserList.count
                    onDropped: (from, to) => playlistChooser.moveShown(from, to)
                }
                // Laid out here rather than left to the control. A CheckBox
                // with its own contentItem draws the box after the text, so a
                // long name ran straight into it.
                delegate: Item {
                    id: entry
                    objectName: "chooserRow"
                    required property var modelData
                    required property int index
                    width: chooserList.width - 12
                    height: 30
                    // Left where it is while it is carried, faded, so the eye
                    // knows which one is on the move.
                    opacity: chooserOrder.from === entry.index ? 0.35 : 1.0

                    DragGrip {
                        id: grip
                        objectName: "chooserGrip"
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        onBegan: (y, pressY) => chooserOrder.begin(entry.index, entry.modelData.title, y, pressY)
                        onCarried: (y) => chooserOrder.carry(y)
                        onEnded: chooserOrder.finish()
                    }

                    CheckBox {
                        id: box
                        objectName: "chooserShowBox"
                        anchors.left: grip.right
                        anchors.verticalCenter: parent.verticalCenter
                        checked: !playlistChooser.away[entry.modelData.ext_id]
                        onToggled: playlistChooser.toggle(entry.modelData.ext_id, !checked)

                        HintBubble {
                            parent: box
                            shown: box.hovered
                            words: "Show it in the sidebar. Unticked, it is kept but out of sight"
                        }
                    }

                    Label {
                        textFormat: Text.PlainText
                        anchors.left: box.right
                        anchors.leftMargin: 4
                        anchors.right: countLabel.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: entry.modelData.title
                        color: Theme.colors.text
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }

                    Label {
                        id: countLabel
                        textFormat: Text.PlainText
                        anchors.right: musicLabel.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: entry.modelData.items ? entry.modelData.items + " videos" : ""
                        color: Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    // A tick here sends a press on one of this playlist's
                    // videos to the music player instead of mpv. The word is
                    // a label of its own rather than the box's own text,
                    // which this style draws in a colour of its choosing.
                    Label {
                        id: musicLabel
                        textFormat: Text.PlainText
                        anchors.right: musicBox.left
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Music"
                        color: musicBox.checked ? Theme.colors.accent : Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    CheckBox {
                        id: musicBox
                        objectName: "chooserMusicBox"
                        anchors.right: reverseLabel.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        checked: entry.modelData.is_music === 1
                        onToggled: {
                            App.setPlaylistMusic(entry.modelData.ext_id, checked)
                            playlistChooser.reload()
                        }

                        HintBubble {
                            parent: musicBox
                            shown: musicBox.hovered
                            words: "Play its videos in the music player rather than "
                                   + (App.videosInWeave ? "as videos" : "in mpv")
                        }
                    }

                    // Drawn and played from its end, for a list that grows at
                    // the bottom and is wanted newest first, or the other way.
                    Label {
                        id: reverseLabel
                        textFormat: Text.PlainText
                        anchors.right: reverseBox.left
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Reversed"
                        color: reverseBox.checked ? Theme.colors.accent : Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    CheckBox {
                        id: reverseBox
                        objectName: "chooserReverseBox"
                        anchors.right: parent.right
                        anchors.verticalCenter: parent.verticalCenter
                        checked: !!entry.modelData.reversed
                        onToggled: {
                            App.setPlaylistReversed(entry.modelData.ext_id, checked)
                            playlistChooser.reload()
                        }

                        HintBubble {
                            parent: reverseBox
                            shown: reverseBox.hovered
                            words: "Show and play it from its last video to its first"
                        }
                    }

                    // The whole row is the target, not just the box, but not
                    // the boxes at the end, which do their own thing.
                    MouseArea {
                        anchors.left: box.right
                        anchors.right: countLabel.right
                        anchors.top: parent.top
                        anchors.bottom: parent.bottom
                        onClicked: playlistChooser.toggle(
                                       entry.modelData.ext_id,
                                       !playlistChooser.away[entry.modelData.ext_id])
                    }
                }

            }

            Row {
                id: closeRow
                spacing: 8
                anchors.right: parent.right
                FlatButton {
                    text: "Hide every one"
                    onClicked: playlistChooser.setEveryOne(true)
                }
                FlatButton {
                    text: "Show every one"
                    onClicked: playlistChooser.setEveryOne(false)
                }
                FlatButton {
                    text: "Done"
                    accent: true
                    onClicked: playlistChooser.close()
                }
            }
        }
    }

    // The same shape as the chooser above, for the playlists kept off somebody
    // else's channel. Without the tick that hides one: these are here because
    // they were kept, and the thing to do with one you no longer want is to
    // let it go rather than to hide it.
    Popup {
        id: keptChooser
        objectName: "keptChooser"
        anchors.centerIn: parent
        width: Math.min(560, root.width - 80)
        height: Math.min(520, root.height - 80)
        padding: 16
        modal: true
        focus: true
        onOpened: reload()
        background: Rectangle {
            radius: 8
            color: Theme.colors.surfaceRaised
            border.width: 1
            border.color: Theme.colors.border
        }

        // A snapshot, like the other one. A live model rebuilds itself under
        // the hand that just moved a row and sends the list to the top.
        property var all: []

        function reload() { all = App.keptPlaylists }

        // Carried by the handle, the same way as in the other window.
        function moveShown(from, to) {
            var scrolled = keptList.contentY
            App.movePlaylistTo(all[from].ext_id, all[to].ext_id)
            reload()
            Qt.callLater(function () { keptList.contentY = scrolled })
        }

        Column {
            anchors.fill: parent
            spacing: 10

            Label {
                textFormat: Text.PlainText
                text: "Linked playlists"
                color: Theme.colors.text
                font.pixelSize: 14
                font.weight: Font.DemiBold
            }

            Label {
                textFormat: Text.PlainText
                width: parent.width
                text: "Playlists you kept from somebody else's channel."
                color: Theme.colors.textMuted
                font.pixelSize: 11
                wrapMode: Text.Wrap
            }

            ListView {
                id: keptList
                objectName: "keptList"
                width: parent.width
                height: parent.height - y - keptCloseRow.height - 20
                clip: true
                model: keptChooser.all
                cacheBuffer: 100000
                // Never dragged by the mouse, for the same reason as the
                // other window's list.
                acceptedButtons: Qt.NoButton
                ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

                DragOrder {
                    id: keptOrder
                    objectName: "keptOrder"
                    parent: keptList
                    list: keptList
                    rowHeight: 34
                    rowCount: keptList.count
                    inset: 0
                    onDropped: (from, to) => keptChooser.moveShown(from, to)
                }

                delegate: Item {
                    id: keptEntry
                    required property var modelData
                    required property int index
                    width: keptList.width
                    height: 34
                    opacity: keptOrder.from === keptEntry.index ? 0.35 : 1.0

                    DragGrip {
                        id: keptGrip
                        objectName: "keptGrip"
                        anchors.left: parent.left
                        anchors.verticalCenter: parent.verticalCenter
                        onBegan: (y, pressY) => keptOrder.begin(keptEntry.index, keptEntry.modelData.title, y, pressY)
                        onCarried: (y) => keptOrder.carry(y)
                        onEnded: keptOrder.finish()
                    }

                    Label {
                        id: keptName
                        textFormat: Text.PlainText
                        anchors.left: keptGrip.right
                        anchors.leftMargin: 4
                        anchors.right: keptCount.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: keptEntry.modelData.title
                        color: Theme.colors.text
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }

                    Label {
                        id: keptCount
                        textFormat: Text.PlainText
                        anchors.right: keptMusicLabel.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        text: keptEntry.modelData.items ? keptEntry.modelData.items + " videos" : ""
                        color: Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    Label {
                        id: keptMusicLabel
                        textFormat: Text.PlainText
                        anchors.right: keptMusicBox.left
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Music"
                        color: keptMusicBox.checked ? Theme.colors.accent : Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    CheckBox {
                        id: keptMusicBox
                        objectName: "keptMusicBox"
                        anchors.right: keptReverseLabel.left
                        anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        checked: keptEntry.modelData.is_music === 1
                        onToggled: {
                            App.setPlaylistMusic(keptEntry.modelData.ext_id, checked)
                            keptChooser.reload()
                        }

                        HintBubble {
                            parent: keptMusicBox
                            shown: keptMusicBox.hovered
                            words: "Play its videos in the music player rather than "
                                   + (App.videosInWeave ? "as videos" : "in mpv")
                        }
                    }

                    // The same as the Reverse button above the playlist itself.
                    Label {
                        id: keptReverseLabel
                        textFormat: Text.PlainText
                        anchors.right: keptReverseBox.left
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Reversed"
                        color: keptReverseBox.checked ? Theme.colors.accent : Theme.colors.textMuted
                        font.pixelSize: 11
                    }

                    CheckBox {
                        id: keptReverseBox
                        objectName: "keptReverseBox"
                        anchors.right: keptDrop.left
                        anchors.rightMargin: 8
                        anchors.verticalCenter: parent.verticalCenter
                        checked: !!keptEntry.modelData.reversed
                        onToggled: {
                            App.setPlaylistReversed(keptEntry.modelData.ext_id, checked)
                            keptChooser.reload()
                        }

                        HintBubble {
                            parent: keptReverseBox
                            shown: keptReverseBox.hovered
                            words: "Show and play it from its last video to its first"
                        }
                    }

                    FlatButton {
                        id: keptDrop
                        objectName: "keptDrop"
                        anchors.right: parent.right
                        anchors.rightMargin: 2
                        anchors.verticalCenter: parent.verticalCenter
                        text: "Let it go"
                        onClicked: {
                            App.keepPlaylist(keptEntry.modelData.ext_id, false)
                            keptChooser.reload()
                        }
                    }
                }
            }

            Label {
                textFormat: Text.PlainText
                visible: keptChooser.all.length === 0
                width: parent.width
                text: "Nothing kept. A playlist on a channel page has a Keep button."
                color: Theme.colors.textMuted
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }

            Row {
                id: keptCloseRow
                spacing: 8
                anchors.right: parent.right

                FlatButton {
                    text: "Done"
                    accent: true
                    onClicked: keptChooser.close()
                }
            }
        }
    }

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

        readonly property bool aGroup: root.namingKind === "group"
        readonly property bool songs: root.namingKind === "musicbox"
        // Weave's own queue, or the playlist mpv holds.
        readonly property bool aQueue: root.namingKind === "queuebox"
                                       || root.namingKind === "mpvbox"
        readonly property bool renaming: root.namingId >= 0

        function commit() {
            var name = nameField.text.trim()
            if (name === "") {
                namePopup.close()
                return
            }
            if (namePopup.aQueue) {
                if (root.namingKind === "mpvbox")
                    App.companionSaveQueue(name)
                else
                    App.saveQueueAsBox(name)
                namePopup.close()
                return
            }
            if (namePopup.songs) {
                if (namePopup.renaming) {
                    App.renameMusicBox(root.namingId, name)
                } else {
                    var made = App.createMusicBox(name)
                    var song = root.namingSong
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
                    App.renameGroup(root.namingId, name)
                else
                    App.renameBox(root.namingId, name)
            } else if (namePopup.aGroup) {
                var group = App.createGroup(name)
                if (group >= 0 && root.namingKey !== "")
                    App.addChannelToGroup(group, root.namingKey)
            } else {
                var box = App.createBox(name)
                if (box >= 0 && root.namingKey !== "")
                    App.addToBox(box, root.namingKey)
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
}
