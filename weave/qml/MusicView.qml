import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Listening rather than watching. It opens on what YouTube Music opens on,
// because a library that is empty is not a place to start from.
Item {
    id: view
    // The page moves when you arrive on it, and what moves is drawn inside
    // this, so it is cut off at the edges rather than reaching the bar above
    // or the one below.
    clip: true
    // Lent out so the window can carry it, the way the other pages lend the
    // part of themselves that scrolls.
    readonly property Item body: layout

    // Wide tiles that fill the page from edge to edge, as the companion's do:
    // as many as fit at their smallest, and what is left over shared between
    // them. The size lives here since the shelves, a box and a section in full
    // all lay the same tiles out.
    readonly property int smallestTile: 250
    readonly property int tileSpacing: 12
    readonly property int perRow:
        Math.max(2, Math.floor((layout.width + tileSpacing) / (smallestTile + tileSpacing)))
    readonly property int tileWidth: Math.floor((layout.width + tileSpacing) / perRow) - tileSpacing
    readonly property int tileHeight: Math.round(tileWidth * 9 / 16)

    // The one section opened in full, empty when the page is not on one. The
    // shelves, one section in full and a track list are the three things this
    // view shows, and exactly one of them is up at a time.
    readonly property var openShelf: App.musicShelfPage

    // Read once here. Every read of one of these off App runs its getter again,
    // the database included, and a box of songs was asked for once per tile.
    readonly property var tabSongs: App.musicTabSongs
    readonly property var foundSongs: App.musicResults
    readonly property var homeShelves: App.musicShelves

    // A new box is named in the window's own popup, so it is asked for from
    // here, with the song it was asked for from when there is one.
    signal newBoxRequested(var song)

    // Which box the boxes row's own menu was opened on.
    property int chipBox: -1

    // The window's sideways step between tabs, lent in so the part under the
    // tabs moves the way every other row of tabs in the window moves it.
    property real slide: 0
    property real fade: 1
    signal tabRequested(int boxId)

    // The tabs are only for the page the music opens on. A search, a list
    // or a whole section has its own way back to it.
    readonly property bool onHome: view.foundSongs.length === 0 && !view.onShelfPage

    // Right pressing a song offers to keep it. One menu for both the shelves
    // and the whole section page, told which tile it was opened on.
    property int askedShelf: -1
    property int askedItem: -1
    property int askedResult: -1

    // A tile of the box a tab shows.
    property int askedTab: -1

    function askAboutTab(index) {
        view.askedShelf = -1
        view.askedItem = -1
        view.askedResult = -1
        view.askedTab = index
        songBoxMenu.holding = App.songBoxes("tab", index, -1)
        songMenu.popup()
    }

    function askAboutResult(resultIndex) {
        view.askedTab = -1
        view.askedShelf = -1
        view.askedItem = -1
        view.askedResult = resultIndex
        songBoxMenu.holding = App.songBoxes("result", resultIndex, -1)
        songMenu.popup()
    }

    function askAbout(shelfIndex, itemIndex) {
        view.askedTab = -1
        view.askedResult = -1
        view.askedShelf = shelfIndex
        view.askedItem = itemIndex
        songBoxMenu.holding = App.songBoxes("shelf", shelfIndex, itemIndex)
        songMenu.popup()
    }

    // A box's own menu, from a right press on it in the row at the top.
    ThemedMenu {
        id: chipMenu
        objectName: "boxChipMenu"
        implicitWidth: 200

        ThemedMenuItem {
            text: "Play it"
            onTriggered: { App.playMusicBox(view.chipBox, false); chipMenu.dismiss() }
        }

        ThemedMenuItem {
            text: "Shuffle it"
            onTriggered: { App.playMusicBox(view.chipBox, true); chipMenu.dismiss() }
        }

        ThemedMenuSeparator {}

        ThemedMenuItem {
            text: "Music settings"
            onTriggered: { App.showMusicSettings(); chipMenu.dismiss() }
        }
    }

    ThemedMenu {
        id: songMenu
        objectName: "songMenu"

        // Queueing comes first, since it is about what happens next and that
        // is the reason to press a song rather than play it. Only while
        // something is playing, because with an empty player there is no
        // queue to add to and no next to be.
        ThemedMenuItem {
            objectName: "songPlayNextEntry"
            visible: Audio.hasQueue
            height: visible ? implicitHeight : 0
            text: "Play it next"
            onTriggered: {
                App.queueSong(songBoxMenu.where, songBoxMenu.first, songBoxMenu.second, true)
                songMenu.dismiss()
            }
        }

        ThemedMenuItem {
            objectName: "songQueueEntry"
            visible: Audio.hasQueue
            height: visible ? implicitHeight : 0
            text: "Add to the queue"
            onTriggered: {
                App.queueSong(songBoxMenu.where, songBoxMenu.first, songBoxMenu.second, false)
                songMenu.dismiss()
            }
        }

        // One entry for both, since keeping a song is the same act whether it
        // was drawn as a tile or as a row in a list that was opened.
        ThemedMenuItem {
            objectName: "songFavoriteEntry"
            // Read from the ticks of the menu below, which are asked for at
            // every opening. A call here would be answered once and kept until
            // the pointer asked about another tile.
            readonly property bool kept: songBoxMenu.holding.indexOf(0) >= 0
            text: kept ? "Remove from favorites" : "Add to favorites"
            onTriggered: {
                // The first of the boxes is the favorites.
                App.putSongInBox(songBoxMenu.where, songBoxMenu.first, songBoxMenu.second, 0)
                songMenu.dismiss()
            }
        }

        // Into one of the boxes, or a new one, or out of one again.
        BoxMenu {
            id: songBoxMenu
            objectName: "songBoxMenu"
            owner: songMenu
            where: view.askedTab >= 0 ? "tab" : view.askedResult >= 0 ? "result" : "shelf"
            first: view.askedTab >= 0 ? view.askedTab
                                      : view.askedResult >= 0 ? view.askedResult : view.askedShelf
            second: view.askedTab >= 0 || view.askedResult >= 0 ? -1 : view.askedItem
            onNewBoxWanted: (song) => view.newBoxRequested(song)
        }

        // Only on a box's own tab, where taking a song out is the obvious
        // thing to want.
        ThemedMenuItem {
            objectName: "songOutOfBox"
            visible: view.askedTab >= 0
            height: visible ? implicitHeight : 0
            text: "Take it out of this box"
            onTriggered: {
                App.takeOutOfMusicTab(view.askedTab)
                songMenu.dismiss()
            }
        }

        ThemedMenuSeparator {}

        // The song as the video it is, wherever videos play, the way a card
        // plays.
        ThemedMenuItem {
            objectName: "songWatchEntry"
            text: App.videosInWeave ? "Watch in Weave" : "Watch in mpv"
            onTriggered: {
                App.watchSong(songBoxMenu.where, songBoxMenu.first, songBoxMenu.second)
                songMenu.dismiss()
            }
        }
    }
    readonly property var openShelfItems: openShelf.items ? openShelf.items : []
    readonly property bool onShelfPage: openShelfItems.length > 0

    ColumnLayout {
        id: layout
        anchors.fill: parent
        anchors.margins: 14
        spacing: 12

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            TextField {
                id: query
                Layout.fillWidth: true
                placeholderText: "Search YouTube Music"
                color: Theme.colors.text
                placeholderTextColor: Theme.colors.textMuted
                background: Rectangle {
                    radius: 6
                    color: Theme.colors.background
                    border.width: 1
                    border.color: query.activeFocus ? Theme.colors.accent : Theme.colors.border
                }
                onAccepted: {
                    if (!musicSuggestions.takePicked()) {
                        App.clearSuggestions()
                        App.musicSearch(text)
                    }
                }
                Keys.onEscapePressed: (event) => {
                    event.accepted = musicSuggestions.opened
                    if (musicSuggestions.opened) App.clearSuggestions()
                }
                Keys.onDownPressed: (event) => { event.accepted = musicSuggestions.move(1) }
                Keys.onUpPressed: (event) => { event.accepted = musicSuggestions.move(-1) }
                // The same as the search box at the top, from the music side.
                onTextEdited: musicSuggestTimer.restart()
                onActiveFocusChanged: if (!activeFocus) musicSuggestLeave.restart()

                Timer {
                    id: musicSuggestTimer
                    interval: 150
                    onTriggered: App.suggest("music", query.text)
                }
                Timer {
                    id: musicSuggestLeave
                    interval: 200
                    onTriggered: if (!query.activeFocus) App.clearSuggestions()
                }

                SuggestionList {
                    id: musicSuggestions
                    objectName: "musicSuggestions"
                    field: query
                    where: "music"
                    onChosen: (words) => {
                        musicSuggestTimer.stop()
                        App.clearSuggestions()
                        query.text = words
                        App.musicSearch(words)
                    }
                }

                // Walking back to the shelves with the mouse buttons leaves
                // no list behind, so the words that opened it should go too.
                // Only while the box is not being typed in, since a search
                // that has not been sent yet is still wanted.
                Connections {
                    target: App
                    function onMusicChanged() {
                        if (App.musicResults.length === 0 && !query.activeFocus)
                            query.text = ""
                    }
                }
            }

            FlatButton {
                text: App.musicSearching ? "Working" : "Search"
                accent: true
                enabled: !App.musicSearching
                onClicked: App.musicSearch(query.text)
            }

            FlatButton {
                // These are YouTube likes rather than YouTube Music likes. The
                // two lists are separate and this is the one with anything in.
                text: "Liked"
                enabled: !App.musicSearching
                onClicked: App.playLiked()
            }

            FlatButton {
                objectName: "musicHomeButton"
                visible: view.foundSongs.length > 0 || view.onShelfPage
                // Always the shelves, never one step back. A search left open
                // is still there when the Music tab is pressed again, and a
                // button that walked back from it went to whatever page was
                // open before, so the only way home was the whole history.
                // The mouse's back button is the one that walks.
                text: "Back to music"
                onClicked: {
                    query.text = ""
                    App.clearResults()
                }
            }

            FlatButton {
                visible: view.foundSongs.length === 0 && !view.onShelfPage
                text: "Refresh"
                onClicked: App.refreshMusic()
            }

        }

        // ---- the tabs ---------------------------------------------------
        //
        // The shelves YouTube Music offers, then every box. Pressing one
        // steps sideways to it the way the tabs of a channel do, and only
        // what is under the row moves.
        Flow {
            objectName: "boxChips"
            visible: view.onHome
            Layout.fillWidth: true
            spacing: 8

            Rectangle {
                id: shelvesTab
                objectName: "shelvesTab"
                readonly property bool chosen: App.musicTab < 0
                height: 30
                radius: 15
                width: shelvesWords.implicitWidth + 28
                color: chosen ? Theme.wash(Theme.colors.accent, 0.26)
                              : (shelvesHover.hovered ? Theme.wash(Theme.colors.accent, 0.16)
                                                      : Theme.colors.surfaceRaised)
                border.width: 1
                border.color: chosen || shelvesHover.hovered
                              ? Theme.wash(Theme.colors.accent, 0.6) : Theme.colors.border

                Label {
                    id: shelvesWords
                    textFormat: Text.PlainText
                    anchors.centerIn: parent
                    text: "Shelves"
                    color: Theme.colors.text
                    font.pixelSize: 12
                    font.weight: shelvesTab.chosen ? Font.DemiBold : Font.Normal
                }

                HoverHandler { id: shelvesHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: view.tabRequested(-1) }
            }

            Repeater {
                model: App.musicBoxes

                Rectangle {
                    id: chip
                    objectName: "boxChip"
                    required property var modelData
                    readonly property bool chosen: App.musicTab === modelData.id
                    height: 30
                    radius: 15
                    width: chipWords.implicitWidth + 28
                    color: chosen ? Theme.wash(Theme.colors.accent, 0.26)
                                  : (chipHover.hovered ? Theme.wash(Theme.colors.accent, 0.16)
                                                       : Theme.colors.surfaceRaised)
                    border.width: 1
                    border.color: chosen || chipHover.hovered
                                  ? Theme.wash(Theme.colors.accent, 0.6) : Theme.colors.border

                    Row {
                        id: chipWords
                        anchors.centerIn: parent
                        spacing: 8

                        Label {
                            textFormat: Text.PlainText
                            text: (chip.modelData.fixed ? "♥  " : "") + chip.modelData.name
                            color: Theme.colors.text
                            font.pixelSize: 12
                            font.weight: chip.chosen ? Font.DemiBold : Font.Normal
                        }

                        Label {
                            textFormat: Text.PlainText
                            text: chip.modelData.count
                            color: Theme.colors.textMuted
                            font.pixelSize: 11
                            anchors.verticalCenter: parent.verticalCenter
                        }
                    }

                    HoverHandler { id: chipHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: view.tabRequested(chip.modelData.id) }
                    TapHandler {
                        acceptedButtons: Qt.RightButton
                        onTapped: {
                            view.chipBox = chip.modelData.id
                            chipMenu.popup()
                        }
                    }
                }
            }

            Rectangle {
                objectName: "newBoxChip"
                height: 30
                radius: 15
                width: newBoxWords.implicitWidth + 28
                color: newBoxHover.hovered ? Theme.wash(Theme.colors.accent, 0.16) : "transparent"
                border.width: 1
                border.color: Theme.colors.border

                Label {
                    id: newBoxWords
                    textFormat: Text.PlainText
                    anchors.centerIn: parent
                    text: "+  New box"
                    color: Theme.colors.textMuted
                    font.pixelSize: 12
                }

                HoverHandler { id: newBoxHover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: view.newBoxRequested(null) }
            }
        }

        // One box, as the tiles the shelves are drawn in. Pressing one plays
        // the box from there, in its own order, and dragging one puts it
        // somewhere else in that order.
        Flickable {
            id: boxArea
            objectName: "boxArea"
            visible: view.onHome && App.musicTab >= 0
            transform: Translate { x: view.slide }
            opacity: view.fade
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: boxColumn.height
            clip: true
            // The wheel scrolls it and a held mouse does not, so a tile
            // dragged up or down is the tile moving rather than the page.
            acceptedButtons: Qt.NoButton
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            // Over the page rather than in what scrolls, so the carried tile
            // and the bar stay where the pointer is while the page moves.
            TileOrder {
                id: tileOrder
                objectName: "boxTileOrder"
                parent: boxArea
                list: boxArea
                grid: boxFlow
                tileWidth: view.tileWidth
                tileHeight: view.tileHeight
                spacing: view.tileSpacing
                count: view.tabSongs.length
                tiles: boxTiles
                onDropped: (from, before) => App.moveMusicTabSong(from, before)
            }

            ColumnLayout {
                id: boxColumn
                width: boxArea.width
                spacing: 10

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 8

                    Label {
                        objectName: "boxSongCount"
                        textFormat: Text.PlainText
                        visible: view.tabSongs.length > 0
                        text: (view.tabSongs.length === 1
                               ? "1 song" : view.tabSongs.length + " songs").toUpperCase()
                        color: Theme.colors.textMuted
                        font.pixelSize: 10
                        font.letterSpacing: 1.2
                        font.weight: Font.DemiBold
                    }

                    Item { Layout.fillWidth: true }

                    FlatButton {
                        objectName: "boxPlay"
                        visible: view.tabSongs.length > 0
                        text: "Play"
                        onClicked: App.playMusicBox(App.musicTab, false)
                    }

                    FlatButton {
                        objectName: "boxShuffle"
                        visible: view.tabSongs.length > 1
                        text: "Shuffle"
                        onClicked: App.playMusicBox(App.musicTab, true)
                    }
                }

                Label {
                    objectName: "boxEmpty"
                    textFormat: Text.PlainText
                    visible: view.tabSongs.length === 0
                    Layout.fillWidth: true
                    Layout.topMargin: 20
                    text: "Nothing in this box yet. Right click a song anywhere and choose "
                          + "Put in a box, or keep the whole queue from beside its Clear."
                    color: Theme.colors.textMuted
                    font.pixelSize: 12
                    wrapMode: Text.Wrap
                }

                Flow {
                    id: boxFlow
                    objectName: "boxTiles"
                    Layout.fillWidth: true
                    spacing: view.tileSpacing

                    Repeater {
                        id: boxTiles
                        model: view.tabSongs

                        MusicTile {
                            id: boxTile
                            required property var modelData
                            required property int index
                            width: view.tileWidth
                            height: view.tileHeight
                            // Where it was taken from stays marked while it
                            // is carried.
                            opacity: tileOrder.from === index ? 0.35 : 1.0
                            title: modelData.title
                            subtitle: modelData.subtitle
                            picture: modelData.thumbnail
                            subtitleLeads: (modelData.artistId || "") !== ""
                            onSubtitleChosen: App.openArtistChannel(modelData.artistId)
                            onChosen: App.playMusicTabSong(index)
                            onAskedFor: view.askAboutTab(index)

                            // The whole tile is taken hold of. A press that
                            // does not move still plays it.
                            carriable: view.tabSongs.length > 1
                            onCarryBegan: (x, y, pressY) => tileOrder.begin(
                                boxTile.index, boxTile.title, boxTile.subtitle,
                                boxTile.picture, x, y, pressY)
                            onCarried: (x, y) => tileOrder.carry(x, y)
                            onCarryEnded: tileOrder.finish()
                        }
                    }
                }
            }
        }

        // ---- what is showing --------------------------------------------

        Flickable {
            id: shelfArea
            objectName: "shelfArea"
            visible: view.onHome && App.musicTab < 0
            transform: Translate { x: view.slide }
            opacity: view.fade
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: shelfColumn.height
            clip: true
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            ColumnLayout {
                id: shelfColumn
                width: shelfArea.width
                spacing: 26

                Repeater {
                    model: view.homeShelves
                    ColumnLayout {
                        id: shelf
                        required property var modelData
                        required property int index
                        // Named, so a tile inside can say which shelf it is in
                        // without colliding with its own index.
                        readonly property int shelfIndex: index
                        readonly property bool saved: modelData.kind === "saved"
                        // Two rows and no more, so a section stays something
                        // glanced at rather than a page in its own right. What
                        // does not fit is behind See all, beside the heading.
                        readonly property int total: modelData.items.length
                        readonly property int shown: Math.min(total, 2 * view.perRow)
                        readonly property bool overflowing: total > shown
                        Layout.fillWidth: true
                        spacing: 8

                        RowLayout {
                            Layout.fillWidth: true
                            // As tall without the button as with it, so every
                            // heading is as far from its tiles.
                            Layout.preferredHeight: 28
                            spacing: 8

                            Label {
                                textFormat: Text.PlainText
                                text: shelf.modelData.title
                                color: Theme.colors.text
                                font.pixelSize: 16
                                font.weight: Font.DemiBold
                            }

                            // The order and which ones show are kept in the
                            // music settings, opened from beside Music in the
                            // sidebar, rather than in arrows on every heading.

                            Item { Layout.fillWidth: true }

                            FlatButton {
                                objectName: "seeAll" + shelf.shelfIndex
                                visible: shelf.overflowing
                                text: "See all " + shelf.total
                                onClicked: App.openShelf(shelf.shelfIndex)
                            }
                        }

                        // The tiles are made once the section is within a
                        // window's height of being looked at, and kept from
                        // then on. All of them at once is a stand still on
                        // opening the page, for tiles mostly far below it.
                        // The room they take is known, so nothing moves.
                        Loader {
                            id: tiles
                            readonly property int rows: Math.ceil(shelf.shown / view.perRow)
                            // Every section is at the top until it is put in
                            // its place.
                            readonly property bool near: (shelf.index === 0 || shelf.y > 0)
                                && shelf.y < shelfArea.contentY + 2 * shelfArea.height
                                && shelf.y + shelf.height > shelfArea.contentY - shelfArea.height
                            active: false
                            onNearChanged: if (near) active = true
                            Component.onCompleted: if (near) active = true
                            Layout.fillWidth: true
                            Layout.preferredHeight: rows * view.tileHeight
                                                    + (rows - 1) * view.tileSpacing
                            sourceComponent: Flow {
                                objectName: "shelfRow" + shelf.shelfIndex
                                spacing: view.tileSpacing
                                Repeater {
                                    model: shelf.modelData.items
                                    MusicTile {
                                        required property var modelData
                                        required property int index
                                        // A Flow skips what is not visible, so
                                        // what does not fit costs a delegate and
                                        // no space, and no picture either.
                                        visible: index < shelf.shown
                                        width: view.tileWidth
                                        height: view.tileHeight
                                        title: modelData.title
                                        subtitle: modelData.subtitle
                                        picture: index < shelf.shown ? modelData.thumbnail : ""
                                        removable: shelf.saved
                                        // The name under a tile goes to whoever
                                        // made it, where the entry carries an
                                        // address for them.
                                        subtitleLeads: (modelData.artistId || "") !== ""
                                        onSubtitleChosen: App.openArtistChannel(modelData.artistId)
                                        onChosen: shelf.saved
                                                  ? App.playSource(modelData.sourceId)
                                                  : App.playShelfItem(shelf.shelfIndex, index)
                                        onAskedFor: if (!shelf.saved)
                                                        view.askAbout(shelf.shelfIndex, index)
                                        onRemoveRequested: App.removeSource(modelData.sourceId)
                                    }
                                }
                            }
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    Layout.fillWidth: true
                    visible: view.homeShelves.length === 0
                    text: App.musicSearching ? "Loading"
                                             : "Nothing to show yet. Search, or press Liked."
                    color: Theme.colors.textMuted
                    font.pixelSize: 13
                }

                Item { Layout.preferredHeight: 4 }
            }
        }

        // ---- one section in full -----------------------------------------

        RowLayout {
            visible: view.onShelfPage
            Layout.fillWidth: true
            Label {
                textFormat: Text.PlainText
                text: (view.openShelf.title ? view.openShelf.title : "").toUpperCase()
                color: Theme.colors.textMuted
                font.pixelSize: 10
                font.letterSpacing: 1.2
                font.weight: Font.DemiBold
            }
            Item { Layout.fillWidth: true }
            Label {
                textFormat: Text.PlainText
                text: view.openShelfItems.length + " entries"
                color: Theme.colors.textMuted
                font.pixelSize: 11
            }
        }

        Flickable {
            id: shelfPageArea
            objectName: "shelfPage"
            visible: view.onShelfPage
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: shelfPageFlow.height
            clip: true
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            Flow {
                id: shelfPageFlow
                objectName: "shelfPageFlow"
                width: shelfPageArea.width
                spacing: view.tileSpacing

                Repeater {
                    model: view.openShelfItems
                    MusicTile {
                        required property var modelData
                        required property int index
                        width: view.tileWidth
                        height: view.tileHeight
                        title: modelData.title
                        subtitle: modelData.subtitle
                        picture: modelData.thumbnail
                        removable: view.openShelf.kind === "saved"
                        subtitleLeads: (modelData.artistId || "") !== ""
                        onSubtitleChosen: App.openArtistChannel(modelData.artistId)
                        // Played through the section it belongs to, so a tile
                        // does the same thing here as it does on its shelf.
                        onChosen: view.openShelf.kind === "saved"
                                  ? App.playSource(modelData.sourceId)
                                  : App.playShelfItem(view.openShelf.index, index)
                        onAskedFor: if (view.openShelf.kind !== "saved")
                                        view.askAbout(view.openShelf.index, index)
                        onRemoveRequested: App.removeSource(modelData.sourceId)
                    }
                }
            }
        }

        RowLayout {
            visible: view.foundSongs.length > 0
            Layout.fillWidth: true
            Label {
                textFormat: Text.PlainText
                text: App.musicLabel.toUpperCase()
                color: Theme.colors.textMuted
                font.pixelSize: 10
                font.letterSpacing: 1.2
                font.weight: Font.DemiBold
            }
            Item { Layout.fillWidth: true }
            Label {
                textFormat: Text.PlainText
                text: view.foundSongs.length + " tracks"
                color: Theme.colors.textMuted
                font.pixelSize: 11
            }
        }

        ListView {
            id: results
            objectName: "musicResultsList"
            visible: view.foundSongs.length > 0
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 2
            model: view.foundSongs
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

            delegate: Rectangle {
                required property var modelData
                required property int index
                width: results.width
                height: 52
                radius: 6
                color: rowHover.hovered ? Theme.wash(Theme.colors.accent, 0.14)
                                        : "transparent"

                HoverHandler { id: rowHover }
                TapHandler { onTapped: App.playResult(index) }
                // A song in an opened list is kept the same way a tile is.
                TapHandler {
                    acceptedButtons: Qt.RightButton
                    onTapped: view.askAboutResult(index)
                }

                Row {
                    anchors.fill: parent
                    anchors.margins: 6
                    spacing: 10

                    RoundedImage { width: 40; height: 40; radius: 5; source: modelData.thumbnail }

                    Column {
                        anchors.verticalCenter: parent.verticalCenter
                        width: parent.width - 120
                        spacing: 2
                        Label {
                            textFormat: Text.PlainText
                            width: parent.width
                            text: modelData.title
                            color: Theme.colors.text
                            font.pixelSize: 12
                            elide: Text.ElideRight
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: parent.width
                            text: modelData.artist
                            color: Theme.colors.textMuted
                            font.pixelSize: 11
                            elide: Text.ElideRight
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    anchors.right: parent.right
                    anchors.rightMargin: 12
                    anchors.verticalCenter: parent.verticalCenter
                    text: modelData.duration
                    color: Theme.colors.textMuted
                    font.pixelSize: 11
                }
            }
        }

        // ---- keeping an address ------------------------------------------

        // For the Saved shelf, so not under a box.
        RowLayout {
            visible: App.musicTab < 0
            Layout.fillWidth: true
            spacing: 8

            TextField {
                id: sourceLabel
                Layout.preferredWidth: 150
                placeholderText: "Name, optional"
                color: Theme.colors.text
                placeholderTextColor: Theme.colors.textMuted
                background: Rectangle {
                    radius: 6; color: Theme.colors.background
                    border.width: 1; border.color: Theme.colors.border
                }
            }
            TextField {
                id: sourceUrl
                Layout.fillWidth: true
                placeholderText: "Keep an address, a round the clock stream for example"
                color: Theme.colors.text
                placeholderTextColor: Theme.colors.textMuted
                background: Rectangle {
                    radius: 6; color: Theme.colors.background
                    border.width: 1; border.color: Theme.colors.border
                }
                onAccepted: addButton.save()
            }
            CheckBox {
                id: isLive
                text: "live"
                contentItem: Label {
                    textFormat: Text.PlainText
                    text: parent.text
                    color: Theme.colors.textMuted
                    font.pixelSize: 11
                    leftPadding: parent.indicator.width + 4
                    verticalAlignment: Text.AlignVCenter
                }
            }
            FlatButton {
                id: addButton
                text: "Save"
                function save() {
                    App.addSource(sourceLabel.text, sourceUrl.text, isLive.checked)
                    sourceLabel.text = ""
                    sourceUrl.text = ""
                }
                onClicked: save()
            }
        }
    }

    SmoothScroll { flickable: shelfArea }
    SmoothScroll { flickable: shelfPageArea }
    SmoothScroll { flickable: results }
}
