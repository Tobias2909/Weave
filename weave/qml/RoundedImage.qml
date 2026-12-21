import QtQuick
import QtQuick.Effects

// An image with genuinely rounded corners.
//
// Setting a radius on a Rectangle and turning on clip does not do this. Qt
// Quick clips to a rectangle whatever the radius is, so the picture keeps its
// square corners and only the frame behind it looks rounded. The picture has
// to be masked instead.
//
// Masking needs a shader, and the software scene graph cannot run one. On that
// backend the effect draws nothing at all, which would mean no pictures rather
// than square ones, so the plain image is shown instead. Rounded on hardware,
// square on software, never missing.
Item {
    id: root

    property url source
    // Whether the picture has arrived, for whoever wants to wait for it.
    readonly property alias status: picture.status
    property real radius: 6
    property bool circle: false
    property int fillMode: Image.PreserveAspectCrop
    property bool masked: (typeof EffectsAvailable === "undefined") ? true : EffectsAvailable
    // The picture's own shape, width over height, once it has loaded, so a
    // square cover can be given a square box among wide ones. 0 before then.
    readonly property real ratio: picture.implicitHeight > 0
                                  ? picture.implicitWidth / picture.implicitHeight : 0

    // A picture is decoded at about the size it is drawn, not at the size it
    // came in. In steps, so tiles a pixel apart share one copy.
    readonly property int sizeStep: 64
    property size askedFor: Qt.size(0, 0)
    property bool built: false

    function steps(length) {
        return Math.ceil(length / root.sizeStep) * root.sizeStep
    }

    // Another picture. It comes in at the size of the box as it is now, and
    // the old one goes at once: a card given to another video must not go on
    // showing the last one's picture.
    function show() {
        if (!root.built)
            return
        var wanted = Qt.size(root.steps(root.width), root.steps(root.height))
        var here = wanted.width > 0 && wanted.height > 0
        picture.retainWhileLoading = false
        if (!here || wanted.width !== root.askedFor.width
                || wanted.height !== root.askedFor.height) {
            // Emptied first, or the size alone would load the old one again.
            picture.source = ""
            root.askedFor = here ? wanted : Qt.size(0, 0)
            picture.sourceSize = root.askedFor
        }
        // A box with no size yet waits for one.
        picture.source = here ? root.source : ""
    }

    // The same picture in a box that has grown past what was decoded. It is
    // read again and the smaller one stays up until then. A box that shrank
    // keeps what it has.
    function grow() {
        if (!root.built || root.width <= 0 || root.height <= 0)
            return
        if (root.askedFor.width <= 0) {
            root.show()
            return
        }
        if (root.width <= root.askedFor.width && root.height <= root.askedFor.height)
            return
        picture.retainWhileLoading = true
        root.askedFor = Qt.size(Math.max(root.askedFor.width, root.steps(root.width)),
                                Math.max(root.askedFor.height, root.steps(root.height)))
        picture.sourceSize = root.askedFor
    }

    onSourceChanged: root.show()
    // Once for both, since a box mostly changes its width and height together.
    // A timer rather than Qt.callLater, which still calls after the picture
    // has begun to be taken down with its card.
    onWidthChanged: grown.restart()
    onHeightChanged: grown.restart()
    Component.onCompleted: {
        root.built = true
        root.show()
    }

    Timer {
        id: grown
        interval: 0
        onTriggered: root.grow()
    }

    Image {
        id: picture
        anchors.fill: parent
        asynchronous: true
        cache: true
        fillMode: root.fillMode
        // PreserveAspectCrop paints outside the item unless it is told not to,
        // which the masked path never notices because the mask cuts it back.
        // The fallback has no mask, so without this a picture whose shape does
        // not match its box hangs over whatever is beside it.
        clip: true
        // Drawn by the effect below when there is one to draw it.
        visible: !root.masked
        layer.enabled: root.masked
    }

    Rectangle {
        id: mask
        anchors.fill: parent
        // No point rendering a mask nothing will read.
        enabled: root.masked
        radius: root.circle ? Math.min(width, height) / 2 : root.radius
        antialiasing: true
        visible: false
        layer.enabled: true
    }

    MultiEffect {
        anchors.fill: parent
        visible: root.masked
        source: picture
        maskEnabled: true
        maskSource: mask
        // A hard edge. Without these the mask fades instead of cutting.
        maskThresholdMin: 0.5
        maskSpreadAtMin: 1.0
    }
}
