// ---- "Update all" banner ownership ----
//
// The batch ("Update all") flow publishes its banner lines through
// Model.setBatchStatus, which memoises the line like noteSyncProgress does.
// The batch's own tail — every app reached a terminal state — is
// Model.endBatchProgress(): it clears the memo and the banner ONLY when the
// banner still shows the batch's own line, never a status a concurrent flow
// owns (the same guarded-tail contract as the sync's endSyncProgress).
// releaseOrphanedRuns() can clear a line a killed batch left behind.
//
// QML-side wiring (the batch pin, the spawn-path removal, the publish
// helper, the surfaceJobOutcome tail) is not exercised here — the harness
// drives Model.js only — but every Model-side pin the wiring relies on is.

import { Model, check } from "../core.mjs"

export function run() {
  // ---- the memo plumbs its line to the status ──────────────────────────────
  Model.setBatchStatus("Updating Sonora…")
  check("setBatchStatus republishes the line",
    Model.state.status === "Updating Sonora…",
    JSON.stringify(Model.state.status))
  check("setBatchStatus memoises the line",
    Model.state.updateAllStatus === "Updating Sonora…",
    JSON.stringify(Model.state.updateAllStatus))

  // The tail clears the memo and the banner when the banner shows the memo.
  Model.endBatchProgress()
  check("endBatchProgress clears the memo and the banner",
    Model.state.status === "" && Model.state.updateAllStatus === "",
    JSON.stringify(Model.state.status))

  // The tail never touches a line another flow owns.
  Model.setBatchStatus("App3 updated to v2.0")
  Model.setStatus("Refreshing menu names…")
  Model.endBatchProgress()
  check("endBatchProgress leaves a concurrent banner alone",
    Model.state.status === "Refreshing menu names…",
    JSON.stringify(Model.state.status))
  check("endBatchProgress still clears the memo",
    Model.state.updateAllStatus === "",
    JSON.stringify(Model.state.updateAllStatus))
  Model.clearStatus()

  // Republishing the memo replaces the old line wholesale (a done banner
  // over the spawn line, never two lines concatenated).
  Model.setBatchStatus("Updating Sonora…")
  Model.setBatchStatus("App3 updated to v2.0")
  check("the memo tracks the last batch line",
    Model.state.updateAllStatus === "App3 updated to v2.0"
      && Model.state.status === "App3 updated to v2.0",
    JSON.stringify(Model.state.updateAllStatus))

  // The self-heal clears the leftover memo and its banner on the next open.
  Model.releaseOrphanedRuns()
  check("self-heal clears the leftover batch memo",
    Model.state.updateAllStatus === "",
    JSON.stringify(Model.state.updateAllStatus))
  check("self-heal clears the leftover batch banner",
    Model.state.status === "",
    JSON.stringify(Model.state.status))

  Model.clearStatus()
}
