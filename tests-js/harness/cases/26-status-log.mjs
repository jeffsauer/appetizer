// ---- the status log: the scrollback behind the status panel -----------------
//
// The status panel renders a session-wide scrollback of the latest status
// messages. The mechanics are pinned here: every setStatus() appends a line,
// empty lines are never recorded, the log is capped at 500 lines with the
// oldest aging out, and a cleared status never wipes the history. The
// panel-side wiring (the toggle, the mirror, the scroll pin) is not
// exercised by the harness — the panel renders from state.statusLog.

import { Model, check } from "../core.mjs"

export function run() {
  const baseline = Model.state.statusLog.length

  // ---- every status line is appended ─────────────────────────────────
  Model.setStatus("Log line one")
  check("setStatus appends the line",
    Model.state.statusLog.length === baseline + 1
      && Model.state.statusLog[Model.state.statusLog.length - 1] === "Log line one",
    JSON.stringify(Model.state.statusLog.slice(baseline)))

  // ---- empty lines are never recorded ────────────────────────────────
  Model.setStatus("")
  check("a cleared status is never logged",
    Model.state.statusLog.length === baseline + 1,
    JSON.stringify(Model.state.statusLog.length))

  // ---- the cap ages out the oldest lines ──────────────────────────────
  for (var i = 0; i < 600; i++) {
    Model.pushStatusLog("filler line " + i)
  }
  check("the log caps at 500 lines",
    Model.state.statusLog.length === 500,
    JSON.stringify(Model.state.statusLog.length))
  check("the cap drops the oldest lines",
    Model.state.statusLog[0] === "filler line 100",
    JSON.stringify(Model.state.statusLog[0]))
  check("the newest line is the last fill line",
    Model.state.statusLog[Model.state.statusLog.length - 1] === "filler line 599",
    JSON.stringify(Model.state.statusLog[Model.state.statusLog.length - 1]))

  // ---- the history survives a clear ────────────────────────────────────
  Model.setStatus("stays logged")
  Model.clearStatus()
  check("clearStatus keeps the log",
    Model.state.statusLog.includes("stays logged"),
    JSON.stringify(Model.state.statusLog.slice(-3)))

  // Restore a clean scrollback for the (absent) cases that follow.
  Model.state.statusLog = []
}
