import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// The browser caught a download and is holding it: take it, queue it, or give
// it back. The browser waits up to four minutes for an answer.
Column {
  id: page

  required property var app

  readonly property var p: app.pendingById(app.confirmId) || ({})
  readonly property int index: {
    for (var i = 0; i < app.pending.length; i++) if (app.pending[i].pid === app.confirmId) return i
    return -1
  }
  property bool dirEdited: false
  property bool nameEdited: false
  property bool categoryEdited: false
  property string category: "other"
  property string error: ""
  property bool busy: false
  // A web page decides when this card opens, maybe while you're typing:
  // keys do nothing until it has been on screen for a moment.
  property bool armed: false

  spacing: Style.space(12)

  function load() {
    page.dirEdited = false
    page.nameEdited = false
    page.categoryEdited = false
    page.error = ""
    page.busy = false
    page.category = page.p.category || "other"
    nameField.text = page.p.name || ""
    dirField.text = page.p.dir || ""
    page.armed = false
    armTimer.restart()
  }

  Timer {
    id: armTimer
    interval: 800
    onTriggered: page.armed = true
  }

  Component.onCompleted: page.load()
  Connections {
    target: app
    function onConfirmIdChanged() { page.load() }
  }

  function decide(action) {
    if (!page.p.pid || page.busy) return
    var args = { pid: page.p.pid, action: action }
    if (action === "start" || action === "later") {
      if (page.nameEdited && nameField.text.trim() !== "") args.name = nameField.text.trim()
      if (page.dirEdited && dirField.text.trim() !== "") args.dir = dirField.text.trim()
      if (page.categoryEdited) args.category = page.category
    }
    page.busy = true
    app.send("decide", args, function(r) {
      page.busy = false
      if (!r.ok) { page.error = r.error || app.tr("error.generic"); return }
      var rest = app.pending.filter(function(x) { return x.pid !== args.pid })
      if (rest.length > 0) app.confirmId = rest[0].pid
      else { app.page = "list"; app.close() }
    })
  }

  // Keyboard, from the panel's key catcher.
  function activate() { if (page.armed) page.decide("start") }
  function textKey(t) {
    if (!page.armed) return
    if (t === "l") page.decide("later")
    else if (t === "b") page.decide("browser")
  }

  Item {
    width: parent.width
    implicitHeight: Math.max(icon.implicitHeight, titles.implicitHeight)

    PlainText {
      id: icon
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      text: app.glyphs[page.category] || app.glyphs.other
      foreground: Commons.Color.accent
      font.family: app.ff
      font.pixelSize: Style.font.display
      elide: Text.ElideNone
    }

    Column {
      id: titles
      anchors.left: icon.right
      anchors.leftMargin: Style.space(12)
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(3)

      PlainText {
        width: parent.width
        text: app.tr("confirm.title")
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.title
        font.bold: true
      }
      PlainText {
        width: parent.width
        dim: true
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.caption
        text: {
          var parts = [page.p.size >= 0 ? app.size(page.p.size) : app.tr("size.unknown")]
          if (page.p.type) parts.push(page.p.type)
          if (page.p.host) parts.push(app.tr("confirm.from").arg(page.p.host))
          if (app.pending.length > 1) parts.push(app.tr("confirm.position").arg(app.num(page.index + 1, 0)).arg(app.num(app.pending.length, 0)))
          return parts.join("  ·  ")
        }
      }
    }
  }

  PlainText {
    visible: !!page.p.duplicate
    width: parent.width
    wrapMode: Text.WordWrap
    foreground: Commons.Color.warning
    font.family: app.ff
    font.pixelSize: Style.font.caption
    text: app.tr("confirm.duplicate")
  }

  Field {
    app: page.app
    label: app.tr("add.name")
    TextField {
      id: nameField
      width: parent.width
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.body
      onTextEdited: page.nameEdited = true
      Keys.onReturnPressed: function(event) { if (page.armed) page.decide("start"); event.accepted = true }
      Keys.onEnterPressed: function(event) { if (page.armed) page.decide("start"); event.accepted = true }
    }
  }

  Row {
    width: parent.width
    spacing: Style.space(10)

    Field {
      width: Style.space(170)
      app: page.app
      label: app.tr("add.category")

      Dropdown {
        width: parent.width
        showLabel: false
        value: page.category
        foreground: app.fg
        fontFamily: app.ff
        options: app.categories.map(function(c) { return { value: c, label: app.categoryName(c) } })
        onChanged: function(value) {
          page.category = value
          page.categoryEdited = true
          if (!page.dirEdited) {
            var base = String(app.settings.dir || "~/Downloads").replace(/\/$/, "")
            var folders = { video: "Video", music: "Music", documents: "Documents",
              compressed: "Compressed", programs: "Programs", images: "Images" }
            dirField.text = app.settings.sortFolders && folders[value] ? base + "/" + folders[value] : page.p.dir
          }
        }
      }
    }

    Field {
      width: parent.width - Style.space(170) - parent.spacing
      app: page.app
      label: app.tr("add.saveTo")

      Row {
        width: parent.width
        spacing: Style.space(6)

        TextField {
          id: dirField
          width: parent.width - browse.width - parent.spacing
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
          onTextEdited: page.dirEdited = true
        }

        PanelActionButton {
          id: browse
          anchors.verticalCenter: parent.verticalCenter
          iconText: app.glyphs.folderOpen
          tooltipText: app.tr("add.browse")
          foreground: app.fg
          fontFamily: app.ff
          onClicked: app.browseFolder(dirField.text, function(path) {
            dirField.text = path
            page.dirEdited = true
          })
        }
      }
    }
  }

  PlainText {
    width: parent.width
    wrapMode: Text.WrapAnywhere
    dim: true
    foreground: app.fg
    font.family: app.ff
    font.pixelSize: Style.font.caption
    text: app.tr("confirm.address").arg(page.p.url || "")
    maximumLineCount: 2
    elide: Text.ElideRight
  }

  Toggle {
    width: parent.width
    label: app.tr("confirm.askAgain")
    description: app.tr("confirm.askAgainHint")
    checked: !!app.settings.browserAsk
    foreground: app.fg
    fontFamily: app.ff
    titleSize: Style.font.bodySmall
    onClicked: app.send("settings", { patch: { browserAsk: !app.settings.browserAsk } })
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

  Item {
    width: parent.width
    implicitHeight: Math.max(leftButtons.implicitHeight, rightButtons.implicitHeight)

    Row {
      id: leftButtons
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(6)

      Button {
        text: app.tr("confirm.browser")
        tooltipText: app.tr("confirm.browserTip")
        enabled: !page.busy
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.bodySmall
        onClicked: page.decide("browser")
      }
      Button {
        text: app.tr("confirm.cancel")
        tooltipText: app.tr("confirm.cancelTip")
        enabled: !page.busy
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.bodySmall
        onClicked: page.decide("cancel")
      }
    }

    Row {
      id: rightButtons
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(6)

      Button {
        text: app.tr("add.later")
        iconText: app.glyphs.schedule
        enabled: !page.busy
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.bodySmall
        onClicked: page.decide("later")
      }
      Button {
        text: app.tr("confirm.start")
        iconText: app.glyphs.download
        enabled: !page.busy
        selected: true
        bordered: true
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.bodySmall
        onClicked: page.decide("start")
      }
    }
  }
}
