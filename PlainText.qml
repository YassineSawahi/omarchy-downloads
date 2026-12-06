import QtQuick
import qs.Commons

// Every label in the panel shows text as typed: names and errors come from
// web servers and the browser, and must never be read as markup.
Text {
  property bool dim: false
  property color foreground: Commons.Color.popups.text

  textFormat: Text.PlainText
  color: dim ? Util.alpha(foreground, 0.62) : foreground
  font.family: Style.font.family
  font.pixelSize: Style.font.body
  elide: Text.ElideRight
}
