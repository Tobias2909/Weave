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

    function askForName(kind, id, key, current) {
        namePopup.ask(kind, id, key, current, null)
    }

    // A new box of songs, with the song it was asked for from going straight
    // into it, or empty when it was asked for on its own.
    function askForMusicBox(song) {
        namePopup.ask("musicbox", -1, "", "", song)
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

    header: TopBar {
        id: toolBar
        host: root
        ground: root.panelColour(Theme.colors.surface)
        playlistHasRow: viewBar.onPlaylist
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

    SideBar {
        id: sidebar
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: miniPlayer.top
        anchors.topMargin: banner.height
        color: root.panelColour(Theme.colors.surface)
        onMoveRequested: root.startSystemMove()
        onBoxRequested: root.askForName("box", -1, "", "")
        onChannelsRequested: (heading) => channelsMenu.popup(heading, 0, heading.height)
        onPlaylistsRequested: playlistMenu.popup()
        onKeptRequested: keptChooser.open()
        onGroupAsked: (id, name) => {
            groupMenu.groupId = id
            groupMenu.groupName = name
            groupMenu.popup()
        }
        onBoxAsked: (id, name) => {
            boxMenu.boxId = id
            boxMenu.boxName = name
            boxMenu.popup()
        }
        onPlaylistAsked: (id, name, music) => {
            playlistRowMenu.playlistId = id
            playlistRowMenu.playlistName = name
            playlistRowMenu.isMusic = music
            playlistRowMenu.popup()
        }
        onKeptAsked: (id, name) => {
            keptPlaylistMenu.playlistId = id
            keptPlaylistMenu.playlistName = name
            keptPlaylistMenu.popup()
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
        toolBar.bells.open()
        toolBar.bells.showFirst()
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
    Binding { target: toolBar.bells; property: "menuOpen"; value: videoMenu.visible || bellHeld.running }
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
    ViewBar {
        id: viewBar
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: channelHeader.visible ? channelHeader.bottom
                                           : (liveBar.visible ? liveBar.bottom : parent.top)
        anchors.topMargin: channelHeader.visible ? 8
                                                 : (liveBar.visible ? 10 : banner.height + 10)
        onHistoryHalfChosen: (music) => root.chooseHistoryHalf(music)
        onChannelTabChosen: (key) => root.chooseChannelTab(key)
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
    GroupBar {
        id: groupBarClip
        cards: grid
        ground: windowGround
        anchors.left: grid.left
        anchors.right: grid.right
        anchors.top: grid.top
        onChosen: (key) => root.chooseGroupShows(key)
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

    LinkCard {
        id: linkCard
        pressedAt: root.lastPress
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

    PlaylistWindow { id: playlistChooser; objectName: "playlistChooser" }
    PlaylistWindow { id: keptChooser; objectName: "keptChooser"; kept: true }

    NamePopup { id: namePopup }
}
