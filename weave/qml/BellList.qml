import QtQuick
import QtQuick.Controls

// The announced streams somebody asked to be told about, under the bell in
// the top bar.
//
// Small cards that take the same presses as a card on a page: a click plays
// or opens it, a right click brings the same menu, and what the menu did is
// said on the picture. One that rings stands on top, marked, until it is
// answered. The card itself goes with its ✕ or once its stream has ended.
Popup {
    id: list
    objectName: "bellList"

    // A menu opened from one of the cards is outside this window as far as
    // the window is concerned, so a press in it would close the list, and
    // with it the picture the menu answers on.
    property bool menuOpen: false

    signal playRequested(string key)
    signal menuRequested(string key, string channelKey)

    readonly property int rowHeight: 72

    width: 430
    padding: 6
    // Never over the edge of a window dragged small.
    margins: 8
    height: Math.min((parent && parent.Window.window ? parent.Window.window.height : 600) - 80,
                     list.topPadding + list.bottomPadding + 36
                     + (Reminders.count > 0 ? Math.min(cards.contentHeight, 6.5 * rowHeight) + 2
                                            : nothing.height + 44))
    modal: false
    // It opens by itself when one rings, and must not take the keys from
    // whatever is being typed into at that moment.
    focus: false
    // The bell itself closes it with a press of its own, so that press is not
    // one outside it.
    closePolicy: list.menuOpen ? Popup.NoAutoClose
                               : Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent

    background: Rectangle {
        radius: 10
        color: Theme.colors.surface
        border.width: 1
        border.color: Reminders.ringing ? Theme.colors.accent : Theme.colors.border
    }

    // The one that just rang is on top, so that is where the list stands.
    function showFirst() { cards.positionViewAtBeginning() }

    contentItem: Item {
        Label {
            id: heading
            textFormat: Text.PlainText
            x: 8
            height: 32
            verticalAlignment: Text.AlignVCenter
            text: "Reminders"
            color: Theme.colors.text
            font.pixelSize: 13
            font.weight: Font.DemiBold
        }

        Column {
            id: nothing
            objectName: "bellListEmpty"
            visible: Reminders.count === 0
            anchors.top: heading.bottom
            anchors.topMargin: 14
            anchors.horizontalCenter: parent.horizontalCenter
            width: parent.width - 60
            spacing: 6

            Label {
                textFormat: Text.PlainText
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: "No reminders yet"
                color: Theme.colors.text
                font.pixelSize: 13
                font.weight: Font.DemiBold
            }
            Label {
                objectName: "bellListHow"
                textFormat: Text.PlainText
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                text: "Press the bell on an announced stream and Weave rings "
                      + (Reminders.leadMinutes > 0
                         ? Reminders.leadMinutes + " minutes before it starts"
                         : "when it starts") + ", as long as Weave is open."
                color: Theme.colors.textMuted
                font.pixelSize: 12
                wrapMode: Text.Wrap
            }
        }

        SmoothScroll { flickable: cards }

        ListView {
            id: cards
            objectName: "bellCards"
            anchors.top: heading.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            clip: true
            model: Reminders.model
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded; width: 8 }

            delegate: BellCard {
                width: cards.width
                height: list.rowHeight
                // Read once a second, and only while somebody can see it.
                countdown: list.visible ? Reminders.left(model.startsAt, Reminders.now) : ""
                title: model.title
                channelTitle: model.channelTitle
                thumbnail: model.thumbnail
                whenText: model.whenText
                ringing: model.ringing
                isLive: model.isLive
                starting: App.startingKey === model.key
                note: App.cardNoteKey === model.key ? App.cardNote : ""
                noteBusy: App.cardNoteKey === model.key && App.cardNoteBusy
                onPlayRequested: list.playRequested(model.key)
                onMenuRequested: list.menuRequested(model.key, model.channelKey)
                onAnswered: Reminders.gotIt(model.key)
                onRemoved: Reminders.remove(model.key)
            }
        }
    }
}
