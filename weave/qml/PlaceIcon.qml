import QtQuick
import QtQuick.Shapes

// A drawing: the ones beside the window's own pages in the sidebar, and the
// bell. Lines on a grid of 24, drawn here rather than taken from a font, which a machine may
// not have, and in whatever colour the theme gives the words beside it.
Shape {
    id: icon

    property string name: ""
    property color colour: Theme.colors.text
    property real size: 20
    // Filled in as well, which is how the bell says that it is set.
    property bool filled: false

    readonly property var drawings: ({
        "feed": "M4 5 h7 v6 h-7 z M13 5 h7 v6 h-7 z M4 13 h7 v6 h-7 z M13 13 h7 v6 h-7 z",
        "recommended": "M12 3 L14.2 9.8 L21 12 L14.2 14.2 L12 21 L9.8 14.2 L3 12 L9.8 9.8 Z",
        "companion": "M4 6 h16 M4 12 h8 M4 18 h8 M15.5 11 L21 14.5 L15.5 18 Z",
        "history": "M3.6 13 a8.5 8.5 0 1 0 2.4 -7 L3.6 8.4 M3.6 3.8 v4.6 h4.6 M12 7.5 v4.8 l3.4 2",
        "music": "M9 18 V5.5 L20 3.5 V16 M9 18 a3 3 0 1 1 -6 0 a3 3 0 1 1 6 0 "
                 + "M20 16 a3 3 0 1 1 -6 0 a3 3 0 1 1 6 0",
        "bell": "M6 17 V11 a6 6 0 0 1 12 0 V17 l1.6 2 H4.4 Z M10 21.6 a2.2 2.2 0 0 0 4 0 M12 5 V3",
        "watching": "M3 5 h18 v12 h-18 z M10 8.3 L14.8 11 L10 13.7 Z M8 20.5 h8"
    })

    width: size
    height: size
    preferredRendererType: Shape.CurveRenderer

    ShapePath {
        scale: Qt.size(icon.size / 24, icon.size / 24)
        strokeColor: icon.colour
        strokeWidth: 1.9
        fillColor: icon.filled ? icon.colour : "transparent"
        capStyle: ShapePath.RoundCap
        joinStyle: ShapePath.RoundJoin
        PathSvg { path: icon.drawings[icon.name] || "" }
    }
}
