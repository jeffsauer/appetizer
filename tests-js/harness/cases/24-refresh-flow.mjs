// ---- Refresh-flow banner ownership ----
//
// The refresh flow (Panel.qml's refreshPlugin) runs the service's --sync
// FIRST and chains its bare re-list to the sync's completion via the
// service's completion callback — no second operation races the sync.
// lib/Model.js owns the busy.sync flag so every consumer (the 10 s re-list
// poll, the refresh() entry guard, the job-adoption banner) can tell that
// a sync owns the banner:
//
//  - the flag sets through setBusy and surfaces in the snapshot;
//  - releaseOrphanedRuns (panel open) must NOT clear the in-flight sync's
//    memo or its banner — an in-flight sync owns them;
//  - releaseOrphanedRuns still clears them when no sync is running (the
//    pre-existing behavior, pinned here alongside the flag semantics);
//  - the flag is never cleared by panel open — only the sync's own tail
//    (endSyncProgress / setBusy("sync", false)) releases it.
//
// QML-side wiring (the chain itself, the busySync poll guard, the
// surfaceJobOutcome suppression) is not exercised here — the harness drives
// Model.js only — but every Model-side pin the wiring relies on is.

import { Model, check } from "../core.mjs"

export function run() {
  const S = Model.strings

  // ---- the flag plumbs through the snapshot ────────────────────────────────
  Model.setBusy("sync", true)
  check("busy.sync true in the snapshot", Model.snapshot().busy.sync === true)
  check("busy.sync leaves the other busy flags alone",
    Model.state.busy.list === false
      && Model.state.busy.remove === false
      && Model.state.busy.integrate === false
      && Model.state.busy.pick === false
      && Model.state.busy.updates === false)

  // ---- the self-heal leaves an in-flight sync alone: progress line ─────────
  Model.noteSyncProgress(
    '{"event":"progress","phase":"verifying-icons","name":"Sonora"}')
  Model.releaseOrphanedRuns()
  check("in-flight sync's progress banner survives panel-open self-heal",
    Model.state.status === "Verifying Sonora's icon…",
    JSON.stringify(Model.state.status))
  check("in-flight sync's memo survives panel-open self-heal",
    Model.state.syncProgressStatus === "Verifying Sonora's icon…",
    JSON.stringify(Model.state.syncProgressStatus))
  check("in-flight sync keeps busy.sync", Model.state.busy.sync === true)
  Model.endSyncProgress()
  check("the run ending clears the memo and the banner",
    Model.state.status === "" && Model.state.syncProgressStatus === "",
    JSON.stringify(Model.state.status))

  // ---- the self-heal leaves an in-flight sync alone: generic line ──────────
  Model.setBusy("sync", true)
  Model.setStatus(S.refreshingGeneric)
  Model.releaseOrphanedRuns()
  check("in-flight sync's generic banner survives panel-open self-heal",
    Model.state.status === S.refreshingGeneric,
    JSON.stringify(Model.state.status))
  Model.endSyncProgress()
  check("the generic line is dismissed when the run ends",
    Model.state.status === "",
    JSON.stringify(Model.state.status))
  Model.setBusy("sync", false)

  // ---- the flag never leaks from panel open with no sync in flight ─────────
  Model.noteSyncProgress(
    '{"event":"progress","phase":"integrating","name":"Sonora"}')
  Model.releaseOrphanedRuns()
  check("no sync in flight: self-heal clears the leftover memo",
    Model.state.syncProgressStatus === "")
  check("no sync in flight: self-heal clears the leftover banner",
    Model.state.status === "",
    JSON.stringify(Model.state.status))

  Model.clearStatus()
  Model.setBusy("sync", false)
}
