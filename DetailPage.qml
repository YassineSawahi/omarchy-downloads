import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Everything about one download, and everything that can be done to it.
Column {
  id: page

  required property var app

  readonly property var it: app.byId[app.detailId] || ({})
  readonly property var d: app.detail || ({})
  readonly property bool running: it.status === "active" || it.status === "queued" || it.status === "seeding"
  readonly property bool waiting: it.status === "paused" || it.status === "later" || it.status === "stopped"
  readonly property bool finished: it.status === "done" || it.status === "error"
  readonly property bool movable: it.status === "queued" || it.status === "later" || it.status === "paused"
  readonly property real fraction: it.total > 0 ? Math.min(1, it.done / it.total) : 0
  property bool deleteArmed: false
  property bool editingUrl: false
  property string error: ""

  spacing: Style.space(12)

  function act(cmd, extra) {
    page.error = ""
    app.send(cmd, Object.assign({ ids: [app.detailId] }, extra || {}), function(r) {
      if (!r.ok) page.error = r.error || app.tr("error.generic")
    })
  }

  function set(fields) {
    page.error = ""
    app.send("set", Object.assign({ id: app.detailId }, fields), function(r) {
      if (!r.ok) page.error = r.error || app.tr("error.generic")
    })
  }

  function moveTo(where) {
    app.send("move", { id: app.detailId, to: where }, function(r) {
      if (!r.ok) page.error = r.error || app.tr("error.generic")
    })
  }

  function toggleRun() {
    if (page.running) page.act("pause")
    else if (page.waiting) page.act("resume")
    else if (page.it.status === "error") page.act("retry")
  }

  // Keyboard, from the panel's key catcher.
  function activate() { if (page.it.status === "done") page.act("open") }
  function textKey(t) {
    if (t === " ") page.toggleRun()
    else if (t === "o" && page.it.status === "done") page.act("open")
    else if (t === "f") page.act("reveal")
    else if (t === "c") page.act("copy")
  }

  Timer {
    id: disarm
    interval: 3000
    onTriggered: page.deleteArmed = false
  }

  component Fact: Item {
    id: fact
    property string label: ""
    property string value: ""
    property bool wrap: false
    visible: value !== ""
    width: parent ? parent.width : 0
    implicitHeight: Math.max(factLabel.implicitHeight, factValue.implicitHeight)

    PlainText {
      id: factLabel
      width: Style.space(110)
      text: fact.label
      dim: true
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.caption
    }
    PlainText {
      id: factValue
      anchors.left: factLabel.right
      anchors.right: parent.right
      text: fact.value
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.caption
      font.features: { "tnum": 1 }
      wrapMode: fact.wrap ? Text.WrapAnywhere : Text.NoWrap
      maximumLineCount: fact.wrap ? 3 : 1
      elide: fact.wrap ? Text.ElideRight : Text.ElideMiddle
    }
  }

  PageHeader {
    app: page.app
    title: page.it.name || page.it.url || ""
    subtitle: app.tr("status." + (page.it.status || "queued"))
      + (page.it.kind === "video" ? "  ·  " + app.tr("kind.video")
         : page.it.kind === "torrent" ? "  ·  " + app.tr("kind.torrent") : "")

    PanelActionButton {
      visible: page.running || page.waiting || page.it.status === "error"
      iconText: page.running ? app.glyphs.pause : page.it.status === "error" ? app.glyphs.refresh : app.glyphs.play
      tooltipText: page.running ? app.tr("action.pause") : page.it.status === "error" ? app.tr("action.retry") : app.tr("action.resume")
      foreground: app.fg
      fontFamily: app.ff
      onClicked: page.toggleRun()
    }
  }

  // Which parts of the file are here: one cell per hundredth.
  Column {
    width: parent.width
    spacing: Style.space(6)

    Grid {
      id: pieces
      width: parent.width
      columns: 50
      spacing: Math.max(1, Style.space(1))
      readonly property real cell: (width - (columns - 1) * spacing) / columns
      readonly property var cells: {
        if (page.d.cells && page.d.cells.length === 100) return page.d.cells
        var c = []
        for (var i = 0; i < 100; i++) c.push((i + 1) / 100 <= page.fraction ? 1 : 0)
        return c
      }

      Repeater {
        model: 100
        Rectangle {
          required property int index
          readonly property real v: pieces.cells[index] || 0
          width: pieces.cell
          height: Math.max(Style.space(6), pieces.cell * 0.8)
          radius: Math.min(2, Style.cornerRadius)
          color: v >= 1 ? (page.it.status === "error" ? Commons.Color.urgent : Commons.Color.accent)
            : v > 0 ? Util.alpha(Commons.Color.accent, 0.25 + v * 0.5)
            : app.faintFg
        }
      }
    }

    PlainText {
      width: parent.width
      dim: true
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.caption
      font.features: { "tnum": 1 }
      text: (page.it.total > 0 && page.it.status !== "done" ? app.num(Math.floor(page.fraction * 100), 0) + "%  ·  " : "") + app.statusLine(page.it)
    }
  }

  Column {
    width: parent.width
    spacing: Style.space(5)

    Fact { label: app.tr("detail.address"); value: page.it.url || ""; wrap: true }
    Fact { label: app.tr("detail.savedTo"); value: page.it.path || page.it.dir || ""; wrap: true }
    Fact { label: app.tr("detail.size"); value: page.it.total >= 0 ? app.size(page.it.total) : app.tr("size.unknown") }
    Fact { label: app.tr("detail.category"); value: page.it.category ? app.categoryName(page.it.category) : "" }
    Fact {
      label: app.tr("detail.quality")
      value: page.it.kind !== "video" || !page.it.format ? ""
        : page.it.format === "audio" ? app.tr("video.audio")
        : page.it.format === "best" ? app.tr("video.best") : page.it.format + "p"
    }
    Fact { label: app.tr("detail.added"); value: app.when(page.it.created) + (page.it.source ? "  ·  " + app.tr("source." + page.it.source) : "") }
    Fact { label: app.tr("detail.finished"); value: page.it.status === "done" ? app.when(page.it.finished) : "" }
    Fact { label: app.tr("detail.checksum"); value: page.it.checksum || "" }
    Fact {
      label: page.it.kind === "torrent" ? app.tr("detail.peers") : app.tr("detail.connections")
      value: page.it.kind === "torrent"
        ? (page.running ? app.trn("detail.peerCount", page.d.peers || 0) + "  ·  " + app.trn("detail.seedCount", page.it.seeds || 0) : "")
        : (page.it.status === "active" && page.it.kind === "file"
           ? app.tr("detail.connectionsOf").arg(app.num(page.it.conns || 0, 0)).arg(app.num(page.it.connections || app.settings.connections || 16, 0)) : "")
    }
    Fact { label: app.tr("detail.files"); value: page.it.kind === "torrent" && page.d.files > 0 ? app.num(page.d.files, 0) : "" }
    Fact {
      label: app.tr("detail.servers")
      value: (page.d.uris || []).map(function(u) { return u.host + (u.status === "used" ? " •" : "") }).join("  ·  ")
      wrap: true
    }
  }

  // Tuning, while it runs or waits.
  Item {
    visible: !page.finished
    width: parent.width
    implicitHeight: Math.max(limitRow.implicitHeight, connField.implicitHeight)

    Row {
      id: limitRow
      anchors.left: parent.left
      anchors.bottom: parent.bottom
      spacing: Style.space(6)

      Field {
        width: Style.space(150)
        app: page.app
        label: app.tr("detail.limit")
        TextField {
          id: limitField
          width: parent.width
          text: page.it.limit > 0 ? app.compactRate(page.it.limit) : ""
          placeholderText: app.tr("limit.none")
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
          onAccepted: applyLimit.clicked()
        }
      }
      Button {
        id: applyLimit
        anchors.bottom: parent.bottom
        text: app.tr("action.apply")
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: {
          var t = limitField.text.trim()
          var v = t === "" ? 0 : app.parseRate(t)
          if (v < 0) { page.error = app.tr("add.badLimit"); return }
          page.set({ speedLimit: v })
        }
      }
    }

    NumberField {
      id: connField
      visible: page.it.kind === "file"
      anchors.right: parent.right
      anchors.bottom: parent.bottom
      label: app.tr("add.connections")
      from: 1
      to: 16
      value: page.it.connections || app.settings.connections || 16
      foreground: app.fg
      fontFamily: app.ff
      fontSize: Style.font.bodySmall
      onModified: function(value) { page.set({ connections: value }) }
    }
  }

  // A link that expired can be swapped for a fresh one; the bytes stay.
  Column {
    visible: page.editingUrl
    width: parent.width
    spacing: Style.space(6)

    Field {
      app: page.app
      label: app.tr("detail.newAddress")
      hint: app.tr("detail.newAddressHint")
      TextField {
        id: urlField
        width: parent.width
        placeholderText: "https://…"
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.bodySmall
        onAccepted: useUrl.clicked()
      }
    }
    Row {
      spacing: Style.space(6)
      Button {
        id: useUrl
        text: app.tr("detail.useAddress")
        selected: true
        bordered: true
        enabled: urlField.text.trim() !== ""
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: {
          var retry = page.it.status === "error" || page.it.status === "stopped"
          app.send("set", { id: app.detailId, url: urlField.text.trim() }, function(r) {
            if (!r.ok) { page.error = r.error || app.tr("error.generic"); return }
            page.editingUrl = false
            if (retry) page.act("retry")
          })
        }
      }
      Button {
        text: app.tr("action.cancel")
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: page.editingUrl = false
      }
    }
  }

  PlainText {
    visible: page.error !== ""
    width: parent.width
    wrapMode: Text.WordWrap
    foreground: Commons.Color.urgent
    font.family: app.ff
    font.pixelSize: Style.font.caption
    text: page.error
  }

  PanelSeparator { width: parent.width; foreground: app.fg }

  Item {
    width: parent.width
    implicitHeight: Math.max(fileActions.implicitHeight, itemActions.implicitHeight)

    Row {
      id: fileActions
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(2)

      PanelActionButton {
        visible: page.it.status === "done"
        iconText: app.glyphs.open
        tooltipText: app.tr("action.open")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.act("open")
      }
      PanelActionButton {
        iconText: app.glyphs.folderOpen
        tooltipText: app.tr("action.reveal")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.act("reveal")
      }
      PanelActionButton {
        iconText: app.glyphs.copy
        tooltipText: app.tr("action.copy")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.act("copy")
      }
      PanelActionButton {
        visible: page.it.status !== "done" && page.it.kind !== "torrent"
        iconText: app.glyphs.link
        tooltipText: app.tr("action.newAddress")
        foreground: page.editingUrl ? Commons.Color.accent : app.fg
        fontFamily: app.ff
        onClicked: {
          page.editingUrl = !page.editingUrl
          if (page.editingUrl) { urlField.text = ""; urlField.forceActiveFocus() }
        }
      }
      PanelActionButton {
        visible: page.it.status === "done" || page.it.status === "error"
        iconText: app.glyphs.refresh
        tooltipText: app.tr("action.redownload")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.act("redownload")
      }

      Item { width: Style.space(8); height: 1; visible: page.movable }

      PanelActionButton {
        visible: page.movable
        iconText: "\u{F0623}"
        tooltipText: app.tr("action.top")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.moveTo("top")
      }
      PanelActionButton {
        visible: page.movable
        iconText: app.glyphs.up
        tooltipText: app.tr("action.up")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.moveTo("up")
      }
      PanelActionButton {
        visible: page.movable
        iconText: app.glyphs.down
        tooltipText: app.tr("action.down")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: page.moveTo("down")
      }
    }

    Row {
      id: itemActions
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(6)

      Button {
        text: app.tr("action.remove")
        tooltipText: app.tr("action.removeTip")
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: { app.send("remove", { ids: [app.detailId], deleteFiles: false }); app.page = "list" }
      }
      Button {
        text: page.deleteArmed ? app.tr("action.deleteConfirm") : app.tr("action.delete")
        iconText: app.glyphs.trash
        tooltipText: app.tr("action.deleteTip")
        bordered: true
        foreground: page.deleteArmed ? Commons.Color.urgent : app.fg
        fontFamily: app.ff
        fontSize: Style.font.caption
        onClicked: {
          if (!page.deleteArmed) { page.deleteArmed = true; disarm.restart(); return }
          app.send("remove", { ids: [app.detailId], deleteFiles: true })
          app.page = "list"
        }
      }
    }
  }
}
