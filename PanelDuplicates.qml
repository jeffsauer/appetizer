import QtQuick
import qs.Commons
import qs.Ui
import "lib/Model.js" as Model

// Duplicates card: the additive duplicate menu-entry scan verdict from the
// last mutation (integrate/remove/update/first-run) or the async job that
// landed a release. One section per group; an entry's Remove is a two-click
// arm-confirm that trashes exactly that entry through --remove-duplicate.
// The card never deletes on a single click, never touches the AppImage
// itself, and never touches the group's other entries — the user picks
// which entry to drop. A clean or absent verdict renders nothing.
BorderSurface {
  id: duplicatesCard

  // Rendered state (owned by Panel.qml): the clean scan doc, or null.
  property var duplicates: null
  property string confirmEntryPath: ""
  property bool busyRemove: false
  property var strings
  property color foreground
  property color dim
  property color urgent
  property string fontFamily
  property real controlHeight

  signal removeRequested(string path)

  function reasonLabel(reason) {
    if (reason === "same-name") return "same display name"
    if (reason === "same-target") return "same AppImage"
    if (reason === "same-name+same-target") return "same name and same AppImage"
    return "mixed match"
  }

  function entryLabel(path) {
    var parts = String(path || "").split("/")
    return parts.length > 0 ? parts[parts.length - 1] : ""
  }

  function skippedCount() {
    if (duplicatesCard.duplicates === null || !duplicatesCard.duplicates.skipped) return 0
    return duplicatesCard.duplicates.skipped.length
  }

  function skippedText() {
    var n = skippedCount()
    if (n === 1) return duplicatesCard.strings.duplicatesSkippedOne
    return Model.formatCount(n, duplicatesCard.strings.duplicatesSkippedMany)
  }

  property bool hasGroups: duplicates !== null && duplicates.duplicates
    && duplicates.duplicates.length > 0
  property bool hasSkipped: skippedCount() > 0

  width: parent.width
  visible: hasGroups
  implicitHeight: visible
    ? dupCol.implicitHeight + Style.spacing.sm * 2
    : 0
  color: Util.alpha(Color.accent, 0.09)
  borderSpec: Border.flat(Util.alpha(Color.accent, 0.45), Math.max(1, Style.normalBorderWidth))
  radius: Style.cornerRadius

  Column {
    id: dupCol
    width: parent.width - Style.spacing.sm * 2
    anchors.centerIn: parent
    spacing: Style.spacing.sm

    Text {
      text: duplicatesCard.strings.duplicatesTitle
      color: duplicatesCard.foreground
      font.family: duplicatesCard.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
    }

    Repeater {
      model: duplicatesCard.hasGroups ? duplicatesCard.duplicates.duplicates : []
      delegate: Column {
        spacing: Style.spacing.xxs
        width: dupCol.width

        Text {
          text: (modelData.name !== "" ? modelData.name
              : duplicatesCard.entryLabel(modelData.entries[0].path))
            + "  ·  " + duplicatesCard.reasonLabel(modelData.reason)
            + "  ·  " + Model.formatCount(modelData.entries.length,
                                           duplicatesCard.strings.duplicatesCount)
          color: duplicatesCard.dim
          font.family: duplicatesCard.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.WordWrap
          width: parent.width
        }

        Repeater {
          model: modelData.entries
          delegate: Row {
            spacing: Style.spacing.sm
            width: dupCol.width

            Text {
              text: modelData.path
              color: duplicatesCard.foreground
              font.family: duplicatesCard.fontFamily
              font.pixelSize: Style.font.caption
              elide: Text.ElideMiddle
              width: dupCol.width
                - (duplicatesCard.confirmEntryPath === modelData.path
                   ? confirmBtn.width : removeBtn.width)
                - Style.spacing.sm
                - kindLabel.width
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              id: kindLabel
              text: modelData.kind === "plugin" ? "(plugin)" : "(user)"
              color: duplicatesCard.dim
              font.family: duplicatesCard.fontFamily
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }

            Button {
              id: confirmBtn
              visible: duplicatesCard.confirmEntryPath === modelData.path
              text: duplicatesCard.strings.removeConfirm
              anchors.verticalCenter: parent.verticalCenter
              foreground: duplicatesCard.urgent
              accent: duplicatesCard.urgent
              fontFamily: duplicatesCard.fontFamily
              fontSize: Style.font.caption
              implicitHeight: duplicatesCard.controlHeight
              enabled: !duplicatesCard.busyRemove
              onClicked: duplicatesCard.removeRequested(modelData.path)
            }

            Button {
              id: removeBtn
              visible: duplicatesCard.confirmEntryPath !== modelData.path
              text: duplicatesCard.strings.removeTooltip
              anchors.verticalCenter: parent.verticalCenter
              foreground: duplicatesCard.foreground
              accent: duplicatesCard.urgent
              fontFamily: duplicatesCard.fontFamily
              fontSize: Style.font.caption
              implicitHeight: duplicatesCard.controlHeight
              enabled: !duplicatesCard.busyRemove
              onClicked: duplicatesCard.removeRequested(modelData.path)
            }
          }
        }
      }
    }

    Text {
      visible: duplicatesCard.hasSkipped
      text: duplicatesCard.skippedText()
      color: duplicatesCard.dim
      font.family: duplicatesCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }
  }
}
