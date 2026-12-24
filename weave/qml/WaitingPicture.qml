import QtQuick
import QtQuick.Controls
import QtQuick.Effects

// What the page a video plays on shows while an announced stream is waited
// for: the stream's own picture as a card on a dark blur of itself, its title
// and channel under it, and the time left. The same sheet mpv is given, drawn
// here, so it needs no mpv.
//
// Small in a corner there is no reading a title, so there it is the picture
// itself, darkened, with the time left across it.
Item {
    id: sheet

    // The picture the card had, which is there at once, and the large one,
    // which not every stream has and which takes its place when it does.
    property string picture: ""
    property string widePicture: ""
    property string title: ""
    property string channel: ""
    // When it begins, in seconds, or 0 with the words said instead.
    property int startsAt: 0
    property string words: ""
    property bool compact: false
    property bool effects: true

    // Everything is placed on a sheet 1080 high, whatever the size here.
    readonly property real unit: height / 1080
    property int now: Math.floor(Date.now() / 1000)
    readonly property int secondsLeft: startsAt > 0 ? startsAt - now : 0
    readonly property bool counting: secondsLeft > 0

    Timer {
        // Oftener than the second it shows, so none is seen to be skipped.
        running: sheet.visible && sheet.startsAt > 0
        interval: 200
        repeat: true
        triggeredOnStart: true
        onTriggered: sheet.now = Math.floor(Date.now() / 1000)
    }

    function clock(seconds) {
        var h = Math.floor(seconds / 3600)
        var m = Math.floor((seconds % 3600) / 60)
        var s = seconds % 60
        return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (s < 10 ? "0" : "") + s
    }
    readonly property string said: counting ? clock(secondsLeft) : words

    Rectangle {
        anchors.fill: parent
        color: "#0c1018"
    }

    // ---- big: the card on its own blur --------------------------------------
    Item {
        objectName: "waitingBig"
        anchors.fill: parent
        opacity: sheet.compact ? 0 : 1
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 160 } }

        // Blurred small and drawn large, so it is as soft on a whole screen as
        // on a page. The small picture alone is most of a blur by itself, and
        // all of it where no shader can run.
        Item {
            width: 320
            height: 180
            transformOrigin: Item.TopLeft
            scale: sheet.width / width

            Image {
                id: ground
                anchors.fill: parent
                source: sheet.picture
                sourceSize: Qt.size(32, 24)
                asynchronous: true
                fillMode: Image.PreserveAspectCrop
                clip: true
                smooth: true
                visible: !sheet.effects
                layer.enabled: sheet.effects
            }
            MultiEffect {
                anchors.fill: parent
                visible: sheet.effects
                source: ground
                autoPaddingEnabled: false
                blurEnabled: true
                blur: 1.0
                blurMax: 48
            }
        }
        Rectangle {
            anchors.fill: parent
            color: Qt.rgba(0.02, 0.03, 0.055, 0.55)
        }

        RoundedImage {
            id: card
            anchors.horizontalCenter: parent.horizontalCenter
            y: 130 * sheet.unit
            width: 800 * sheet.unit
            height: 450 * sheet.unit
            radius: 22 * sheet.unit
            source: sheet.picture
            masked: sheet.effects
        }
        RoundedImage {
            objectName: "waitingWide"
            anchors.fill: card
            visible: status === Image.Ready
            radius: card.radius
            source: sheet.widePicture
            masked: sheet.effects
        }

        Label {
            objectName: "waitingTitle"
            textFormat: Text.PlainText
            anchors.horizontalCenter: parent.horizontalCenter
            y: 610 * sheet.unit
            width: Math.min(parent.width, 1600 * sheet.unit)
            height: 64 * sheet.unit
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            text: sheet.title
            color: "#ffffff"
            font.pixelSize: Math.max(1, 44 * sheet.unit)
            font.weight: Font.DemiBold
            elide: Text.ElideRight
        }
        Label {
            objectName: "waitingChannel"
            textFormat: Text.PlainText
            anchors.horizontalCenter: parent.horizontalCenter
            y: 674 * sheet.unit
            width: Math.min(parent.width, 1600 * sheet.unit)
            height: 44 * sheet.unit
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            text: sheet.channel
            color: Qt.rgba(1, 1, 1, 0.69)
            font.pixelSize: Math.max(1, 30 * sheet.unit)
            elide: Text.ElideRight
        }
        Label {
            objectName: "waitingClock"
            textFormat: Text.PlainText
            anchors.horizontalCenter: parent.horizontalCenter
            y: 840 * sheet.unit - height / 2
            text: sheet.said
            color: "#ffffff"
            font.pixelSize: Math.max(1, (sheet.counting ? 150 : 56) * sheet.unit)
        }
    }

    // ---- small ---------------------------------------------------------------
    Item {
        objectName: "waitingSmall"
        anchors.fill: parent
        opacity: sheet.compact ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 160 } }

        Image {
            anchors.fill: parent
            source: sheet.picture
            asynchronous: true
            fillMode: Image.PreserveAspectCrop
            clip: true
        }
        Rectangle {
            anchors.fill: parent
            color: Qt.rgba(0.02, 0.03, 0.055, 0.6)
        }
        Label {
            objectName: "waitingSmallClock"
            textFormat: Text.PlainText
            anchors.centerIn: parent
            width: parent.width - 16
            horizontalAlignment: Text.AlignHCenter
            text: sheet.said
            color: "#ffffff"
            font.pixelSize: Math.max(10, (sheet.counting ? 0.3 : 0.11) * parent.height)
            minimumPixelSize: 8
            fontSizeMode: Text.HorizontalFit
        }
    }
}
