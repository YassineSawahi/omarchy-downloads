import QtQuick
import qs.Commons

// A caption over whatever control it holds.
Column {
  id: field

  required property var app
  property string label: ""
  property string hint: ""
  default property alias content: holder.data

  width: parent ? parent.width : implicitWidth
  spacing: Style.space(4)

  PlainText {
    visible: field.label !== ""
    width: parent.width
    text: field.label
    dim: true
    foreground: app.fg
    font.family: app.ff
    font.pixelSize: Style.font.caption
  }

  Item {
    id: holder
    width: parent.width
    implicitHeight: childrenRect.height
    height: implicitHeight
  }

  PlainText {
    visible: field.hint !== ""
    width: parent.width
    text: field.hint
    dim: true
    wrapMode: Text.WordWrap
    foreground: app.fg
    font.family: app.ff
    font.pixelSize: Style.font.caption
  }
}
