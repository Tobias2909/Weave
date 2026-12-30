import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

// Why nothing is arriving. Every scraper failure here looks the same from the
// outside, exit zero with no items and no error, so this is the place where a
// quiet one has to show up.
Item {
    id: view

    // The part that scrolls, lent out so a wheel notch can be given the
    // same distance it has over the videos. What turns a notch into a
    // distance has to be declared beside a Flickable rather than inside
    // one, since a child of a Flickable rides in the content.
    readonly property Flickable scrolls: sheet

    // The palette has one red and one amber. Red for something that is
    // broken, amber for something worth a look, and the accent for fine.
    function markColour(state) {
        if (state === "fail") return Theme.colors.live
        if (state === "warn") return Theme.colors.error
        return Theme.colors.accent
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 14
        spacing: 10

        RowLayout {
            Layout.fillWidth: true
            spacing: 10

            Label {
                textFormat: Text.PlainText
                text: "How things are"
                color: Theme.colors.text
                font.pixelSize: 18
                font.weight: Font.Bold
            }

            Item { Layout.fillWidth: true }

            FlatButton {
                text: "Check again"
                accent: true
                onClicked: App.runChecks(true)
            }
            FlatButton {
                // The two checks that make a request are the slow ones and the
                // only ones that cost anything.
                text: "Without asking YouTube"
                onClicked: App.runChecks(false)
            }
            // Everything on this page in one file, to be sent to somebody who
            // is not sitting at this machine.
            FlatButton {
                objectName: "exportReport"
                text: "Save a report"
                onClicked: App.exportReport()
            }
        }

        // Where the last one went. Only after one has been written, and it
        // opens the folder rather than the file, since the thing to do with
        // it is attach it to something.
        Rectangle {
            objectName: "reportLine"
            visible: App.reportPath !== ""
            Layout.fillWidth: true
            height: visible ? 34 : 0
            radius: 6
            color: Theme.colors.surface
            border.width: 1
            border.color: Theme.colors.border

            Label {
                textFormat: Text.PlainText
                anchors.left: parent.left
                anchors.leftMargin: 10
                anchors.right: openFolder.left
                anchors.rightMargin: 10
                anchors.verticalCenter: parent.verticalCenter
                text: "Report written to " + App.reportPath
                color: Theme.colors.textMuted
                font.pixelSize: 12
                elide: Text.ElideMiddle
            }

            FlatButton {
                id: openFolder
                objectName: "openReportFolder"
                anchors.right: parent.right
                anchors.rightMargin: 4
                anchors.verticalCenter: parent.verticalCenter
                text: "Open the folder"
                onClicked: App.showReport()
            }
        }

        Flickable {
            id: sheet
            // Named so a probe can scroll to the foot of the page, where the
            // schedule is. The rest of the view is already reachable by name.
            objectName: "debugSheet"
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentHeight: body.height
            clip: true
            ScrollBar.vertical: ScrollBar { policy: ScrollBar.AlwaysOn; width: 10 }

            Column {
                id: body
                width: sheet.width - 16
                spacing: 14

                Repeater {
                    model: App.checks
                    Rectangle {
                        width: body.width
                        height: line.height + (why.visible ? why.height + 4 : 0) + 14
                        radius: 6
                        color: Theme.colors.surface
                        border.width: 1
                        border.color: Theme.colors.border

                        Rectangle {
                            anchors.left: parent.left
                            anchors.top: parent.top
                            anchors.bottom: parent.bottom
                            width: 3
                            radius: 2
                            color: view.markColour(modelData.state)
                        }

                        Row {
                            id: line
                            x: 14
                            y: 7
                            spacing: 12
                            Label {
                                textFormat: Text.PlainText
                                width: 190
                                text: modelData.name
                                color: Theme.colors.text
                                font.pixelSize: 12
                                font.weight: Font.DemiBold
                                elide: Text.ElideRight
                            }
                            Label {
                                textFormat: Text.PlainText
                                width: body.width - 230
                                text: modelData.detail
                                color: Theme.colors.textMuted
                                font.pixelSize: 12
                                elide: Text.ElideRight
                            }
                        }

                        Label {
                            id: why
                            textFormat: Text.PlainText
                            visible: modelData.fix !== "" && modelData.state !== "ok"
                            x: 14
                            anchors.top: line.bottom
                            anchors.topMargin: 4
                            width: body.width - 28
                            text: modelData.fix
                            color: view.markColour(modelData.state)
                            font.pixelSize: 11
                            wrapMode: Text.Wrap
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    visible: App.problems.length > 0
                    text: "What has gone wrong lately"
                    color: Theme.colors.text
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                }

                Repeater {
                    model: App.problems
                    Label {
                        textFormat: Text.PlainText
                        width: body.width
                        text: "•  " + modelData
                        color: Theme.colors.textMuted
                        font.pixelSize: 12
                        wrapMode: Text.Wrap
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    text: "Where the requests go"
                    color: Theme.colors.text
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                }

                Label {
                    textFormat: Text.PlainText
                    width: body.width
                    text: App.trafficWindowText
                    color: Theme.colors.textMuted
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                }

                // Small on purpose. Four numbers per endpoint answer the whole
                // question: what it is costing now, what that normally looks
                // like, the worst it has been, and what it is allowed.
                Repeater {
                    objectName: "trafficRows"
                    model: App.traffic
                    Row {
                        width: body.width
                        spacing: 12
                        Label {
                            textFormat: Text.PlainText
                            width: 70
                            text: modelData.endpoint
                            color: Theme.colors.text
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 54
                            horizontalAlignment: Text.AlignRight
                            text: modelData.sent
                            // Coloured only when there is something to say. A
                            // column of accent on every row would read as a
                            // link and bury the one line that matters.
                            color: modelData.state === "ok" ? Theme.colors.text
                                                            : view.markColour(modelData.state)
                            font.pixelSize: 12
                            font.weight: Font.DemiBold
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 110
                            text: modelData.usualText
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 90
                            text: modelData.most ? "peak " + modelData.most : ""
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 80
                            text: modelData.limitText
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            text: modelData.refused ? modelData.refused + " refused" : ""
                            color: Theme.colors.error
                            font.pixelSize: 12
                        }
                    }
                }

                Label {
                    textFormat: Text.PlainText
                    text: "When each channel is asked"
                    color: Theme.colors.text
                    font.pixelSize: 15
                    font.weight: Font.DemiBold
                }

                Label {
                    textFormat: Text.PlainText
                    width: body.width
                    text: "In the order the poller will take them, so the top of this list is "
                          + "what the next few minutes will do. How often a channel posts is "
                          + "what names it; how often it is asked is the interval beside that. "
                          + "While the subscriptions sweep is answering it finds anything new "
                          + "first, so a channel it covers is asked on its own only every few "
                          + "hours whatever its own rate would be."
                    color: Theme.colors.textMuted
                    font.pixelSize: 11
                    wrapMode: Text.Wrap
                }

                Repeater {
                    model: App.schedule
                    // A Flow, so a page too narrow for the columns carries
                    // them onto a second line rather than past its edge.
                    Flow {
                        id: asked
                        width: body.width
                        spacing: 12
                        // What the columns between the name and the error take,
                        // gaps included.
                        readonly property int fixedColumns: 624
                        Label {
                            textFormat: Text.PlainText
                            // Gives way before the times beside it do.
                            width: Math.max(140, Math.min(240, asked.width - asked.fixedColumns))
                            text: modelData.title
                            color: Theme.colors.text
                            font.pixelSize: 12
                            elide: Text.ElideRight
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 120
                            text: modelData.tier
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 96
                            text: modelData.everyText
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 108
                            text: modelData.whyText
                            color: Theme.colors.accent
                            font.pixelSize: 11
                            elide: Text.ElideRight
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 130
                            text: "asked " + modelData.lastText
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            textFormat: Text.PlainText
                            width: 110
                            text: "next " + modelData.dueText
                            color: Theme.colors.textMuted
                            font.pixelSize: 12
                        }
                        Label {
                            objectName: "scheduleError"
                            textFormat: Text.PlainText
                            // What is left of the line, or a line of its own
                            // when that is too little to read in.
                            readonly property real room: asked.width - 240 - asked.fixedColumns - 12
                            visible: modelData.error !== ""
                            width: room >= 160 ? room : asked.width
                            text: modelData.error
                            color: Theme.colors.error
                            font.pixelSize: 11
                            wrapMode: Text.Wrap
                        }
                    }
                }
            }
        }
    }
}
