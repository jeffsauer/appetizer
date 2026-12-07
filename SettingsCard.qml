import QtQuick
import qs.Commons
import qs.Ui

// Settings card: file-management settings (folder, containment and move
// policy) plus the update-check cadence. Pure view: the working-copy state,
// the --set-setting save chain and the store re-read stay in Panel.qml.
//
// The cadence number fields stay Loader-gated on the card's visibility: the
// inner SpinBox TextInput exists only while the card is open, and its field
// is hard-flipped to `editable: false` on load, so value changes go through
// the spin buttons only. The folder field needs no such gate: SafeTextField
// is permanently readOnly, which is the whole reason the type exists, so it
// is always safe to keep mounted.
BorderSurface {
  id: settingsCard

  // Rendered state (owned by Panel.qml). The card writes back through the
  // signals below; it never mutates the store.
  property bool settingsOpen: false
  property bool settingsBusy: false
  property bool editEnabled: true
  property int editInterval: 15
  property int editDelay: 0
  property string editFolder: ""
  property bool editManageOutside: true
  property bool editMoveOnIntegration: true
  property var strings
  property color foreground
  property color dim
  property string fontFamily
  property real controlHeight

  // The enable toggle flipped (the panel flips its working copy).
  signal enableToggled()
  // The move-into-folder toggle flipped.
  signal moveOnIntegrateToggled()
  // The manage-outside-folder toggle flipped.
  signal manageOutsideToggled()
  // The folder field was edited (the panel keeps the raw text).
  signal folderEdited(string value)
  // The cadence number fields were moved (the card never mutates the
  // panel's working copies itself — Panel owns them).
  signal intervalEdited(int value)
  signal delayEdited(int value)
  // Save pressed — or Enter held in the folder field (the field consumes
  // the key, so it cannot reach the panel's key catcher).
  signal saveRequested()
  // Cancel pressed: close without saving — nothing is written and no
  // status line fires. Disabled while the save chain is in flight.
  signal cancelRequested()

  // Whether any field inside the card holds focus (Panel's key-catcher guard
  // reads this). The folder field must count: its raw TextInput swallows
  // the shortcut letters the panel would otherwise fire on keystroke.
  readonly property bool anyFieldFocused:
    folderField.activeFocus
    || (settingsNumbersLoader.item
        ? settingsNumbersLoader.item.anyFieldFocused : false)

  width: parent.width
  visible: settingsOpen
  implicitHeight: visible ? settingsCol.implicitHeight + Style.spacing.xl * 2 : 0
  color: Util.alpha(Color.accent, 0.06)
  borderSpec: Border.flat(Util.alpha(Color.accent, 0.35), Math.max(1, Style.normalBorderWidth))
  radius: Style.cornerRadius

  Column {
    id: settingsCol
    width: parent.width - Style.spacing.xl * 2
    anchors.centerIn: parent
    spacing: Style.spacing.xs

    Text {
      text: settingsCard.strings.settingsTitle
      color: settingsCard.foreground
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.bodySmall
      font.bold: true
    }

    // ---- file management -------------------------------------------
    PanelSectionHeader {
      text: settingsCard.strings.settingsFiles
      foreground: settingsCard.foreground
      width: parent.width
    }

    Text {
      text: settingsCard.strings.defaultFolderLabel
      color: settingsCard.foreground
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.bodySmall
    }

    SafeTextField {
      id: folderField
      placeholderText: settingsCard.strings.defaultFolderLabel
      foreground: settingsCard.foreground
      accent: Color.accent
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.bodySmall
      implicitHeight: Math.max(Style.spacing.controlHeight, Style.font.body + Style.spacing.controlPaddingY * 2)
      width: parent.width
      enabled: !settingsCard.settingsBusy
      value: settingsCard.editFolder
      onEdited: function(v) { settingsCard.folderEdited(v) }
      onAccepted: settingsCard.saveRequested()
    }

    Text {
      text: settingsCard.strings.settingsFolderHint
      color: settingsCard.dim
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }

    Row {
      width: parent.width
      spacing: Style.spacing.sm

      Text {
        text: settingsCard.strings.moveOnIntegrateLabel
        color: settingsCard.foreground
        font.family: settingsCard.fontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
        width: parent.width - moveToggle.width - Style.spacing.sm
        anchors.verticalCenter: parent.verticalCenter
      }

      ToggleSwitch {
        id: moveToggle
        checked: settingsCard.editMoveOnIntegration
        foreground: settingsCard.foreground
        accent: Color.accent
        enabled: !settingsCard.settingsBusy
        anchors.verticalCenter: parent.verticalCenter
        onToggled: settingsCard.moveOnIntegrateToggled()
      }
    }

    Text {
      text: settingsCard.strings.settingsMoveHint
      color: settingsCard.dim
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }

    Row {
      width: parent.width
      spacing: Style.spacing.sm

      Text {
        text: settingsCard.strings.manageOutsideLabel
        color: settingsCard.foreground
        font.family: settingsCard.fontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
        width: parent.width - outsideToggle.width - Style.spacing.sm
        anchors.verticalCenter: parent.verticalCenter
      }

      ToggleSwitch {
        id: outsideToggle
        checked: settingsCard.editManageOutside
        foreground: settingsCard.foreground
        accent: Color.accent
        enabled: !settingsCard.settingsBusy
        anchors.verticalCenter: parent.verticalCenter
        onToggled: settingsCard.manageOutsideToggled()
      }
    }

    Text {
      text: settingsCard.strings.settingsOutsideHint
      color: settingsCard.dim
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }

    // ---- update-check cadence ---------------------------------------
    PanelSectionHeader {
      text: settingsCard.strings.settingsUpdateChecks
      foreground: settingsCard.foreground
      width: parent.width
    }

    Row {
      width: parent.width
      spacing: Style.spacing.sm

      Text {
        text: settingsCard.editEnabled ? settingsCard.strings.enabledLabel
          : settingsCard.strings.disabledLabel
        color: settingsCard.foreground
        font.family: settingsCard.fontFamily
        font.pixelSize: Style.font.bodySmall
        elide: Text.ElideRight
        width: parent.width - settingsToggle.width - Style.spacing.sm
        anchors.verticalCenter: parent.verticalCenter
      }

      // Caller-owned value: `checked` binds to the working copy and toggled()
      // flips it.
      ToggleSwitch {
        id: settingsToggle
        checked: settingsCard.editEnabled
        foreground: settingsCard.foreground
        accent: Color.accent
        enabled: !settingsCard.settingsBusy
        anchors.verticalCenter: parent.verticalCenter
        onToggled: settingsCard.enableToggled()
      }
    }

    Loader {
      id: settingsNumbersLoader
      active: settingsCard.settingsOpen
      width: parent.width
      sourceComponent: settingsNumbersComp
    }

    Text {
      text: settingsCard.strings.notificationsOnNewUpdates
      color: settingsCard.dim
      font.family: settingsCard.fontFamily
      font.pixelSize: Style.font.caption
      wrapMode: Text.WordWrap
      width: parent.width
    }

    Row {
      width: parent.width
      spacing: Style.spacing.sm

      Button {
        id: settingsSaveButton
        text: settingsCard.strings.settingsSave
        enabled: !settingsCard.settingsBusy
        foreground: settingsCard.foreground
        accent: Color.accent
        fontFamily: settingsCard.fontFamily
        fontSize: Style.font.caption
        implicitHeight: settingsCard.controlHeight
        onClicked: settingsCard.saveRequested()
      }

      // Cancel: the card closes with nothing saved and no status line.
      // Disabled while the save chain runs (same gate as Save) — closing
      // mid-chain would abandon the save the chain is still writing.
      Button {
        id: settingsCancelButton
        text: settingsCard.strings.pickerCancel
        enabled: !settingsCard.settingsBusy
        foreground: settingsCard.foreground
        accent: Color.accent
        fontFamily: settingsCard.fontFamily
        fontSize: Style.font.caption
        implicitHeight: settingsCard.controlHeight
        onClicked: settingsCard.cancelRequested()
      }
    }
  }

  // The cadence fields: Loader-created so no text input exists while the card
  // is hidden. The SpinBox contentItem is a native TextInput that arms the Qt
  // 6.12 clipboard hook while editable; `editable: false` is the switch that
  // flips it readOnly.
  Component {
    id: settingsNumbersComp

    Row {
      width: parent ? parent.width : 0
      spacing: Style.spacing.sm

      readonly property bool anyFieldFocused:
        (intervalField.field.contentItem
         ? intervalField.field.contentItem.activeFocus : false)
        || (delayField.field.contentItem
            ? delayField.field.contentItem.activeFocus : false)

      NumberField {
        id: intervalField
        label: settingsCard.strings.checkIntervalMinutes
        value: settingsCard.editInterval
        from: 15
        to: 10080
        enabled: !settingsCard.settingsBusy
        foreground: settingsCard.foreground
        accent: Color.accent
        fontFamily: settingsCard.fontFamily
        Component.onCompleted: field.editable = false
        onModified: function(v) { settingsCard.intervalEdited(v) }
      }

      NumberField {
        id: delayField
        label: settingsCard.strings.firstCheckDelayMinutes
        value: settingsCard.editDelay
        from: 0
        to: 1440
        enabled: !settingsCard.settingsBusy
        foreground: settingsCard.foreground
        accent: Color.accent
        fontFamily: settingsCard.fontFamily
        Component.onCompleted: field.editable = false
        onModified: function(v) { settingsCard.delayEdited(v) }
      }
    }
  }
}
