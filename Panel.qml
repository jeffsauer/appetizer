import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "lib/Model.js" as Model
import "lib/Backend.js" as Backend
import "lib/JobDocs.js" as JobDocs

// Main AppImage manager surface. The plugin declares both "bar-widget" and
// "panel" kinds: this panel is mounted by the shell's panel loader as a
// standalone layer-shell surface; BarWidget.qml is just the bar launcher.
// The qs.Ui.Panel base supplies opened/open()/close()/toggle(); open(payloadJson)
// below extends open() for the summon payload. Every action runs
// backend/main.py through dedicated Process/Timer pairs: a shared short-call
// pair for refresh-style calls, a dedicated pair for the --update --async
// spawn (refresh traffic can never synthetically fail it) and the python
// probe pair. Update runs per row as a detached background job whose
// on-disk job document is the only row state; the background service lives
// in Service.qml — this panel only edits what it runs on.
Panel {
  id: root
  moduleName: "io.github.jeffsauer.appetizer"
  ipcTarget: "io.github.jeffsauer.appetizer"
  // Own IPC handler: extra verbs (refresh, list) ride alongside the
  // standard lifecycle set; the base would install a second handler on the
  // same target if left enabled.
  manageIpc: false

  property var shell: null
  property var manifest: null
  // The plugin's background service (shell-injected, the same mechanism that
  // wires shell/manifest into a panel): the refresh button drives the same
  // startup sync the service runs on every start, so a refresh is the
  // plugin's launch sequence on demand.
  property var service: null
  property string omarchyPath: Quickshell.env("OMARCHY_PATH")
  readonly property string homeDir: Quickshell.env("HOME") || ""
  // Cache policy: show the cached list immediately and rescan only when the
  // cache is older than this. Refresh always forces one.
  readonly property int staleAfterMs: 60000
  // Integrating means squashfs extraction + a file copy; give it room.
  readonly property int integrateTimeoutMs: 120000
  // A URL integrate downloads the whole AppImage inside this panel's
  // process — the watchdog must outlast the transfer.
  readonly property int integrateUrlTimeoutMs: 600000
  // Update sweeps walk every configured release source over the network.
  readonly property int checkTimeoutMs: 120000
  // --pick-file: the backend bounds probe + portal dialog + zenity under one
  // 600 s deadline; the watchdog matches it instead of undercutting it, so a
  // slow portal is never reaped while the backend still considers the dialog
  // alive.
  readonly property int pickTimeoutMs: 600000
  // How long the two-click remove confirmation stays armed.
  readonly property int confirmResetMs: 4000
  // Grace before the post-launch refresh so `ps` can see the new process.
  readonly property int launchSettleMs: 1500
  // Launch failure: execDetached cannot report the AppImage runtime's own
  // death, so the verdict comes from the first listing that STARTED after
  // the click (one already in flight has a pre-spawn ps snapshot). The
  // fuse2 hint rides the banner only when that same listing says "missing".

  // ---- background update jobs ----------------------------------------------
  // Row update state is derived from the backend's on-disk job documents:
  // every open and every poll tick re-reads them, so a reload mid-download
  // re-derives everything from disk and no spinner can outlive its doc.
  readonly property int jobPollMs: 3000
  // jobs.py's path rule; XDG_STATE_HOME defaults to ~/.local/state.
  readonly property string jobsDir: (Quickshell.env("XDG_STATE_HOME")
    || (homeDir + "/.local/state")) + "/io.github.jeffsauer.appetizer/jobs"
  // The panel's OWN Model namespace, handed to the controllers
  // (PanelJobs/PanelUpdates/PanelIntegrate/PanelSourceEditor/PanelPython).
  // A QML *type* instantiated by name gets its own copy of an `.pragma
  // library` script, so a controller writing through its own import lands in
  // a store this panel never reads. Every controller therefore reaches the
  // store THROUGH this reference.
  readonly property var modelApi: Model
  // desktop_id → adopted decision (JobDocs shape); row bindings read
  // jobStates[id]; jobsBusy gates the job polls.
  property var jobStates: ({})
  property bool jobsBusy: false
  // At most one job document is read at a time: a FileView repointed
  // mid-read aborts the old load, so the queue never races on one instance.
  property var jobReadQueue: []
  property string jobReadingId: ""
  // Click grace (per id): a "no document" read within jobStartGraceMs of a
  // job-started reply races the grandchild's FIRST write and must not
  // overwrite the provisional active decision. Past the grace an absent
  // document means the job died before writing anything.
  readonly property int jobStartGraceMs: 10000
  property var jobStartGraces: ({})

  // Force-quit confirm card: Update on a running row opens this card first.
  // The id, name and count are pinned at click time because the refresh that
  // follows may replace the row's model data; nothing is spawned until
  // confirmForceQuit. running_pids 0 means "not known" and the card falls
  // back to its count-free sentence.
  property string forceQuitId: ""
  property string forceQuitName: ""
  property int forceQuitPids: 0

  // "Update all" consent card: the click only OPENS it — the batch spawns
  // after the user accepts, and dismissing starts nothing. The apps are
  // pinned at open time, so a refresh cannot rewrite what is consented to.
  property bool updateAllOpen: false
  property var updateAllApps: []

  // "Clean up" consent card: the broom click only OPENS it — nothing is
  // deleted until the user accepts, and dismissing starts nothing.
  property bool cleanupOpen: false
  readonly property var updateAllSummary: Model.updateAllSummary(root.updateAllApps)
  // The ids whose background job still has to be spawned.
  property var updateAllQueue: []
  // The pinned "Update all" batch: every app the current batch spawned or
  // will spawn, until each has reached a terminal state. Owns the banner
  // for the batch's whole life — the panel clears the banner when the last
  // app settles. Session-only: closing the panel without the batch finishing
  // kills the session with it (the jobs themselves keep running).
  property var updateAllBatch: []

  // Current Backend.run context (null while idle); the Process and Timer
  // signal handlers feed it back into lib/Backend.js.
  property var runCtx: null

  // Context for the --update --async spawn (null while idle). It needs its
  // own Process/Timer pair: through the shared short-call pair, any in-flight
  // re-list or update check would synthetically fail the click via
  // callBackend's single flight.
  property var updateSpawnCtx: null

  // ---- python3 dependency (authorized install) ------------------------------
  // The probe settles python presence once per open (and every second while
  // an authorized install runs). A confirmed-missing python3 swaps the body
  // for the install card, whose button opens a visible floating terminal
  // running `/usr/bin/omarchy pkg add python` — the terminal (and its sudo
  // prompt) is the authorization; the marker files under XDG_RUNTIME_DIR are
  // its report channel. The presented command is a CONSTANT shell source:
  // the runtime dir the panel holds is validated and travels only as argv
  // data, never inside a shell string.
  property bool pythonStateKnown: false
  property bool pythonMissing: false
  property bool installingPython: false
  // Install-button verify gate: set when the user presses Install and
  // consumed by the next probe result, which alone decides whether the prep
  // step + terminal may start. The verify probe runs with
  // installingPython=false, so stale marker files cannot trigger a terminal.
  property bool installVerifyPending: false
  // Backend.run context for the in-flight probe (null while idle).
  property var probeCtx: null
  readonly property string runtimeDir: Quickshell.env("XDG_RUNTIME_DIR") || ""
  readonly property string pythonFailureMarker: Model.pythonMarkerPaths(runtimeDir).failure
  readonly property string pythonCompleteMarker: Model.pythonMarkerPaths(runtimeDir).complete

  // Mirrored from the shared Model store: a JS library has no property
  // notifications, so a subscription copies state into reactive properties.
  property var items: []
  property bool busyList: false
  property bool busyIntegrate: false
  property bool busyPick: false
  property bool busyRemove: false
  property bool busyUpdates: false
  property bool busySync: false
  property string lastError: ""
  // The status log: up to 500 lines of the latest status messages (the
  // store's session scrollback), mirrored into a reactive property so the
  // panel re-renders when the store changes. Session-only, never persisted.
  property var statusLog: []
  // Whether the multi-line status panel is showing. Session-only and
  // controlled solely by the toolbar's logs button.
  property bool statusPanelOpen: false
  property var unsubscribe: null
  property var pendingIds: []

  // Integrate picker: Quickshell ships no FileDialog, so the picker is a
  // path field, a Browse button backed by the backend's crash-isolated
  // --pick-file dialog (portal first, zenity fallback), and AppImages
  // found in ~/Downloads and ~/downloads.
  property bool pickerOpen: false
  property string pickerPath: ""

  // Confirm-before-integrate preview: the integrate action first runs the
  // offline --preview-integrate and renders the preview card; Confirm then
  // installs. previewInput pins the exact input the shown document was
  // computed from, so editing the path dismisses the card and Confirm can
  // only install what the user actually saw.
  readonly property int previewTimeoutMs: 10000
  property bool previewOpen: false
  property bool busyPreview: false
  property string previewInput: ""
  property var previewDoc: null

  // Single source of the picker-owning busy state.
  readonly property bool pickerBusy: busyPick || busyIntegrate || busyPreview

  // Drop-to-integrate: the bar widget converts its dropped URIs and hands
  // the usable path over in the summon payload; open() parks it here and
  // tryConsumePendingDrop runs it once the store is idle. This pending pair
  // is transport for a gesture that happened before the panel existed;
  // closing cancels it (onOpenedChanged).
  property string pendingDropPath: ""
  property int pendingDropIgnored: 0

  // desktop_id whose Remove button is armed for the second click.
  property string confirmRemoveId: ""

  // Settings card: opened by the header gear, mutually exclusive with the
  // integrate picker. The edit* fields are working copies the card mutates;
  // Save pushes them key by key through --set-setting and the store is re-read.
  property bool settingsOpen: false
  // Session-only window mode: pinned turns the full-screen overlay into a
  // compact floating window sized to the card (never persisted).
  property bool pinned: false
  // Session-only drag position of that floating window, in screen
  // coordinates (top-left of the window surface). -1 = never dragged, so
  // the window centers itself on the screen until the user grabs it by
  // the logo band. Like the pin state itself, never persisted.
  property real pinLeft: -1
  property real pinTop: -1
  // True while the logo band is being dragged; drives the grab cursor.
  property bool dragging: false
  property bool settingsBusy: false
  property bool editEnabled: false
  property int editInterval: 1500
  property int editDelay: 5
  property string editFolder: ""
  property bool editIncludeVersion: false
  property var pendingSettingKeys: []
  // Set when the pending queue changes which files the listing can see
  // (the folder is the only rule) — the chain re-lists after it finishes
  // instead of only re-reading --settings.
  property bool pendingSettingRelist: false

  // Effective pinned-window position, in screen coordinates, clamped so
  // the window always stays fully on screen. Until the user drags (or
  // after a screen resize that shrinks the room), the window centers itself.
  readonly property real windowScreenW: window.screen ? window.screen.width : 1920
  readonly property real windowScreenH: window.screen ? window.screen.height : 1080
  readonly property real windowW: window.implicitWidth
  readonly property real windowH: window.implicitHeight
  readonly property real centerPinLeft: Math.max(Style.gapsOut, Math.round((windowScreenW - windowW) / 2))
  readonly property real centerPinTop: Math.max(Style.gapsOut, Math.round((windowScreenH - windowH) / 2))
  readonly property real maxPinLeft: Math.max(0, windowScreenW - windowW)
  readonly property real maxPinTop: Math.max(0, windowScreenH - windowH)
  readonly property real currentPinLeft: Math.max(0, Math.min(root.pinLeft >= 0 ? root.pinLeft : centerPinLeft, maxPinLeft))
  readonly property real currentPinTop: Math.max(0, Math.min(root.pinTop >= 0 ? root.pinTop : centerPinTop, maxPinTop))

  function setPinPosition(x, y) {
    root.pinLeft = Math.max(0, Math.min(x, root.maxPinLeft))
    root.pinTop = Math.max(0, Math.min(y, root.maxPinTop))
  }
  // Set when the pending queue changes the installed entries' Name (the
  // version-suffix rule) — the chain re-writes every entry via
  // --refresh-menu-names after it finishes.
  property bool pendingSettingRefreshNames: false

  // Per-app source editor: one editor at a time, keyed by desktop_id. Field
  // values live as strings ("true"/"false" for bools) so the Save argv can
  // pass them straight through as key=value tokens.
  property string sourceEditId: ""
  property string sourceEditName: ""
  property string sourceEditManager: ""
  property var sourceEditValues: ({})
  property bool sourceBusy: false
  // Focus count over EVERY editable text field. PanelKeyCatcher must hand
  // raw keys to whichever field is typing and be blocked while one holds
  // focus: its Keys handler CONSUMES every key it is handed, so an unblocked
  // catcher silently eats typed characters.
  property int textFieldFocusCount: 0
  // Mirrors the manager Dropdown's popupOpen so formEditing keeps blocking
  // the key catcher while the popup (outside this item tree) owns keys.
  property bool sourceDropdownOpen: false

  // Manager choices resolved through the strings table so display names
  // stay central for i18n.
  readonly property var managerOptions: {
    var opts = []
    for (var i = 0; i < Model.MANAGERS.length; i++) {
      var mgr = Model.MANAGERS[i]
      opts.push({ value: mgr.name, label: Model.strings[mgr.labelKey] || mgr.name })
    }
    return opts
  }

  // Emitted by the [Integrate] button and the "i" shortcut.
  signal integrateRequested()
  // Aliases for visual-tree ids the controllers reach (QML ids are
  // lexically scoped to this file, not properties of the object).
  property alias keyCatcherRef: keyCatcher
  property alias pickerCardRef: pickerCard
  property alias listFlickRef: listFlick

  // Domain controllers (one per feature cluster; state stays on root).
  PanelJobs {
    id: jobs
    panel: root
  }
  PanelIntegrate {
    id: integrateCtl
    panel: root
  }
  PanelUpdates {
    id: updatesCtl
    panel: root
  }
  PanelSourceEditor {
    id: sourceEditorCtl
    panel: root
  }
  PanelPython {
    id: pythonCtl
    panel: root
  }


  readonly property var strings: Model.strings
  readonly property color foreground: Commons.Color.popups.text
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color urgent: Commons.Color.urgent
  readonly property string fontFamily: Style.font.family
  readonly property real controlHeight: Style.font.icon
    + Style.spacing.controlPaddingY * 2 + Style.normalBorderWidth * 2

  // argv for the backend CLI. Priority: an explicit setting handed to
  // Model.configureBackend(), then python3 + <pluginDir>/backend/main.py
  // from the manifest's source dir, then the canonical install location.
  // The shell strips __sourceDir from third-party manifests, so the manifest
  // hint is usually absent and the PluginRegistry path is the real source.
  readonly property var backendCommand: {
    var configured = Model.state.backendCommand
    if (configured && configured.length > 0) return configured
    var sourceDir = manifest && manifest.__sourceDir ? String(manifest.__sourceDir) : ""
    if (sourceDir === "") sourceDir = homeDir + "/.config/omarchy/plugins/" + moduleName
    if (sourceDir !== "") return ["python3", sourceDir + "/backend/main.py"]
    return []
  }

  readonly property string subtitleText: {
    var parts = []
    var count = items.length
    parts.push(count === 1
      ? strings.itemsOne
      : Model.formatCount(count, strings.itemsMany))
    var running = Model.runningCount()
    if (running > 0) parts.push(Model.formatCount(running, strings.runningCount))
    return parts.join(" · ")
  }

  function shellHost() {
    return shell || null
  }


  function syncFromModel() {
    // Keep the items identity stable across syncs: a fresh array identity
    // makes the Repeater destroy and re-create every row, which would drop
    // row-local state (re-extract latch, in-flight callback liveness) and
    // reset the visible icon on every status update. Only reassign when the
    // content actually changed.
    var nextItems = Model.state.items.slice()
    if (JSON.stringify(nextItems) !== JSON.stringify(items)) {
      items = nextItems
    }
    // One snapshot of the operation state: the panel and the service read
    // the same shape, so a second surface can never disagree about who
    // owns a run.
    var ops = Model.snapshot()
    busyList = ops.busy.list
    busyIntegrate = ops.busy.integrate
    busyPick = ops.busy.pick
    busyRemove = ops.busy.remove
    busyUpdates = ops.busy.updates
    busySync = ops.busy.sync === true
    var mirrors = {}
    for (var id in Model.state.jobStates) {
      mirrors[id] = Model.state.jobStates[id].decision
    }
    jobStates = mirrors
    jobsBusy = Model.anyJobActive()
    lastError = Model.state.lastError
    statusLog = Model.state.statusLog.slice()
    pendingIds = Model.pendingUpdateIds()
    // A bar-widget drop waits here for an idle store (see
    // tryConsumePendingDrop): the sync after the last in-flight call
    // lands is the moment the pending preview can start.
    tryConsumePendingDrop()
  }

  // True while any editor inside the panel should own raw keys instead of
  // the key catcher's shortcuts (see the keyCatcher binding below). The
  // picker and settings fields are Loader-created (see the field templates
  // at the bottom of this file), so guard on the loaded items.
  readonly property bool formEditing: pickerCard.fieldFocused
    || textFieldFocusCount > 0
    || root.sourceDropdownOpen
    || settingsCard.anyFieldFocused

  // ---- lifecycle -----------------------------------------------------------

  function open(payloadJson) {
    Model.setMockMode(false)
    if (backendCommand.length > 0) Model.configureBackend(backendCommand)
    // Bar-widget drop handoff: the payload carries the file the user
    // dropped on the bar icon (already converted and validated there).
    // Parked, not run: the cache-first refresh below may occupy the shared
    // backend process, and tryConsumePendingDrop waits that out.
    readDropPayload(payloadJson)
    // Mirror the store. Run flags left by a DESTROYED instance were already
    // released in Component.onCompleted — never here, because the shell
    // re-delivers open() to a live panel.
    syncFromModel()
    // Settle the python3 state first: with it missing, refresh() below is
    // a no-op and the install card takes over the body instead.
    probePython()
    // Cache-first: whatever the store holds renders now; a backend rescan
    // only fires when the cache is empty or stale (never blocks the UI —
    // the Process is asynchronous and the watchdog bounds it).
    if (Model.state.items.length === 0
        || Date.now() - Model.state.lastSyncMs > staleAfterMs) {
      refresh()
    }
    // Adopt whatever the on-disk job documents say right now: state
    // comes from disk on EVERY open, so a reload mid-download re-renders
    // the running job (or its interruption) instead of resurrecting an
    // in-memory flag.
    refreshJobStates()
    controller.show()
    Qt.callLater(function() {
      if (root.opened && keyCatcher) keyCatcher.forceActiveFocus()
    })
    // Idle-store backstop: if nothing was in flight and nothing starts,
    // no syncFromModel fires after the one above — consume the pending
    // drop once more from the event loop (a no-op when already taken).
    Qt.callLater(root.tryConsumePendingDrop)
  }

  // User-initiated close (Escape, outside click): tell the shell so its
  // openPanelIds map stays consistent and the next toggle summons again.
  // Host-initiated close goes straight to root.close(), which only flips
  // the controller.
  function requestClose() {
    var host = shellHost()
    if (host && typeof host.hide === "function") host.hide(moduleName)
    else close()
  }

  // ---- backend bridge ------------------------------------------------------

  function callBackend(args, options, onDone) {
    // Single flight on the shared Process: a second call started while one
    // is in flight would overwrite runCtx and misroute the first call's
    // output. Fail the newcomer synthetically (same result shape as
    // Backend.handleExit's timeout report) so the caller's normal failure
    // path runs.
    if (runCtx && runCtx.active === true) {
      // A second call is a WAIT, never a failure: the caller's normal
      // failure path would otherwise invent "Backend call failed (list)"
      // and wipe the status line of the run that is still healthy.
      onDone({ ok: false, exitCode: -1, stdout: "", stderr: "", json: null,
               timedOut: false, spawnFailed: false, error: "busy",
               wait: true })
      return
    }
    // Wrap the caller's onDone so a queued re-extract is retried the moment
    // any backend call completes — the row must not settle on the glyph just
    // because another operation owns the shared Process for a few hundred ms.
    var wrappedOnDone = function(result) {
      if (typeof onDone === "function") onDone(result)
      drainPendingReExtracts()
    }
    var ctx = Backend.run(backendProc, backendTimer, backendCommand, args, options || {}, wrappedOnDone)
    runCtx = ctx && ctx.active ? ctx : null
  }

  // Re-extract requests that could not start because the shared Process is
  // busy are queued here and drained after the current call finishes.
  property var pendingReExtractQueue: ([])

  function drainPendingReExtracts() {
    if (pendingReExtractQueue.length === 0) return
    var next = pendingReExtractQueue.shift()
    reExtractIcon(next.path, next.stem, next.onDone)
  }

  // The panel's image-error fallback: re-extract one AppImage's icon via
  // the backend (the same discovery + sanitisation the install path uses)
  // and let the row reload the file it writes. Quiet by design: the row
  // already has a glyph fallback, so a failure here must never surface as
  // a scary banner.
  function reExtractIcon(appimagePath, stem, onDone) {
    if (!appimagePath || !stem) {
      onDone(false, "", "no-appimage-path")
      return
    }
    callBackend(["--extract-icon", appimagePath, stem], { timeoutMs: 60000 },
      function(result) {
        if (!result) {
          onDone(false, "", "no-result")
          return
        }
        // A wait means another backend call owns the shared Process right
        // now (e.g. the open-time listing): queue this instead of settling
        // on the glyph, and retry when the in-flight call finishes.
        if (result.wait === true) {
          pendingReExtractQueue.push({ path: appimagePath, stem: stem, onDone: onDone })
          return
        }
        if (result.timedOut || result.spawnFailed) {
          onDone(false, "", "backend-unavailable")
          return
        }
        var doc = Backend.parseJson(result.stdout)
        if (doc && doc.result === "ok" && doc.icon_file) {
          onDone(true, String(doc.icon_file), "")
          return
        }
        var message = doc && doc.error ? String(doc.error) : "extract-icon failed"
        onDone(false, "", message)
      })
  }

  // Map a finished Backend.run result onto the store's error/status state.
  // Covers: watchdog timeout, spawn failure (python3 missing), non-JSON
  // stdout, and the backend's own {"result":"error"} documents.
  //
  // `app` is the row this call concerned ({ id, name }) or null: an error
  // about one app must name it, and only that same app's next outcome may
  // replace it.
  function reportFailure(result, what, app) {
    var subject = app ? app.id : ""
    var detail = function(message) {
      return app ? Model.appErrorBanner(app.name, message) : message
    }
    // Another operation owns the shared Process: say so quietly and leave
    // whatever status the running operation set exactly as it is — this is
    // a wait, not an outcome.
    if (result.wait === true) {
      Model.setTransientStatus(strings.operationBusy)
      return
    }
    // A watchdog timeout means the backend ran but overran its budget —
    // a different problem from "never ran at all", and blaming python3
    // here sent users hunting for the wrong fix during slow updates.
    if (result.timedOut) {
      Model.setError(detail(strings.timeout), subject)
      return
    }
    if (result.spawnFailed || result.error === "no-backend-command") {
      // A probe-confirmed missing python3 is the install card's job — the
      // banner would only duplicate it.
      if (result.spawnFailed && root.pythonStateKnown && root.pythonMissing) {
        Model.clearError()
        return
      }
      // LOCAL PATCH (#69): tag the subject so a later successful listing can
      // retire this one (noteOutcome) — a listing's failure is a listing's own
      // business, and it used to be retired by the unconditional clearError().
      Model.setError(strings.backendMissing, subject)
      return
    }
    // A genuine error document (exit != 0) beats stderr for copy quality;
    // garbage stdout parses to null and falls through to the stderr line.
    var doc = Backend.parseJson(result.stdout)
    if (doc && doc.result === "error" && doc.error) {
      // The backend's own message already names the target where it can.
      Model.setError(String(doc.error), subject)
      return
    }
    if (result.stderr !== "" || result.stdout !== "") {
      Model.setError(detail(strings.backendFailed + ": "
        + Backend.elide(result.stderr || result.stdout)), subject)
      return
    }
    Model.setError(detail(strings.backendFailed + " (" + what + ")"), subject)
  }

  // Delegating wrappers: the python3 probe/install cluster lives in
  // PanelPython.qml.
  function probePython() { return pythonCtl.probePython() }
  function handleProbe(exitCode, output) { return pythonCtl.handleProbe(exitCode, output) }
  function installPython() { return pythonCtl.installPython() }
  function startPythonInstall() { return pythonCtl.startPythonInstall() }
  function stopPythonRecovery() { return pythonCtl.stopRecoveryPoll() }

  function refresh() {
    // A sync owns the whole screen: its progress line must not be wiped by a
    // bare listing's job-adoption or a launch verdict settling mid-run.
    if (Model.state.busy.sync) return
    if (Model.state.busy.list) return
    if (Model.state.mockMode) return
    // Probe-confirmed missing python3: every call would just spawn-fail;
    // the install card owns the screen until the user authorizes Python.
    // The card's success path clears pythonMissing before refreshing.
    if (root.pythonStateKnown && root.pythonMissing) return
    if (backendCommand.length === 0) {
      // LOCAL PATCH (#69): a listing failure, so name it as one — the next
      // listing that works retires it, instead of the poll clearing every error.
      Model.setError(strings.backendMissing, Model.LISTING_SUBJECT)
      syncFromModel()
      return
    }
    var refreshStartedMs = Date.now()
    Model.setBusy("list", true)
    syncFromModel()
    callBackend(["--list-installed", "--json"], null, function(result) {
      Model.setBusy("list", false)
      if (result.ok) {
        var parsed = Model.parseListJson(result.stdout)
        if (parsed.ok) {
          // A listing that settled an armed launch verdict just raised the
          // failure banner; clearing here would erase it before it paints.
          var settled = Model.setItems(
                parsed.items, parsed.runtime, refreshStartedMs)
          // LOCAL PATCH (#69): a listing is an outcome only for a previous
          // LISTING failure. An integrate/update/launch failure raised in this
          // visit belongs to its own operation (PanelJobs.noteOutcome retires
          // those) or to the visit (dismissNotices) — clearing unconditionally
          // here erased the integrate error a few hundred ms after it appeared.
          if (settled !== true) Model.noteOutcome(Model.LISTING_SUBJECT)
        } else {
          Model.setError(parsed.error, Model.LISTING_SUBJECT)
        }
      } else {
        reportFailure(result, "list", { id: Model.LISTING_SUBJECT, name: "" })
      }
      syncFromModel()
      // The row set may have changed (first-ever open, post-install):
      // adopt the job documents for whatever is installed now.
      refreshJobStates()
    })
  }

  // "Refresh" on the toolbar is the plugin's launch sequence on demand: the
  // service's startup sync (integrate every missing AppImage in the managed
  // folder, verify every plugin-owned icon, rewrite the menu names to match
  // the version setting) followed by the same bare re-list the bar widget
  // does once at startup, so the panel and the bar's installed/update counts
  // both sync from the store. The cheap bare listing stays the default for
  // every other refresh path (post-launch settle, the running poll, the
  // shell's IPC refresh) — those are not relaunch commands.
  function refreshPlugin() {
    if (Model.state.busy.list || Model.state.mockMode) return
    // Probe-confirmed missing python3: same rule as the bare listing.
    if (root.pythonStateKnown && root.pythonMissing) return
    if (backendCommand.length === 0) {
      Model.setError(strings.backendMissing, Model.LISTING_SUBJECT)
      syncFromModel()
      return
    }
    // Watch the refresh through the log (same rule as integratePath): it
    // opens before the sync starts, for both the service path and the
    // bare-listing fallback. Only opens — an already-open panel is left as is.
    if (!statusPanelOpen) toggleStatusPanel()
    if (service && typeof service.runStartupSync === "function") {
      // The banner names the AppImage being refreshed once the sync
      // streams per-file progress; the generic line covers the window
      // before the first document arrives. When a sync is already running
      // the banner already carries its progress line, so the click leaves
      // the line alone.
      if (!Model.state.busy.sync) {
        Model.setStatus(strings.refreshingGeneric)
        syncFromModel()
      }
      // Sync first, then re-list: the bare listing runs as the sync's own
      // completion callback, so no second operation races it. The panel
      // may have been destroyed by the time it lands (reload, close) — the
      // guard keeps a dead panel from being touched.
      service.runStartupSync(function() {
        try {
          root.refresh()
        } catch (e) {
          console.warn("appetizer refresh: chained re-list skipped:", e)
        }
      })
      return
    }
    // A dev checkout without the service injected degrades to the bare listing.
    refresh()
  }

  // Launch through the backend's `--exec-with-scale` entry point —
  // [backendCommand..., "--exec-with-scale", image, ...args] — so the
  // panel launch renders at the focused monitor's scale exactly like a
  // launcher click; DESKTOPINTEGRATION=1 comes from the verb itself. The
  // scale tail and the env-prefixed argv come from the backend's ONE
  // launch-command builder (the listing's `launch_scale_argv` /
  // `launch_argv` keys) — the launch assembly is never re-implemented in
  // QML, and no shell ever sees the path: it arrives as a single argv
  // token. The backend has already dropped the desktop field codes the
  // panel cannot fill; the fallback ladder for an older pairing is
  // launch_argv, then the bare path. execDetached fully detaches the
  // child, and the backend hands over with os.execve — the detached pid
  // BECOMES the app — so spawn success says nothing about the AppImage
  // runtime; the settle listing below still judges it.
  function launchArgvFor(item) {
    if (backendCommand.length > 0 && item.launchScaleArgv
        && item.launchScaleArgv.length > 0) {
      return backendCommand.concat(["--exec-with-scale"], item.launchScaleArgv)
    }
    if (item.launchArgv && item.launchArgv.length > 0) return item.launchArgv
    return [item.path]
  }

  function launchItem(item) {
    if (!item || item.path === "") return
    Quickshell.execDetached(launchArgvFor(item))
    Model.markRunning(item.id, true)
    // Only a panel that stays open can judge the launch: its settle timer
    // asks for the listing. The unpinned panel below closes itself on click
    // and takes the timer with it, so arming there would leave a verdict no
    // listing can observe — the next open would then blame a normal quit.
    if (root.pinned) {
      Model.armLaunchVerdict(item.id)
      launchSettleTimer.restart()
    } else {
      root.requestClose()
    }
  }

  // First click arms the inline confirmation, second click runs --remove
  // keyed on the desktop_id (the stable identifier — names can repeat when
  // two versions coexist, CONTRACT.md).
  function requestRemove(item) {
    if (!item) return
    // A row whose detached update job is still downloading/replacing is
    // not removable: the job installs where the AppImage sits, so a
    // removal now would land the new release in a target that is already
    // in the trash. Fail closed here as well as on the buttons (same
    // shape as updateItem's per-app single-flight guard).
    if (root.jobActive(item.id)) return
    if (confirmRemoveId !== item.id) {
      confirmRemoveId = item.id
      confirmResetTimer.restart()
      return
    }
    confirmRemoveId = ""
    confirmResetTimer.stop()
    if (Model.state.busy.remove) return
    Model.setBusy("remove", true)
    syncFromModel()
    callBackend(["--remove", item.id, "--yes", "--json"], null, function(result) {
      Model.setBusy("remove", false)
      if (result.ok) {
        var action = Model.parseActionJson(result.stdout)
        if (action.result === "removed") {
          Model.removeById(item.id)
          Model.clearError()
          // The scan rides the mutation's own document: adopt it (and clear
          // a stale verdict).
          if (action.duplicates) Model.setDuplicates(action.duplicates)
        } else {
          reportFailure(result, "remove", item)
        }
      } else {
        reportFailure(result, "remove", item)
      }
      syncFromModel()
      refresh()
    })
  }

  // Run --integrate on the chosen path. Outcome handling per CONTRACT.md:
  // "integrated", "already-integrated" (exit 0, success with different
  // copy) and {"result":"error"}.
  function integratePath(path) {
    var trimmed = String(path || "").trim()
    if (trimmed === "") return
    if (Model.state.busy.integrate) return
    if (backendCommand.length === 0) {
      Model.setError(strings.backendMissing)
      syncFromModel()
      return
    }
    // An integration is watched through the log: open the panel first so
    // the user follows the status messages as the AppImage is being
    // integrated. Only opens — an already-open panel is left as is.
    if (!statusPanelOpen) toggleStatusPanel()
    Model.clearError()
    Model.setBusy("integrate", true)
    Model.setStatus(strings.integrateWorking)
    syncFromModel()
    // A GitHub release URL install downloads the whole AppImage first;
    // give it the long transfer budget. Local paths keep the fast extract
    // budget. Only the URL run streams progress documents (the backend's
    // emitter exists for URL targets only), so only it attaches the stdout
    // line reader: each complete line goes through
    // Model.noteIntegrateProgress, which ignores everything that is not a
    // progress document — the result document on the same stream still
    // reaches the outcome handling below through the full stdout text.
    var isUrl = /^https?:\/\//i.test(trimmed)
    var options = {
      timeoutMs: isUrl ? integrateUrlTimeoutMs : integrateTimeoutMs
    }
    if (isUrl) options.onStdoutLine = Model.noteIntegrateProgress
    callBackend(["--integrate", trimmed, "--yes", "--json"],
        options, function(result) {
      Model.setBusy("integrate", false)
      if (result.ok) {
        var action = Model.parseActionJson(result.stdout)
        if (action.result === "integrated") {
          // The same icon pass --clean-menu runs rides the document; the
          // status line says when it changed something.
          var status = Model.formatCount(action.app && action.app.name
            ? action.app.name : trimmed, strings.statusIntegrated)
          var iconsNote = Model.iconsChangeNote(action.icons)
          if (iconsNote !== "")
            status += " · " + iconsNote
          Model.setStatus(status)
        } else if (action.result === "already-integrated") {
          Model.setStatus(strings.statusAlreadyIntegrated)
        } else {
          Model.setError(action.error !== "" ? action.error : strings.backendFailed)
        }
        // The scan rides the mutation's own document: adopt it (and clear
        // a stale verdict).
        if (action.duplicates) Model.setDuplicates(action.duplicates)
      } else {
        reportFailure(result, "integrate")
      }
      syncFromModel()
      pickerOpen = false
      pickerPath = ""
      refresh()
    })
  }

  // Sweep every configured source. The offline error document arrives as
  // exit 1 + {"result":"error"} and reportFailure below surfaces its own
  // message ("Internet connection not available" and friends).
  function checkUpdates() {
    if (Model.state.mockMode) return
    if (backendCommand.length === 0) {
      Model.setError(strings.backendMissing)
      syncFromModel()
      return
    }
    // Single flight with the background service — a sweep that started in
    // Service.qml wins and this click is a no-op.
    if (!Model.claimUpdateCheck("panel")) return
    // Watch the sweep through the log: the claim won, so the action runs —
    // open it before the first status line is published.
    if (!statusPanelOpen) toggleStatusPanel()
    Model.clearError()
    Model.setStatus(strings.checkingUpdates)
    syncFromModel()
    callBackend(["--list-updates", "--json"],
      { timeoutMs: checkTimeoutMs, onStdoutLine: Model.noteCheckProgress },
      function(result) {
        Model.releaseUpdateCheck("panel")
        if (result.ok) {
          var parsed = Model.parseUpdatesJson(result.stdout)
          if (parsed.ok) {
            Model.applyUpdates(parsed.updates)
            Model.setStatus(parsed.updates.length > 0
              ? Model.formatCount(parsed.updates.length, strings.updatesAvailable)
              : strings.updatesNone)
          } else {
            Model.setError(parsed.error)
          }
        } else {
          reportFailure(result, "list-updates")
        }
        syncFromModel()
      })
  }

  // Delegating wrappers: the update / force-quit / update-all cluster lives
  // in PanelUpdates.qml.
  function requestUpdate(item) { return updatesCtl.requestUpdate(item) }
  function dismissForceQuit() { return updatesCtl.dismissForceQuit() }
  function confirmForceQuit() { return updatesCtl.confirmForceQuit() }
  // Remove an app from the in-flight batch. When the last app settles, the
  // batch's own banner dies with it (guarded like the sync's: never a status
  // owned by a concurrent flow). The caller may run any other bookkeeping
  // first; this only touches the batch and the banner.
  function clearBatchApp(id) {
    var batch = root.updateAllBatch
    if (!batch || batch.length === 0) return
    var sid = String(id || "")
    var kept = []
    for (var i = 0; i < batch.length; i++) {
      if (String(batch[i]) !== sid) kept.push(batch[i])
    }
    if (kept.length === batch.length) return
    root.updateAllBatch = kept
    if (kept.length > 0) return
    root.updateAllBatch = []
    Model.endBatchProgress()
  }

  function requestUpdateAll() { return updatesCtl.requestUpdateAll() }
  function dismissUpdateAll() { return updatesCtl.dismissUpdateAll() }
  function confirmUpdateAll() { return updatesCtl.confirmUpdateAll() }
  function pumpUpdateAll() { return updatesCtl.pumpUpdateAll() }
  function updateItem(item, killRunning) { return updatesCtl.updateItem(item, killRunning) }

  // "Clean up": the click TOGGLES the consent card — open, so nothing
  // runs until the user accepts; the click also dismisses it (the tooltip
  // reads "Cancel" when the card is showing). The confirm runs
  // --clean-menu once, then adopts whatever the backend reports.
  function requestCleanup() {
    if (Model.state.busy.remove) return
    // Only one consent card at a time (same rule as requestUpdateAll).
    dismissForceQuit()
    dismissUpdateAll()
    cleanupOpen = true
  }

  function dismissCleanup() {
    cleanupOpen = false
  }

  function confirmCleanup() {
    if (!root.cleanupOpen) return
    root.cleanupOpen = false
    if (Model.state.busy.remove) return
    // Watch the cleanup through the log: the confirm won, so open it before
    // the run starts. Only opens — an already-open panel is left as is.
    if (!statusPanelOpen) toggleStatusPanel()
    Model.setBusy("remove", true)
    syncFromModel()
    callBackend(["--clean-menu", "--yes", "--json"],
      { onStdoutLine: Model.noteCleanProgress }, function(result) {
        Model.setBusy("remove", false)
        if (result.ok) {
          var action = Model.parseActionJson(result.stdout)
          if (action.result === "cleaned" || action.result === "nothing"
              || action.result === "skipped") {
            Model.clearError()
            if (action.message !== "") Model.setStatus(action.message)
            // The backend's own scan rides this document — adopt it.
            if (action.duplicates) Model.setDuplicates(action.duplicates)
          } else {
            reportFailure(result, "clean-menu")
          }
        } else {
          reportFailure(result, "clean-menu")
        }
        syncFromModel()
        refresh()
      })
  }

  // Delegating wrappers: the background-job cluster lives in PanelJobs.qml.
  function jobActive(id) { return jobs.jobActive(id) }
  function refreshJobStates() { return jobs.refreshJobStates() }
  function queueJobRead(id) { return jobs.queueJobRead(id) }
  function pumpJobReads() { return jobs.pumpJobReads() }
  function idleParsed() { return jobs.idleParsed() }
  function adoptJob(id, parsed) { return jobs.adoptJob(id, parsed) }
  function surfaceJobOutcome(id, parsed, consumed) { return jobs.surfaceJobOutcome(id, parsed, consumed) }
  function jobProgressLabel(id) { return jobs.jobProgressLabel(id) }

  // ---- settings card ----------------------------------------------------------

  function toggleSettings() {
    if (settingsOpen) {
      settingsOpen = false
      closeSourceEditor()
      return
    }
    // A browse in flight keeps the picker card (closePicker guards it);
    // opening settings under it would recreate the width/focus fight the
    // cards' mutual exclusion exists to prevent.
    if (Model.state.busy.pick) return
    closePicker()
    settingsOpen = true
    mirrorEditFields()
    loadSettingsCard()
  }

  // Cancel: the card closes with nothing saved — no --set-setting, no
  // status line. The working copies die with the visit (the next open
  // re-pours the store), so there is nothing to revert. The button is
  // disabled while the save chain is in flight, so this is never a
  // mid-chain close.
  function cancelSettings() {
    settingsOpen = false
  }

  // Pour the store's settings into the card's working copies.
  function mirrorEditFields() {
    editEnabled = Model.state.settings.enabled
    editInterval = Model.state.settings.intervalMinutes
    editDelay = Model.state.settings.delayMinutes
    editFolder = Model.state.settings.defaultFolder
    editIncludeVersion = Model.state.settings.includeVersion
  }

  // Re-read --settings from the backend so the card shows truth (opening
  // the card, and the tail of saveSettings, both land here). The optional
  // `onDone` is called once the read has settled, so a folder-change save
  // can chain the re-list AFTER the single flight is idle (a synchronous
  // refresh() from settleSettingsSave would hit the busy path and be
  // silently dropped).
  function loadSettingsCard(onDone) {
    if (backendCommand.length === 0 || settingsBusy) {
      if (typeof onDone === "function") onDone()
      return
    }
    settingsBusy = true
    syncFromModel()
    callBackend(["--settings", "--json"], null, function(result) {
      settingsBusy = false
      if (result.ok) {
        var parsed = Model.parseSettingsJson(result.stdout)
        if (parsed.ok) {
          Model.applySettings(parsed.settings)
        } else {
          Model.setError(parsed.error)
        }
      } else {
        reportFailure(result, "settings")
      }
      mirrorEditFields()
      syncFromModel()
      if (typeof onDone === "function") onDone()
    })
  }

  // Save the working copy: one --set-setting per changed key, then re-read
  // the document so the card (and the service, via the settingsRevision bump)
  // converges on what the backend actually stored. The queue is diffed in the
  // shared model so its keys and floors are testable; an invalid folder is
  // refused here rather than letting the backend's usage error abort the
  // whole chain.
  function saveSettings() {
    if (settingsBusy) return
    var diff = Model.settingsDiff(Model.state.settings, {
      enabled: editEnabled,
      intervalMinutes: editInterval,
      delayMinutes: editDelay,
      defaultFolder: editFolder,
      includeVersion: editIncludeVersion
    })
    if (diff.invalid.length > 0) {
      Model.setError(strings.settingsFolderInvalid)
      syncFromModel()
      return
    }
    if (diff.queue.length === 0) {
      // Nothing to save: the card has done its job — close it.
      settingsOpen = false
      Model.setStatus(strings.settingsSaved)
      syncFromModel()
      return
    }
    settingsBusy = true
    pendingSettingKeys = diff.queue
    pendingSettingRelist = Model.settingsQueueRelists(diff.queue)
    pendingSettingRefreshNames = Model.settingsQueueRefreshesNames(diff.queue)
    runNextSettingSave()
  }

  // The chain converged on what the backend stored: close the card,
  // re-read --settings (the card shows truth and the service's check-timer
  // reschedules off the bump), then re-list when the queue changed which
  // files the listing can see. `options.status` sets the status line;
  // leave it unset when the refresh-menu-names call already reported an
  // error — the failure banner must not be overwritten by a success line.
  //
  // A folder change is the one save whose effect is not just a listing:
  // the new folder must be brought to full state — every AppImage found
  // there integrated, icons verified, names rewritten to match the
  // version setting (the same work the startup sync does on every start) —
  // and the menu must drop every entry the new folder does not own, or
  // the desktop still shows apps the plugin no longer manages. Both ride
  // the same chain, BEFORE the re-read and the re-list, so the rows the
  // listing sees are the rows the menu offers.
  function settleSettingsSave(options) {
    options = options || {}
    settingsOpen = false
    var folderChanged = pendingSettingRelist
    pendingSettingRelist = false
    if (options.status) Model.setStatus(options.status)
    syncFromModel()
    if (!folderChanged) {
      loadSettingsCard()
      return
    }
    // First drop what the new folder does not own: --clean-menu is the
    // verb whose removal rule is exactly the folder rule. Then sync the
    // new folder — integrate, icons, names — so the menu lands in full
    // state before the re-read and the re-list.
    callBackend(["--clean-menu", "--yes", "--json"], null, function(cleanResult) {
      var cleanStatus = ""
      if (!cleanResult.ok) {
        reportFailure(cleanResult, "clean-menu")
      } else {
        var action = Model.parseActionJson(cleanResult.stdout)
        cleanStatus = Model.cleanMenuStatus(action)
      }
      callBackend(["--sync", "--json"], null, function(syncResult) {
        var syncStatus = ""
        if (!syncResult.ok) {
          reportFailure(syncResult, "sync")
        } else {
          syncStatus = Model.syncStatus(Model.parseSyncJson(syncResult.stdout))
        }
        // The sync's line wins when it says something; a no-op sync keeps
        // the cleanup's line (or the caller's own status).
        var status = syncStatus !== "" ? syncStatus
          : cleanStatus !== "" ? cleanStatus : ""
        if (status !== "") Model.setStatus(status)
        // The re-read lands first (it is what re-reads the store the listing
        // shows, and what reschedules the service's check timer), and the
        // re-list runs in its callback — a synchronous refresh() here would
        // hit the busy path and be silently dropped.
        loadSettingsCard(function() { refresh() })
      })
    })
  }

  function runNextSettingSave() {
    if (!settingsBusy) return
    if (pendingSettingKeys.length === 0) {
      pendingSettingKeys = []
      settingsBusy = false
      // The version suffix lives in the installed entries' Name, so a
      // toggle of the setting re-writes every entry before the panel
      // settles — the menu must not keep the pre-save names. The sync is
      // the same rewrite for a folder change (it rewrites names after
      // the scan), so the standalone call is redundant there.
      if (pendingSettingRefreshNames && !pendingSettingRelist) {
        pendingSettingRefreshNames = false
        callBackend(["--refresh-menu-names", "--json"], null, function(result) {
          if (!result.ok) {
            reportFailure(result, "refresh-menu-names")
            settleSettingsSave()
            return
          }
          settleSettingsSave({ status: strings.settingsSavedMenus })
        })
        return
      }
      // A folder change rides its own sync, which rewrites names itself —
      // no standalone --refresh-menu-names call, and the stale flag is
      // consumed so a later save does not re-run one.
      pendingSettingRefreshNames = false
      settleSettingsSave({ status: strings.settingsSaved })
      return
    }
    var kv = pendingSettingKeys.shift()
    callBackend(["--set-setting", kv, "--json"], null, function(result) {
      if (!result.ok) {
        // Abort the chain on failure; the reload keeps the card honest
        // about what actually stuck.
        pendingSettingKeys = []
        pendingSettingRelist = false
        pendingSettingRefreshNames = false
        settingsBusy = false
        reportFailure(result, "set-setting")
        loadSettingsCard()
        return
      }
      runNextSettingSave()
    })
  }

  // Delegating wrappers: the per-app source editor lives in
  // PanelSourceEditor.qml.
  function openSourceEditor(item) { return sourceEditorCtl.openSourceEditor(item) }
  function closeSourceEditor() { return sourceEditorCtl.closeSourceEditor() }
  function rebuildSourceEditValues() { return sourceEditorCtl.rebuildSourceEditValues() }
  function setSourceValue(key, value) { return sourceEditorCtl.setSourceValue(key, value) }
  function saveSource() { return sourceEditorCtl.saveSource() }
  function unsetSource() { return sourceEditorCtl.unsetSource() }

  // Delegating wrappers: the picker/preview/drop cluster lives in
  // PanelIntegrate.qml.
  function openPicker() { return integrateCtl.openPicker() }
  function closePicker() { return integrateCtl.closePicker() }
  function clearPreview() { return integrateCtl.clearPreview() }
  function requestPreview(path) { return integrateCtl.requestPreview(path) }
  function confirmPreview() { return integrateCtl.confirmPreview() }
  function dismissPreview() { return integrateCtl.dismissPreview() }
  function previewAppLine() { return integrateCtl.previewAppLine() }
  function previewDestinationLine() { return integrateCtl.previewDestinationLine() }
  function browseForFile() { return integrateCtl.browseForFile() }
  function focusPickerField() { return integrateCtl.focusPickerField() }
  function dropBusy() { return integrateCtl.dropBusy() }
  function seedDropPreview(path, ignored) { return integrateCtl.seedDropPreview(path, ignored) }
  function handleDropUris(uris) { return integrateCtl.handleDropUris(uris) }
  function readDropPayload(payloadJson) { return integrateCtl.readDropPayload(payloadJson) }
  function tryConsumePendingDrop() { return integrateCtl.tryConsumePendingDrop() }

  // The toolbar's logs toggle. Opening pins the log to its tail (the latest
  // lines) after layout settles; closing discards the visit's scroll state.
  function toggleStatusPanel() {
    statusPanelOpen = !statusPanelOpen
    if (statusPanelOpen) Qt.callLater(root.stickStatusToLatest)
  }

  function stickStatusToLatest() {
    if (!statusPanelOpen || !statusFlick) return
    statusFlick.contentY = Math.max(0, statusFlick.contentHeight - statusFlick.height)
  }

  // In-panel notices (status line and error banner) are VISIT-scoped, not
  // store-scoped (reported 2026-11-20): the store outlives this QML object,
  // so a notice left showing at close was re-mirrored on every reopen.
  // Both notices die with the visit — there is no auto-clear window any
  // more — so they are dismissed when the panel closes; the destruction
  // path calls this before it raises its own integrateInterrupted notice,
  // which is deliberately later.
  function dismissNotices() {
    if (Model.state.status === "" && Model.state.lastError === "") return
    Model.clearStatus()
    Model.clearError()
  }

  Component.onCompleted: {
    // Release flags a DESTROYED panel instance left behind. Only a fresh
    // instance can run this: closing the panel unloads this whole QML
    // object, which SIGTERMs its backend child (the shell's kill is
    // `running: false`) and so never runs the onDone callback that would
    // have cleared the flag. `lib/Model.js` is engine-wide, so without this
    // the "Integrating…" of a run that died with the last instance is
    // permanent and the busy guard refuses every retry. It must NOT live in
    // open(): the shell re-delivers open() to the live panel (summon, bar
    // drop), and a live panel releasing its own claim lets the service
    // start a second sweep beside it.
    Model.releaseOrphanedRuns()
    syncFromModel()
    unsubscribe = Model.subscribe(syncFromModel)
    probePython()
  }

  Component.onDestruction: {
    // This instance is being destroyed and takes its backend child with it
    // (panel close unloads the object → Process destroyed → python gets
    // SIGTERM). A killed integrate can never write its own outcome, so say
    // so: the next open explains the vanished download instead of showing
    // a stuck spinner. The flags themselves are released by open()'s
    // releaseOrphanedRuns(). Any notice the visit still showed is dropped
    // FIRST, so only the interruption explanation can survive the reload.
    dismissNotices()
    if (Model.state.busy.integrate) {
      Model.setError(strings.integrateInterrupted)
    }
    if (unsubscribe) unsubscribe()
  }

  // Closing the panel (every path — Escape, outside click, host hide, IPC
  // close — ends in `opened` going false) stops the post-timeout recovery
  // poll, and the install timeout itself only starts that poll while the
  // panel is open — so no 15 s probe survives a closed panel for the
  // shell's lifetime. open() re-probes on every open, and a fresh Install
  // press re-arms recovery.
  onOpenedChanged: {
    if (!root.opened) {
      stopPythonRecovery()
      // A bar-widget drop not yet consumed dies with the panel: a later
      // open must never surface a stale gesture as a fresh preview card.
      root.pendingDropPath = ""
      root.pendingDropIgnored = 0
      // Same rule for the #27 confirm card: a force-quit decision belongs
      // to the visit that asked for it, never to a later open.
      root.dismissForceQuit()
      // In-panel notices die with the visit: see dismissNotices().
      root.dismissNotices()
      // An armed launch verdict dies with the visit too: after this close
      // no listing can observe the launch, so letting the next open's
      // refresh judge it would raise a false "did not start." banner.
      Model.dropLaunchVerdict()
      syncFromModel()
    }
  }

  Process {
    id: backendProc
    command: []
    stdout: SplitParser {
      // Streamed producer-side bound (see Backend.feedLine)
      onRead: function(line) { Backend.feedLine(root.runCtx, "stdout", line) }
    }
    stderr: SplitParser {
      onRead: function(line) { Backend.feedLine(root.runCtx, "stderr", line) }
    }
    // Proof of spawn: separates "python3 missing" (never started) from
    // "ran and failed" in the failure reporting above.
    onStarted: Backend.markStarted(root.runCtx)
    onExited: function(exitCode) {
      var ctx = root.runCtx
      Backend.handleExit(ctx, exitCode, ctx ? ctx.stdoutText : "", ctx ? ctx.stderrText : "")
    }
  }

  Timer {
    id: backendTimer
    repeat: false
    onTriggered: Backend.handleTimeout(root.runCtx)
  }

  Timer {
    id: confirmResetTimer
    interval: root.confirmResetMs
    repeat: false
    onTriggered: root.confirmRemoveId = ""
  }

  Timer {
    id: launchSettleTimer
    interval: root.launchSettleMs
    repeat: false
    onTriggered: root.refresh()
  }

  // Periodic re-list while the panel is open and idle: a row's "● running"
  // flag otherwise goes stale forever if the app is closed outside this panel
  // (explicit Refresh / reopen / post-launch settle are the only other
  // refresh paths). The running binding auto-pauses while any backend
  // operation — including a live background update job — is in flight and
  // resumes after; refresh()'s own busy guard makes a racing trigger a
  // no-op anyway.
  Timer {
    id: runningPollTimer
    interval: 10000
    repeat: true
    running: root.opened && !root.busyList && !root.busySync && !root.busyIntegrate && !root.busyRemove
      && !root.busyUpdates && !root.busyPick && !root.jobsBusy
      && !root.settingsBusy && !root.sourceBusy
    onTriggered: root.refresh()
  }

  IpcHandler {
    target: root.moduleName

    function open() { root.open() }
    function close() { root.close() }
    function show() { root.open() }
    function hide() { root.close() }
    function toggle() { root.toggle() }
    function refresh(): string { root.refresh(); return "ok" }
    function list(): string { return JSON.stringify(Model.state.items) }
  }

  PanelWindow {
    id: window
    visible: root.opened
    anchors {
      // Pinned: anchor only the top-left corner so the surface can be
      // positioned by margins (the drag), the card size stays content-
      // driven and the bottom/right edges stay free. Unpinned: fill the
      // screen.
      top: true
      bottom: !root.pinned
      left: true
      right: !root.pinned
    }
    // Position of the surface, in screen coordinates (top-left corner).
    // 0 in the unpinned overlay, where the screen anchors own placement.
    margins {
      top: root.pinned ? root.currentPinTop : 0
      left: root.pinned ? root.currentPinLeft : 0
      bottom: 0
      right: 0
    }
    // Pinned: drop the screen anchors and size the layer surface to the
    // card plus a margin; unpinned the anchors win and the implicit sizes
    // below are inert (ProxyWindowBase consumes implicit size on
    // layer-shell windows — `width`/`height` are deprecated there).
    implicitWidth: root.pinned ? card.width + Style.gapsOut * 2 : 0
    implicitHeight: root.pinned ? card.height + Style.gapsOut * 2 : 0
    color: "transparent"
    exclusionMode: ExclusionMode.Ignore

    WlrLayershell.namespace: "io.github.jeffsauer.appetizer"
    WlrLayershell.layer: WlrLayer.Overlay
    // Exclusive while the overlay is open so Escape/`r`/`i`/`u` always work;
    // pinned keeps OnDemand so the browser keeps typing until clicked.
    WlrLayershell.keyboardFocus: root.opened
      ? (root.pinned ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.Exclusive)
      : WlrKeyboardFocus.None

    // Theme-derived scrim over the desktop behind the card.
    Rectangle {
      anchors.fill: parent
      visible: !root.pinned
      color: Util.alpha(Commons.Color.background, 0.45)
    }

    MouseArea {
      anchors.fill: parent
      visible: !root.pinned
      acceptedButtons: Qt.AllButtons
      onClicked: root.requestClose()
    }

    BorderSurface {
      id: card
      anchors.centerIn: parent
      // Pinned the window sizes to the card, so the cap must fall back to
      // the screen; unpinned the window fills the screen and sizes as before.
      // The card is never narrower than the toolbar row's natural content
      // width plus 10% breathing room — the last toolbar icon must never sit
      // flush against the card's edge, whatever the theme font or scale is
      // (measured ~425px on a 12px monospace, wider on denser themes).
      // The fixed 440 floor keeps the narrowest layout from shrinking below
      // its tested width.
      width: Math.min(Math.max(Style.space(440), cardHeader.naturalWidth * 1.1), root.pinned
        ? (window.screen ? window.screen.width : 1920) - Style.gapsOut * 2
        : window.width - Style.gapsOut * 2)
      height: Math.min(
        contentCol.implicitHeight + card.contentTopInset + card.contentBottomInset,
        root.pinned
          ? (window.screen ? window.screen.height : 1080) - Style.gapsOut * 2
          : window.height - Style.gapsOut * 2)
      color: Commons.Color.popups.background
      borderSpec: Border.surfaceSpec("popups", "border", Commons.Color.popups.border, Math.max(1, Style.space(2)))
      radius: Style.cornerRadius
      padding: Style.spacing.popupPadding

      // Swallow clicks on the card so they don't reach the dismissal
      // MouseArea behind it.
      MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.AllButtons
        onClicked: {}
      }

      PanelKeyCatcher {
        id: keyCatcher
        anchors.fill: parent
        anchors.margins: card.padding
        // Inline editors need raw keys while they hold focus (same pattern
        // as the weather panel's inline editor): the picker's path field,
        // the source editor's dynamic fields (tracked by focus count —
        // moving between them fires leave/gain out of order), the
        // NumberFields' inner SpinBox editors, and the per-row manager
        // dropdown's popup — root.sourceDropdownOpen mirrors its popupOpen
        // because the popup list is not in this panel's item tree.
        blocked: root.formEditing
        // The confirm step owns Escape first: Esc dismisses the preview
        // back to the picker with zero side effects; a second Esc (no
        // preview showing) closes the panel as before. The force-quit
        // card outranks both: Esc cancels it, nothing runs. The
        // "Update all" card is modal in the same way: Esc dismisses it
        // and no job is spawned.
        onCloseRequested: {
          if (root.forceQuitId !== "") root.dismissForceQuit()
          else if (root.cleanupOpen) root.dismissCleanup()
          else if (root.updateAllOpen) root.dismissUpdateAll()
          else if (root.previewOpen) root.dismissPreview()
          else root.requestClose()
        }
        // Enter on the catcher confirms the shown preview (while the path
        // field holds focus, its own Enter reaches requestPreview through
        // SafeTextField.accepted instead). Confirm on the force-quit card
        // wins over a preview: that card is the later, blocking decision.
        // The "Update all" card is blocking in the same way: Enter starts
        // the batch the card names.
        onActivateRequested: {
          if (root.forceQuitId !== "") root.confirmForceQuit()
          else if (root.cleanupOpen) root.confirmCleanup()
          else if (root.updateAllOpen) root.confirmUpdateAll()
          else if (root.previewOpen) root.confirmPreview()
        }
        onTextKey: function(t) {
          // Behind the confirm card the single-letter shortcuts would fire
          // blind actions (refresh/integrate/checks); the preview owns the
          // keyboard from the moment its call starts until it is confirmed
          // or dismissed (a refresh racing the fetch would only earn the
          // shared-process "busy" banner). The force-quit card is modal in
          // the same way while it asks — and so is the "Update all" card.
          if (root.forceQuitId !== "" || root.cleanupOpen || root.updateAllOpen
              || root.previewOpen || root.busyPreview) return
          if (t === "r" || t === "R") root.refresh()
          else if (t === "i" || t === "I") root.integrateRequested()
          else if (t === "u" || t === "U") root.checkUpdates()
        }

        Column {
          id: contentCol
          width: parent.width
          spacing: Style.spacing.md

          // ---- Logo: brand at the top, above the toolbar --------------------
          Item {
            id: logoBand
            width: parent.width
            height: Math.round(width * 200 / 720)
            implicitHeight: height

            AppetizerLogo {
              anchors.fill: parent
              // The mark is a static brand file (fixed colors) — it does
              // not re-theme. The wordmark and tagline are the
              // theme-adaptive parts: the wordmark in the theme's popup
              // text color and font, never the Qt palette fallbacks.
              titleColor: Commons.Color.popups.text
              fontFamily: root.fontFamily
            }

            // Pinned: the band is the drag handle — grab the floating
            // window by its logo and move it anywhere on the screen. The
            // unpinned overlay stays a plain decoration (it owns the whole
            // screen, so there is nothing to reposition). A plain click
            // ends the press without moving the window.
            MouseArea {
              id: dragArea
              anchors.fill: parent
              visible: root.pinned
              acceptedButtons: Qt.LeftButton
              cursorShape: root.dragging ? Qt.ClosedHandCursor : Qt.OpenHandCursor
              // The drag is measured in SCREEN coordinates, not local ones:
              // moving the window under the cursor would otherwise reset the
              // local mouse position, feeding each move back into the next.
              // mapToGlobal gives the cursor's scene position, so the window
              // can always be placed exactly where the cursor (minus the
              // grab offset) puts it.
              property real pressGlobalX: 0
              property real pressGlobalY: 0
              property real pressStartLeft: 0
              property real pressStartTop: 0
              // A short way from the press is still a click, not a move —
              // the window only starts tracking once the pointer is far
              // enough from where it was grabbed.
              property bool dragStarted: false
              onPressed: function(mouse) {
                var g = mapToGlobal(mouse.x, mouse.y)
                pressGlobalX = g.x
                pressGlobalY = g.y
                pressStartLeft = root.currentPinLeft
                pressStartTop = root.currentPinTop
                dragStarted = false
                root.dragging = true
              }
              onPositionChanged: function(mouse) {
                if (!root.dragging) return
                var g = mapToGlobal(mouse.x, mouse.y)
                var dx = g.x - pressGlobalX
                var dy = g.y - pressGlobalY
                if (!dragStarted && Math.hypot(dx, dy) < Style.space(6)) return
                dragStarted = true
                root.setPinPosition(pressStartLeft + dx, pressStartTop + dy)
              }
              onReleased: function(mouse) { root.dragging = false }
              onCanceled: root.dragging = false
            }
          }

          // ---- Header: title, counts, actions --------------------------
          CardHeader {
            id: cardHeader
            pickerOpen: root.pickerOpen
            settingsOpen: root.settingsOpen
            cleanupOpen: root.cleanupOpen
            busyList: root.busyList
            busyUpdates: root.busyUpdates
            busyRemove: root.busyRemove
            pendingIds: root.pendingIds
            pinned: root.pinned
            statusPanelOpen: root.statusPanelOpen
            subtitleText: root.subtitleText
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onIntegrateClicked: {
              if (root.pickerOpen) root.closePicker()
              else root.integrateRequested()
            }
            onRefreshClicked: root.refreshPlugin()
            onCheckUpdatesClicked: root.checkUpdates()
            onUpdateAllClicked: root.requestUpdateAll()
            onPinToggled: root.pinned = !root.pinned
            onCleanupClicked: {
              if (root.cleanupOpen) root.dismissCleanup()
              else root.requestCleanup()
            }
            onSettingsClicked: root.toggleSettings()
            onLogsClicked: root.toggleStatusPanel()
          }

          PanelSeparator { foreground: root.foreground }

          // ---- Error banner ────────────────────────────────────────────
          // Errors are the one notice that still lives in an in-line banner:
          // they are urgent, persist until replaced, and are never lost to a
          // scrollback. Status messages are the log panel's job (see below).
          BorderSurface {
            id: noticeBanner
            width: parent.width
            visible: root.lastError !== ""
            implicitHeight: visible ? noticeRow.implicitHeight + Style.spacing.sm * 2 : 0
            color: Util.alpha(root.urgent, 0.10)
            borderSpec: Border.flat(Util.alpha(root.urgent, 0.55), Math.max(1, Style.normalBorderWidth))
            radius: Style.cornerRadius

            Row {
              id: noticeRow
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.spacing.sm
              anchors.rightMargin: Style.spacing.sm
              spacing: Style.spacing.sm

              Text {
                text: root.lastError
                color: root.urgent
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                wrapMode: Text.WordWrap
                anchors.verticalCenter: parent.verticalCenter
                width: parent.width
              }
            }
          }

          // ---- Force-quit confirm card -----------------------------------
          ForceQuitCard {
            id: forceQuitCard
            forceQuitId: root.forceQuitId
            forceQuitName: root.forceQuitName
            forceQuitPids: root.forceQuitPids
            jobActive: root.jobActive(root.forceQuitId)
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            urgent: root.urgent
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onConfirmed: root.confirmForceQuit()
            onDismissed: root.dismissForceQuit()
          }

          // ---- "Update all" consent card ---------------------------------
          UpdateAllCard {
            id: updateAllCard
            updateAllOpen: root.updateAllOpen
            appsLine: root.updateAllSummary.appsLine
            processLine: root.updateAllSummary.processLine
            confirmEnabled: root.pendingIds.length > 0
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            urgent: root.urgent
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onConfirmed: root.confirmUpdateAll()
            onDismissed: root.dismissUpdateAll()
          }

          // ---- "Clean up" consent card ──────────────────────────────────
          CleanupCard {
            id: cleanupCard
            cleanupOpen: root.cleanupOpen
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            urgent: root.urgent
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onConfirmed: root.confirmCleanup()
            onDismissed: root.dismissCleanup()
          }

          // ---- Python dependency card (authorized install) ----------------
          PythonDependencyCard {
            id: pythonCard
            pythonVisible: root.pythonStateKnown && root.pythonMissing
            installingPython: root.installingPython
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onInstallRequested: root.installPython()
          }

          // ---- Integrate picker -------------------------------------------
          IntegratePicker {
            id: pickerCard
            pickerOpen: root.pickerOpen
            pickerPath: root.pickerPath
            busyPick: root.busyPick
            busyIntegrate: root.busyIntegrate
            busyPreview: root.busyPreview
            previewOpen: root.previewOpen
            previewDoc: root.previewDoc
            pickerBusy: root.pickerBusy
            previewAppLine: root.previewAppLine()
            previewDestinationLine: root.previewDestinationLine()
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            urgent: root.urgent
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            homeDir: root.homeDir
            onPathEdited: function(v) {
              root.pickerPath = v
              // A preview computed for the old text is stale the moment
              // the path changes: drop it so Confirm can never install
              // anything other than what is on screen (same-trimmed edits
              // keep it).
              if (root.previewOpen && v.trim() !== root.previewInput) {
                root.dismissPreview()
              }
            }
            onPreviewRequested: root.requestPreview(root.pickerPath)
            onBrowseClicked: root.browseForFile()
            onGoClicked: root.previewOpen
              ? root.confirmPreview() : root.requestPreview(root.pickerPath)
            onQuickPicked: function(path) {
              root.pickerPath = path
              root.requestPreview(path)
            }
            onPreviewConfirmed: root.confirmPreview()
            onPreviewDismissed: root.dismissPreview()
            onFieldFocusChanged: function(delta) {
              root.textFieldFocusCount = delta > 0
                ? root.textFieldFocusCount + delta
                : Math.max(0, root.textFieldFocusCount + delta)
            }
          }

          // ---- Settings card (cadence only — per-app sources are on each row) ----
          SettingsCard {
            id: settingsCard
            settingsOpen: root.settingsOpen
            settingsBusy: root.settingsBusy
            editEnabled: root.editEnabled
            editInterval: root.editInterval
            editDelay: root.editDelay
            editFolder: root.editFolder
            editIncludeVersion: root.editIncludeVersion
            strings: root.strings
            foreground: root.foreground
            dim: root.dim
            fontFamily: root.fontFamily
            controlHeight: root.controlHeight
            onEnableToggled: root.editEnabled = !root.editEnabled
            onFolderEdited: function(v) { root.editFolder = v }
            onIncludeVersionToggled: root.editIncludeVersion = !root.editIncludeVersion
            onIntervalEdited: function(v) { root.editInterval = v }
            onDelayEdited: function(v) { root.editDelay = v }
            onSaveRequested: root.saveSettings()
            onCancelRequested: root.cancelSettings()
          }

          // ---- Body: loading / list / empty ------------------------------
          // The install card replaces the whole body while python3 is
          // confirmed missing — a list of nothing is noise next to it.
          Item {
            id: body
            visible: !(root.pythonStateKnown && root.pythonMissing)
            width: parent.width
            implicitHeight: root.items.length === 0
              ? (root.busyList ? Style.space(110) : emptyCol.implicitHeight)
              : Math.min(listCol.implicitHeight, Style.space(320))

            Column {
              id: emptyCol
              visible: root.items.length === 0 && !root.busyList
              anchors.centerIn: parent
              width: parent.width
              spacing: Style.spacing.sm

              ThemeIcon {
                name: "cube-unfolded"
                size: Style.font.displayLarge * 1.5
                strokeWidth: 1.5
                color: root.dim
                anchors.horizontalCenter: parent.horizontalCenter
              }

              Text {
                text: root.strings.emptyTitle
                color: root.foreground
                font.family: root.fontFamily
                font.pixelSize: Style.font.body
                font.bold: true
                anchors.horizontalCenter: parent.horizontalCenter
              }

              Text {
                text: root.strings.emptyHint
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.bodySmall
                wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter
                width: parent.width
              }
            }

            Text {
              visible: root.busyList && root.items.length === 0
              anchors.centerIn: parent
              text: root.strings.loading
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.body
            }

            Flickable {
              id: listFlick
              visible: root.items.length > 0
              anchors.fill: parent
              contentWidth: width
              contentHeight: listCol.implicitHeight
              clip: true
              boundsBehavior: Flickable.StopAtBounds
              interactive: contentHeight > height
              opacity: root.busyList ? 0.5 : 1

              Column {
                id: listCol
                width: listFlick.width
                spacing: Style.spacing.xs

                Repeater {
                  model: root.items

                  AppRow {
                    // Explicit assignment, never a `required` property:
                    // this Qt does not auto-initialize required delegate
                    // properties, so every row fails to instantiate
                    // without it.
                    modelData: root.items[index]
                    jobActive: root.jobActive(modelData.id)
                    progressLabel: root.jobProgressLabel(modelData.id)
                    confirmRemoveId: root.confirmRemoveId
                    busyRemove: root.busyRemove
                    sourceEditId: root.sourceEditId
                    sourceEditName: root.sourceEditName
                    sourceEditManager: root.sourceEditManager
                    sourceEditValues: root.sourceEditValues
                    sourceBusy: root.sourceBusy
                    managerOptions: root.managerOptions
                    strings: root.strings
                    foreground: root.foreground
                    dim: root.dim
                    urgent: root.urgent
                    fontFamily: root.fontFamily
                    controlHeight: root.controlHeight
                    reExtractIcon: root.reExtractIcon
                    onLaunchRequested: root.launchItem(modelData)
                    onUpdateRequested: root.requestUpdate(modelData)
                    onRemoveRequested: root.requestRemove(modelData)
                    onSourceEditRequested: root.openSourceEditor(modelData)
                    onSourceSaveRequested: root.saveSource()
                    onSourceUnsetRequested: root.unsetSource()
                    onSourceValueChanged: function(key, value) {
                      root.setSourceValue(key, value)
                    }
                    onManagerSelected: function(value) {
                      root.sourceEditManager = value
                      root.rebuildSourceEditValues()
                    }
                    onPopupOpenChanged: function(open) {
                      root.sourceDropdownOpen = open
                    }
                    onFieldFocusChanged: function(delta) {
                      root.textFieldFocusCount = delta > 0
                        ? root.textFieldFocusCount + delta
                        : Math.max(0, root.textFieldFocusCount + delta)
                    }
                  }
                }
              }
            }
          }

          // ---- Status log panel ─────────────────────────────────────────
          // The session scrollback of status messages: the latest 500 lines,
          // newest at the bottom, auto-sticking to the tail while the user
          // has not scrolled up. Hidden until the toolbar's logs button is
          // pressed (the accent tint on that icon shows the state).
          BorderSurface {
            id: statusPanel
            visible: root.statusPanelOpen
            width: parent.width
            implicitHeight: visible ? statusCol.implicitHeight + Style.spacing.sm * 2 : 0
            color: Util.alpha(Commons.Color.accent, 0.05)
            borderSpec: Border.flat(Util.alpha(Commons.Color.accent, 0.28), Math.max(1, Style.normalBorderWidth))
            radius: Style.cornerRadius

            Column {
              id: statusCol
              width: parent.width - Style.spacing.sm * 2
              anchors.centerIn: parent
              spacing: 0

              Text {
                visible: root.statusLog.length === 0
                text: root.strings.statusLogEmpty
                color: root.dim
                font.family: root.fontFamily
                font.pixelSize: Style.font.caption
                horizontalAlignment: Text.AlignHCenter
                width: parent.width
              }

              Flickable {
                id: statusFlick
                visible: root.statusLog.length > 0
                width: parent.width
                height: Math.min(statusLogText.implicitHeight, Style.space(150))
                contentWidth: width
                contentHeight: statusLogText.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                interactive: contentHeight > height
                // Keep the tail in view: stick to the bottom unless the
                // user has scrolled up. onContentYChanged re-derives the
                // flag from the live position, so a programmatic tail
                // re-pin is never mistaken for a user scroll.
                property bool keepAtBottom: true
                onContentHeightChanged: if (keepAtBottom) contentY = Math.max(0, contentHeight - height)
                onContentYChanged: keepAtBottom = contentY + height >= contentHeight - 4

                Text {
                  id: statusLogText
                  width: statusFlick.width
                  text: root.statusLog.join("\n")
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.WordWrap
                }
              }
            }
          }
        }
      }
    }

    // ---- drop-to-integrate: the whole window is a drop target ----------
    // Dropping an AppImage opens the picker seeded with the file and
    // straight into the preview flow (handleDropUris — never an install).
    // keys restricts the target to real file drags (text/uri-list), so a
    // dragged web address never even lights the affordance — URL-text
    // drops are out of scope by the spec. The veil + chip below are the
    // hover affordance; theme-derived like every other surface here.
    DropArea {
      id: panelDropArea
      anchors.fill: parent
      enabled: root.opened
      keys: ["text/uri-list"]
      onDropped: function(drop) {
        root.handleDropUris(drop.hasUrls ? drop.urls : [])
      }
    }

    Rectangle {
      anchors.fill: parent
      visible: panelDropArea.containsDrag
      color: Util.alpha(Commons.Color.accent, 0.10)

      BorderSurface {
        anchors.centerIn: parent
        implicitWidth: dropChipRow.implicitWidth + Style.spacing.md * 2
        implicitHeight: dropChipRow.implicitHeight + Style.spacing.sm * 2
        color: Commons.Color.popups.background
        borderSpec: Border.flat(Commons.Color.accent, Math.max(1, Style.normalBorderWidth))
        radius: Style.cornerRadius

        Row {
          id: dropChipRow
          anchors.centerIn: parent
          spacing: Style.spacing.xs

          ThemeIcon {
            name: "cube-unfolded"
            size: Style.font.icon
            strokeWidth: 1.75
            color: Commons.Color.accent
            anchors.verticalCenter: parent.verticalCenter
          }

          Text {
            text: root.strings.dropHint
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
            anchors.verticalCenter: parent.verticalCenter
          }
        }
      }
    }
  }


  onIntegrateRequested: openPicker()
}
