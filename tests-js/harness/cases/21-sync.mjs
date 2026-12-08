// ---- startup --sync document parse ──────────────────────────────────────────
// The per-start sync document: { schema_version, result: "done", folder,
// summary: { total, integrated, skipped, failed }, integrated,
// already_integrated, failed, names: { refreshed, unchanged }, icons,
// duplicates }. The service gates its bar refresh + notification on
// integrated > 0 || iconChanges > 0 || namesRefreshed > 0, and the status
// line on Model.syncStatus, so the parse layer pins both. Additive document:
// every missing sub-key normalizes to a safe default, never undefined.

import { Model, check } from "../core.mjs"

export function run() {
  const done = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done",
    folder: "/home/u/Applications",
    summary: { total: 3, integrated: 1, skipped: 1, failed: 1 },
    integrated: [{ file_path: "/home/u/Applications/a.appimage",
                   name: "A", desktop_file_path: "/home/u/.local/share/applications/a.desktop" }],
    already_integrated: [{ file_path: "/home/u/Applications/b.appimage", name: "B" }],
    failed: [{ file_path: "/home/u/Applications/c.appimage", error: "not an AppImage" }]
  }))
  check("sync: a done document parses with its summary",
    done.ok === true && done.result === "done"
      && done.folder === "/home/u/Applications"
      && done.summary.total === 3 && done.summary.integrated === 1
      && done.summary.skipped === 1 && done.summary.failed === 1,
    JSON.stringify(done))

  check("sync: integrated records ride through with their desktop path",
    done.integrated.length === 1
      && done.integrated[0].filePath === "/home/u/Applications/a.appimage"
      && done.integrated[0].name === "A"
      && done.integrated[0].desktopFilePath === "/home/u/.local/share/applications/a.desktop",
    JSON.stringify(done.integrated))

  check("sync: already-integrated records keep their name",
    done.alreadyIntegrated.length === 1
      && done.alreadyIntegrated[0].name === "B",
    JSON.stringify(done.alreadyIntegrated))

  check("sync: failed records keep their error",
    done.failed.length === 1
      && done.failed[0].filePath === "/home/u/Applications/c.appimage"
      && done.failed[0].error === "not an AppImage",
    JSON.stringify(done.failed))

  // Additive document: missing summary/record lists normalize to safe
  // defaults, never undefined.
  const minimal = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x" }))
  check("sync: missing sub-keys normalize to safe defaults",
    minimal.ok === true && minimal.summary === null
      && minimal.integrated.length === 0 && minimal.failed.length === 0
      && minimal.alreadyIntegrated.length === 0
      && minimal.namesRefreshed === 0 && minimal.namesUnchanged === 0
      && minimal.icons.length === 0,
    JSON.stringify(minimal))

  // Records without a path are dropped (a record we cannot point at is not
  // actionable); a malformed record in the middle does not poison the list.
  const mixed = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 2, integrated: 1, skipped: 0, failed: 1 },
    integrated: [
      { name: "NoPath" },
      { file_path: "/x/a.appimage", name: "A" },
      "garbage",
      null
    ],
    failed: [{ file_path: "/x/b.appimage" }]
  }))
  check("sync: records without a path are dropped, the rest survive",
    mixed.integrated.length === 1 && mixed.integrated[0].name === "A"
      && mixed.failed.length === 1 && mixed.failed[0].error === "",
    JSON.stringify(mixed))

  // A corrupt shape is rejected, never partially trusted.
  check("sync: garbage is rejected",
    Model.parseSyncJson("this is not json").ok === false,
    "")

  check("sync: an error document never parses as a successful run",
    (() => {
      const p = Model.parseSyncJson(JSON.stringify({
        result: "error", error: "cannot read the managed AppImages folder /no" }))
      return p.ok === false && p.error === "cannot read the managed AppImages folder /no"
    })(), "")

  check("sync: a document without a result is rejected",
    (() => {
      const p = Model.parseSyncJson(JSON.stringify({
        schema_version: 1, folder: "/x" }))
      return p.ok === false && p.error === "Backend response had no result field"
    })(), "")

  // The names key: the refresh counts ride through and are floored at 0.
  const namesDoc = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 1, integrated: 0, skipped: 1, failed: 0 },
    integrated: [], already_integrated: [], failed: [],
    names: { refreshed: 3, unchanged: 2 }
  }))
  check("sync: the names key carries the refresh counts",
    namesDoc.namesRefreshed === 3 && namesDoc.namesUnchanged === 2,
    JSON.stringify({ r: namesDoc.namesRefreshed, u: namesDoc.namesUnchanged }))

  const garbageNames = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 1, integrated: 0, skipped: 1, failed: 0 },
    integrated: [], already_integrated: [], failed: [],
    names: { refreshed: "garbage", unchanged: -5 }
  }))
  check("sync: garbage names counts normalize to 0",
    garbageNames.namesRefreshed === 0 && garbageNames.namesUnchanged === 0,
    JSON.stringify(garbageNames))

  // ---- the additive icons key (the sync's automatic icon pass) ----
  const iconsDoc = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 1, integrated: 0, skipped: 1, failed: 0 },
    integrated: [], already_integrated: [{ file_path: "/x/a.appimage" }], failed: [],
    icons: [
      { stem: "handplaced", name: "Hand Placed", verdict: "restored",
        icon_file: "/x/.icons/handplaced.png",
        desktop_file_path: "/y/handplaced.desktop", error: "" },
      { stem: "broken", name: "Broken", verdict: "error",
        icon_file: "", desktop_file_path: "/y/broken.desktop",
        error: "could not restore the icon" },
      { stem: "gone", name: "Gone", verdict: "no-icon-in-appimage",
        icon_file: "", desktop_file_path: "/y/gone.desktop", error: "" },
      { stem: "clean", name: "Clean", verdict: "present",
        icon_file: "/x/.icons/clean.png",
        desktop_file_path: "/y/clean.desktop", error: "" }
    ]
  }))
  check("sync: the additive icons key parses with camelCase paths",
    iconsDoc.ok === true && iconsDoc.icons.length === 4
      && iconsDoc.icons[0].verdict === "restored"
      && iconsDoc.icons[0].iconFile === "/x/.icons/handplaced.png"
      && iconsDoc.icons[0].desktopFilePath === "/y/handplaced.desktop"
      && iconsDoc.icons[1].verdict === "error"
      && iconsDoc.icons[1].error === "could not restore the icon",
    JSON.stringify(iconsDoc.icons))

  check("sync: unusable icons records are dropped, never made up",
    (function() {
      const p = Model.parseSyncJson(JSON.stringify({
        schema_version: 1, result: "done", folder: "/x",
        summary: { total: 1, integrated: 0, skipped: 1, failed: 0 },
        integrated: [], already_integrated: [], failed: [],
        icons: [null, "garbage", { stem: "" }, { stem: "ok", verdict: "present" }]
      }))
      return p.icons.length === 1 && p.icons[0].stem === "ok"
    })(), "garbage")

  check("sync: a document without icons parses an empty icons list",
    Model.parseSyncJson(JSON.stringify({
      schema_version: 1, result: "done", folder: "/x" })).icons.length === 0,
    "empty")

  check("sync: iconChanges counts restored + linked only",
    Model.iconChanges(iconsDoc.icons) === 1
      && Model.iconChanges([{ verdict: "present" }, { verdict: "error" },
                            { verdict: "no-icon-in-appimage" }]) === 0
      && Model.iconChanges([]) === 0,
    "counts")

  check("sync: iconsChangeNote describes the changes it made",
    Model.iconsChangeNote(iconsDoc.icons) === "restored 1 icon"
      && Model.iconsChangeNote([{ verdict: "linked" }, { verdict: "linked" }]) === "re-pointed 2 menu entries"
      && Model.iconsChangeNote([{ verdict: "present" }]) === "",
    "note")

  // The additive duplicates key: the scan rides through (never gates the
  // sync). Pinned thoroughly in 22-duplicates.mjs; this pins the passthrough.
  const withDuplicates = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 1, integrated: 0, skipped: 1, failed: 0 },
    integrated: [], already_integrated: [], failed: [],
    duplicates: {
      schema_version: 1, result: "duplicates", checked: 2, skipped: [],
      duplicates: [{ reason: "same-name", name: "A", execTarget: "",
        entries: [
          { path: "/apps/a.desktop", name: "A", execTarget: "/x.appimage", kind: "plugin" },
          { path: "/apps/b.desktop", name: "a", execTarget: "/y.appimage", kind: "user" }
        ] }],
      outside_managed_folder: []
    }
  }))
  check("sync: the duplicates verdict rides through",
    withDuplicates.duplicates !== null
      && withDuplicates.duplicates.result === "duplicates"
      && withDuplicates.duplicates.duplicates.length === 1,
    JSON.stringify(withDuplicates.duplicates))

  // The exact gate the service applies: refresh when the sync integrated
  // something OR when the icon pass changed something OR when it rewrote
  // entries. A bare parse — 0 integrated, 0 icon changes, 0 names — must
  // not refresh.
  const bare = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 2, integrated: 0, skipped: 2, failed: 0 },
    integrated: [], already_integrated: [], failed: [],
    icons: [{ stem: "a", name: "A", verdict: "present", icon_file: "/x/.icons/a.png",
      desktop_file_path: "/y/a.desktop", error: "" }],
    names: { refreshed: 0, unchanged: 2 }
  }))
  check("sync: the refresh gate — integrated || icon changes || names refreshed",
    bare.summary.integrated === 0
      && Model.iconChanges(bare.icons) === 0
      && bare.namesRefreshed === 0
      && !(bare.summary.integrated > 0
        || Model.iconChanges(bare.icons) > 0
        || bare.namesRefreshed > 0),
    "service gate shape")

  check("sync: an icon change refreshes even with 0 integrated",
    iconsDoc.summary.integrated === 0
      && Model.iconChanges(iconsDoc.icons) === 1
      && (iconsDoc.summary.integrated > 0
        || Model.iconChanges(iconsDoc.icons) > 0
        || iconsDoc.namesRefreshed > 0),
    "service gate")

  check("sync: a name rewrite refreshes even with 0 integrated",
    namesDoc.summary.integrated === 0
      && Model.iconChanges(namesDoc.icons) === 0
      && namesDoc.namesRefreshed === 3
      && (namesDoc.summary.integrated > 0
        || Model.iconChanges(namesDoc.icons) > 0
        || namesDoc.namesRefreshed > 0),
    "service gate")

  // ---- Model.syncStatus: the one-line status for a folder change ----
  check("syncStatus: empty document says nothing",
    Model.syncStatus(null) === "" && Model.syncStatus({ ok: false }) === ""
      && Model.syncStatus({ ok: true, summary: null }) === "",
    "null-safe")

  check("syncStatus: a no-op sync says nothing",
    Model.syncStatus(bare) === "",
    JSON.stringify(bare))

  const statusDoc = Model.parseSyncJson(JSON.stringify({
    schema_version: 1, result: "done", folder: "/x",
    summary: { total: 4, integrated: 2, skipped: 1, failed: 1 },
    integrated: [{ file_path: "/x/a.appimage", name: "A" },
                 { file_path: "/x/b.appimage", name: "B" }],
    already_integrated: [],
    failed: [{ file_path: "/x/c.appimage", error: "bad" }],
    icons: [{ stem: "x", name: "X", verdict: "restored", icon_file: "/i.png",
      desktop_file_path: "/x.desktop", error: "" }],
    names: { refreshed: 3, unchanged: 0 }
  }))
  const statusLine = Model.syncStatus(statusDoc)
  check("syncStatus: integrates, failures, icons and rewrites in one line",
    statusLine.includes("Integrated 2 app(s)")
      && statusLine.includes("1 of 4 app(s) could not be integrated")
      && statusLine.includes("restored 1 icon")
      && statusLine.includes("rewrote 3 menu entries"),
    statusLine)

  check("syncStatus: a lone integration reads as one clause",
    Model.syncStatus(Model.parseSyncJson(JSON.stringify({
      schema_version: 1, result: "done", folder: "/x",
      summary: { total: 1, integrated: 1, skipped: 0, failed: 0 },
      integrated: [{ file_path: "/x/a.appimage", name: "A" }],
      already_integrated: [], failed: []
    }))) === "Integrated 1 app(s)",
    "")
}
