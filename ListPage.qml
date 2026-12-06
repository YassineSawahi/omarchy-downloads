import QtQuick
import QtQuick.Controls
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The list: what is downloading, waiting, done and failed.
Column {
  id: page

  required property var app
  property int cursor: -1
  readonly property int listMax: Style.space(430)

  spacing: Style.space(12)

  // Keyboard, from the panel's key catcher.
  function move(dy) {
    if (app.view.length === 0) return
    page.cursor = Math.max(0, Math.min(app.view.length - 1, page.cursor + dy))
    var row = rows.itemAt(page.cursor)
    if (row) {
      var y = row.y
      if (y < flick.contentY) flick.contentY = y
      else if (y + row.height > flick.contentY + flick.height) flick.contentY = y + row.height - flick.height
    }
  }
  function activate() { if (page.cursor >= 0 && page.cursor < app.view.length) app.showDetail(app.view[page.cursor]) }
  function removeCurrent() { var row = rows.itemAt(page.cursor); if (row) row.remove() }
  function textKey(t) {
    if (t === "a" || t === "n" || t === "+") app.showAdd("", false)
    else if (t === "s") app.page = "settings"
    else if (t === "/") search.forceActiveFocus()
    else if (t === " ") { var row = rows.itemAt(page.cursor); if (row) row.toggleRun() }
    else if (t === "p") app.pauseOrResumeAll()
  }

  PanelHero {
    width: parent.width
    title: app.tr("title")
    meta: !app.online ? app.tr("hero.offline")
      : app.activeCount > 0 ? app.trn("hero.active", app.activeCount) + "  ·  " + app.rate(app.totals.down)
      : app.queuedCount > 0 ? app.trn("tooltip.queued", app.queuedCount)
      : app.items.length > 0 ? app.tr("hero.idle") : app.tr("hero.empty")
    foreground: app.fg
    fontFamily: app.ff
    iconComponent: Component {
      PlainText {
        text: app.glyphs.download
        foreground: app.busy ? Commons.Color.accent : app.fg
        font.family: app.ff
        font.pixelSize: Style.font.display
        elide: Text.ElideNone
      }
    }
    trailingControl: Component {
      Row {
        spacing: Style.space(2)
        PanelActionButton {
          iconText: app.glyphs.plus
          tooltipText: app.tr("action.add")
          foreground: app.fg
          fontFamily: app.ff
          onClicked: app.showAdd("", false)
        }
        PanelActionButton {
          visible: app.busy || (app.counts.waiting || 0) > 0
          iconText: app.busy ? app.glyphs.pause : app.glyphs.play
          tooltipText: app.busy ? app.tr("action.pauseAll") : app.tr("action.resumeAll")
          foreground: app.fg
          fontFamily: app.ff
          onClicked: app.pauseOrResumeAll()
        }
        PanelActionButton {
          iconText: app.glyphs.cog
          tooltipText: app.tr("action.settings")
          foreground: app.fg
          fontFamily: app.ff
          onClicked: app.page = "settings"
        }
      }
    }
  }

  ButtonGroup {
    visible: app.items.length > 0
    value: app.filter
    foreground: app.fg
    fontFamily: app.ff
    fontSize: Style.font.bodySmall
    options: [
      { value: "all", label: app.tr("filter.all") + " " + app.num(app.counts.all, 0) },
      { value: "active", label: app.tr("filter.active") + " " + app.num(app.counts.active, 0) },
      { value: "waiting", label: app.tr("filter.waiting") + " " + app.num(app.counts.waiting, 0) },
      { value: "done", label: app.tr("filter.done") + " " + app.num(app.counts.done, 0) },
      { value: "failed", label: app.tr("filter.failed") + " " + app.num(app.counts.failed, 0) }
    ]
    onChanged: function(value) { app.filter = value; page.cursor = -1 }
  }

  TextField {
    id: search
    visible: app.items.length > 6 || app.search !== ""
    width: parent.width
    placeholderText: app.tr("search.placeholder")
    text: app.search
    foreground: app.fg
    font.family: app.ff
    font.pixelSize: Style.font.body
    onTextEdited: app.search = text
    Keys.onEscapePressed: function(event) {
      if (text !== "") { text = ""; app.search = "" } else page.forceActiveFocus()
      event.accepted = true
    }
    Keys.onDownPressed: function(event) { page.move(1); event.accepted = true }
    Keys.onReturnPressed: function(event) { page.cursor = Math.max(0, page.cursor); page.activate(); event.accepted = true }
  }

  Flickable {
    id: flick
    visible: app.view.length > 0
    width: parent.width
    height: Math.min(listColumn.implicitHeight, page.listMax)
    contentWidth: width
    contentHeight: listColumn.implicitHeight
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    interactive: contentHeight > height
    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

    Column {
      id: listColumn
      width: flick.width - (flick.interactive ? Style.space(10) : 0)
      spacing: Style.space(2)

      // Bound to the count, not the array, so live progress updates the rows
      // in place instead of rebuilding them under the pointer.
      Repeater {
        id: rows
        model: app.view.length
        delegate: DownloadRow {
          required property int index
          width: listColumn.width
          app: page.app
          itemId: app.view[index] || ""
          current: index === page.cursor
        }
      }
    }
  }

  PlainText {
    visible: app.view.length === 0
    width: parent.width
    topPadding: Style.space(10)
    bottomPadding: Style.space(10)
    horizontalAlignment: Text.AlignHCenter
    wrapMode: Text.WordWrap
    dim: true
    foreground: app.fg
    font.family: app.ff
    text: app.items.length === 0 ? app.tr("list.empty") : app.tr("list.nothingHere")
  }

  PanelSeparator { width: parent.width; foreground: app.fg }

  // Speed limit for everything, and the housekeeping.
  Item {
    width: parent.width
    implicitHeight: Math.max(limitRow.implicitHeight, tidy.implicitHeight)

    Row {
      id: limitRow
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(8)

      PlainText {
        anchors.verticalCenter: parent.verticalCenter
        text: app.glyphs.speed
        dim: app.totals.limit <= 0
        foreground: app.totals.limit > 0 ? Commons.Color.accent : app.fg
        font.family: app.ff
        font.pixelSize: Style.font.icon
        elide: Text.ElideNone
      }

      ButtonGroup {
        anchors.verticalCenter: parent.verticalCenter
        readonly property var presets: [0, 524288, 2097152, 8388608]
        value: String(presets.indexOf(app.totals.limit) >= 0 ? app.totals.limit : -1)
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        options: {
          var list = [{ value: "0", label: app.tr("limit.off"), tooltip: app.tr("limit.tooltip") }]
          for (var i = 1; i < presets.length; i++) list.push({ value: String(presets[i]), label: app.compactRate(presets[i]) })
          if (presets.indexOf(app.totals.limit) < 0) list.push({ value: "-1", label: app.compactRate(app.totals.limit) })
          return list
        }
        onChanged: function(value) {
          if (value !== "-1") app.send("settings", { patch: { speedLimit: Number(value) } })
        }
      }
    }

    Row {
      id: tidy
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(6)

      Button {
        visible: (app.totals.count.later || 0) > 0
        text: app.tr("action.startQueue")
        tooltipText: app.settings.schedule && app.settings.schedule.enabled
          ? app.tr("queue.scheduledAt").arg(app.settings.schedule.start) : app.tr("queue.tooltip")
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: app.send("startQueue", {})
      }

      Button {
        visible: app.counts.done + app.counts.failed > 0
        text: app.tr("action.clear")
        tooltipText: app.tr("action.clearTooltip")
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: app.send("clear", { which: app.filter === "failed" ? "failed" : app.filter === "done" ? "done" : "finished" })
      }
    }
  }
}
