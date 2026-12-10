import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// "Clean up" consent card. Pure view: the panel owns the open state, the
// backend call and the result handling. The card only asks — nothing is
// deleted until the user accepts, and Enter confirms, Esc cancels.
BorderSurface {
  id: cleanupCard

  // Rendered state (owned by Panel.qml).
  property bool cleanupOpen: false
  property var strings
  property color foreground
  property color dim
  property color urgent
  property string fontFamily
  property real controlHeight

  signal confirmed()
  signal dismissed()

  width: parent.width
  visible: cleanupOpen
  implicitHeight: visible ? cleanupCol.implicitHeight + Style.spacing.sm * 2 : 0
  color: Util.alpha(urgent, 0.09)
  borderSpec: Border.flat(Util.alpha(urgent, 0.45), Math.max(1, Style.normalBorderWidth))
  radius: Style.cornerRadius

  Column {
    id: cleanupCol
    width: parent.width - Style.spacing.sm * 2
    anchors.centerIn: parent
    spacing: Style.spacing.xs

    Text {
      text: cleanupCard.strings.cleanupTitle
      color: cleanupCard.foreground
      font.family: cleanupCard.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
      wrapMode: Text.WordWrap
      width: parent.width
    }

    Text {
      text: cleanupCard.strings.cleanupHint
      color: cleanupCard.dim
      font.family: cleanupCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }

    Row {
      spacing: Style.spacing.xs

      Button {
        text: cleanupCard.strings.cleanupConfirm
        foreground: cleanupCard.foreground
        accent: cleanupCard.urgent
        fontFamily: cleanupCard.fontFamily
        fontSize: Style.font.bodySmall
        implicitHeight: cleanupCard.controlHeight
        onClicked: cleanupCard.confirmed()
      }

      Button {
        text: cleanupCard.strings.pickerCancel
        foreground: cleanupCard.foreground
        accent: Commons.Color.accent
        fontFamily: cleanupCard.fontFamily
        fontSize: Style.font.bodySmall
        implicitHeight: cleanupCard.controlHeight
        onClicked: cleanupCard.dismissed()
      }
    }

    Text {
      text: cleanupCard.strings.cleanupKeysHint
      color: cleanupCard.dim
      font.family: cleanupCard.fontFamily
      font.pixelSize: Style.font.caption
    }
  }
}
