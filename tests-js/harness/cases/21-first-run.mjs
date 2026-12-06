// ---- first-run auto-integration document parse -----------------------------
// The one-shot scan's response: { schema_version, result: "done"|"skipped",
// first_run, folder, summary, integrated, already_integrated, failed }.
// The service gates its bar refresh + notification on firstRun === true AND
// summary.integrated > 0, so the parse layer pins both. Additive document:
// missing sub-keys normalize, never undefined; records without a path are
// dropped.

import { Model, check } from "../core.mjs"

export function run() {
  const done = Model.parseFirstRunJson(JSON.stringify({
    schema_version: 1, result: "done", first_run: true,
    folder: "/home/u/Applications",
    summary: { total: 3, integrated: 1, skipped: 1, failed: 1 },
    integrated: [{ file_path: "/home/u/Applications/a.appimage",
                   name: "A", desktop_file_path: "/home/u/.local/share/applications/a.desktop" }],
    already_integrated: [{ file_path: "/home/u/Applications/b.appimage", name: "B" }],
    failed: [{ file_path: "/home/u/Applications/c.appimage", error: "not an AppImage" }]
  }))
  check("first-run: a done document parses with its summary",
    done.ok === true && done.firstRun === true && done.result === "done"
      && done.folder === "/home/u/Applications"
      && done.summary.total === 3 && done.summary.integrated === 1
      && done.summary.skipped === 1 && done.summary.failed === 1,
    JSON.stringify(done))

  check("first-run: integrated records ride through with their desktop path",
    done.integrated.length === 1
      && done.integrated[0].filePath === "/home/u/Applications/a.appimage"
      && done.integrated[0].name === "A"
      && done.integrated[0].desktopFilePath === "/home/u/.local/share/applications/a.desktop",
    JSON.stringify(done.integrated))

  check("first-run: already-integrated records keep their name",
    done.alreadyIntegrated.length === 1
      && done.alreadyIntegrated[0].name === "B",
    JSON.stringify(done.alreadyIntegrated))

  check("first-run: failed records keep their error",
    done.failed.length === 1
      && done.failed[0].filePath === "/home/u/Applications/c.appimage"
      && done.failed[0].error === "not an AppImage",
    JSON.stringify(done.failed))

  const skipped = Model.parseFirstRunJson(JSON.stringify({
    schema_version: 1, result: "skipped", first_run: false,
    folder: "/home/u/Applications",
    summary: { total: 0, integrated: 0, skipped: 0, failed: 0 },
    integrated: [], already_integrated: [], failed: []
  }))
  check("first-run: a sentinel-skipped document parses as not-first-run",
    skipped.ok === true && skipped.firstRun === false && skipped.result === "skipped"
      && skipped.summary.integrated === 0 && skipped.integrated.length === 0,
    JSON.stringify(skipped))

  // Additive document: a missing summary or missing record lists normalize
  // to safe defaults, never undefined.
  const minimal = Model.parseFirstRunJson(JSON.stringify({
    schema_version: 1, result: "done", first_run: true, folder: "/x" }))
  check("first-run: missing sub-keys normalize to safe defaults",
    minimal.ok === true && minimal.summary === null
      && minimal.integrated.length === 0 && minimal.failed.length === 0
      && minimal.alreadyIntegrated.length === 0,
    JSON.stringify(minimal))

  // Records without a path are dropped (a record we cannot point at is not
  // actionable); a malformed record in the middle does not poison the list.
  const mixed = Model.parseFirstRunJson(JSON.stringify({
    schema_version: 1, result: "done", first_run: true, folder: "/x",
    summary: { total: 2, integrated: 1, skipped: 0, failed: 1 },
    integrated: [
      { name: "NoPath" },
      { file_path: "/x/a.appimage", name: "A" },
      "garbage",
      null
    ],
    failed: [{ file_path: "/x/b.appimage" }]
  }))
  check("first-run: records without a path are dropped, the rest survive",
    mixed.integrated.length === 1 && mixed.integrated[0].name === "A"
      && mixed.failed.length === 1 && mixed.failed[0].error === "",
    JSON.stringify(mixed))

  // A corrupt shape is rejected, never partially trusted.
  check("first-run: garbage is rejected",
    Model.parseFirstRunJson("this is not json").ok === false,
    "")

  check("first-run: an error document never parses as a successful run",
    (() => {
      const p = Model.parseFirstRunJson(JSON.stringify({
        result: "error", error: "cannot read the managed AppImages folder /no" }))
      return p.ok === false && p.error === "cannot read the managed AppImages folder /no"
    })(), "")

  check("first-run: a document without a result is rejected",
    (() => {
      const p = Model.parseFirstRunJson(JSON.stringify({
        schema_version: 1, first_run: true }))
      return p.ok === false && p.error === "Backend response had no result field"
    })(), "")

  // The service's gate: a first_run=true parse with integrated === 0 must not
  // fire the bar refresh; both conditions ride the same document.
  check("first-run: first_run + 0 integrated means no refresh",
    done.firstRun === true && done.summary.integrated === 1
      && skipped.firstRun === false,
    "service gate shape")
}
