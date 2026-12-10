import QtQuick
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// Header: title, counts, actions. Pure view: every flag it renders and every
// action it reports stay owned by Panel.qml.
//
// The shell Button has no image slot (its iconText is a Nerd Font glyph), so
// each action supplies the tabler icon in an inner Row while Button keeps
// owning every state visual. The width override mirrors Button's own
// label-based sizing math over that row. The caption lives in the tooltip.
Item {
  id: cardHeader

  // Rendered state (owned by Panel.qml).
  property bool pickerOpen: false
  property bool settingsOpen: false
  property bool cleanupOpen: false
  property bool busyList: false
  property bool busyUpdates: false
  property bool busyRemove: false
  // The apps a batch update would touch: the Update-all button is enabled
  // exactly while this is not empty.
  property var pendingIds: []
  property bool pinned: false
  property string subtitleText: ""
  property var strings
  property color foreground
  property color dim
  property string fontFamily
  property real controlHeight

  // Whether the status log panel is showing; the logs button toggles it.
  property bool statusPanelOpen: false

  // The [Integrate] button toggles the picker; refresh/check-updates run their
  // verbs; update-all opens the consent card; pin flips the overlay into a
  // floating window; cleanup toggles the cleanup card; settings toggles the
  // settings card; the logs button toggles the status log panel. All
  // handled by the panel.
  signal integrateClicked()
  signal refreshClicked()
  signal checkUpdatesClicked()
  signal updateAllClicked()
  signal cleanupClicked()
  signal pinToggled()
  signal settingsClicked()
  signal logsClicked()

  width: parent.width
  implicitHeight: headerRow.implicitHeight

  // The row's natural (content-driven) width: title, spacer and every
  // toolbar button. The panel sizes its card to this so the last toolbar
  // icon can never clip past the card's edge, whatever the theme font or
  // scale is.
  readonly property real naturalWidth: headerRow.implicitWidth

  Row {
    id: headerRow
    anchors.left: parent.left
    anchors.right: parent.right
    spacing: Style.spacing.controlGap

    Column {
      id: headerText
      spacing: Style.spacing.xxs
      anchors.verticalCenter: parent.verticalCenter

      // The panel title lives in the logo band above (AppetizerLogo), so
      // this column carries only the subtitle count line.
      Text {
        text: cardHeader.subtitleText
        color: cardHeader.dim
        font.family: cardHeader.fontFamily
        font.pixelSize: Style.font.caption
      }
    }

    Item { width: 1; height: 1; anchors.verticalCenter: parent.verticalCenter }

    Button {
      id: integrateButton
      text: ""
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.pickerOpen ? cardHeader.strings.pickerCancel : cardHeader.strings.integrate
      implicitWidth: integrateRow.implicitWidth
        + integrateButton.horizontalPadding * 2
        + integrateButton._reservedBorderLeft
        + integrateButton._reservedBorderRight

      Row {
        id: integrateRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "plus"
          size: Style.font.icon
          strokeWidth: 1.75
          color: integrateButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.integrateClicked()
    }

    Button {
      id: refreshButton
      text: ""
      enabled: !cardHeader.busyList
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.strings.refresh
      implicitWidth: refreshRow.implicitWidth
        + refreshButton.horizontalPadding * 2
        + refreshButton._reservedBorderLeft
        + refreshButton._reservedBorderRight

      Row {
        id: refreshRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "refresh"
          size: Style.font.icon
          strokeWidth: 1.75
          color: refreshButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.refreshClicked()
    }

    // Icon-only header button (tooltip carries the caption); same
    // Button+ThemeIcon row pattern as Integrate/Refresh above.
    Button {
      id: checkUpdatesButton
      text: ""
      enabled: !cardHeader.busyUpdates
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.strings.checkUpdates
      implicitWidth: checkUpdatesRow.implicitWidth
        + checkUpdatesButton.horizontalPadding * 2
        + checkUpdatesButton._reservedBorderLeft
        + checkUpdatesButton._reservedBorderRight

      Row {
        id: checkUpdatesRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "cloud-download"
          size: Style.font.icon
          strokeWidth: 1.75
          color: checkUpdatesButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.checkUpdatesClicked()
    }

    // "Update all": one action for every pending app, reusing the row's
    // arrow-up icon. The click only OPENS the consent card; nothing is spawned
    // until the user accepts it.
    Button {
      id: updateAllButton
      text: ""
      enabled: cardHeader.pendingIds.length > 0
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.strings.updateAllTooltip
      implicitWidth: updateAllRow.implicitWidth
        + updateAllButton.horizontalPadding * 2
        + updateAllButton._reservedBorderLeft
        + updateAllButton._reservedBorderRight

      Row {
        id: updateAllRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "arrow-up"
          size: Style.font.icon
          strokeWidth: 1.75
          color: updateAllButton.enabled
            ? updateAllButton.foreground
            : cardHeader.dim
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.updateAllClicked()
    }

    // Pin toggle: flips the overlay into a compact floating window
    // (session-only).
    Button {
      id: pinButton
      text: ""
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.pinned ? cardHeader.strings.pinTooltipUnpin : cardHeader.strings.pinTooltip
      implicitWidth: pinRow.implicitWidth
        + pinButton.horizontalPadding * 2
        + pinButton._reservedBorderLeft
        + pinButton._reservedBorderRight

      Row {
        id: pinRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "pin"
          size: Style.font.icon
          strokeWidth: 1.75
          color: pinButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.pinToggled()
    }

    // "Clean up": toggles the consent card asking whether to delete stale
    // or duplicate menu entries. When the card is showing, the tooltip
    // reads "Cancel" and the click dismisses it — same as the Integrate
    // button. Deletion never happens from a click alone; the card's own
    // Yes is what runs the cleanup.
    Button {
      id: cleanupButton
      text: ""
      enabled: !cardHeader.busyRemove
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.cleanupOpen ? cardHeader.strings.pickerCancel : cardHeader.strings.cleanupTooltip
      implicitWidth: cleanupRow.implicitWidth
        + cleanupButton.horizontalPadding * 2
        + cleanupButton._reservedBorderLeft
        + cleanupButton._reservedBorderRight

      Row {
        id: cleanupRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "broom"
          size: Style.font.icon
          strokeWidth: 1.75
          color: cleanupButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.cleanupClicked()
    }

    // Settings gear: toggles the settings card below.
    Button {
      id: settingsButton
      text: ""
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.settingsOpen ? cardHeader.strings.pickerCancel : cardHeader.strings.settingsTitle
      implicitWidth: settingsRow.implicitWidth
        + settingsButton.horizontalPadding * 2
        + settingsButton._reservedBorderLeft
        + settingsButton._reservedBorderRight

      Row {
        id: settingsRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "settings"
          size: Style.font.icon
          strokeWidth: 1.75
          color: settingsButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.settingsClicked()
    }

    // Status log: toggles the multi-line status panel below the list. The
    // icon tints accent while the panel is showing, so the state reads at
    // a glance; the tooltip flips with it.
    Button {
      id: logsButton
      text: ""
      anchors.verticalCenter: parent.verticalCenter
      foreground: cardHeader.foreground
      accent: Commons.Color.accent
      fontFamily: cardHeader.fontFamily
      fontSize: Style.font.bodySmall
      implicitHeight: cardHeader.controlHeight
      tooltipText: cardHeader.statusPanelOpen
        ? cardHeader.strings.statusLogHide : cardHeader.strings.statusLogShow
      implicitWidth: logsRow.implicitWidth
        + logsButton.horizontalPadding * 2
        + logsButton._reservedBorderLeft
        + logsButton._reservedBorderRight

      Row {
        id: logsRow
        anchors.centerIn: parent
        spacing: Style.spacing.xs

        ThemeIcon {
          name: "logs"
          size: Style.font.icon
          strokeWidth: 1.75
          color: cardHeader.statusPanelOpen ? Commons.Color.accent : logsButton.foreground
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      onClicked: cardHeader.logsClicked()
    }
  }
}
