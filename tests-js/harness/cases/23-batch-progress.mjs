// ---- The batch-flow progress streams (ticket-style, mirroring the integrate
// progress case) ----
//
// The refresh / check-updates / clean-up flows stream event:progress
// documents ahead of the result document. Model.batchProgressText(doc,
// strings) is the pure derivation over one document:
//   - phase "integrating" with a name → "Refreshing <name>…", without →
//     the generic "Refreshing…";
//   - phase "verifying-icons" with a name → "Verifying <name>'s icon…",
//     without → "Verifying icons…";
//   - phase "refreshing-names" with a name → "Refreshing <name>'s name…",
//     without → "Refreshing menu names…";
//   - phase "checking" with a name → "Checking <name>…", without →
//     "Checking updates…";
//   - phase "cleaning" with a name → "Cleaning up <name>…", without →
//     "Cleaning up…";
//   - anything unrecognised → "" (the line is never fabricated).
// The three live wires gate on their own stream (a sync line must not light
// up a check's memo), publish the text as the store status AND remember it
// in the flow's memo so releaseOrphanedRuns() can clear a line a killed run
// left behind. endSyncProgress() is the sync's tail: it clears the memo and
// the banner ONLY when the banner still shows the sync's own line (or the
// generic refresh line the panel set) — never a status a concurrent flow
// owns.

import { Model, check } from "../core.mjs"

