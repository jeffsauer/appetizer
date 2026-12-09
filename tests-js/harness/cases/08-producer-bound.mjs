// ---- Backend.js streamed producer bound (security round 2) -----------------
// SplitParser.onRead feeds every COMPLETE line through Backend.feedLine (the
// line's byte length plus the newline SplitParser strips); past the per-stream
// cap the child is killed via proc.running = false (same kill path as
// handleTimeout — Quickshell Process has no terminate()).

import { Backend, check } from "../core.mjs"
import { fakeProc, fakeTimer } from "../fakes.mjs"

export function run() {
  const timer = fakeTimer()
  let doneResults = []
  const onDone = (r) => doneResults.push(r)

  // ctx accounting fields + options override
  {
    const proc = fakeProc()
    const ctx = Backend.run(proc, timer, ["python3", "main.py"], ["--json"], { maxStreamChars: 10 }, onDone)
    check("run ctx stream accounting", ctx.stdoutLen === 0 && ctx.stderrLen === 0
      && ctx.stdoutText === "" && ctx.stderrText === ""
      && ctx.overflow === false, JSON.stringify(ctx))
    check("run maxStreamChars override", ctx.maxStreamChars === 10, String(ctx.maxStreamChars))
    const ctxDefault = Backend.run(fakeProc(), timer, ["python3"], [], {}, onDone)
    check("run maxStreamChars default", ctxDefault.maxStreamChars === Backend.MAX_STREAM_CHARS,
      String(ctxDefault.maxStreamChars))

    // a line under the cap accumulates; no kill
    Backend.feedLine(ctx, "stdout", "aaaaaaaaa") // 9 chars + newline = 10, exactly the cap
    check("feedLine under cap no kill", ctx.stdoutLen === 10
      && ctx.overflow === false && proc.killCount === 0, JSON.stringify(ctx))
    // the line that pushes past the cap flips overflow, stops the
    // watchdog (so the timer can never fire handleTimeout and misattribute
    // the failure as "timeout") and kills the child exactly once
    Backend.feedLine(ctx, "stdout", "bbbb")
    check("feedLine past cap kills once + stops watchdog", ctx.overflow === true
      && proc.killCount === 1 && proc.running === false && timer.stopped === true,
      JSON.stringify(ctx))
    // later lines never double-kill
    Backend.feedLine(ctx, "stderr", "err!!")
    check("feedLine overflow once only", proc.killCount === 1 && ctx.stderrLen === 6,
      JSON.stringify(ctx))
    // null ctx is a safe no-op
    let threw = false
    try { Backend.feedLine(null, "stdout", "ignored") } catch (e) { threw = true }
    check("feedLine null ctx no-op", threw === false)

    // with the watchdog already stopped, the real process exit reaches
    // handleExit, which attributes the failure to the overflow — not a
    // timeout — exactly once
    Backend.handleExit(ctx, 0, "truncated-garbage", "stderr-leftover")
    Backend.handleExit(ctx, 0, "truncated-garbage", "stderr-leftover") // late exit ignored
    const r = doneResults[0]
    check("handleExit overflow shape", r && r.ok === false && r.json === null
      && r.timedOut === false && r.spawnFailed === true && r.error === "output-overflow",
      JSON.stringify(r))
    check("handleExit overflow clamp + once", r.stdout === "truncated-garbage"
      && r.stderr === "stderr-leftover" && doneResults.length === 1,
      JSON.stringify(doneResults))
  }
}
