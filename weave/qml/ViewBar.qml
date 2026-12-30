import QtQuick
import QtQuick.Controls

// The row above the cards, on the pages that have one: the filters of a
// search, the halves of the history or of a channel, whose playlist this is,
// and how old the suggestions are.
Item {
    id: viewBar
    objectName: "gridHeader"
    readonly property bool onHistory: App.viewKind === "history"
    readonly property bool onSuggestions: App.viewKind === "recommended"
    readonly property bool onChannel: App.viewKind === "channel"
    // Only a playlist opened off a channel page. Your own were not opened
    // from anywhere and have nowhere to go back to.
    readonly property bool onPlaylist: App.viewKind === "playlist"
                                       && source.channel_key !== undefined
    // Read once: every read asks the database. Not "playlist": beside a
    // property of that name `onPlaylist` is taken for its handler and stops
    // following anything.
    readonly property var source: App.playlistView
    // What YouTube answered for a search, which can be narrowed.
    readonly property bool onWebSearch: App.viewKind === "search"
                                        && App.searchScope === "youtube"

    visible: onHistory || onSuggestions || onChannel || onPlaylist || onWebSearch
    height: visible ? 42 : 0

    // One half of the page was asked for: of the history, or of a channel.
    signal historyHalfChosen(bool music)
    signal channelTabChosen(string key)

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
            onClicked: viewBar.historyHalfChosen(false)
        }
        Tab {
            objectName: "historyMusic"
            text: "Music"
            selected: App.historyShowsMusic
            onClicked: viewBar.historyHalfChosen(true)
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
            onClicked: viewBar.channelTabChosen("videos")
        }
        // Only for a channel with a stream stored. Most channels have
        // never streamed, and a tab onto an empty half is worse than no
        // tab.
        Tab {
            objectName: "channelStreamsTab"
            visible: App.channelInfo.streams > 0
            text: "Streams"
            selected: App.channelTab === "streams"
            onClicked: viewBar.channelTabChosen("streams")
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
            onClicked: viewBar.channelTabChosen("members")
        }
        Tab {
            objectName: "channelPlaylistsTab"
            text: "Playlists"
            selected: App.channelTab === "playlists"
            onClicked: viewBar.channelTabChosen("playlists")
        }
        // Always offered, unlike Streams and Members, because whether a
        // channel has a music side cannot be known without asking and
        // asking costs a request. So the question is put when the tab is
        // pressed, and the answer is kept, an empty one included.
        Tab {
            objectName: "channelMusicTab"
            text: "Music"
            selected: App.channelTab === "music"
            onClicked: viewBar.channelTabChosen("music")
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
            text: "\u2190 " + (viewBar.source.channel_title || "channel")
            onClicked: App.openChannelPlaylists(viewBar.source.channel_key)
        }

        Label {
            objectName: "playlistHeaderTitle"
            textFormat: Text.PlainText
            anchors.left: backToChannel.right
            anchors.leftMargin: 12
            anchors.right: playlistReadAt.left
            anchors.rightMargin: 10
            anchors.verticalCenter: parent.verticalCenter
            text: viewBar.source.title || ""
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
            text: viewBar.source.reversed ? "Reversed" : "Reverse"
            accent: viewBar.source.reversed === true
            hint: "Show and play this playlist from its last video to its first"
            onClicked: App.setPlaylistReversed(viewBar.source.ext_id,
                                               !viewBar.source.reversed)
        }

        FlatButton {
            id: keepThis
            objectName: "playlistKeep"
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            text: viewBar.source.kept ? "Kept" : "Keep"
            accent: viewBar.source.kept === true
            onClicked: App.keepPlaylist(viewBar.source.ext_id,
                                        !viewBar.source.kept)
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
