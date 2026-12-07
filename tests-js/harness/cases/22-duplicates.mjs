// ---- duplicate menu-entry scan document parse ────────────────────────────────
// The additive `duplicates` key on the mutation verbs' JSON documents: the
// scan's own shape (backend/omarchy_appimage/commands/verify_menu.py).
// Tolerant parse: anything unusable normalizes to null, never a made-up
// verdict; groups with fewer than two usable entries never reach the caller.

import { Model, JobDocs, check } from "../core.mjs"

const scanDoc = {
  schema_version: 1,
  result: "duplicates",
  checked: 4,
  skipped: [{ path: "/apps/broken.desktop", error: "not a regular file" }],
  duplicates: [
    { reason: "same-name", name: "Fake App", execTarget: "",
      entries: [
        { path: "/apps/a.desktop", name: "Fake App", execTarget: "/x.appimage", kind: "plugin" },
        { path: "/apps/b.desktop", name: "fake app", execTarget: "/y.appimage", kind: "user" }
      ] }
  ],
  outside_managed_folder: [
    { path: "/apps/c.desktop", name: "Outside App", execTarget: "/elsewhere/app.appimage", kind: "user" }
  ]
}

export function run() {
  const parsed = Model.parseDuplicates(scanDoc)
  check("duplicates: a full scan document parses with its group",
    parsed !== null && parsed.result === "duplicates" && parsed.checked === 4
      && parsed.skipped.length === 1
      && parsed.duplicates.length === 1
      && parsed.duplicates[0].entries.length === 2,
    JSON.stringify(parsed))

  check("duplicates: the outside-folder list rides through",
    parsed.outsideManagedFolder.length === 1
      && parsed.outsideManagedFolder[0].path === "/apps/c.desktop"
      && parsed.outsideManagedFolder[0].kind === "user"
      && parsed.outsideManagedFolder[0].execTarget === "/elsewhere/app.appimage",
    JSON.stringify(parsed.outsideManagedFolder))

  check("duplicates: entries keep their kind and paths",
    parsed.duplicates[0].entries[0].kind === "plugin"
      && parsed.duplicates[0].entries[1].kind === "user"
      && parsed.duplicates[0].entries[1].path === "/apps/b.desktop",
    JSON.stringify(parsed.duplicates[0].entries))

  check("duplicates: an absent or garbage value normalizes to null",
    Model.parseDuplicates(null) === null
      && Model.parseDuplicates(undefined) === null
      && Model.parseDuplicates("") === null
      && Model.parseDuplicates({ result: "bogus" }) === null
      && Model.parseDuplicates([1, 2]) === null,
    JSON.stringify(Model.parseDuplicates({ result: "bogus" })))

  check("duplicates: groups with fewer than two usable entries are dropped",
    Model.parseDuplicates({ result: "duplicates", checked: 1, skipped: [],
      duplicates: [{ reason: "same-name", name: "A", execTarget: "",
                     entries: [{ path: "/a.desktop", name: "A", execTarget: "", kind: "user" }] }] })
      && Model.parseDuplicates({ result: "duplicates", checked: 1, skipped: [],
      duplicates: [{ reason: "same-name", name: "A", execTarget: "", entries: [
        { path: "", name: "A", execTarget: "", kind: "user" },
        { path: "/b.desktop", name: "A", execTarget: "", kind: "user" }] }] })
      .duplicates.length === 0,
    JSON.stringify(Model.parseDuplicates({ result: "duplicates", checked: 1,
      skipped: [], duplicates: [{ reason: "same-name", name: "A", execTarget: "",
        entries: [{ path: "/a.desktop", name: "A", execTarget: "", kind: "user" }] }] })))

  check("duplicates: a clean scan verdict is kept as-is",
    Model.parseDuplicates({ result: "clean", checked: 4, skipped: [], duplicates: [] })
      .result === "clean"
      && Model.parseDuplicates({ result: "clean", checked: 4, skipped: [], duplicates: [] })
      .duplicates.length === 0)

  // ---- passthrough on the action and first-run parse layers
  const action = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "removed", message: "gone", app: null,
    duplicates: scanDoc }))
  check("action parse: the duplicates scan verdict rides through",
    action.duplicates !== null && action.duplicates.result === "duplicates"
      && action.duplicates.duplicates[0].entries[0].path === "/apps/a.desktop",
    JSON.stringify(action.duplicates))

  const firstRun = Model.parseFirstRunJson(JSON.stringify({
    schema_version: 1, result: "done", first_run: true, folder: "/f",
    summary: { total: 1, integrated: 1, skipped: 0, failed: 0 },
    integrated: [], already_integrated: [], failed: [],
    duplicates: scanDoc }))
  check("first-run parse: the duplicates scan verdict rides through",
    firstRun.duplicates !== null && firstRun.duplicates.checked === 4
      && firstRun.duplicates.duplicates[0].entries.length === 2
      && firstRun.duplicates.outsideManagedFolder.length === 1,
    JSON.stringify(firstRun.duplicates))

  const noDuplicates = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "integrated", message: "ok", app: null }))
  check("action parse: a document without the key carries a null verdict",
    noDuplicates.duplicates === null, JSON.stringify(noDuplicates))

  // ---- JobDocs: the async job's done document carries the verdict
  const adopted = JobDocs.adoptDocument(JSON.stringify({
    schema_version: 1, desktop_id: "fakeapp.desktop", phase: "done",
    status: "updated", message: "updated", progress: 1,
    duplicates: scanDoc }), null, Date.now())
  check("job parse: a done document with duplicates carries the verdict",
    adopted.decision.duplicates !== null
      && adopted.decision.duplicates.result === "duplicates"
      && adopted.decision.duplicates.duplicates.length === 1
      && adopted.decision.duplicates.outsideManagedFolder.length === 1,
    JSON.stringify(adopted.decision.duplicates))

  const noDups = JobDocs.adoptDocument(JSON.stringify({
    schema_version: 1, desktop_id: "fakeapp.desktop", phase: "done",
    status: "updated", message: "updated", progress: 1 }), null, Date.now())
  check("job parse: a job without the key carries a null verdict",
    noDups.decision.duplicates === null, JSON.stringify(noDups.decision))

  const idle = JobDocs.adoptDocument("", null, Date.now())
  check("job parse: the idle decision carries a null verdict",
    idle.decision.duplicates === null, JSON.stringify(idle.decision))

  // ---- the store: setDuplicates/hasDuplicateGroups
  Model.setDuplicates(scanDoc)
  check("store: setDuplicates records the verdict",
    Model.state.duplicates !== null && Model.state.duplicates.result === "duplicates"
      && Model.state.duplicates.outsideManagedFolder.length === 1,
    JSON.stringify(Model.state.duplicates))
  check("store: hasDuplicateGroups sees the verdict",
    Model.hasDuplicateGroups(Model.state.duplicates) === true,
    JSON.stringify(Model.state.duplicates))
  Model.setDuplicates({ result: "clean", checked: 2, skipped: [], duplicates: [] })
  check("store: a clean verdict is recorded and hides the section",
    Model.state.duplicates !== null && Model.state.duplicates.result === "clean"
      && Model.hasDuplicateGroups(Model.state.duplicates) === false,
    JSON.stringify(Model.state.duplicates))
  Model.setDuplicates({ result: "duplicates", checked: 1, skipped: [], duplicates: [],
    outside_managed_folder: [{ path: "/apps/c.desktop", name: "C", execTarget: "/elsewhere/c.appimage", kind: "user" }] })
  check("store: an out-of-folder-only verdict still surfaces",
    Model.hasDuplicateGroups(Model.state.duplicates) === true
      && Model.state.duplicates.outsideManagedFolder.length === 1,
    JSON.stringify(Model.state.duplicates))
  Model.setDuplicates(null)
  check("store: null clears the verdict", Model.state.duplicates === null,
    JSON.stringify(Model.state.duplicates))
}
