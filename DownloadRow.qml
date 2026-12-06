import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// One download in the list: kind, name, progress and the quick actions.
Item {
  id: row

  required property var app
  required property string itemId
  property bool current: false
  readonly property var it: app.byId[itemId] || ({ id: itemId, name: "", url: "", status: "", total: -1, done: 0 })
  readonly property bool hot: mouse.containsMouse || row.current
  readonly property bool running: it.status === "active" || it.status === "queued" || it.status === "seeding"
  readonly property bool resumable: it.status === "paused" || it.status === "later" || it.status === "stopped"
  readonly property real fraction: it.total > 0 ? Math.min(1, it.done / it.total) : 0
  property bool armed: false   // first click on remove; the second removes

  implicitHeight: body.implicitHeight + Style.space(14)

  Rectangle {
    anchors.fill: parent
    radius: Style.cornerRadius
    color: row.hot ? Style.hoverFillFor(app.fg, Commons.Color.accent) : "transparent"
  }

  MouseArea {
    id: mouse
    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.LeftButton | Qt.MiddleButton
    cursorShape: Qt.PointingHandCursor
    onClicked: function(event) {
      if (event.button === Qt.MiddleButton) row.toggleRun()
      else app.showDetail(row.itemId)
    }
    onDoubleClicked: if (row.it.status === "done") app.send("open", { ids: [row.itemId] })
  }

  function toggleRun() {
    if (row.running) app.send("pause", { ids: [row.itemId] })
    else if (row.resumable) app.send("resume", { ids: [row.itemId] })
    else if (row.it.status === "error") app.send("retry", { ids: [row.itemId] })
  }

  function remove() {
    if (!row.armed) {
      row.armed = true
      disarm.restart()
      return
    }
    app.send("remove", { ids: [row.itemId], deleteFiles: false })
  }

  Timer {
    id: disarm
    interval: 3000
    onTriggered: row.armed = false
  }

  Item {
    id: body
    anchors.left: parent.left
    anchors.right: parent.right
    anchors.leftMargin: Style.space(8)
    anchors.rightMargin: Style.space(4)
    anchors.verticalCenter: parent.verticalCenter
    implicitHeight: Math.max(icon.implicitHeight, textColumn.implicitHeight)

    PlainText {
      id: icon
      anchors.left: parent.left
      anchors.top: parent.top
      anchors.topMargin: Style.space(1)
      width: Style.space(22)
      text: app.categoryGlyph(row.it)
      foreground: row.it.status === "error" ? Commons.Color.urgent
        : row.it.status === "active" ? Commons.Color.accent : app.fg
      opacity: row.it.status === "done" || row.it.status === "active" || row.it.status === "error" ? 1 : 0.6
      font.family: app.ff
      font.pixelSize: Style.font.iconLarge
      elide: Text.ElideNone
    }

    Column {
      id: textColumn
      anchors.left: icon.right
      anchors.leftMargin: Style.space(6)
      anchors.right: actions.left
      anchors.rightMargin: Style.space(6)
      spacing: Style.space(4)

      PlainText {
        width: parent.width
        text: row.it.name || row.it.url || ""
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.body
        font.bold: row.it.status === "active"
        elide: Text.ElideMiddle
      }

      // Progress, while there is any to show.
      Rectangle {
        visible: row.it.status !== "done" && row.it.status !== "error" && (row.it.total > 0 || row.it.status === "active")
        width: parent.width
        height: Math.max(2, Style.space(3))
        radius: height / 2
        color: app.faintFg

        Rectangle {
          height: parent.height
          radius: parent.radius
          width: row.it.total > 0 ? parent.width * row.fraction : parent.width * 0.25
          x: row.it.total > 0 ? 0 : indeterminate.offset * (parent.width - width)
          color: row.it.status === "active" ? Commons.Color.accent : Util.alpha(app.fg, 0.45)
          Behavior on width { NumberAnimation { duration: Style.duration(250); easing.type: Easing.OutCubic } }
        }

        // An unknown size still shows that bytes are moving.
        QtObject {
          id: indeterminate
          property real offset: 0
        }
        NumberAnimation {
          target: indeterminate
          property: "offset"
          from: 0
          to: 1
          duration: 1400
          loops: Animation.Infinite
          running: row.it.total <= 0 && row.it.status === "active" && Style.duration(1) > 0 && app.popupOpen
        }
      }

      PlainText {
        width: parent.width
        text: (row.it.total > 0 && row.it.status !== "done" && row.it.status !== "error"
               ? app.num(Math.floor(row.fraction * 100), 0) + "%  ·  " : "") + app.statusLine(row.it)
        dim: row.it.status !== "error"
        foreground: row.it.status === "error" ? Commons.Color.urgent : app.fg
        font.family: app.ff
        font.pixelSize: Style.font.caption
        font.features: { "tnum": 1 }
      }
    }

    Row {
      id: actions
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(2)

      PanelActionButton {
        visible: row.running || row.resumable || row.it.status === "error"
        iconText: row.running ? app.glyphs.pause : row.it.status === "error" ? app.glyphs.refresh : app.glyphs.play
        tooltipText: row.running ? app.tr("action.pause") : row.it.status === "error" ? app.tr("action.retry") : app.tr("action.resume")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: row.toggleRun()
      }

      PanelActionButton {
        visible: row.it.status === "done"
        iconText: app.glyphs.folderOpen
        tooltipText: app.tr("action.reveal")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: app.send("reveal", { ids: [row.itemId] })
      }

      PanelActionButton {
        iconText: app.glyphs.close
        tooltipText: row.armed ? app.tr("action.removeConfirm") : app.tr("action.remove")
        foreground: row.armed ? Commons.Color.urgent : app.fg
        hoverColor: row.armed ? Commons.Color.urgent : app.fg
        fontFamily: app.ff
        onClicked: row.remove()
      }
    }
  }
}
