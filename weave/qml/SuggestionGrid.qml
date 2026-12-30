import QtQuick
import QtQuick.Controls

// What YouTube suggests beside what is playing, as pictures, with a line above
// them when there is something to say about why there are none.
Item {
    id: suggestions

    // What its parts are found by, "nowPlaying" or "watching".
    property string stem: ""
    property string note: ""
    property var tiles: []
    // The keys of those in the queue already.
    property var queued: []

    signal chosen(int index)
    signal askedFor(int index, string key)

    RaisedNote {
        objectName: suggestions.stem + "RecommendedNote"
        width: parent.width
        text: suggestions.note
    }

    GridView {
        id: tileGrid
        objectName: suggestions.stem + "Recommended"
        anchors.fill: parent
        anchors.topMargin: suggestions.note !== "" ? 60 : 0
        clip: true
        model: suggestions.tiles
        readonly property int gap: 12
        readonly property int columns: Math.max(2, Math.floor((width + gap) / (250 + gap)))
        cellWidth: Math.floor(width / columns)
        cellHeight: Math.round((cellWidth - gap) * 9 / 16) + gap
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

        delegate: Item {
            id: cell
            objectName: suggestions.stem + "Tile"
            required property var modelData
            required property int index
            width: tileGrid.cellWidth
            height: tileGrid.cellHeight

            VideoTile {
                width: cell.width - tileGrid.gap
                height: cell.height - tileGrid.gap
                key: cell.modelData.key
                title: cell.modelData.title
                channel: cell.modelData.channel
                picture: cell.modelData.picture
                duration: cell.modelData.duration
                queued: suggestions.queued.indexOf(cell.modelData.key) >= 0
                channelLeads: cell.modelData.channelId !== ""
                onChannelChosen: App.openChannel("yt:" + cell.modelData.channelId)
                onChosen: suggestions.chosen(cell.index)
                onAskedFor: suggestions.askedFor(cell.index, cell.modelData.key)
            }
        }
    }

    SmoothScroll {
        flickable: tileGrid
        step: tileGrid.cellHeight * App.scrollRowsPerNotch
    }
}
