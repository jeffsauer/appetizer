// ---- F8/F9: --settings / --set-setting ----------------------------------------

import { Backend, Model, cap, check } from "../core.mjs"

export function run() {
  const settings = Model.parseSettingsJson(cap("settings.json"))
  check("settings ok", settings.ok === true)
  check("settings mapped", settings.settings.enabled === true
    && settings.settings.intervalMinutes === 1500 && settings.settings.delayMinutes === 5
    && settings.settings.includeVersion === false)

  // Tolerant defaults: missing/null keys fall back (1500/5/off) instead of 0.
  const tolerantSettings = Model.parseSettingsJson(
    '{"schema_version":1,"settings":{"update_check_enabled":false,"update_check_interval_minutes":null}}')
  check("settings tolerant defaults", tolerantSettings.ok === true
    && tolerantSettings.settings.enabled === false
    && tolerantSettings.settings.intervalMinutes === 1500
    && tolerantSettings.settings.delayMinutes === 5)

  // Floors mirror --set-setting: interval min 15, delay min 0.
  const flooredSettings = Model.parseSettingsJson(
    '{"settings":{"update_check_interval_minutes":5,"update_check_delay_minutes":-3}}')
  check("settings floors", flooredSettings.settings.intervalMinutes === 15
    && flooredSettings.settings.delayMinutes === 0)

  // The folder key rides the same document: parsed and mapped.
  check("settings file key parsed from the capture",
    settings.settings.defaultFolder === "~/Applications")

  // Tolerant defaults for an older backend that omits the keys.
  const oldBackend = Model.parseSettingsJson(
    '{"settings":{"update_check_interval_minutes":30}}')
  check("settings file-key defaults", oldBackend.ok === true
    && oldBackend.settings.defaultFolder === "~/Applications"
    && oldBackend.settings.includeVersion === false)

  // The update-check master switch is opt-in: an absent or non-literal key
  // reads as off — an older backend can never silently arm the sweep.
  check("settings update-check flag is strict", Model.parseSettingsJson(
    '{"settings":{}}').settings.enabled === false
    && Model.parseSettingsJson(
    '{"settings":{"update_check_enabled":"yes"}}').settings.enabled === false
    && Model.parseSettingsJson(
    '{"settings":{"update_check_enabled":true}}').settings.enabled === true)

  // The version flag is opt-in: any truthy-ish value but a literal true is
  // stored as off — an absent or garbage key cannot turn the suffix on.
  check("settings version flag is strict", Model.parseSettingsJson(
    '{"settings":{"include_version_in_menu":true}}').settings.includeVersion === true
    && Model.parseSettingsJson(
    '{"settings":{"include_version_in_menu":"yes"}}').settings.includeVersion === false)

  // The folder is trimmed like everything else; a missing value stays "".
  const trimmed = Model.parseSettingsJson(
    '{"settings":{"appimages_default_folder":"  /opt/apps  "}}')
  check("settings folder trimmed", trimmed.settings.defaultFolder === "/opt/apps")

  Model.applySettings(settings.settings)
  check("applySettings stores", Model.state.settings.enabled === true
    && Model.state.settings.intervalMinutes === 1500 && Model.state.settings.delayMinutes === 5
    && Model.state.settings.defaultFolder === "~/Applications"
    && Model.state.settings.includeVersion === false)

  // ---- the save-chain diff ─────────────────────────────────────────────────
  const stored = { enabled: false, intervalMinutes: 60, delayMinutes: 5,
                   defaultFolder: "~/Applications", includeVersion: false }

  // A no-op working copy saves nothing.
  check("settingsDiff: identical working copy is empty",
    Model.settingsDiff(stored, {
      enabled: false, intervalMinutes: 60, delayMinutes: 5,
      defaultFolder: "~/Applications", includeVersion: false
    }).queue.length === 0)

  // Each changed key produces its --set-setting token; floors clamp first.
  check("settingsDiff: the changed keys",
    Model.settingsDiff(stored, {
      enabled: true, intervalMinutes: 5, delayMinutes: -9,
      defaultFolder: "/opt/apps", includeVersion: true
    }).queue.join(",") === (
      "update_check_enabled=true,update_check_interval_minutes=15," +
      "update_check_delay_minutes=0,appimages_default_folder=/opt/apps," +
      "include_version_in_menu=true"))

  // An empty working copy of the folder is a no-op, not a bogus write; a
  // relative folder is rejected in `invalid` instead of aborting the chain.
  const relative = Model.settingsDiff(stored, { defaultFolder: "relative/path" })
  check("settingsDiff: a relative folder is reported, not queued",
    relative.queue.length === 0 && relative.invalid.indexOf("appimages_default_folder") !== -1)

  check("settingsFolderValid", Model.settingsFolderValid("~/Applications") === true
    && Model.settingsFolderValid("/opt/apps/x") === true
    && Model.settingsFolderValid("relative/apps") === false
    && Model.settingsFolderValid("") === false)

  check("settingsQueueRelists: folder change the list",
    Model.settingsQueueRelists(["appimages_default_folder=/opt/apps"]) === true
    && Model.settingsQueueRelists(["update_check_enabled=false"]) === false
    && Model.settingsQueueRelists([]) === false)

  check("settingsQueueRefreshesNames: version toggle rewrites the entries",
    Model.settingsQueueRefreshesNames(["include_version_in_menu=true"]) === true
    && Model.settingsQueueRefreshesNames(["appimages_default_folder=/opt/apps"]) === false
    && Model.settingsQueueRefreshesNames([]) === false)

  // The clean-menu document rides the folder-change save: the status line
  // names what the cleanup did. A "cleaned"/"skipped" outcome carries the
  // backend's own message; a no-op cleanup carries nothing to say.
  const cleaned = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "cleaned",
    message: "Removed 37 menu entries.",
    removed: [{ path: "/x/a.desktop", name: "A", kind: "plugin",
                reason: "outside-managed-folder", icon_deleted: true,
                record_deleted: true }],
    kept: [], skipped: [], icons: []
  }))
  check("cleanMenuStatus: a removal names it",
    cleaned.ok === true && cleaned.result === "cleaned"
    && Model.cleanMenuStatus(cleaned) === "Removed 37 menu entries.",
    JSON.stringify(cleaned))

  const skippedClean = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "skipped",
    message: "Skipped 1 menu entry — owned by a running update.",
    removed: [], kept: [], skipped: [{ path: "/x/a.desktop" }], icons: []
  }))
  check("cleanMenuStatus: a skipped entry names it",
    skippedClean.ok === true && skippedClean.result === "skipped"
    && Model.cleanMenuStatus(skippedClean) === "Skipped 1 menu entry — owned by a running update.",
    JSON.stringify(skippedClean))

  const nothingClean = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "nothing", message: "Nothing to clean.",
    removed: [], kept: [], skipped: [], icons: []
  }))
  check("cleanMenuStatus: a no-op cleanup says nothing",
    nothingClean.ok === true && nothingClean.result === "nothing"
    && Model.cleanMenuStatus(nothingClean) === "",
    JSON.stringify(nothingClean))

  const errored = Model.parseActionJson(JSON.stringify({
    schema_version: 1, result: "error", error: "cannot read the managed folder"
  }))
  check("cleanMenuStatus: an error document says nothing",
    errored.ok === false && Model.cleanMenuStatus(errored) === "",
    JSON.stringify(errored))

  const revisionAfterFirst = Model.state.settingsRevision
  Model.applySettings({ enabled: false, intervalMinutes: 60, delayMinutes: 0 })
  check("applySettings bumps revision", Model.state.settingsRevision === revisionAfterFirst + 1
    && Model.state.settings.enabled === false)

  // ---- F9: update-source manager metadata (settings UI contract) -----------------
  const expectedManagerKeys = {
    StaticFileUpdater: ["url"],
    LatestStaticUpdater: ["homepage", "pattern"],
    GithubUpdater: ["repo", "repo_filename", "allow_prereleases"],
    GitlabUpdater: ["repo_url", "repo_filename"],
    CodebergUpdater: ["repo", "repo_filename", "allow_prereleases"],
    ForgejoUpdater: ["repo_url", "repo_filename", "allow_prereleases"]
  }
  let managersOk = Model.MANAGERS.length === Object.keys(expectedManagerKeys).length
  for (const mgr of Model.MANAGERS) {
    if (!mgr.name || !mgr.labelKey || Model.strings[mgr.labelKey] === undefined) managersOk = false
    const keys = mgr.fields.map((f) => f.key)
    if (JSON.stringify(keys) !== JSON.stringify(expectedManagerKeys[mgr.name])) managersOk = false
    if (!mgr.fields.every((f) => f.type === "string" || f.type === "bool")) managersOk = false
  }
  check("MANAGERS match contract", managersOk)
  const byName = Model.managersByName()
  check("managersByName", byName.GithubUpdater.fields.length === 3
    && byName.StaticFileUpdater.fields[0].key === "url")
  check("fieldLabel", Model.fieldLabel("allow_prereleases") === "Allow prereleases"
    && Model.fieldLabel("mystery_key") === "mystery_key")

  // ---- M2: --update / --set-update-source outcomes -------------------------------
  // Real capture: the nvim install (custom StaticFileUpdater over its embedded
  // source) updated against a local server serving the same release padded —
  // same current version, bytes differ.
  const updatedDoc = Model.parseActionJson(cap("update-updated.json"))
  check("update updated result", updatedDoc.ok === true && updatedDoc.result === "updated")
  check("update updated app mapped", updatedDoc.app && updatedDoc.app.id === "neovim.desktop"
    && updatedDoc.app.version === "v0.11.3" && updatedDoc.app.updateVersion === "")
  check("update downloaded bytes", Backend.parseJson(cap("update-updated.json")).downloaded_bytes
    === 10996235)

  const upToDateDoc = Model.parseActionJson(cap("update-up-to-date.json"))
  check("update up-to-date passthrough", upToDateDoc.ok === true && upToDateDoc.result === "up-to-date")
  check("update up-to-date rechecked source", upToDateDoc.app && upToDateDoc.app.manager === "StaticFileUpdater"
    && upToDateDoc.app.downloadSize === 10996235)

  const skippedDoc = Model.parseActionJson(cap("update-skipped-running.json"))
  check("update skipped-running passthrough", skippedDoc.ok === true
    && skippedDoc.result === "skipped-running" && skippedDoc.message.includes("running"))
  check("update skipped-running app mapped", skippedDoc.app
    && skippedDoc.app.id === "neovim.desktop" && skippedDoc.app.running === true)

  const setSourceDoc = Model.parseActionJson(cap("set-source.json"))
  check("set-source passthrough", setSourceDoc.ok === true && setSourceDoc.result === "set"
    && setSourceDoc.app.manager === "StaticFileUpdater" && setSourceDoc.app.downloadSize === 0)

  const unsetSourceDoc = Model.parseActionJson(cap("unset-source.json"))
  check("unset-source passthrough", unsetSourceDoc.ok === true && unsetSourceDoc.result === "unset"
    && unsetSourceDoc.app.manager === "" && unsetSourceDoc.app.downloadSize === 0)
}
