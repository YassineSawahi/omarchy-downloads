import QtQuick
import QtQuick.Controls
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// How downloads behave: where they go, how fast, the browser, video,
// the schedule. Every change goes to the daemon, which checks and keeps it.
Column {
  id: page

  required property var app

  readonly property var s: app.settings || ({})
  readonly property var sched: s.schedule || ({ enabled: false, start: "02:00", stop: "", days: [] })
  readonly property var e: app.engine || ({})
  property string error: ""

  spacing: Style.space(10)

  function put(patch) {
    page.error = ""
    app.send("settings", { patch: patch }, function(r) {
      if (!r.ok) page.error = r.error || app.tr("error.generic")
    })
  }

  function putRate(key, field) {
    var t = field.text.trim()
    var v = t === "" ? 0 : app.parseRate(t)
    if (v < 0) { page.error = app.tr("add.badLimit"); return }
    if (v === (page.s[key] || 0)) return
    var patch = {}
    patch[key] = v
    page.put(patch)
  }

  function copy(text) { if (text) Quickshell.execDetached(["wl-copy", "--", text]) }

  // Weekdays in the reader's order. The daemon counts from Monday (0),
  // Qt from Sunday (0).
  readonly property var dayOrder: {
    var loc = Qt.locale(Commons.I18n.formatLocale)
    var first = loc.firstDayOfWeek % 7
    var out = []
    for (var k = 0; k < 7; k++) {
      var qtDay = (first + k) % 7
      out.push({ day: (qtDay + 6) % 7, label: loc.dayName(qtDay, Locale.ShortFormat) })
    }
    return out
  }

  function toggleDay(day) {
    var days = (page.sched.days || []).slice()
    var at = days.indexOf(day)
    if (at >= 0) days.splice(at, 1)
    else days.push(day)
    page.put({ schedule: { days: days } })
  }

  PageHeader {
    app: page.app
    title: app.tr("settings.title")
    subtitle: page.e.version ? app.tr("settings.engine")
      .arg(page.e.aria2 || "—").arg(page.e.ytdlp || "—").arg(page.e.ffmpeg ? app.tr("settings.yes") : app.tr("settings.no")) : ""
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

  Flickable {
    id: flick
    width: parent.width
    height: Math.min(body.implicitHeight, Style.space(600))
    contentWidth: width
    contentHeight: body.implicitHeight
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    interactive: contentHeight > height
    ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }

    Column {
      id: body
      width: flick.width - (flick.interactive ? Style.space(12) : 0)
      spacing: Style.space(10)

      // ---- Where and how many

      PanelSectionHeader { text: app.tr("settings.downloads").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      Field {
        app: page.app
        label: app.tr("settings.folder")
        Row {
          width: parent.width
          spacing: Style.space(6)
          TextField {
            width: parent.width - browse.width - parent.spacing
            text: page.s.dir || ""
            foreground: app.fg
            font.family: app.ff
            font.pixelSize: Style.font.bodySmall
            onEditingFinished: if (text.trim() !== "" && text.trim() !== page.s.dir) page.put({ dir: text.trim() })
          }
          PanelActionButton {
            id: browse
            anchors.verticalCenter: parent.verticalCenter
            iconText: app.glyphs.folderOpen
            tooltipText: app.tr("add.browse")
            foreground: app.fg
            fontFamily: app.ff
            onClicked: app.browseFolder(page.s.dir, function(path) { page.put({ dir: path }) })
          }
        }
      }

      Toggle {
        width: parent.width
        label: app.tr("settings.sortFolders")
        description: app.tr("settings.sortFoldersHint")
        checked: !!page.s.sortFolders
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ sortFolders: !page.s.sortFolders })
      }

      Flow {
        width: parent.width
        spacing: Style.space(14)

        NumberField {
          label: app.tr("settings.maxActive")
          from: 1; to: 20
          value: page.s.maxActive || 3
          foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
          onModified: function(value) { page.put({ maxActive: value }) }
        }
        NumberField {
          label: app.tr("settings.connections")
          from: 1; to: 16
          value: page.s.connections || 16
          foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
          onModified: function(value) { page.put({ connections: value }) }
        }
        NumberField {
          label: app.tr("settings.minSplit")
          from: 1; to: 1024
          value: page.s.minSplitMB || 1
          foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
          onModified: function(value) { page.put({ minSplitMB: value }) }
        }
        NumberField {
          label: app.tr("settings.maxTries")
          from: 0; to: 100
          value: page.s.maxTries !== undefined ? page.s.maxTries : 5
          foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
          onModified: function(value) { page.put({ maxTries: value }) }
        }
      }

      Toggle {
        width: parent.width
        label: app.tr("settings.notify")
        description: app.tr("settings.notifyHint")
        checked: !!page.s.notify
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ notify: !page.s.notify })
      }

      // ---- Speed

      PanelSectionHeader { text: app.tr("settings.speed").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      Row {
        width: parent.width
        spacing: Style.space(10)

        Field {
          width: (parent.width - 2 * parent.spacing) / 3
          app: page.app
          label: app.tr("settings.speedLimit")
          TextField {
            id: downField
            width: parent.width
            text: page.s.speedLimit > 0 ? app.compactRate(page.s.speedLimit) : ""
            placeholderText: app.tr("limit.none")
            foreground: app.fg
            font.family: app.ff
            font.pixelSize: Style.font.bodySmall
            onEditingFinished: page.putRate("speedLimit", downField)
          }
        }
        Field {
          width: (parent.width - 2 * parent.spacing) / 3
          app: page.app
          label: app.tr("settings.uploadLimit")
          TextField {
            id: upField
            width: parent.width
            text: page.s.uploadLimit > 0 ? app.compactRate(page.s.uploadLimit) : ""
            placeholderText: app.tr("limit.none")
            foreground: app.fg
            font.family: app.ff
            font.pixelSize: Style.font.bodySmall
            onEditingFinished: page.putRate("uploadLimit", upField)
          }
        }
        Field {
          width: (parent.width - 2 * parent.spacing) / 3
          app: page.app
          label: app.tr("settings.seedRatio")
          TextField {
            width: parent.width
            text: page.s.seedRatio > 0 ? app.num(page.s.seedRatio, 1) : ""
            placeholderText: app.tr("settings.seedNone")
            foreground: app.fg
            font.family: app.ff
            font.pixelSize: Style.font.bodySmall
            onEditingFinished: {
              var v = text.trim() === "" ? 0 : Number(text.trim().replace(",", "."))
              if (isNaN(v) || v < 0) { page.error = app.tr("settings.badNumber"); return }
              if (v !== (page.s.seedRatio || 0)) page.put({ seedRatio: v })
            }
          }
        }
      }

      PlainText {
        width: parent.width
        wrapMode: Text.WordWrap
        dim: true
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.caption
        text: app.tr("settings.speedHint")
      }

      // ---- Schedule

      PanelSectionHeader { text: app.tr("settings.schedule").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      Toggle {
        width: parent.width
        label: app.tr("settings.scheduleOn")
        description: app.tr("settings.scheduleHint")
        checked: !!page.sched.enabled
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ schedule: { enabled: !page.sched.enabled } })
      }

      Column {
        visible: !!page.sched.enabled
        width: parent.width
        spacing: Style.space(10)

        Row {
          width: parent.width
          spacing: Style.space(10)

          Field {
            width: Style.space(120)
            app: page.app
            label: app.tr("settings.startAt")
            TextField {
              width: parent.width
              text: page.sched.start || ""
              placeholderText: "02:00"
              foreground: app.fg
              font.family: app.ff
              font.pixelSize: Style.font.bodySmall
              onEditingFinished: {
                var t = text.trim()
                if (!/^([01]?\d|2[0-3]):[0-5]\d$/.test(t)) { page.error = app.tr("settings.badTime"); return }
                if (t !== page.sched.start) page.put({ schedule: { start: t } })
              }
            }
          }
          Field {
            width: Style.space(120)
            app: page.app
            label: app.tr("settings.stopAt")
            TextField {
              width: parent.width
              text: page.sched.stop || ""
              placeholderText: app.tr("settings.never")
              foreground: app.fg
              font.family: app.ff
              font.pixelSize: Style.font.bodySmall
              onEditingFinished: {
                var t = text.trim()
                if (t !== "" && !/^([01]?\d|2[0-3]):[0-5]\d$/.test(t)) { page.error = app.tr("settings.badTime"); return }
                if (t !== (page.sched.stop || "")) page.put({ schedule: { stop: t } })
              }
            }
          }
        }

        Row {
          spacing: Style.space(4)
          Repeater {
            model: page.dayOrder
            Button {
              required property var modelData
              text: modelData.label
              selected: (page.sched.days || []).indexOf(modelData.day) >= 0
              bordered: true
              foreground: app.fg
              fontFamily: app.ff
              fontSize: Style.font.caption
              onClicked: page.toggleDay(modelData.day)
            }
          }
        }
      }

      Field {
        app: page.app
        label: app.tr("settings.afterDone")
        hint: app.tr("settings.afterDoneHint")
        ButtonGroup {
          value: page.s.afterDone || "none"
          foreground: app.fg
          fontFamily: app.ff
          fontSize: Style.font.bodySmall
          options: [
            { value: "none", label: app.tr("after.none") },
            { value: "suspend", label: app.tr("after.suspend"), icon: "\u{F04B2}" },
            { value: "poweroff", label: app.tr("after.poweroff"), icon: "\u{F0425}" }
          ]
          onChanged: function(value) { page.put({ afterDone: value }) }
        }
      }

      // ---- Browser

      PanelSectionHeader { text: app.tr("settings.browser").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      PlainText {
        width: parent.width
        wrapMode: Text.WordWrap
        foreground: page.e.browserSeen > 0 ? app.fg : Commons.Color.warning
        font.family: app.ff
        font.pixelSize: Style.font.caption
        text: page.e.browserSeen > 0 ? app.tr("browser.seen").arg(app.ago(page.e.browserSeen))
          : !page.e.bridge ? app.tr("browser.noBridge") : app.tr("browser.notSeen")
      }

      Column {
        visible: !(page.e.browserSeen > 0)
        width: parent.width
        spacing: Style.space(6)

        PlainText {
          width: parent.width
          wrapMode: Text.WordWrap
          dim: true
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.caption
          text: app.tr("browser.steps")
        }

        Row {
          width: parent.width
          spacing: Style.space(6)
          PlainText {
            width: parent.width - copyDir.width - parent.spacing
            anchors.verticalCenter: parent.verticalCenter
            foreground: app.fg
            font.family: app.ff
            font.pixelSize: Style.font.caption
            elide: Text.ElideMiddle
            text: page.e.extensionDir || ""
          }
          PanelActionButton {
            id: copyDir
            iconText: app.glyphs.copy
            tooltipText: app.tr("browser.copyFolder")
            foreground: app.fg
            fontFamily: app.ff
            onClicked: page.copy(page.e.extensionDir || "")
          }
        }

        Button {
          visible: !page.e.bridge
          text: app.tr("browser.install")
          tooltipText: app.tr("browser.installTip")
          bordered: true
          foreground: app.fg
          fontFamily: app.ff
          fontSize: Style.font.caption
          onClicked: Quickshell.execDetached([app.dlm, "install"])
        }
      }

      Toggle {
        width: parent.width
        label: app.tr("settings.browserCatch")
        description: app.tr("settings.browserCatchHint")
        checked: !!page.s.browserCatch
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ browserCatch: !page.s.browserCatch })
      }

      Column {
        visible: !!page.s.browserCatch
        width: parent.width
        spacing: Style.space(10)

        Toggle {
          width: parent.width
          label: app.tr("settings.browserAsk")
          description: app.tr("settings.browserAskHint")
          checked: !!page.s.browserAsk
          foreground: app.fg
          fontFamily: app.ff
          titleSize: Style.font.bodySmall
          onClicked: page.put({ browserAsk: !page.s.browserAsk })
        }

        Row {
          width: parent.width
          spacing: Style.space(10)

          Field {
            width: parent.width - minField.width - parent.spacing
            app: page.app
            label: app.tr("settings.catchTypes")
            TextField {
              width: parent.width
              text: page.s.catchTypes || ""
              foreground: app.fg
              font.family: app.ff
              font.pixelSize: Style.font.caption
              onEditingFinished: if (text.trim() !== page.s.catchTypes) page.put({ catchTypes: text.trim() })
            }
          }
          NumberField {
            id: minField
            label: app.tr("settings.browserMin")
            from: 0; to: 1048576
            value: page.s.browserMinKB || 0
            foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
            onModified: function(value) { page.put({ browserMinKB: value }) }
          }
        }
      }

      Toggle {
        width: parent.width
        label: app.tr("settings.videoButton")
        description: app.tr("settings.videoButtonHint")
        checked: !!page.s.videoButton
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ videoButton: !page.s.videoButton })
      }

      Toggle {
        width: parent.width
        label: app.tr("settings.clipboard")
        description: app.tr("settings.clipboardHint")
        checked: !!page.s.clipboard
        foreground: app.fg
        fontFamily: app.ff
        titleSize: Style.font.bodySmall
        onClicked: page.put({ clipboard: !page.s.clipboard })
      }

      // ---- Video

      PanelSectionHeader { text: app.tr("settings.video").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      PlainText {
        visible: !page.e.ytdlp
        width: parent.width
        wrapMode: Text.WordWrap
        foreground: Commons.Color.warning
        font.family: app.ff
        font.pixelSize: Style.font.caption
        text: app.tr("settings.noYtdlp")
      }

      Row {
        width: parent.width
        spacing: Style.space(10)

        Field {
          width: Style.space(160)
          app: page.app
          label: app.tr("video.quality")
          Dropdown {
            width: parent.width
            showLabel: false
            value: page.s.videoQuality || "best"
            foreground: app.fg
            fontFamily: app.ff
            options: ["best", "2160", "1440", "1080", "720", "480", "360", "audio"].map(function(q) {
              return { value: q, label: q === "best" ? app.tr("video.best") : q === "audio" ? app.tr("video.audio") : q + "p" }
            })
            onChanged: function(value) { page.put({ videoQuality: value }) }
          }
        }
        Field {
          width: Style.space(160)
          app: page.app
          label: app.tr("settings.videoCookies")
          Dropdown {
            width: parent.width
            showLabel: false
            value: page.s.videoCookies || ""
            foreground: app.fg
            fontFamily: app.ff
            options: ["", "chrome", "chromium", "brave", "firefox", "edge", "vivaldi", "opera"].map(function(b) {
              return { value: b, label: b === "" ? app.tr("settings.noCookies") : b.charAt(0).toUpperCase() + b.slice(1) }
            })
            onChanged: function(value) { page.put({ videoCookies: value }) }
          }
        }
        NumberField {
          label: app.tr("settings.videoActive")
          from: 1; to: 8
          value: page.s.videoActive || 2
          foreground: app.fg; fontFamily: app.ff; fontSize: Style.font.bodySmall
          onModified: function(value) { page.put({ videoActive: value }) }
        }
      }

      PlainText {
        width: parent.width
        wrapMode: Text.WordWrap
        dim: true
        foreground: app.fg
        font.family: app.ff
        font.pixelSize: Style.font.caption
        text: app.tr("settings.videoCookiesHint")
      }

      // ---- Network

      PanelSectionHeader { text: app.tr("settings.network").toUpperCase(); foreground: app.fg; fontFamily: app.ff }

      Field {
        app: page.app
        label: app.tr("settings.proxy")
        hint: app.tr("settings.proxyHint")
        TextField {
          width: parent.width
          text: page.s.proxy || ""
          placeholderText: "http://127.0.0.1:8080"
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.bodySmall
          onEditingFinished: {
            var t = text.trim()
            if (t !== "" && !/^https?:\/\/[^\s\/]+(:\d+)?\/?$/.test(t)) { page.error = app.tr("settings.badProxy"); return }
            if (t !== (page.s.proxy || "")) page.put({ proxy: t })
          }
        }
      }

      Field {
        app: page.app
        label: app.tr("settings.userAgent")
        hint: app.tr("settings.userAgentHint")
        TextField {
          width: parent.width
          text: page.s.userAgent || ""
          placeholderText: app.tr("settings.userAgentDefault")
          foreground: app.fg
          font.family: app.ff
          font.pixelSize: Style.font.caption
          onEditingFinished: if (text.trim() !== (page.s.userAgent || "")) page.put({ userAgent: text.trim() })
        }
      }

      Item { width: 1; height: Style.space(4) }
    }
  }
}