export function run() {
  const S = Model.strings

  // ---- pure derivation ------------------------------------------------------
  check("integrating with name", Model.batchProgressText(
    { phase: "integrating", name: "Sonora" }, S) === "Refreshing Sonora…")
  check("integrating without name", Model.batchProgressText(
    { phase: "integrating" }, S) === S.refreshingGeneric)
  check("verifying-icons without name", Model.batchProgressText(
    { phase: "verifying-icons" }, S) === S.refreshingIcons)
  check("verifying-icons with name", Model.batchProgressText(
    { phase: "verifying-icons", name: "Sonora" }, S) === "Verifying Sonora's icon…")
  check("refreshing-names without name", Model.batchProgressText(
    { phase: "refreshing-names" }, S) === S.refreshingNames)
  check("refreshing-names with name", Model.batchProgressText(
    { phase: "refreshing-names", name: "Sonora" }, S) === "Refreshing Sonora's name…")
  check("checking with name", Model.batchProgressText(
    { phase: "checking", name: "Sonora" }, S) === "Checking Sonora…")
  check("checking without name", Model.batchProgressText(
    { phase: "checking" }, S) === S.checkingUpdates)
  check("cleaning with name", Model.batchProgressText(
    { phase: "cleaning", name: "Sonora" }, S) === "Cleaning up Sonora…")
  check("cleaning without name", Model.batchProgressText(
    { phase: "cleaning" }, S) === S.cleaningUpGeneric)
  check("unknown phase derives nothing", Model.batchProgressText(
    { phase: "teleporting" }, S) === "")
  check("null doc derives nothing", Model.batchProgressText(null, S) === "")

  // ---- the updating line is per-app phrasing ────────────────────────────────
  check("updating line names the app",
    S.updating === "Updating %1…"
      && Model.formatCount("Sonora", S.updating) === "Updating Sonora…")

  // ---- live wire: the sync stream ───────────────────────────────────────────
  Model.clearStatus()
  Model.noteSyncProgress(
    '{"schema_version":1,"event":"progress","phase":"integrating","name":"Sonora"}')
  check("sync line becomes the status",
    Model.state.status === "Refreshing Sonora…"
      && Model.state.syncProgressStatus === "Refreshing Sonora…",
    JSON.stringify(Model.state.status))
  Model.noteSyncProgress(
    '{"event":"progress","phase":"verifying-icons","name":"Sonora"}')
  check("tail event replaces the line",
    Model.state.status === "Verifying Sonora's icon…"
      && Model.state.syncProgressStatus === "Verifying Sonora's icon…")
  Model.noteSyncProgress(
    '{"event":"progress","phase":"refreshing-names","name":"Sonora"}')
  check("name-refresh line replaces the line",
    Model.state.status === "Refreshing Sonora's name…"
      && Model.state.syncProgressStatus === "Refreshing Sonora's name…")
  Model.noteSyncProgress(
    '{"event":"progress","phase":"checking","name":"WrongFlow"}')
  check("a check line cannot light the sync memo",
    Model.state.status === "Refreshing Sonora's name…"
      && Model.state.syncProgressStatus === "Refreshing Sonora's name…")
  Model.noteSyncProgress("this is not json")
  check("non-JSON line ignored",
    Model.state.status === "Refreshing Sonora's name…")
  Model.noteSyncProgress('{"event":"other"}')
  check("non-progress document ignored",
    Model.state.status === "Refreshing Sonora's name…")
  Model.noteSyncProgress('{"result":"done"}')
  check("result line is not a progress event",
    Model.state.status === "Refreshing Sonora's name…")

  // ---- live wire: the check stream ──────────────────────────────────────────
  Model.clearStatus()
  Model.noteCheckProgress(
    '{"schema_version":1,"event":"progress","phase":"checking","name":"Sonora"}')
  check("check line becomes the status",
    Model.state.status === "Checking Sonora…"
      && Model.state.checkingProgressStatus === "Checking Sonora…",
    JSON.stringify(Model.state.status))
  Model.noteCheckProgress(
    '{"event":"progress","phase":"integrating","name":"WrongFlow"}')
  check("a sync line cannot light the check memo",
    Model.state.status === "Checking Sonora…"
      && Model.state.checkingProgressStatus === "Checking Sonora…")

  // ---- live wire: the cleanup stream ────────────────────────────────────────
  Model.clearStatus()
  Model.noteCleanProgress(
    '{"schema_version":1,"event":"progress","phase":"cleaning","name":"Sonora"}')
  check("clean line becomes the status",
    Model.state.status === "Cleaning up Sonora…"
      && Model.state.cleaningProgressStatus === "Cleaning up Sonora…",
    JSON.stringify(Model.state.status))
  Model.noteCleanProgress(
    '{"event":"progress","phase":"checking","name":"WrongFlow"}')
  check("a check line cannot light the clean memo",
    Model.state.status === "Cleaning up Sonora…"
      && Model.state.cleaningProgressStatus === "Cleaning up Sonora…")

  // ---- endSyncProgress: the sync's guarded tail ──────────────────────────────
  Model.noteSyncProgress(
    '{"event":"progress","phase":"integrating","name":"Sonora"}')
  Model.endSyncProgress()
  check("endSyncProgress clears the memo and the banner",
    Model.state.status === "" && Model.state.syncProgressStatus === "",
    JSON.stringify(Model.state.status))

  // The generic line the refresh click publishes (before any stream opens)
  // dies with the run too.
  Model.setStatus(S.refreshingGeneric)
  Model.endSyncProgress()
  check("endSyncProgress clears the generic refresh line",
    Model.state.status === "")

  // A concurrent flow's line survives the sync's tail. The check line is
  // published last, so it owns the banner; the sync's endSyncProgress()
  // must not clobber it.
  Model.noteSyncProgress(
    '{"event":"progress","phase":"integrating","name":"Other"}')
  Model.noteCheckProgress(
    '{"event":"progress","phase":"checking","name":"Sonora"}')
  Model.endSyncProgress()
  check("endSyncProgress never clobbers a concurrent flow",
    Model.state.status === "Checking Sonora…"
      && Model.state.syncProgressStatus === "",
    JSON.stringify(Model.state.status))
  Model.releaseOrphanedRuns()
  Model.clearStatus()

  // ---- the self-heal covers the batch progress lines ────────────────────────
  Model.noteSyncProgress(
    '{"event":"progress","phase":"integrating","name":"Sonora"}')
  Model.noteCheckProgress(
    '{"event":"progress","phase":"checking","name":"Other"}')
  Model.noteCleanProgress(
    '{"event":"progress","phase":"cleaning","name":"Third"}')
  // The last wire wins the banner: noteCleanProgress published last.
  check("last wire owns the banner",
    Model.state.status === "Cleaning up Third…",
    JSON.stringify(Model.state.status))
  Model.releaseOrphanedRuns()
  check("self-heal clears a batch progress banner", Model.state.status === "")
  check("self-heal resets the batch memos",
    Model.state.syncProgressStatus === ""
      && Model.state.checkingProgressStatus === ""
      && Model.state.cleaningProgressStatus === "")

  Model.clearStatus()
}
