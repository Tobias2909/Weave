import QtQuick

// A wheel read in whole notches: `notched` once for each, 1 for up and -1 for
// down. A touchpad sends one turn as a pile of small ones, so they are carried
// until they make a notch, and a flick moves once rather than not at all.
WheelHandler {
    id: wheel

    signal notched(int up)

    property real carried: 0

    acceptedDevices: PointerDevice.Mouse | PointerDevice.TouchPad
    onWheel: function (event) {
        carried += event.angleDelta.y
        while (carried >= 120) {
            carried -= 120
            wheel.notched(1)
        }
        while (carried <= -120) {
            carried += 120
            wheel.notched(-1)
        }
    }
}
