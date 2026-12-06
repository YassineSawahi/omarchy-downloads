import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Back arrow, title and an optional line under it, for the inner pages.
Item {
  id: header

  required property var app
  property string title: ""
  property string subtitle: ""
  default property alias trailing: trailingRow.children

  width: parent ? parent.width : implicitWidth
  implicitHeight: Math.max(back.height, titles.implicitHeight, trailingRow.implicitHeight)

  PanelActionButton {
    id: back
    anchors.left: parent.left
    anchors.verticalCenter: parent.verticalCenter
    iconText: Commons.I18n.rightToLeft ? "\u{F0142}" : app.glyphs.back
    tooltipText: app.tr("action.back")
    foreground: app.fg
    fontFamily: app.ff
    onClicked: app.page = "list"
  }

  Column {
    id: titles
    anchors.left: back.right
    anchors.leftMargin: Style.space(8)
    anchors.right: trailingRow.left
    anchors.rightMargin: Style.space(8)
    anchors.verticalCenter: parent.verticalCenter
    spacing: Style.space(2)

    PlainText {
      width: parent.width
      text: header.title
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.title
      font.bold: true
      elide: Text.ElideMiddle
    }
    PlainText {
      visible: text !== ""
      width: parent.width
      text: header.subtitle
      dim: true
      foreground: app.fg
      font.family: app.ff
      font.pixelSize: Style.font.caption
    }
  }

  Row {
    id: trailingRow
    anchors.right: parent.right
    anchors.verticalCenter: parent.verticalCenter
    spacing: Style.space(4)
  }
}
