import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Downloads: a download manager in the bar.
//
// The transfers run in `dlm`, a small daemon (backend/dlm.py) that drives
// aria2 and yt-dlp. This widget is only its face: it keeps one socket open to
// the daemon, receives the list and live progress, and sends what the user
// does. It starts the daemon when it can't reach it.
BarWidget {
  id: root
  moduleName: "io.github.yassinesawahi.downloads"

  // The folder this file is in, wherever the plugin was installed.
  readonly property string pluginDir: decodeURIComponent(String(Qt.resolvedUrl(".")).replace(/^file:\/\//, "").replace(/\/$/, ""))
  readonly property string dlm: pluginDir + "/backend/dlm"
  readonly property string socketPath: Quickshell.env("XDG_RUNTIME_DIR") + "/dlm/ctl.sock"

  // Nerd Font (Material Design) glyphs.
  readonly property var glyphs: ({
    download: "\u{F01DA}", tray: "\u{F0120}", pause: "\u{F03E4}", play: "\u{F040A}",
    close: "\u{F0156}", cog: "\u{F0493}", plus: "\u{F0415}", folderOpen: "\u{F0770}",
    folder: "\u{F024B}", magnet: "\u{F0347}", video: "\u{F0230}", music: "\u{F075A}",
    documents: "\u{F0219}", compressed: "\u{F05C4}", programs: "\u{F03D6}", images: "\u{F02E9}",
    other: "\u{F0214}", refresh: "\u{F0450}", back: "\u{F0141}", copy: "\u{F018F}",
    link: "\u{F0339}", speed: "\u{F04C5}", clock: "\u{F0150}", check: "\u{F012C}",
    alert: "\u{F0028}", trash: "\u{F01B4}", up: "\u{F005D}", down: "\u{F0045}",
    open: "\u{F03CC}", web: "\u{F059F}", schedule: "\u{F00F0}", motion: "\u{F158F}",
    search: "\u{F0349}", stop: "\u{F04DB}", info: "\u{F02FD}", upload: "\u{F0552}"
  })

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  function tr(key) { return strings.t(key) }
  function trn(key, count) { return strings.tn(key, count).arg(Commons.I18n.formatNumber(count)) }
  function num(value, decimals) { return Commons.I18n.formatNumber(value, decimals) }

  // ---- What the daemon last told us

  property var items: []
  readonly property var byId: {
    var map = ({})
    for (var i = 0; i < root.items.length; i++) map[root.items[i].id] = root.items[i]
    return map
  }
  property var settings: ({})
  property var totals: ({ down: 0, up: 0, count: ({}), limit: 0 })
  property var pending: []
  property var engine: ({})
  property var categories: ["video", "music", "documents", "compressed", "programs", "images", "other"]
  property var detail: ({})
  property bool online: false
  property bool reachedOnce: false
  property var lastStatus: ({})
  readonly property var callbacks: ({})
  property int requestSeq: 0

  // ---- Panel state

  property bool popupOpen: false
  property bool browsing: false
  property string page: "list"            // list, add, detail, settings, confirm
  property string detailId: ""
  property string confirmId: ""
  property var addSeed: ({ url: "", video: false, referer: "", nonce: 0 })
  property string filter: "all"           // all, active, waiting, done, failed
  property string search: ""
  property var view: []                   // ids, in the order the list shows them
  property double flashUntil: 0

  readonly property color fg: root.bar ? root.bar.foreground : Commons.Color.popups.text
  readonly property string ff: root.bar ? root.bar.fontFamily : Style.font.family
  readonly property color dimFg: Util.alpha(root.fg, 0.62)
  readonly property color faintFg: Util.alpha(root.fg, 0.14)

  readonly property int activeCount: (root.totals.count.active || 0) + (root.totals.count.seeding || 0)
  readonly property int queuedCount: root.totals.count.queued || 0
  readonly property bool busy: root.activeCount + root.queuedCount > 0
  readonly property bool hasPending: root.pending.length > 0
  readonly property bool flashing: root.flashUntil > 0
  readonly property real overall: {
    var done = 0, total = 0
    for (var i = 0; i < root.items.length; i++) {
      var it = root.items[i]
      if ((it.status === "active" || it.status === "queued") && it.total > 0) {
        done += it.done
        total += it.total
      }
    }
    return total > 0 ? done / total : 0
  }

  readonly property var counts: {
    var c = { all: root.items.length, active: 0, waiting: 0, done: 0, failed: 0 }
    for (var i = 0; i < root.items.length; i++) c[root.group(root.items[i].status)]++
    return c
  }

  function group(status) {
    if (status === "active" || status === "queued" || status === "seeding") return "active"
    if (status === "paused" || status === "later") return "waiting"
    if (status === "done") return "done"
    return "failed"
  }

  // ---- Formatting

  function size(n) {
    if (n === undefined || n === null || n < 0) return root.tr("size.unknown")
    var units = ["B", "KB", "MB", "GB", "TB"]
    var i = 0, v = n
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
    return (i === 0 ? root.num(Math.round(v), 0) : root.num(v, v >= 100 ? 0 : 1)) + " " + units[i]
  }

  function rate(n) { return root.tr("unit.perSecond").arg(root.size(n || 0)) }

  function compactRate(n) {
    var units = ["B", "K", "M", "G"]
    var i = 0, v = n || 0
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
    return root.num(v, (i === 0 || v >= 10) ? 0 : 1) + units[i]
  }

  function eta(s) {
    if (s === undefined || s < 0) return ""
    if (s < 60) return root.tr("eta.seconds").arg(root.num(Math.max(1, Math.round(s)), 0))
    if (s < 3600) return root.tr("eta.minutes").arg(root.num(Math.round(s / 60), 0))
    if (s < 86400) return root.tr("eta.hours").arg(root.num(Math.floor(s / 3600), 0)).arg(root.num(Math.round((s % 3600) / 60), 0))
    return root.tr("eta.days").arg(root.num(Math.round(s / 86400), 0))
  }

  function ago(ts) {
    if (!ts) return ""
    var s = Date.now() / 1000 - ts
    if (s < 60) return root.tr("ago.now")
    if (s < 3600) return root.tr("ago.minutes").arg(root.num(Math.floor(s / 60), 0))
    if (s < 86400) return root.tr("ago.hours").arg(root.num(Math.floor(s / 3600), 0))
    return new Date(ts * 1000).toLocaleDateString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  function when(ts) {
    if (!ts) return ""
    return new Date(ts * 1000).toLocaleString(Qt.locale(Commons.I18n.formatLocale), Locale.ShortFormat)
  }

  function parseRate(text) {
    var m = String(text).trim().toLowerCase().replace(",", ".").match(/^(\d+(?:\.\d+)?)\s*([kmg]?)(?:i?b)?(?:\/s)?$/)
    if (!m) return -1
    return Math.round(Number(m[1]) * ({ "": 1, "k": 1024, "m": 1048576, "g": 1073741824 })[m[2]])
  }

  function categoryGlyph(it) {
    if (it && it.kind === "torrent") return root.glyphs.magnet
    if (it && it.kind === "video") return root.glyphs.motion
    return root.glyphs[(it && it.category) || "other"] || root.glyphs.other
  }

  function categoryName(cat) { return root.tr("category." + cat) }

  function statusLine(it) {
    if (!it) return ""
    var parts = []
    var progress = it.total > 0 ? root.tr("row.of").arg(root.size(it.done)).arg(root.size(it.total))
      : (it.done > 0 ? root.size(it.done) : "")
    switch (it.status) {
    case "active":
      if (progress) parts.push(progress)
      parts.push(root.rate(it.speed))
      if (it.eta >= 0) parts.push(root.tr("row.left").arg(root.eta(it.eta)))
      if (it.kind === "torrent") parts.push(root.trn("row.peers", it.conns || 0))
      else if (it.conns > 1) parts.push(root.trn("row.connections", it.conns))
      if (it.phase) parts.push(root.tr("row.item").arg(it.phase))
      break
    case "seeding":
      parts.push(root.tr("status.seeding"))
      parts.push(root.tr("row.up").arg(root.rate(it.upSpeed)))
      break
    case "queued":
      parts.push(it.pos >= 0 ? root.tr("row.queuedAt").arg(root.num(it.pos + 1, 0)) : root.tr("status.queued"))
      if (progress) parts.push(progress)
      break
    case "paused":
      parts.push(root.tr("status.paused"))
      if (progress) parts.push(progress)
      break
    case "later":
      parts.push(root.settings.schedule && root.settings.schedule.enabled
        ? root.tr("row.startsAt").arg(root.settings.schedule.start) : root.tr("status.later"))
      if (progress) parts.push(progress)
      break
    case "done":
      parts.push(root.size(it.total))
      parts.push(root.ago(it.finished))
      break
    case "error":
      parts.push(it.error || root.tr("status.error"))
      break
    case "stopped":
      parts.push(root.tr("status.stopped"))
      break
    }
    return parts.filter(function(p) { return p !== "" }).join("  ·  ")
  }

  // ---- Talking to the daemon

  function send(cmd, args, callback) {
    if (!sock.connected) {
      if (callback) callback({ ok: false, error: root.tr("error.offline") })
      return
    }
    var id = ++root.requestSeq
    var msg = Object.assign({}, args || {}, { id: id, cmd: cmd })
    if (callback) root.callbacks[id] = callback
    sock.write(JSON.stringify(msg) + "\n")
    sock.flush()
  }

  function handleLine(line) {
    if (!line) return
    var msg
    try { msg = JSON.parse(line) } catch (e) { return }
    if (!msg || typeof msg !== "object") return
    if (msg.ev === "snapshot") root.applySnapshot(msg)
    else if (msg.ev === "progress") root.applyProgress(msg)
    else if (msg.ev === "detail") { if (msg.id === root.detailId) root.detail = msg }
    else if (msg.ev === "open") root.handleOpen(msg)
    else if (msg.ev === "bye") root.online = false
    else if (msg.id !== undefined && msg.id !== 0) {
      var callback = root.callbacks[msg.id]
      delete root.callbacks[msg.id]
      if (callback) callback(msg)
    }
  }

  function applySnapshot(msg) {
    var list = Array.isArray(msg.items) ? msg.items : []
    var prev = root.lastStatus
    var next = ({})
    var finished = false
    for (var i = 0; i < list.length; i++) {
      next[list[i].id] = list[i].status
      if (list[i].status === "done" && prev[list[i].id] !== undefined && prev[list[i].id] !== "done") finished = true
    }
    root.lastStatus = next
    root.items = list
    root.settings = msg.settings || ({})
    if (msg.global) root.totals = msg.global
    root.pending = Array.isArray(msg.pending) ? msg.pending : []
    root.engine = msg.engine || ({})
    if (Array.isArray(msg.categories)) root.categories = msg.categories
    if (finished) {
      root.flashUntil = Date.now() + 4000
      flashTimer.restart()
    }
    root.rebuildView()
    if (root.page === "confirm" && !root.pendingById(root.confirmId)) {
      root.confirmId = root.pending.length > 0 ? root.pending[0].pid : ""
      if (root.confirmId === "") root.page = "list"
    }
    if (root.page === "detail" && !root.byId[root.detailId]) root.page = "list"
  }

  function applyProgress(msg) {
    var rows = Array.isArray(msg.items) ? msg.items : []
    if (rows.length > 0) {
      var index = ({})
      var copy = root.items.slice()
      for (var i = 0; i < copy.length; i++) index[copy[i].id] = i
      for (var j = 0; j < rows.length; j++) {
        var k = index[rows[j].id]
        if (k !== undefined) copy[k] = Object.assign({}, copy[k], rows[j])
      }
      root.items = copy
    }
    if (msg.global) root.totals = msg.global
  }

  function pendingById(pid) {
    for (var i = 0; i < root.pending.length; i++) if (root.pending[i].pid === pid) return root.pending[i]
    return null
  }

  function handleOpen(msg) {
    if (msg.page === "confirm") {
      root.confirmId = String(msg.pid || "")
      root.page = "confirm"
    } else if (msg.page === "add") {
      root.addSeed = { url: String(msg.url || ""), video: !!msg.video, referer: String(msg.referer || ""), nonce: Date.now() }
      root.page = "add"
    } else {
      return
    }
    // Every bar (one per monitor) got this event. Only the copy that leads
    // IPC asks the shell to open the panel, which picks the focused monitor.
    if (ipc.enabled) Quickshell.execDetached(["omarchy-shell", "shell", "summon", root.moduleName, "{}"])
  }

  function rebuildView() {
    var rank = { active: 0, seeding: 1, queued: 2, paused: 3, later: 4, error: 5, stopped: 6, done: 7 }
    var query = root.search.trim().toLowerCase()
    var rows = root.items.filter(function(it) {
      if (root.filter !== "all" && root.group(it.status) !== root.filter) return false
      if (query && (String(it.name || "") + " " + String(it.url || "")).toLowerCase().indexOf(query) < 0) return false
      return true
    })
    rows.sort(function(a, b) {
      var ra = rank[a.status] !== undefined ? rank[a.status] : 9
      var rb = rank[b.status] !== undefined ? rank[b.status] : 9
      if (ra !== rb) return ra - rb
      if (ra >= 5) return (b.finished || b.created || 0) - (a.finished || a.created || 0)
      return (a.seq || 0) - (b.seq || 0)
    })
    var ids = rows.map(function(r) { return r.id })
    if (JSON.stringify(ids) !== JSON.stringify(root.view)) root.view = ids
  }

  onFilterChanged: root.rebuildView()
  onSearchChanged: root.rebuildView()

  // Piece map and hosts stream only while the details page is on screen.
  readonly property string watchWanted: root.popupOpen && root.page === "detail" ? root.detailId : ""
  onWatchWantedChanged: root.syncWatch()
  function syncWatch() {
    root.detail = ({})
    root.send("watch", { id: root.watchWanted || null })
  }

  // ---- Actions the pages share

  function showDetail(id) {
    root.detailId = id
    root.page = "detail"
  }

  function showAdd(url, video) {
    root.addSeed = { url: url || "", video: !!video, referer: "", nonce: Date.now() }
    root.page = "add"
  }

  function pauseOrResumeAll() {
    if (root.busy) root.send("pause", { ids: "all" })
    else root.send("resume", { ids: root.items.filter(function(it) { return it.status === "paused" }).map(function(it) { return it.id }) })
  }

  // zenity's dialog is a normal window, so the panel (a layer above every
  // window) steps aside while it is open and comes back with the answer.
  property var browseCallback: null
  function browseFolder(start, callback) {
    root.browseCallback = callback
    root.browsing = true
    root.popupOpen = false
    var dir = String(start || "").replace(/^~(?=\/|$)/, Quickshell.env("HOME"))
    folderPicker.command = ["zenity", "--file-selection", "--directory",
      "--title=" + root.tr("browse.title"), "--filename=" + (dir ? dir.replace(/\/?$/, "/") : "")]
    folderPicker.running = true
  }

  Process {
    id: folderPicker
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        var path = text.trim()
        if (path && root.browseCallback) root.browseCallback(path)
      }
    }
    onExited: {
      root.browseCallback = null
      root.popupOpen = true
      root.browsing = false
    }
  }

  // ---- Panel contract (shell summon/hide, KeyboardPanel's owner)

  readonly property bool opened: root.popupOpen
  function open() { root.popupOpen = true }
  function close() {
    root.popupOpen = false
    if (!root.browsing && root.page !== "confirm") root.page = "list"
  }
  function toggle() { if (root.popupOpen) root.close(); else root.open() }

  ShellIpc {
    id: ipc
    target: "io.github.yassinesawahi.downloads"

    function toggle(): void { root.toggle() }
    function open(): void { root.open() }
    function close(): void { root.close() }
    function add(url: string): void { root.showAdd(url, false); root.open() }
    function pauseAll(): void { root.send("pause", { ids: "all" }) }
    function resumeAll(): void { root.send("resume", { ids: "all" }) }
  }

  // ---- The connection

  Socket {
    id: sock
    path: root.socketPath
    parser: SplitParser { onRead: function(data) { root.handleLine(data) } }
    onConnectionStateChanged: {
      if (connected) {
        root.online = true
        root.reachedOnce = true
        reconnect.attempts = 0
        write(JSON.stringify({ id: 0, cmd: "subscribe" }) + "\n")
        flush()
        if (root.watchWanted) root.syncWatch()
      } else {
        root.online = false
        reconnect.restart()
      }
    }
    onError: function(error) {
      root.online = false
      if (!reconnect.running) reconnect.restart()
    }
  }

  // Connect at start; after a miss, start the daemon (once, then now and then)
  // and keep trying with a growing pause.
  Timer {
    id: reconnect
    property int attempts: 0
    interval: Math.min(5000, 300 * Math.pow(2, Math.min(attempts, 4)))
    running: true
    onTriggered: {
      if (sock.connected) return
      attempts++
      if (attempts === 2 || attempts % 15 === 0) Quickshell.execDetached([root.dlm, "start"])
      sock.connected = true
    }
  }

  Timer {
    id: flashTimer
    interval: 4000
    onTriggered: root.flashUntil = 0
  }

  // ---- The bar

  readonly property bool showSpeed: root.activeCount > 0 && !root.vertical && root.totals.down > 0
  readonly property color glyphColor: root.hasPending ? Commons.Color.urgent
    : (root.busy || root.flashing) ? Commons.Color.accent : button.foreground

  readonly property string tooltipLabel: {
    if (!root.online) return root.reachedOnce ? root.tr("tooltip.reconnecting") : root.tr("tooltip.starting")
    var lines = [root.tr("tooltip.title")]
    if (root.hasPending) lines.push(root.tr("tooltip.pending"))
    if (root.activeCount > 0) lines.push(root.trn("tooltip.active", root.activeCount) + "  ·  " + root.rate(root.totals.down))
    if (root.queuedCount > 0) lines.push(root.trn("tooltip.queued", root.queuedCount))
    if (!root.busy && !root.hasPending) lines.push(root.tr("tooltip.idle"))
    if (root.totals.limit > 0) lines.push(root.tr("tooltip.limit").arg(root.rate(root.totals.limit)))
    lines.push(root.tr("tooltip.hint"))
    return lines.join("\n")
  }

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    tooltipText: root.tooltipLabel
    fixedWidth: root.vertical ? -1 : content.width + button.scaledHorizontalMargin * 2
    fixedHeight: root.vertical ? Style.bar.iconSlot : -1

    onPressed: function(mouseButton) {
      if (mouseButton === Qt.MiddleButton) root.pauseOrResumeAll()
      else if (mouseButton === Qt.RightButton) { root.showAdd("", false); root.open() }
      else root.toggle()
    }

    Row {
      id: content
      anchors.centerIn: parent
      spacing: Style.space(4)

      Item {
        width: glyph.width
        height: glyph.height
        anchors.verticalCenter: parent.verticalCenter

        OpticalGlyph {
          id: glyph
          width: Style.bar.iconCanvas
          height: Style.bar.iconCanvas
          text: root.flashing && !root.busy ? root.glyphs.check : root.glyphs.download
          fontFamily: button.fontFamily
          fontSize: Style.bar.iconFont
          color: root.glyphColor
          opacity: root.online ? 1 : 0.45
        }

        // Overall progress of what is downloading, under the arrow.
        Rectangle {
          visible: root.busy && root.overall > 0
          anchors.top: glyph.bottom
          anchors.topMargin: Style.space(1)
          anchors.left: glyph.left
          width: glyph.width
          height: Math.max(1, Style.space(2))
          color: Util.alpha(button.foreground, 0.25)

          Rectangle {
            width: parent.width * root.overall
            height: parent.height
            color: Commons.Color.accent
            Behavior on width { NumberAnimation { duration: Style.duration(250); easing.type: Easing.OutCubic } }
          }
        }
      }

      Text {
        visible: root.showSpeed
        anchors.verticalCenter: parent.verticalCenter
        textFormat: Text.PlainText
        text: root.compactRate(root.totals.down)
        color: button.foreground
        font.family: button.fontFamily
        font.pixelSize: Style.font.bodySmall
        font.features: { "tnum": 1 }
      }
    }
  }

  KeyboardPanel {
    id: popup
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.popupOpen
    focusTarget: keys
    contentWidth: popup.fittedContentWidth(Style.space(540))
    contentHeight: popup.fittedContentHeight(pageLoader.item ? pageLoader.item.implicitHeight : Style.space(120), Style.space(760))

    PanelKeyCatcher {
      id: keys
      anchors.fill: parent
      // Typing in a field must not reach the list's shortcuts.
      blocked: {
        var item = keys.Window.activeFocusItem
        return !!item && item !== keys && ("echoMode" in item)
      }
      onCloseRequested: {
        if (root.page === "list" || root.page === "confirm") root.close()
        else root.page = "list"
      }
      onMoveRequested: function(dx, dy) { if (pageLoader.item && pageLoader.item.move) pageLoader.item.move(dy) }
      onActivateRequested: function(mods) { if (pageLoader.item && pageLoader.item.activate) pageLoader.item.activate() }
      onDeleteRequested: { if (pageLoader.item && pageLoader.item.removeCurrent) pageLoader.item.removeCurrent() }
      onTextKey: function(text, mods) { if (pageLoader.item && pageLoader.item.textKey) pageLoader.item.textKey(text) }

      Loader {
        id: pageLoader
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        sourceComponent: !root.online && !root.reachedOnce ? offlinePage
          : root.page === "add" ? addPage
          : root.page === "detail" ? detailPage
          : root.page === "settings" ? settingsPage
          : root.page === "confirm" ? confirmPage
          : listPage
      }
    }
  }

  Component { id: listPage; ListPage { app: root } }
  Component { id: addPage; AddPage { app: root } }
  Component { id: detailPage; DetailPage { app: root } }
  Component { id: settingsPage; SettingsPage { app: root } }
  Component { id: confirmPage; ConfirmPage { app: root } }
  Component {
    id: offlinePage
    Column {
      spacing: Style.space(10)
      PanelSectionHeader {
        text: root.tr("title").toUpperCase()
        foreground: root.fg
        fontFamily: root.ff
      }
      PlainText {
        width: parent.width
        wrapMode: Text.WordWrap
        foreground: root.fg
        font.family: root.ff
        text: root.tr("offline.starting")
      }
      PlainText {
        width: parent.width
        wrapMode: Text.WordWrap
        dim: true
        foreground: root.fg
        font.family: root.ff
        font.pixelSize: Style.font.caption
        text: root.tr("offline.hint")
      }
    }
  }
}
