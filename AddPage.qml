import QtQuick
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Add a download: paste links, see what they are, pick where and how.
Column {
  id: page

  required property var app

  readonly property var folders: ({ video: "Video", music: "Music", documents: "Documents",
    compressed: "Compressed", programs: "Programs", images: "Images" })

  property string mode: "file"          // file or video
  property bool modeChosen: false
  property var probe: null
  property bool probing: false
  property int probeSeq: 0
  property var formats: null
  property string formatsUrl: ""
  property bool loadingFormats: false
  property string formatsError: ""
  property string quality: "best"
  property bool playlist: false
  property bool nameEdited: false
  property bool dirEdited: false
  property string category: "other"
  property bool categoryEdited: false
  property bool more: false
  property int connections: app.settings.connections || 16
  property string error: ""
  property bool submitting: false
  property string referer: ""

  readonly property var urls: urlField.text.split(/\s+/).filter(function(u) { return u.length > 0 })
  readonly property bool single: urls.length === 1
  readonly property string firstUrl: urls.length > 0 ? urls[0] : ""
  readonly property bool torrent: /^magnet:\?/i.test(firstUrl) || /\.torrent(\?.*)?$/i.test(firstUrl)
  readonly property bool looksLikeLink: /^(https?|ftp|sftp):\/\/\S+$|^magnet:\?\S+$/i.test(firstUrl)

  spacing: Style.space(12)

  function seed() {
    urlField.text = app.addSeed.url || ""
    page.referer = app.addSeed.referer || ""
    page.mode = app.addSeed.video ? "video" : "file"
    page.modeChosen = !!app.addSeed.video
    page.quality = app.settings.videoQuality || "best"
    page.probe = null
    page.formats = null
    page.formatsUrl = ""
    page.nameEdited = false
    page.dirEdited = false
    page.categoryEdited = false
    page.category = "other"
    page.error = ""
    nameField.text = ""
    dirField.text = page.defaultDir("other")
    if (urlField.text !== "") lookTimer.restart()
    urlField.forceActiveFocus()
  }

  Component.onCompleted: page.seed()
  Connections {
    target: app
    function onAddSeedChanged() { page.seed() }
  }

  // Where the daemon will put a file of this category unless told otherwise.
  function defaultDir(cat) {
    var base = String(app.settings.dir || "~/Downloads").replace(/\/$/, "")
    return app.settings.sortFolders && page.folders[cat] ? base + "/" + page.folders[cat] : base
  }

  function look() {
    page.probe = null
    page.error = ""
    if (!page.single || !page.looksLikeLink) return
    var seq = ++page.probeSeq
    page.probing = true
    app.send("probe", { url: page.firstUrl, referer: page.referer }, function(r) {
      if (seq !== page.probeSeq) return
      page.probing = false
      page.probe = r
      if (!r.ok && !r.name) return
      if (!page.nameEdited) nameField.text = r.name || ""
      if (!page.categoryEdited) page.category = r.category || "other"
      if (!page.dirEdited) dirField.text = page.defaultDir(page.category)
      if (!page.modeChosen && (r.video || (r.page && !r.torrent))) page.mode = "video"
      if (page.mode === "video") page.loadFormats()
    })
  }

  function loadFormats() {
    if (!page.single || page.torrent || page.formatsUrl === page.firstUrl || !page.looksLikeLink) return
    page.formatsUrl = page.firstUrl
    page.formats = null
    page.formatsError = ""
    page.loadingFormats = true
    var url = page.firstUrl
    app.send("formats", { url: url }, function(r) {
      if (url !== page.formatsUrl) return
      page.loadingFormats = false
      if (!r.ok) { page.formatsError = r.error || ""; return }
      page.formats = r
      if (!page.nameEdited) nameField.text = r.title || ""
      var ids = (r.formats || []).map(function(f) { return f.id })
      if (ids.indexOf(page.quality) < 0) page.quality = "best"
    })
  }

  onModeChanged: if (page.mode === "video") page.loadFormats()

  function qualityLabel(f) {
    var label = f.id === "best" ? app.tr("video.best") + (f.height ? "  ·  " + f.height + "p" : "")
      : f.id === "audio" ? app.tr("video.audio")
      : f.id + "p"
    if (f.size > 0) label += "  ·  ~" + app.size(f.size)
    return label
  }

  function submit(start) {
    if (page.urls.length === 0 || page.submitting) return
    var args = { urls: page.urls, start: start, source: "panel" }
    if (page.mode === "video" && !page.torrent) {
      args.video = true
      args.format = page.quality
      args.playlist = page.playlist
    }
    if (page.single && page.nameEdited && nameField.text.trim() !== "") args.name = nameField.text.trim()
    if (page.dirEdited && dirField.text.trim() !== "") args.dir = dirField.text.trim()
    if (page.categoryEdited) args.category = page.category
    if (page.referer) args.referer = page.referer
    if (page.more) {
      if (page.connections !== (app.settings.connections || 16)) args.connections = page.connections
      var limit = app.parseRate(limitField.text)
      if (limitField.text.trim() !== "" && limit < 0) { page.error = app.tr("add.badLimit"); return }
      if (limit > 0) args.speedLimit = limit
      if (sumField.text.trim() !== "") args.checksum = sumField.text.trim()
      if (refField.text.trim() !== "") args.referer = refField.text.trim()
      if (userField.text !== "") { args.user = userField.text; args.password = passField.text }
    }
    page.submitting = true
    page.error = ""
    app.send("add", args, function(r) {
      page.submitting = false
      if (r.ok) app.page = "list"
      else page.error = r.error || app.tr("error.generic")
    })
  }

  Timer {
    id: lookTimer
    interval: 600
    onTriggered: page.look()
  }

  PageHeader {
    app: page.app
    title: app.tr("add.title")
    subtitle: app.tr("add.subtitle")
  }

  Field {
    app: page.app
    label: app.tr("add.links")
    hint: page.urls.length > 1 ? app.trn("add.manyLinks", page.urls.length) : app.tr("add.linksHint")

    Row {
      width: parent.width
      spacing: Style.space(6)

      TextField {
        id: urlField
        width: parent.width - paste.width - parent.spacing
        placeholderText: app.tr("add.placeholder")
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.body
        onTextEdited: { page.formatsUrl = ""; lookTimer.restart() }
        Keys.onReturnPressed: function(event) { page.submit("now"); event.accepted = true }
        Keys.onEnterPressed: function(event) { page.submit("now"); event.accepted = true }
        Keys.onEscapePressed: function(event) { app.page = "list"; event.accepted = true }
      }

      PanelActionButton {
        id: paste
        anchors.verticalCenter: parent.verticalCenter
        iconText: "\u{F014A}"
        tooltipText: app.tr("add.paste")
        foreground: app.fg
        fontFamily: app.ff
        onClicked: {
          var clip = String(Quickshell.clipboardText || "").trim()
          if (clip === "") return
          urlField.text = clip
          page.formatsUrl = ""
          lookTimer.restart()
        }
      }
    }
  }

  // What the link turned out to be.
  PlainText {
    visible: text !== ""
    width: parent.width
    wrapMode: Text.WordWrap
    dim: !(page.probe && page.probe.duplicate)
    foreground: page.probe && page.probe.duplicate ? Commons.Color.warning : app.fg
    font.family: app.ff
    font.pixelSize: Style.font.caption
    text: {
      if (page.probing) return app.tr("add.looking")
      var p = page.probe
      if (!p || !page.single) return ""
      var parts = []
      if (p.duplicate) parts.push(app.tr("add.duplicate"))
      if (p.torrent) parts.push(app.tr("add.torrent"))
      else if (p.video) parts.push(app.tr("add.videoSite"))
      else if (p.page) parts.push(app.tr("add.webPage"))
      else if (p.ok) {
        parts.push(p.size >= 0 ? app.size(p.size) : app.tr("size.unknown"))
        if (p.type) parts.push(p.type)
        parts.push(p.resumable ? app.tr("add.resumable") : app.tr("add.notResumable"))
      } else if (p.error) parts.push(app.tr("add.lookFailed").arg(p.error))
      return parts.join("  ·  ")
    }
  }

  ButtonGroup {
    visible: page.urls.length > 0 && !page.torrent
    value: page.mode
    foreground: app.fg
    fontFamily: app.ff
    fontSize: Style.font.bodySmall
    options: [
      { value: "file", label: app.tr("add.modeFile"), icon: app.glyphs.other, tooltip: app.tr("add.modeFileTip") },
      { value: "video", label: app.tr("add.modeVideo"), icon: app.glyphs.motion, tooltip: app.tr("add.modeVideoTip") }
    ]
    onChanged: function(value) { page.mode = value; page.modeChosen = true }
  }

  // Video: which quality, as yt-dlp reads it from the page.
  Field {
    visible: page.mode === "video" && page.urls.length > 0 && !page.torrent
    app: page.app
    label: app.tr("video.quality")
    hint: page.loadingFormats ? app.tr("video.reading")
      : page.formatsError !== "" ? app.tr("video.readFailed").arg(page.formatsError)
      : page.formats && page.formats.uploader ? page.formats.uploader : ""

    Dropdown {
      width: parent.width
      showLabel: false
      value: page.quality
      foreground: app.fg
      fontFamily: app.ff
      options: {
        var list = page.formats && page.formats.formats ? page.formats.formats
          : [{ id: "best" }, { id: "1080" }, { id: "720" }, { id: "480" }, { id: "audio" }]
        return list.map(function(f) { return { value: f.id, label: page.qualityLabel(f) } })
      }
      onChanged: function(value) { page.quality = value }
    }
  }

  Toggle {
    visible: page.mode === "video" && !!page.formats && page.formats.playlist
    width: parent.width
    label: app.tr("video.playlist")
    description: page.formats ? app.trn("video.entries", page.formats.entries || 0) : ""
    checked: page.playlist
    foreground: app.fg
    fontFamily: app.ff
    titleSize: Style.font.bodySmall
    onClicked: page.playlist = !page.playlist
  }

  Field {
    visible: page.single
    app: page.app
    label: page.mode === "video" ? app.tr("add.videoTitle") : app.tr("add.name")

    TextField {
      id: nameField
      width: parent.width
      placeholderText: page.mode === "video" ? app.tr("add.nameVideoHint") : app.tr("add.nameHint")
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.body
      onTextEdited: page.nameEdited = true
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
          if (!page.dirEdited) dirField.text = page.defaultDir(value)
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

  Button {
    text: app.tr("add.more")
    iconText: page.more ? "\u{F0143}" : "\u{F0140}"
    foreground: app.fg
    fontFamily: app.ff
    fontSize: Style.font.caption
    iconSize: Style.font.caption
    onClicked: page.more = !page.more
  }

  Column {
    visible: page.more
    width: parent.width
    spacing: Style.space(10)

    Row {
      width: parent.width
      spacing: Style.space(10)

      NumberField {
        id: connField
        label: app.tr("add.connections")
        from: 1
        to: 16
        value: page.connections
        foreground: app.fg
        fontFamily: app.ff
        fontSize: Style.font.bodySmall
        onModified: function(value) { page.connections = value }
      }

      Field {
        width: parent.width - connField.width - parent.spacing
        app: page.app
        label: app.tr("add.limit")

        TextField {
          id: limitField
          width: parent.width
          placeholderText: app.tr("add.limitHint")
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
        }
      }
    }

    Field {
      app: page.app
      label: app.tr("add.checksum")
      TextField {
        id: sumField
        width: parent.width
        placeholderText: "sha-256=…"
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.bodySmall
      }
    }

    Field {
      app: page.app
      label: app.tr("add.referer")
      TextField {
        id: refField
        width: parent.width
        placeholderText: page.referer || "https://…"
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.bodySmall
      }
    }

    Row {
      width: parent.width
      spacing: Style.space(10)

      Field {
        width: (parent.width - parent.spacing) / 2
        app: page.app
        label: app.tr("add.user")
        TextField {
          id: userField
          width: parent.width
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
        }
      }
      Field {
        width: (parent.width - parent.spacing) / 2
        app: page.app
        label: app.tr("add.password")
        TextField {
          id: passField
          width: parent.width
          password: true
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
        }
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

  Row {
    width: parent.width
    spacing: Style.space(8)
    layoutDirection: Qt.RightToLeft

    Button {
      text: page.submitting ? app.tr("add.adding") : app.tr("add.now")
      iconText: app.glyphs.download
      enabled: page.urls.length > 0 && !page.submitting
      selected: true
      bordered: true
      foreground: app.fg
      fontFamily: app.ff
      fontSize: Style.font.bodySmall
      onClicked: page.submit("now")
    }
    Button {
      text: app.tr("add.later")
      iconText: app.glyphs.schedule
      tooltipText: app.settings.schedule && app.settings.schedule.enabled
        ? app.tr("queue.scheduledAt").arg(app.settings.schedule.start) : app.tr("add.laterTip")
      enabled: page.urls.length > 0 && !page.submitting
      bordered: true
      foreground: app.fg
      fontFamily: app.ff
      fontSize: Style.font.bodySmall
      onClicked: page.submit("later")
    }
    Button {
      text: app.tr("add.paused")
      enabled: page.urls.length > 0 && !page.submitting
      bordered: true
      foreground: app.fg
      fontFamily: app.ff
      fontSize: Style.font.bodySmall
      onClicked: page.submit("paused")
    }
  }
}
