# CONTRACT.md — Backend CLI contract for `backend/main.py`

> Stable interface between the QML frontend (Quickshell `Process`) and the
> Python backend. The QML layer must only rely on what is documented here.
>
> Backend derived from GearLever (c) mijorus, GPL-3.0.

## Invocation

```sh
python3 <plugin_dir>/backend/main.py [OPTION]...
```

- Runtime: Python 3, **standard library only** (no third-party packages).
- External tools: none required for AppImage handling. `unsquashfs` /
  `bsdtar` are used as optional fallbacks for exotic squashfs compressions;
  `zstd` CLI is used only on Python < 3.14 for zstd-compressed AppImages;
  `update-desktop-database` and `ps` are called best-effort and failures are
  ignored. `notify-send` is used best-effort by `--fetch-updates` only
  (a missing binary just means no notification, never a failure), and
  `ldconfig -p` is used best-effort by `--list-installed` only (a missing
  binary or a non-zero exit just degrades the fuse2 probe to the library
  directory globs — never a failure). `gdbus` and `zenity` are probed and
  used by `--pick-file` only (a missing binary is a typed `unavailable`
  result, never a failure).
- The AppImage is **never executed** (metadata is read with a built-in
  squashfs reader; updates download and re-integrate the new file).
- `APPETIZER_DEBUG=1` enables debug logging (stderr), including
  `--update` download progress.

## Output purity

- With `--json`, **stdout contains exactly one JSON document** and nothing
  else (single trailing newline). All logging and human-readable text goes
  to stderr.
- Without `--json`, human-readable output goes to stdout, errors to stderr.

## Commands

### `--list-installed [--json]`

Lists integrated apps. Plain text (name, version, path) or JSON. Runs the
janitor sweep first (see *Document lifecycle* under `--update --async`)
— best-effort, it can never fail the listing.

For every app an update source is resolved **locally** (the per-app config
in `apps.ini`, else the AppImage's embedded `.upd_info` ELF section — no
network access), so `manager` / `embedded_source` are filled. An app whose
source comes from the embedded string reports `embedded_source: true` and
the routed manager name (e.g. `GithubUpdater` for a `gh-releases-zsync|...`
string). `available_version` / `download_size` stay `null` here; only
`--list-updates` populates them.

The pending verdict is the backend's durable record of the last check
(`updates-state.json`, see *Filesystem layout*), not something this call
recomputes: the listing reads the record once per invocation and reports
`pending_update` / `pending_version` / `pending_installable` per app. That
record is the single owner of the row's marker, the bar badge count and
the Update button, so all three agree with the last real check instead of
disappearing with the next 10 s poll, and they survive a shell restart.
An app the last check found up to date reports `pending_update: false`; an
app whose check failed keeps its last known verdict (issue #43's rule).

**Icon display gate (additive `icon_safe`, tickets #62/#63).** Each app
object also carries `icon_safe: {"png": bool, "svg": bool} | null`: one
key per EXISTING candidate (`<managed>/.icons/<stem>.png`, then `.svg` —
`<stem>` is the `.desktop` entry's basename without extension, the
desktop id, NOT the AppImage file's name — a candidate that does not
exist gets no key), true only when the CURRENT sanitiser
(`icon.sanitize_icon`, `SANITIZER_VERSION`) proved that exact file — via the persisted per-file
verdict registry (`sanitized-icons.json`, see *Filesystem layout*) or a
fresh verification that may rewrite the file. Per-candidate since #63:
a .png that is verdict-safe but fails to DECODE makes the row's `Image`
fall through to the next candidate, so the row loads only the candidates
whose OWN verdict is true — the safe png never vouches for the svg. No
icon file at all, or a non-object `icon_safe` (an older backend),
reports `null`. The listing is the proof, and it never relaxes the sweep:
a file that cannot be sanitised reports `false` for its key and stays on
disk (deletion belongs to the sweep). **The panel row renders its built-in
glyph unless the candidate's own verdict is exactly true** — the row's
decoder never opens `.icons/<stem>.{png,svg}` unproved (not during a
throttle window, not after an interrupted sweep, not past the sweep's
file cap, not after a failed atomic rewrite). **Accepted residual:** the
LAUNCHER grid decodes the same file through the `.desktop` entry's `Icon=`
path (provider_install) without this gate; there it is covered only by the
async sweep — scoping the gate to the panel row is deliberate, since the
launcher's icon choice is not ours to override.

The fast path's trust boundary is the file identity it records:
`(SANITIZER_VERSION, size, mtime_ns)`. A writer who replaces the content
and restores `utimes` afterwards defeats the size/mtime check — out of
scope by construction: that is a same-user process that already owns the
whole state dir the registry lives in.

**Sanitiser version 3 (ticket #63).** The PNG path validates every IHDR
field a conforming decoder checks: compression method and filter method
must both be 0, interlace 0 or 1, and the (colour type, bit depth) pair
must be on the PNG spec's table (colour 0 → 1/2/4/8/16; 2 → 8/16;
3 → 1/2/4/8; 4 → 8/16; 6 → 8/16; other colour types were already
refused). A PLTE is required exactly for colour type 3. An IHDR a
decoder would reject is refused instead of re-emitted — re-emitting it
just moved the decode failure into the row, which then fell through to
the next, otherwise-unverified candidate. The verdict change bumped
`SANITIZER_VERSION` to 3, so v2 registry entries and the v2 sweep marker
force one re-verification / re-sweep respectively (no migration code).

The listing is desktop-driven: a record in `apps.ini` whose `.desktop` file
is gone is **not** listed as installed. It is logged on stderr instead
(`stale integration record: the desktop file <path> is gone; orphaned
AppImage: <path> (remove it with --remove <desktop id>)`), so the user can
reclaim the file — the record itself is removed only on an explicit
`--remove <desktop id> --yes`.

`running` and `running_pids` are computed per app from the same process
view and by the same identity rule (Process identity under Security
model), so the two keys of one object can never disagree about what is
ours: `running: true` with `running_pids: 0` means the `fuse.*` mount is
still attributed to the file while no process of ours answers —
`running_pids` is display-only and no command ever reads it back.

**`runtime` block (fuse2).** Every successful JSON envelope also carries an
additive `runtime` block: `{"fuse2": <state>}` with exactly one of

| State | Meaning |
|---|---|
| `present` | the `libfuse.so.2` shared object was found (type-2 AppImages can launch) |
| `missing` | the probe ran to a decision and the library is absent |
| `unknown` | the probe could not decide (see below) — never an error |

The probe is best-effort and cheap (one linker-cache read + a few globs,
once per call, never per app). Signal order: the dynamic-linker cache
(`ldconfig -p`) first — a `libfuse.so.2` entry is decisive; otherwise the
standard library directories (`lib/x86_64-linux-gnu`, `lib64`, `lib` under
`/`, `/usr`, `/usr/local`) are globbed for `libfuse.so.2*` — a hit is
decisive too (even when the cache phase failed). No glob hit after a
*successful* cache read reports `missing`; a failed cache phase (binary
absent, non-zero exit) with no glob hit reports `unknown`. Probing never
errors the call: the block is always present and any unexpected probe
failure is logged and reported as `unknown`. Consumers must treat
`unknown` as "no claim" (no fuse2 hint may be shown unless the state is
exactly `missing`).

### `--integrate <path> [--yes] [--replace] [--json]`

Integrates an AppImage: extracts the `.desktop` entry + icon from the
embedded squashfs, copies the AppImage to the managed folder (chmod 755),
writes the desktop entry and icon, then **moves** (deletes) the original
file — a file that landed in the folder this way is the permanent one.

After a successful install (and only then — nothing is verified on the
already-integrated or failed path), the plugin runs the same icon pass
`--clean-menu` runs: every plugin-owned entry is verified against its
AppImage, and the per-entry verdicts ride the JSON document under
`icons` (plain mode carries a short `icons:` line plus one `!` line per
check failure). No user action, no prompts — see the JSON example below.

- `--yes` is **required** with `--json` (no interactive prompts), otherwise
  exit code 2.
- Integrating a file whose content already matches **an app a desktop
  entry backs** prints `already-integrated` and exits 0 (nothing
  is changed). A bare file left in the managed folder that no desktop entry
  backs (a removal leftover, an orphaned record, or the file the user
  re-picked) is NOT integrated: it installs normally, so a removed app can
  always be added back.
- Name conflict (same app, different content): default keeps both — the
  second copy gets a version-suffixed filename and a `Name (version)`
  desktop name when `include_version_in_menu` is on (GearLever behaviour,
  off by default). `--replace` overwrites the existing installation in
  place instead.

`<path>` may also be an **https URL**. The URL is classified (first match
wins) and routed to a download/verify path; after a successful install the
matching per-app update source is auto-populated in `apps.ini` (an existing
source is **never overwritten** — a manual `--set-update-source` choice
wins):

| # | URL form | Download | Digest | Auto-source |
|---|---|---|---|---|
| 1 | `github.com/<o>/<r>/releases/download/<tag>/<f>` | asset | `sha256:` **required** (GitHub API) | `GithubUpdater {repo, repo_filename, allow_prereleases=false}` |
| 2 | any host, path ends `.zsync` | control file's target | `SHA-1:` from the control file when present | `StaticFileUpdater {url: <the .zsync url>}` |
| 3 | host `gitlab.com` | GitLab release API asset | none (reduced) | `GitlabUpdater {repo_url, repo_filename}` |
| 4 | host `codeberg.org` | Gitea API on codeberg.org | none (reduced) | `CodebergUpdater {repo, repo_filename, allow_prereleases=false}` |
| 5 | other host, `/releases/download/<tag>/<f>` | Gitea API at that host | none (reduced) | `ForgejoUpdater {repo_url, repo_filename, allow_prereleases=false}` |
| 6 | anything else (plain https URL) | the pasted URL | none (reduced) | `StaticFileUpdater {url: <the pasted url>}` |

`repo_filename` is the asset filename with the release's version (tag minus
a leading `v`) rewritten to a `*` glob, so a future release still matches;
if the version isn't in the name the exact filename is kept (`GithubUpdater`
case included).

**Version of a URL integrate (v0.9.4).** `X-AppImage-Version` is the only
version source, and real AppImages ship without it (Terax, OpenTypeless).
When the downloaded image states no version of its own, the **release tag**
the URL names (cases 1 and 3–5 — from the URL itself or the release API;
never invented for cases 2 and 6) is recorded as the app's version: it is
written to the installed desktop entry's `X-AppImage-Version` (and, when
`include_version_in_menu` is on, to the keep-both `Name (version)`
suffix) by `provider.apply_release_version`, so
the app is listed with the release it actually is instead of with no
version at all. An image that states its own `X-AppImage-Version` always
wins. `--update` does the same with the tag of the release its manager just
downloaded (`provider.update_from_url`), which also repairs an install made
by an older version of the plugin.

**Re-integrating an already-installed URL (v0.9.5).** `already-integrated`
still installs nothing, but when the URL names a tag and the installed
desktop entry states no `X-AppImage-Version`, that tag is written into the
installed entry (`provider.apply_version_to_installed`) — metadata only, the
AppImage is untouched — together with a repair of a leftover GearLever md5
suffix in the display name (`Terax (77efdf)` → `Terax`). This is the only
way an install made before v0.9.4 gains its version without a newer release
to update to, and the `app` object in the `already-integrated` document
reports the resulting name/version. An entry that already has a version is
never touched, so the call stays idempotent.

**Relaxed digest rule (deliberate deviation, `--integrate <url>` only).**
For the verbs in this section a cryptographic digest is verified whenever
the source publishes one — GitHub `sha256:` (required) and a `.zsync`
`SHA-1:` line are **not weakened** — but a URL is **never refused merely
because no digest exists**. In that case the artifact is downloaded, then
accepted only if it passes the AppImage magic-byte check and its byte count
equals the advertised size when one is known (release-API `size`; an HTTP
`Content-Length` short body already fails inside the transport), and a
WARNING records that assurance was reduced. If the release-API lookup for
cases 3–5 fails (404/network) the pasted URL is installed as a case-6
static source instead of erroring. **`--update` and the update managers are
unaffected**: they keep the strict mandatory-digest policy below, and the
auto-populated cases 3–5 sources therefore still refuse to install updates.

**Progress stream (`--integrate <url> --json`, ticket #58).** The command
is no longer silent for the whole transfer: it emits one JSON object per
line on stdout **ahead of** the single result document, which is unchanged
and still last. The stream shape is additive:

    {"schema_version": 1, "event": "progress", "phase": "downloading",
     "bytes": <n>, "total": <n|0>}   while the transfer runs
    {"event": "progress", "phase": "verifying"}   once the bytes land
    {"event": "progress", "phase": "installing"}  before the install
    <the existing result document>   unchanged, last

Downloading documents fire only on percent changes of the declared
Content-Length (plus the phase transitions), so a ten-minute transfer is a
few hundred lines; every line is flushed when written. `total` is `0` when
the server sends no Content-Length — `bytes` is still reported (every
32 MiB, since there is no length to divide into percent steps). A caller
that reads only the last line keeps working, and unknown `event` values
must be ignored. The `verifying` event is emitted once the fetch returns
and covers the post-download processing (extraction/metadata); the digest
check itself has already completed inside the fetch. A plain (non-`--json`)
integrate keeps its human output
exactly, and a failing `--json` run still ends with a well-formed error
document after any progress lines. A local-file integrate emits no progress
(there is no transfer); the phases exist only for a URL integrate.

### `--preview-integrate <path-or-url> [--json]`

The offline pre-install preview document: what `--integrate` would do,
without installing, downloading or executing anything. Read-only and
**advisory** — the integrate command remains the single authority and
re-classifies/re-verifies at its own runtime (a file can change between
preview and confirm; nothing is cached or trusted across the two).

- **Zero network**: classification is by URL shape (the exact classifier
  of `--integrate <url>`, first match wins, same source `kind` values)
  and no request is ever made — release metadata, digests and `.zsync`
  control files are only fetched at integrate time. Fully usable offline.
- **The AppImage is never executed.** For local files the embedded
  desktop entry is read in place (stdlib squashfs reader, bounded by the
  same superblock quotas extraction uses, nothing written to disk).
- A missing path, a non-regular file, a non-AppImage file and a
  non-https `scheme://` URL (integrate's egress policy) produce the
  typed error document (exit 1).
- Read-only, so `--json` does **not** require `--yes` here.
- `--json` is the only option this verb takes: any other
  `--`-prefixed argument is a usage error (exit 2), never ignored.

Verification matrix — what integrate WILL verify, so a source that
installs without a publisher-attested digest says so before the
download starts:

| source `kind` | `verification.method` | `reduced_assurance` |
|---|---|---|
| `local` | `none` | `false` — no download; the AppImage magic-byte check only |
| `github` | `sha256` | `false` — API digest mandatory at integrate time |
| `zsync` | `zsync-sha1` | `false` — SHA-1 when the control file publishes one, else the reduced checks; the control file is only readable at integrate time |
| `gitlab` / `codeberg` / `forgejo` / `static` | `none` | `true` — reduced assurance |

The `method` vocabulary is the same one `<app>.verification` uses, and each
entry also names the fetch `policy` it will run under (`reduced`, or `null`
when nothing is fetched) — see Fetch policies.

Flags: `already_integrated` is true when the file's content already
matches an app a desktop entry backs (integrate would print
`already-integrated` and change nothing; `destination.path` is then the
installed file itself). A file that merely sits in the managed folder
without a desktop entry backing it — a removal leftover or the very file
the user re-picked — is not integrated and previews as a normal install.
`name_conflict` is true when another version of the same app is installed
(integrate keeps both — the derived `destination` already carries the
version-suffixed, non-clobbering file name — or replaces it with
`--replace`).

Plain text (no `--json`): a short human-readable preview block.

The document schema is under "JSON schemas" below; keys are additive
within `schema_version` 1 (same policy as `exec_arguments`).

### `--remove <target> [--yes] [--delete] [--json]`

Refused while an update job for that app is active — exit 1,
`<path> is being updated by a running job (pid <pid>); refusing to remove
it`. Removing the file under a job that is about to replace it would leave
the job installing a file with no installation record.

Removes an integrated app. `<target>` is resolved in this order:

1. exact AppImage file path (e.g. `~/Applications/neovim.appimage`)
2. desktop id, with or without `.desktop` (e.g. `neovim` or `neovim.desktop`)
3. desktop `Name`, case-insensitive (e.g. `Neovim (v0.11.3)`)
4. the desktop id of a **stale record** — an `apps.ini` record whose
   `.desktop` file is gone (see `--list-installed`)

The AppImage, its `.desktop` file and its icon are moved to the FreeDesktop
trash (`$XDG_DATA_HOME/Trash`); `--delete` removes them permanently instead.
Per-app config entries (including the update source) are deleted either way.
**All commands taking a `<target>` use this same resolution order.**

Nothing is ever removed automatically: a stale record is only cleaned up
when the user asks for it explicitly (`--remove <desktop id> --yes`).

The guard asks the update **claim** (the `flock` on that app's job log), not
just the job document: a synchronous `--update` holds the claim for the whole
download-and-replace window without ever writing a document, so a
document-only guard would let a removal uninstall the file the updater is
about to replace, and `commit_install` would then resurrect the app after it
was reported removed.

### Duplicate menu-entry scan (additive)

Every mutation verb — `--integrate`, `--remove`, `--update`, `--sync`
(and the terminal `done` job document of an async update) — ends its success
document with an **additive `duplicates` key**: a scan of the user's
desktop-entry pool for duplicate menu entries, so a scan runs at the moment
the user is most likely to have created the duplicates (by integrating an
AppImage, removing one, or updating one).

**Scope.** Only AppImage-derived entries are considered: an entry whose
`TryExec` or `Exec` carries an `.appimage` path, or which carries an
`X-AppImage-Name` key (any entry that is not AppImage-derived is ignored —
the panel never deletes or reports on a foreign entry). `.desktop` files
that cannot be read at all are counted in `skipped` (never fatal); an
unreadable applications directory makes the standalone verb an operation
error but leaves the mutation path quiet.

**Duplicate criteria.** Entries whose display `Name` are equal (case-insensitive,
whitespace-collapsed) **or** whose AppImage target are equal (same resolved
`.appimage` path, tilde-expanded and made absolute) are grouped together.
Version-suffixed names are distinct keys and never flag each other: `Name`
`Foo (v1.0)` and `Foo (v2.0)` are not duplicates (they coexist by design).
A group's reason reports the union of both keys, from `same-name` /
`same-target` / `same-name+same-target` (all entries share both keys) or
`mixed`.

**Report, never delete.** The scan never deletes or modifies anything.
An empty scan (nothing found, or nothing to consider) reports
`result: "clean"`; a non-empty scan reports `result: "duplicates"` with the
groups. The QML layer surfaces the verdict (a card plus one notification
when an async update lands a release with duplicates) and offers **per-entry
removal** through `--remove-duplicate` — the human picks which entry to
drop; a group is never removed wholesale.

**Managed folder.** The plugin manages exactly the configured
`appimages_default_folder`. Entries whose resolved `.appimage` target lives
outside that folder are reported in an additive `outside_managed_folder`
list (not in the groups) and count toward `result: "duplicates"` — but an
entry whose target cannot be resolved is never treated as out-of-folder:
containment must be proven, never guessed. The list also holds entries that
are in a duplicate group, so every flagged entry is visible in exactly one
place per list.

The scan rides the mutation's **own** JSON document (an additive key,
`schema_version` stays 1) — the mutation verbs do not get a second scan,
and `--verify-menu-entries` is the standalone form of the same scan.

### `--verify-menu-entries [--json]`

The pure scan: no side effects of any kind. Output is the same document
shape the mutation documents carry:

```json
{"schema_version": 1, "result": "clean" | "duplicates", "checked": <int>, "skipped": [{"path": "<abs>", "error": "<message>"}], "duplicates": [{"reason": "same-name" | "same-target" | "same-name+same-target" | "mixed", "name": "<group name>", "execTarget": "<resolved .appimage path>", "entries": [{"path": "<abs>", "name": "<display name>", "execTarget": "<resolved .appimage path>", "kind": "plugin" | "user"}]}], "outside_managed_folder": [{"path": "<abs>", "name": "<display name>", "execTarget": "<resolved .appimage path>", "kind": "plugin" | "user"}]}
```

- `checked` is the number of readable AppImage-derived entries considered.
- `skipped` is the list of AppImage-derived entries that could not be read
  (kept with their error so a broken file is visible, never fatal).
- `duplicates` is an empty list on a clean scan; each entry carries
  `reason` / `name` / `execTarget` / `entries`. Each entry's `kind` is
  `plugin` when the entry is owned by an integration record (or carries
  the plugin's marker, `X-AppImage-Name`, or the plugin's `main.py` path)
  and `user` otherwise. Entries are sorted by path; groups are sorted by
  exec target (then name, then first entry path).
- `outside_managed_folder` is an empty list on a clean scan; each entry
  carries `path` / `name` / `execTarget` / `kind` (the same shapes as a
  group entry) and is an entry whose resolved `.appimage` target lives
  outside the managed folder. The list may include entries that are also
  in a duplicate group; the verdict is `duplicates` whenever either list
  is non-empty.
- An applications directory that does not exist at all reports a clean
  empty scan (`checked: 0`, both lists empty); a directory that exists
  but is not readable is a typed operation error (exit 1, JSON error
  document).
- Plain text (no `--json`): the counts, one block per group — the
  group's display name (or reason) and one line per entry — then one
  block per out-of-folder entry, then the skipped entries.

### `--remove-duplicate <target> [--yes] [--delete] [--json]`

Trashes exactly one entry the scan reported. `<target>` is the entry's
absolute `.desktop` path, its desktop id (with or without `.desktop`), or
its display name (case-insensitive) of a scan-reported entry. Removal is
exactly:

1. the `.desktop` file itself — always;
2. for a plugin-owned entry (one carrying `X-AppImage-Name`, an
   `apps.ini` record whose `desktop_file_path` resolves to it, or an
   AppImage inside the managed folder): the plugin-owned icon the entry
   points at (the recorded `icon_path`, or any `.icons/` candidate with a
   matching stem) and the entry's `apps.ini` record, when one exists;

and **nothing else** — never the AppImage file, never the group's other
entries, never any unrelated record. `--delete` removes the files
permanently instead of trashes them (irreversible).

Refused (nothing is deleted, exit 1, JSON error document) while a live
update job owns a plugin-owned entry — the same refusal `--remove` makes,
so a remove can never land under a job that is about to replace the file.
An interactive terminal is offered the same two-click-style confirmation
as `--remove` (`--yes` / `-y` or `--json` skips it); `--json` without
`--yes` is a usage error (exit 2).

Plain text (no `--json`): one line naming the removed entry. The JSON
document carries `result: "removed"`, the `entry` (path / name / kind),
`removed` (the files that were actually trashed), `icon_deleted` and
`record_deleted` (true only when the action actually happened — an icon
that could not be removed or is missing leaves `icon_deleted` false, and
same for `record_deleted`).

### `--clean-menu [--yes] [--delete] [--json]`

Deletes stale and duplicate AppImage menu entries, verifies every
plugin-owned entry still has its icon, and re-points every plugin-owned
entry whose Exec references a stale plugin backend at the current one.
No positional arguments are accepted — the scan decides what goes.

- **Stale**: the entry's resolved `.appimage` target is missing on disk.
  An entry whose target cannot be resolved is never treated as stale —
  staleness must be proven, not guessed.
- **Duplicate**: the entry is in a same-name/same-target group (same
  semantics as `--verify-menu-entries`) and is not the keeper. A group
  keeps exactly one entry — a live entry carrying an `apps.ini` record
  inside the managed folder, else a live entry inside the managed folder;
  a group with no live, in-folder entry is deleted whole.
- **Out-of-folder**: the entry's resolved `.appimage` target lives outside
  the managed folder — the plugin manages only the managed folder, so
  these entries are never removed whatever else the scan knows about them.
  They are reported (in the scan and, for grouped entries, in `kept` with
  reason `not-managed`) but never deleted. The AppImage file itself is
  never touched.

Removal uses the same surgical rules as `--remove-duplicate`: the
`.desktop` file always; plugin-owned entries also lose their plugin-owned
icon, and their `apps.ini` record when one exists. The AppImage itself is
never touched, and out-of-scope or unreadable entries are never removed.
`--delete` removes the files permanently instead of trashes them
(irreversible).

Entries a live update job owns are **skipped**, not removed: the
plugin-owned half of `--remove`'s job refusal is applied (a live job or a
held claim); entries whose ownership cannot be proven carry no claim and
are never refused.

The settings card calls this verb when `appimages_default_folder` changes:
the menu follows the folder the setting now names — every entry whose
target is outside the new folder is reported but never removed (the
plugin manages only the folder itself), the remaining entries are
verified and re-pointed, and the listing is re-read afterwards.

The same refusal applies to icon verification: an entry a live update job
owns is reported with verdict `skipped-update` and is never touched.

#### Icon verification

Every plugin-owned entry is checked for its icon — the
`.icons/<desktop-id-stem>.<ext>` file the install path writes — and
repaired when missing or refused. An entry is plugin-owned when it
carries an `apps.ini` record or when its resolved `.appimage` target
lives inside the managed folder, however it was installed (integrated by
the plugin, or hand-placed). An entry whose ownership cannot be proven —
no record and no provable in-folder target — is never touched.

- A usable retained icon (proven by the same gate the panel uses,
  `icon.sanitize_icon`) is kept: its `.desktop` is re-pointed at it when
  the entry names something else, and `apps.ini`'s `icon_path` is kept
  truthful. Verdict `linked` (re-pointed) or `present` (already correct).
- A missing or refused icon is restored byte-for-byte from the AppImage
  (`extractor.read_icon_in_place` — same extraction, same sanitizer, same
  `.svg`/`.png` extension rule as the install path). The `.icons/<stem>.<ext>`
  file is written atomically (0o644), stale sibling `.png`/`.svg`/`.xpm`
  files of the same stem are removed, the `.desktop` `Icon=` key is
  re-written to the restored file when it names something else, and
  `apps.ini`'s `icon_path` is updated. Verdict `restored`.
- An AppImage that carries no icon is reported with verdict
  `no-icon-in-appimage`; when the `.desktop` still points at a missing
  plugin-owned icon it is re-pointed at `applications-other` and the
  record's `icon_path` is cleared, so the menu shows an honest entry.
- A hand-set `Icon=` (any value that is not a plugin-owned path and not
  the generic `applications-other` fallback) is the user's business:
  it is never managed, never rewritten, and the record is never
  repointed — a stale recorded `icon_path` is left as-is so removal never
  deletes a user-owned file. Verdict `present`, `icon_file` = the hand-set
  value. One exception: a hand-set path whose file no longer exists is a
  broken choice, not a deliberate one — it is repaired exactly like a
  missing plugin-owned icon (restored or re-pointed, the record updated).
  Theme names (`nvim`, `applications-other`) are never reported as
  missing — they are theme lookups, not file references.
- An entry whose ownership cannot be proven (no `apps.ini` record and
  no resolved `.appimage` target inside the managed folder, e.g. a bare
  `X-AppImage-Name` marker with no target) is reported with verdict
  `skipped-user` and never touched — no `.icons` file created, no
  `.desktop` rewritten.
- Entries the scan is removing in this same run are reported with
  verdict `skipped-removed` and never touched.
- The AppImage file itself is never modified.

Verdicts per entry: `present` / `linked` / `restored` /
`no-icon-in-appimage` / `skipped-update` / `skipped-user` /
`skipped-removed` / `error`. Icon verification writes nothing to the
user's display during planning; the record-only bookkeeping action
(repointed `apps.ini` `icon_path` when the `.desktop` and icon are already
correct) is applied silently even when nothing else changed. `.desktop`
entries are rewritten via a `DesktopEntry` round-trip (every other key
preserved) and only when the current value differs from the wanted one.

#### Entry-point re-point

Every plugin-owned entry is checked for a stale entry point: an `Exec=`
that parses as the entry-point shape (the ONE launch builder's output)
but names a backend directory other than the current one — the plugin was
renamed or moved after the entry was written, so the entry launches a
dead backend. The stale `Exec=` is rebuilt from the current backend
through the same launch builder, keeping the entry's own env variables,
arguments and image path, and the record's `launch_backend_dir` is kept
truthful when a record exists.

- A non-entry-point `Exec=` (a legacy raw-image `Exec=`, or a hand-written
  one) names no backend at all — it is never re-pointed. Verdict `present`.
- An entry whose Exec already names the current backend and whose backend
  script exists is left byte-identical. Verdict `present`.
- Every `[Desktop Action]` `Exec=` that parses as a stale entry point is
  re-pointed the same way — no env prefix, matching the install path — and
  is rewritten only when it differs. Raw or hand-written action Execs
  are left alone.
- Every other key — main section and actions — is preserved byte for byte
  via a `DesktopEntry` round-trip.
- Entries the scan is removing in this run are reported with verdict
  `skipped-removed` and never touched; entries a live update job owns
  carry verdict `skipped-update` (the same refusal as removal and icon
  verification); entries whose ownership cannot be proven (no record and
  no provable in-folder target) carry `skipped-user`.
- Entries carrying no `apps.ini` record but whose AppImage is inside the
  managed folder are plugin-owned (the folder rule) and re-pointed.

Verdicts per entry: `repaired` / `present` / `skipped-removed` /
`skipped-update` / `skipped-user` / `error`.

`--json` requires `--yes` (no interactive prompts), exit 2 otherwise.
Without `--yes`, an interactive terminal is offered one confirmation
listing the to-remove entries, the icons to restore or re-point, the kept
keeper count and the skipped count (`y/N`, `--delete` adds "This action is
irreversible"); a declined confirmation exits 0 with `Cancelled.`

Exit codes:

- `cleaned` — at least one entry was removed and/or at least one icon
  was restored/re-pointed and/or at least one entry was re-pointed at the
  current backend (`removed` lists the per-entry results: `path` / `name` /
  `kind` / `reason` (`stale` or `duplicate`) /
  `icon_deleted` / `record_deleted`; `icons` lists the per-entry verdicts —
  see below; `entries` lists the entry-point verdicts).
- `nothing` — nothing was removed and no planned icon change applied and
  no entry re-pointed (empty `removed`, no `restored`/`linked` verdicts,
  no fallback-re-pointed `no-icon-in-appimage` verdict, no `repaired`
  entry verdicts).
- `skipped` — nothing was removed and no icons changed, but at least one
  entry is owned by a running update (non-empty `skipped` or an icon-phase
  `skipped-update` verdict, empty `removed`).
- Exit 1, error document — removal failed for every selected entry.
- Exit 2 — usage error (`--json` without `--yes`, or a positional
  argument).

The JSON document also carries `kept` (the duplicate-group keepers, each
with `reason: "duplicate-keeper"`), `skipped` (`path` / `name` / `kind` /
`error`), `failed` (same shape), the additive `duplicates` scan verdict
(same as every mutation) and the additive `icons` and `entries` lists. A
permanent removal additionally carries `deleted_permanently: true`.

`icons` is one record per scanned entry (also the user entries, so the
document is self-contained), each with:

- `desktop_file_path` — absolute `.desktop` path.
- `name` — the entry's display name.
- `stem` — the `.desktop` basename (the desktop id).
- `verdict` — `present` / `linked` / `restored` / `no-icon-in-appimage` /
  `skipped-update` / `skipped-user` / `skipped-removed` / `error`.
- `icon_file` — the file the entry should reference (the retained icon,
  the restored icon, or the hand-set value); empty when there is nothing
  usable (`no-icon-in-appimage`, `skipped-user`, `skipped-removed`, or
  the `error` verdict).
- `error` — empty, or the reason (an unreadable AppImage, a missing
  AppImage, a job refusal message, ...).

A failed icon application flips the verdict to `error` in place;
`error` carries the message.

`entries` is one record per scanned entry (the same discipline as `icons`),
each with:

- `desktop_file_path` — absolute `.desktop` path.
- `name` — the entry's display name.
- `stem` — the `.desktop` basename (the desktop id).
- `backend_dir` — the backend directory the Exec names after a re-point
  (the current one), or the stale one it was re-pointed from, or empty.
- `verdict` — `repaired` / `present` / `skipped-removed` / `skipped-update` /
  `skipped-user` / `error`.
- `error` — empty, or the reason (a refusal message, an unreadable entry,
  a failed re-point, ...).

A failed re-point flips the verdict to `error` in place; `error` carries
the message.

Plain text (no `--json`): the `cleaned` / `nothing` / `skipped` message,
then one `removed <path>  (<reason>)` line per removed entry, plus the
skipped and failed blocks and the icon error/skip lines and the entry
error lines.

**Progress stream (`--clean-menu --json`).** The command emits one JSON
object per line on stdout **ahead of** the single result document, which
is unchanged and still last. The stream is additive and exists only under
`--json`:

    {"schema_version": 1, "event": "progress", "phase": "cleaning",
     "name": <app name>}   before each entry is removed, an orphan icon is
                           re-applied, or an entry-point repair is applied
    <the existing result document>   unchanged, last

The line is emitted immediately before the work, so a caller that reads
only the last line keeps working; `name` rides when the line has one (the
AppImage's embedded Name, else its basename) and every line is flushed
when written. Unknown `event` values must be ignored. A plain (non-`--json`)
run emits no progress lines.

### `--refresh-menu-names [--json]`

Rewrites every installed menu entry's `Name` to match the
`include_version_in_menu` setting. No positional arguments are accepted.

- With the setting **on**: an entry that states a version (`X-AppImage-Version`
  — the only version source) carries the same ` (<version>)` suffix
  `plan_install` writes.
- With the setting **off** (the default): that suffix is stripped — and a
  stale md5-hash artifact (`Terax (77efdf)`) is stripped too — leaving the
  plain app name. Any other parenthetical is the app's own and is never
  touched (`Fake App (Beta)` stays), and a suffix that matches neither the
  entry's `X-AppImage-Version` nor the hash shape is never rewritten.
- An entry that states no version never gains a suffix — there is no
  version to show.

Only the `Name` key is touched: every other field is preserved verbatim,
`apps.ini` records are never written, and the AppImage file itself is never
touched. Entries outside the managed folder are invisible to the listing,
so they are never rewritten. An entry already matching is left byte-identical.

Exit 0 in every case — an unreadable entry is logged and skipped, like the
listing, and never fails the caller (no `--yes` and no interactive prompt;
`--json` simply changes the document shape, exactly like `--verify-menu-entries`).

Exit code 2, error document — an unknown option.

JSON document (`--json`):

```json
{
  "schema_version": 1,
  "result": "refreshed",
  "include_version_in_menu": true,
  "refreshed": [{"path": "/home/user/.local/share/applications/demo.desktop", "name": "Demo App (1.2.3)"}],
  "unchanged": 2
}
```

`result` is `refreshed` when at least one entry's `Name` changed, else
`unchanged`. Plain text prints one line: `Refreshed N menu entries to match
the version setting.` (or `Refreshed 1 menu entry ...`), or
`Menu entries already match the version setting.`

The settings card calls this verb when the version setting changes, so the
desktop menus follow the toggle immediately instead of waiting for the
next install or update.

### `--list-updates [--json]`

Checks every installed app that has an update source (custom config or
embedded `.upd_info`) for a new release. Apps without a source are skipped;
per-app errors are logged (stderr) and skipped.

- Offline (no connectivity): exit 1 — plain text prints
  `Internet connection not available` to stderr; `--json` prints the error
  document (see below).
- Plain text (real output):

  ```
  Neovim [Update available, GithubUpdater]   /home/user/Applications/neovim.appimage
  ```

  or `No updates available` (exit 0).

- JSON (real example output):

```json
{"schema_version": 1, "updates": [{"name": "Neovim (v0.11.3)", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": 10996237, "manager": "StaticFileUpdater", "embedded_source": false, "running": false, "running_pids": 0, "exec_arguments": "%F"}]}
```

Like `--fetch-updates`, a completed sweep writes the durable check
record (see *Filesystem layout*): an app whose check found a newer
release gets an entry, an app found up to date has its entry retired, and
an app whose verdict was not determinable keeps its previous entry. This
verb never announces anything — the notification belongs to
`--fetch-updates`.

**Progress stream (`--list-updates --json`).** The command emits one JSON
object per line on stdout **ahead of** the single result document, which
is unchanged and still last. The stream is additive and exists only under
`--json`:

    {"schema_version": 1, "event": "progress", "phase": "checking",
     "name": <app name>}   before each app that has an update source is checked
    <the existing result document>   unchanged, last

The line is emitted with the app it names — the embedded Name, else the
source basename — before the check runs, so a caller that reads only the
last line keeps working; every line is flushed when written. Apps without
an update source emit no line: there is nothing to say about them. The
background sweep (`--fetch-updates`, which calls the same check walk)
does not emit these lines — its caller is the service, which never
renders them. Unknown `event` values must be ignored, and a plain
(non-`--json`) run emits no progress lines.

### `--update <target> [--yes] [--keep-both] [--force] [--kill-running] [--json]`

Downloads the new release through the app's update source and installs it.
Every fetch here runs under the **strict** verification policy (see Fetch
policies): a source that cannot prove its artifact is refused before any
byte is downloaded.

- `--json` requires `--yes` (exit 2 otherwise).
- **One update per app at a time.** The claim belongs to the update
  pipeline itself, not to a caller, so a second update of the same app is
  refused identically whether it was started by the panel's background job
  or by this command: exit 1, error
  `an update is already running for <path>; refusing to start a second one`.
  The claim is an exclusive `flock` on that app's job log, released by the
  kernel when its last holder dies — never a claim file, so nothing goes
  stale. An app whose desktop id cannot name a job file claims nothing and
  updates synchronously as before.
- No update source configured: exit 1, error
  `No update method was found for this AppImage (set one with --set-update-source)`.
- App currently running (the `running` flag, `utils.is_app_running`: a
  `ps` `exe` equal to the AppImage path, or a `fuse.*` mount in
  `/proc/mounts` attributed to it — what may then actually be *signalled*
  is narrower, see Process identity under Security model), and neither
  `--force` nor `--kill-running` given: exit 0, result `skipped-running`,
  and **no process is signalled**. An interactive terminal is asked one
  `y/N` question first — the update pipeline's only interactive question,
  skipped by `--yes` or `--json`; a non-TTY (`--async`'s grandchild, a
  script) gets the result straight away with a message that names the fix:
  `... was skipped because the application is running; pass
  --kill-running to close it and update, or --force to replace it in
  place`. `--keep-both` is exempt: it installs beside the running file,
  so the guard neither asks nor skips (see its bullet below).
- **The availability check comes first.** The target is asked whether
  there is anything to install *before* any process is touched: a
  `up-to-date` target returns exit 0 with result `up-to-date`, never
  closes the app (not even with `--kill-running`), never asks the
  question and never records `force_quit`. When there *is* an update, the
  close still happens **before the download starts**, so nothing is
  ever downloaded for an app that cannot be replaced. When the check
  itself cannot run (no reachable source) the refusal needs no knowledge
  of the update, so a non-interactive, no-grant run still answers
  `skipped-running`; a granted run, or one that would ask the question,
  propagates the error instead of silently skipping.
- **`--kill-running` vs `--force`** — the two ways past that guard, and
  they differ in exactly one respect: whether the running app is closed.
  - `--kill-running` closes the app, then updates, and **never asks**:
    the flag is the consent, on a terminal as much as in a script. The
    grant is unconditional for the whole job and covers two moments: at
    job start (fail fast — nothing is downloaded for an app that cannot
    be replaced) and again immediately before the atomic replace, so a
    process relaunched during the download is closed too. Processes are
    picked by the process-identity rule (`procs.pids_for`) and signalled
    `SIGTERM` first, escalating to `SIGKILL` after a grace period
    (`procs.quit_app`). What was actually closed is recorded in the job
    document as `force_quit` (see Job documents); the sync `--json`
    result does not carry it.
  - A target that **survives** the round — another user's process, or one
    that ignores both signals — makes the update refuse rather than
    replace: exit 1, error `<path> is still running before the update
    start: process(es) <pid>, ... could not be closed; refusing to
    replace the file` (the stage is `the atomic replace` when the
    survivor appeared during the download and the pre-replace re-check
    caught it). Replacing the file under a live process while the panel
    claimed the app was closed is the failure this refuses; the pids in
    the message are the ones the user has to close by hand.
  - `--force` replaces the AppImage **while the app keeps running**, in
    place, without closing anything. Existing processes keep the old
    inode open until they exit; the file on disk is the new release
    immediately.
  - Both given: the explicit close request wins, i.e. `--kill-running`
    behaviour.
- Availability check says "definitely up to date": exit 0, result
  `up-to-date`. An indeterminate state (network error, no matching asset —
  tri-state `None`) still attempts the download, like a `True` result.
  A definite `up-to-date` also retires the app's entry in
  `updates-state.json` (see the last bullet): the pinned pending verdict
  is stale, so the row marker, the badge count and the Update button go
  away instead of waiting for the next sweep.
- Authenticity policy (v0.4.2): installation only proceeds for sources
  that expose a cryptographic digest (GitHub asset digest, zsync SHA-1
  control-file line). A source without one (plain static URL, GitLab,
  Codeberg, Forgejo) fails the download with a clear refusal message —
  exit 1, error document — even though the availability check may still
  report the update.
- `--keep-both` installs the new release next to the old one (KEEP logic,
  version-suffixed filename); default replaces in place (REPLACE, same
  filename + desktop id, so the app-menu entry stays valid). `--keep-both`
  together with `--kill-running` accepts the flag but **closes nothing**:
  the new file lands beside the running one and `os.replace` never touches
  the running app's path, so both the job-start quit and the pre-replace
  hook are skipped and the document carries no `force_quit`. The guard
  itself is skipped too — no question, no `skipped-running` — because
  nothing is replaced under the running app; without `--keep-both` the
  guard applies exactly as documented above.
- On success the app's entry in `updates-state.json` is retired (deleted),
  so its pending verdict — and with it the row marker, the badge count and
  the Update button — goes away at once, and the next `--fetch-updates`
  does not re-notify for the now-installed release. The same retirement
  runs on the definite `up-to-date` path above, because both are truths
  the pipeline proved about that app (`commands/update.py`'s
  `_retire_update_verdict`, re-exported as `cli._retire_update_verdict`;
  ticket #56 split cli.py into per-verb modules under
  backend/appetizer/commands/ — envelope helpers, integrate/preview,
  listing, checks, update, jobs, settings, urls — with cli.py keeping the
  usage text, dispatch table and main, and re-exporting every moved name
  so `appetizer.cli.<name>` stays the public import surface).

Real example output (success) — the `duplicates` key (see *Duplicate menu-
entry scan*) is **additive** and present on every mutation document:

```json
{"schema_version": 1, "result": "updated", "message": "/home/user/Applications/neovim.appimage was updated successfully", "app": {"name": "Neovim", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": null, "manager": null, "embedded_source": false, "running": false, "running_pids": 0, "exec_arguments": "%F"}, "downloaded_bytes": 10996237, "duplicates": {"result": "clean", "checked": 2, "skipped": [], "duplicates": [], "outside_managed_folder": []}}
```

Real example output (up-to-date):

```json
{"schema_version": 1, "result": "up-to-date", "app": {"name": "Neovim", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": 10996237, "manager": "StaticFileUpdater", "embedded_source": false, "running": false, "running_pids": 0, "exec_arguments": "%F"}}
```

Real example output (skipped-running, exit 0):

```json
{"schema_version": 1, "result": "skipped-running", "message": "/home/user/Applications/neovim.appimage was skipped because the application is running; pass --kill-running to close it and update, or --force to replace it in place", "app": <app>}
```

### `--update <target> --async [--yes] [--keep-both] [--force] [--kill-running] [--json]`

Runs the whole `--update` pipeline as a **detached background job** and
returns immediately.

- Same target resolution and flags as plain `--update`; `--json` still
  requires `--yes` (exit 2 otherwise).
- The app's desktop id must be usable as a job file name
  (`^[A-Za-z0-9][A-Za-z0-9._-]*$` after the `.desktop` suffix is
  stripped). A **legal** `.desktop` filename may violate that (a space, a
  non-ASCII char); plain `--update` accepts it, `--async` cannot name a
  job file for it and refuses **before any side effect** (no sweep, no
  fork) with exit 1 and the error document `<path> cannot be updated in
  the background: its desktop id <id> is not usable as a job file name
  (allowed: letters, digits, ".", "_" and "-", starting with a letter
  or digit)`.
- **Atomic claim, then the liveness check.** The parent opens the
  per-job log and takes an exclusive non-blocking `flock` on that fd
  *before* it consults any document; the claim is held by the live
  grandchild (the inherited open file description survives the `dup2`
  onto its stdout/stderr) and released by the kernel when it dies, so
  there is no claim file to go stale. A second start is thereby refused
  even when both start before either job document exists (two starts
  used to pass the active-document check and truncate/write the same
  log). If an **active** job document already exists for the app
  (liveness rule below), the command refuses too: exit 1, error document
  `an update job is already active for <desktop id> (pid <pid>); refusing
  to start a second one` (pid omitted when only the claim said so) — the
  running job's document is left untouched and its log is never reopened
  for writing.
- Otherwise the updater detaches as a grandchild (double `fork()`,
  `setsid`, stdin from `/dev/null`, stdout+stderr into the per-job log)
  and the parent reports `job-started` and exits **0** immediately; the
  job survives the invoking process. No shell, no exec: the grandchild
  continues the same process image.
- Everything else plain `--update` reports — the running guard
  (`skipped-running`), `up-to-date`, the download, digest verification,
  the atomic replace, and the pending-notification-marker drop — happens
  **inside the job** through the same shared update core, and is
  published as the job document. A missing update source therefore
  surfaces as a terminal `error` document, not a spawn-time failure.
- `--kill-running` is passed down to the grandchild and applies for the
  job's whole life, including the re-check before the replace. The
  grandchild's stdin is `/dev/null`, so **it** never asks — but `--async`
  is no longer implicitly non-interactive: when stdin is a TTY and the app
  is running and neither `--yes` nor `--keep-both` is given, the **parent**
  asks the same `y/N` question before it spawns anything, and a yes
  appends `--kill-running` to the grandchild's argv. A no (or Ctrl-C, or
  EOF) starts no job at all and answers like the sync path: exit 0,
  result `skipped-running` with the message that names the two flags.
  `--yes` and `--json` never ask, and `--keep-both` never asks because
  nothing is replaced in place.
- The surviving-target refusal (see `--kill-running` above) applies inside
  the job too: it surfaces as a terminal `error` document that still
  carries the `force_quit` record of whatever *was* closed.

Real example output (job-started, exit 0):

```json
{"schema_version": 1, "result": "job-started", "desktop_id": "neovim.desktop", "job_path": "/home/user/.local/state/io.github.jeffsauer.appetizer/jobs/neovim.json", "log_path": "/home/user/.local/state/io.github.jeffsauer.appetizer/jobs/neovim.log", "pid": 12345}
```

#### Job documents

One JSON document per app at
`$XDG_STATE_HOME/io.github.jeffsauer.appetizer/jobs/<desktop id stem>.json`
(`$XDG_STATE_HOME` is honoured like `XDG_DATA_HOME`/`XDG_CONFIG_HOME`,
default `~/.local/state`). Every rewrite is atomic (temp file +
`os.replace`) — on every phase change and progress tick, plus a heartbeat
refresh at least every 2 s (`JOB_HEARTBEAT_INTERVAL_SECONDS`).
`schema_version` stays **1**.

| Key | Type | Notes |
|---|---|---|
| `desktop_id` | string | The app's desktop id (e.g. `neovim.desktop`) |
| `phase` | string | Writer-set: `starting` / `downloading` / `verifying` / `replacing` / `done` / `error`. Terminal: `done`, `error`. `verifying` is best-effort: sources without a `Content-Length` go straight from `downloading` to `replacing` |
| `progress` | float | Download fraction 0.0–1.0 (1.0 from `replacing` on) |
| `total_bytes` | int or null | Download size declared at the availability check; `null` when unknown. For `.zsync` sources that is the control file's size, so mid-download `downloaded_bytes` are approximate — the terminal value is exact |
| `downloaded_bytes` | int | Derived from the fraction while downloading; exact once terminal |
| `pid` | int | The detached job's process id |
| `started`, `heartbeat` | float | Epoch seconds; `heartbeat` refreshes on every rewrite |
| `message` | string | Human-readable phase/status text |
| `status` | string or null | Terminal result: `updated` / `up-to-date` / `skipped-running` / `error`; `null` while running |
| `new_version` | string or null | Installed release (`updated` jobs) |
| `error` | string or null | Error text (`error` jobs); the traceback tail goes to the log, never into the document |
| `duplicates` | object or absent | **Additive** duplicate menu-entry scan document (see *Duplicate menu-entry scan*) — written on the terminal `done` document whenever the scan ran for this job — with its additive `outside_managed_folder` list (a clean scan is the truthy `result: "clean"` document and is written; the key is absent only when the scan itself could not run — an unreadable applications directory). Written alongside `force_quit`; absent on `error` documents and every other document. Read-side, a document without the key reports a null verdict |
| `force_quit` | object or absent | **Additive** record of the running-app grant: `{"count": n, "sigkill": bool}` — how many processes this job signalled and whether any needed `SIGKILL`. Present **only** when the job actually closed something (`--kill-running`, or the consented question); absent in every other document, including a granted job that found nothing to close **and every `up-to-date` document** (nothing was applied, so no close can be claimed — the finishing writer drops a stale record). `count` is the whole job's: the processes signalled by the job-start quit plus those the pre-replace re-check had to close, i.e. every pid that got a `SIGTERM`/`SIGKILL`, not just the ones still alive at the end. The record is written on **terminal `error` documents too** — a job that closed the app and then failed is exactly the case where the user needs to know. The field never changes `status`, `phase` or `schema_version`, and the CLI's `--json` result does not carry it; when it is present the panel's banner appends its closed-app clause (`Model.js` `jobDoneBanner` for `updated`, `jobErrorBanner` for `error`), and a `sigkill: true` picks the force-quit wording over the plain close wording |

**Liveness rule:** a job is **ACTIVE** if and only if its phase is
non-terminal **and** its `pid` is alive **and** its `heartbeat` is
fresher than `JOB_STALE_AFTER_SECONDS` = **120 s** (comfortably above the
downloader's 30 s per-read stall guard). `interrupted` is **never
written**: it is the reader-side classification for a non-terminal
document that fails the rule (dead pid or stale heartbeat); unparsable
documents classify the same way.

The per-job log lives next to the document (`<stem>.log`, append mode)
and is size-capped at 256 KiB (`JOB_LOG_MAX_BYTES`): an over-cap log is
truncated by the next job that legitimately opens it (i.e. only under
the held claim, so a refused start can never wipe a live job's log), and
the running job drops it back to empty whenever it passes the cap
(`JobWriter.enforce_log_cap`, driven by the 2 s heartbeat thread) — the
log therefore always holds the most recent phase and never grows
without bound.

#### Document lifecycle (janitor sweep, additive)

Every `--list-installed` and every async job start (in the spawning
**parent**, before the fork — never inside the grandchild) runs a
best-effort sweep that **never fails the command** and removes,
silently (debug log only — there is no expiry notification):

- **`--list-installed` is throttled**: it runs on the panel's 10 s poll
  and a sweep is an unbounded `listdir` + `stat` walk of the shared temp
  dir in the CLI's foreground, so the listing hook sweeps at most once
  per `janitor.SWEEP_THROTTLE_SECONDS` = **300 s**
  (`janitor.sweep_throttled()`, recorded in
  `$XDG_STATE_HOME/io.github.jeffsauer.appetizer/last-sweep` — the plugin
  state dir, never the temp area the sweep cleans). A **missing or
  corrupt marker sweeps** (the throttle is an optimisation, never a
  precondition). An async job start still sweeps **unconditionally**
  (`janitor.sweep()`), and both entry points share the same removal
  semantics.

- a **terminal** (`done`/`error`) or **`interrupted`** document — together
  with its `<stem>.log` — once `JOB_ACK_WINDOW_SECONDS` = **24 h** have
  passed since its last activity. The window clock is the document's
  `heartbeat` (refreshed on every rewrite, so a terminal document's
  heartbeat is its finished-at time and a dead job's is its last sign of
  life); a document without a usable `heartbeat` (corrupt JSON, malformed
  field) ages out from its **file mtime** under the same window.
- an **`appimage-update-*` directory** in the temp area whose *effective
  mtime* — its own mtime vs. the newest of its immediate entries (a live
  download keeps writing its one file, so the file's mtime is the live
  signal while the directory's own mtime goes stale at entry creation) —
  is older than `UPDATE_TEMP_GRACE_SECONDS` = **600 s** (5× the 120 s
  liveness threshold, 20× the downloader's 30 s per-read stall guard).
  This disk-only rule reclaims legacy orphans from hard-killed pre-async
  downloads, which carry neither a registry entry nor a job document.
- the same rule for an **`omarchy-integrate-*` directory**
  (`janitor.INTEGRATE_TEMP_PREFIX`, the `--integrate <url>` per-run
  `mkdtemp`). A clean exit removes it in `cmd_integrate`'s `finally`, but
  a **signalled** child skips that: the panel's Quickshell `Process` is
  killed with the panel QML object when the panel closes, mid-download.
  The sweep is what reclaims the truncated multi-MiB AppImage it leaves.
  Both prefixes live in `janitor.UPDATE_TEMP_PREFIXES`; no other prefix
  (`gearlever_appimage_*` above all) is ever touched, and symlinks are
  never followed.

**ACTIVE documents are never removed.** Readers may therefore rely on:
a document they can read survives at least until 24 h after its last
heartbeat; `read_job() == None` means "no job known" (never expired, and
an expired one disappears rather than reading as `interrupted`).
Removals are capped per sweep (`janitor.MAX_REMOVALS_PER_SWEEP` = 200)
so a pathological state dir cannot grow unbounded removal work (the scan itself reads each document once).

### `--set-update-source <target> --manager <name> [key=value ...] [--unset] [--json]`

Sets or removes a per-app custom update source (stored in `apps.ini` under
`app.<md5-of-path>.update_manager`; it **wins over the AppImage's embedded
update string**).

- `--unset` removes the config: `{"schema_version": 1, "result": "unset", "app": <app>}`, exit 0.
- `<name>` must be one of the manager names from `--list-update-managers`,
  else exit 2.
- `key=value` pairs must match the manager's config keys **exactly**
  (missing or extra keys → exit 2 with the required list). Boolean keys
  accept `1/true/yes/on` and `0/false/no/off`. The manager's own
  validation runs last (e.g. a non-HTTP URL → exit 2).

Real example output (set):

```json
{"schema_version": 1, "result": "set", "app": {"name": "Neovim (v0.11.3)", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": null, "manager": "StaticFileUpdater", "embedded_source": false, "running": false, "exec_arguments": "%F"}, "manager": "StaticFileUpdater", "config": {"url": "https://example.com/nvim.appimage"}}
```

### `--get-update-source <target> [--json]`

Reads back the per-app custom update source stored by `--set-update-source`
(`--list-installed` deliberately carries only the resolved manager name,
never the raw config — the panel's source editor pre-fills from this verb).
`<target>` resolves like `--remove` (unknown id → exit 1 error document).
Both result shapes exit 0:

Real example output (a source is configured, exit 0):

```json
{"schema_version": 1, "result": "ok", "manager": "StaticFileUpdater", "config": {"url": "https://example.com/nvim.appimage"}, "app": <app>}
```

No source configured (exit 0, the editor keeps its blank fields):

```json
{"schema_version": 1, "result": "no-source", "app": <app>}
```

Boolean config values come back normalized as `"true"`/`"false"` strings
(the on-disk layout `--set-update-source` stores).

### `--list-update-managers [--json]`

The available update managers and the config keys each accepts.

`LatestStaticUpdater` is for a plain static host that publishes only the
newest build of an app: `homepage` is fetched and walked for anchor links,
each link whose FILENAME matches `pattern` (a glob matched against the
link's basename, resolved relative to the homepage) is a candidate, and
the match is HEAD-checked and size-compared with the installed file.
When several candidates match, the local architecture is preferred (the
same heuristic the release managers use); a single match is trusted.
This source publishes no digest and no version, so like every digest-free
source its check stays informative and installation refuses.

```json
{"schema_version": 1, "managers": [{"name": "StaticFileUpdater", "label": "Static URL", "config_keys": ["url"]}, {"name": "LatestStaticUpdater", "label": "Latest Static URL", "config_keys": ["homepage", "pattern"]}, {"name": "GithubUpdater", "label": "Github", "config_keys": ["repo", "repo_filename", "allow_prereleases"]}, {"name": "GitlabUpdater", "label": "Gitlab", "config_keys": ["repo_url", "repo_filename"]}, {"name": "CodebergUpdater", "label": "Codeberg", "config_keys": ["repo", "repo_filename", "allow_prereleases"]}, {"name": "ForgejoUpdater", "label": "Forgejo", "config_keys": ["repo_url", "repo_filename", "allow_prereleases"]}]}
```

Update-source semantics (ported from GearLever): `repo_filename` is a glob
matched against release asset names; when several assets match, the local
architecture is preferred; for GitHub, a `sha256:` asset digest is
compared against the local file when present (otherwise the size —
availability stays informative either way, only installation demands a
digest); `.zsync` sources use the control file's `SHA-1:` line. The FTP
updater is **not ported** (P2).

### `--fetch-updates [--json]`

One-shot background update check (F8) for the panel's timer service —
**never fails hard** (always exit 0 unless the usage itself is wrong).

Behaviour:

1. Offline → `{"schema_version": 1, "updates": [], "notified": false, "offline": true}` and the state file is not touched.
2. Otherwise the same checks as `--list-updates` run. Per-app signature =
   `"<available_version>|<download_size>"` (e.g. `"v0.12.0|11000000"`).
3. Updates whose signature **differs** from `updates-state.json` (or that
   are not in it) are "new". For new updates exactly **one** notification is
   sent, best-effort:

   ```sh
   notify-send -a 'Appetizer' --expire-time=5000 \
       'AppImage updates available' '<N> update(s) available — click the AppImage icon in the bar.'
   ```

   `notified` is `true` only if `notify-send` ran and exited 0 (missing
   binary / non-zero exit → `false`, never an error).
4. The state file is updated **per app**, never replaced wholesale. An app
   that is still installed keeps its entry when this sweep could not check
   it (network error, unreachable source); this run's own results overwrite
   theirs. An entry is dropped only when the app is not listed **and** the
   AppImage it names is gone — the listing silently skips an app whose
   desktop entry is momentarily unreadable (VS Code forks rewrite their own
   entry on first launch), and that is not an uninstall. A failed sweep
   therefore learns nothing and forgets nothing, instead of re-notifying
   every app it could not see. Each entry is an object
   `{"signature": "<available_version>|<download_size>", "installable": true | false | null, "path": "<absolute AppImage path>", "version": "<release version the source named, "" when it names none>"}`
   — an entry present means a pending release is known for that app, a
   legacy plain-string entry is still read as pending (with no version and
   no verdict), and an entry without `path` is pruned as before.
5. `--update` retires the updated app's entry (its pending verdict), which
   re-arms the notification for the next genuinely new release.
6. The state lives at `<plugin config dir>/updates-state.json`; a save
   failure is logged and never turns the sweep into a failure (this verb
   always exits 0).

**Ordering (v0.11.0).** The record is written **before** the
announcement: a sweep whose record write fails sends no notification at
all (the failure is logged) and still exits 0. Writing first is what stops
a failed write from leaving the old record behind, which would make the
next sweep announce the same release again.

Real example output (update available, notification delivered):

```json
{"schema_version": 1, "updates": [{"name": "Neovim (v0.11.3)", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": 10996237, "manager": "StaticFileUpdater", "embedded_source": false, "running": false, "running_pids": 0, "exec_arguments": "%F"}], "notified": true, "offline": false}
```

Second run with no change: same shape, `"notified": false`.

### `--pick-file [--json]`

Opens a native **single-file, AppImage-filtered** file dialog and prints
the picked file. The backend **orchestrates, it does not dialog**: the
dialog lives in child processes, so a crashed or hung dialog can never
take down the caller (the panel's backend process). This verb never
mutates anything, so it works with or without `--yes`.

Probe order (first available wins):

1. **Desktop portal** — `org.freedesktop.portal.FileChooser.OpenFile`
   through the glib DBus CLI, when `gdbus` exists and introspection of
   `/org/freedesktop/portal/desktop` exposes the FileChooser interface
   (the probe is side-effect free: probing never opens a dialog). The
   call is **monitor-then-call**: a `gdbus monitor --session --dest
   org.freedesktop.portal.Desktop` child is started first, then the
   `gdbus call` runs — the method reply only carries the request handle
   (an object path, pinned by a constant `handle_token`), the actual
   answer arrives as the `Request.Response` signal on the monitored
   stream, matched by that handle. Portal response code 1 (user cancel)
   → `cancelled`; any other non-zero code is a typed error.
2. **zenity** — `zenity --file-selection` (single file: no `--multiple`)
   with an `AppImage | *.AppImage *.appimage` file filter. Exit 1 =
   `cancelled`.

A portal **error** falls through to zenity (a broken portal must not cost
the user the feature); an explicit user **cancel** never does (reopening
a second dialog after a cancel is never wanted). Neither backend
available → typed `unavailable` result (exit 0) so the panel keeps
today's path-field UX.

**Discipline** (same as every other child process, see the security
model): one absolute whole-operation deadline of **600 s**
(`DEFAULT_DEADLINE_SECONDS` in `appetizer/pick_file.py`) covers
probe, call, signal wait and zenity together — a stuck dialog yields a
typed timeout error, never a hang. One-shot children run through the
bounded-output `run_command` (10 MiB/stream cap, own process group,
killpg reap); the monitor child also runs in its own process group, is
always reaped (killpg) and its stream is read line-by-line with a
per-line cap of 1 MiB. Subprocess argv is fully constant — the dialog
title is a constant, nothing user-controlled is ever interpolated, no
shell is involved; the picked path is returned as JSON data only.

The picked portal URI is validated: `file://` scheme only, empty or
`localhost` host, percent-decoded to an absolute plain path. Anything
else (https, remote share) is a typed `not-local` error.

Result payloads (all exit 0 except `error`):

```json
{"schema_version": 1, "result": "picked", "path": "/home/user/Downloads/nvim-linux-x86_64.appimage", "backend": "portal"}
{"schema_version": 1, "result": "cancelled", "backend": "zenity"}
{"schema_version": 1, "result": "unavailable", "message": "no file chooser is available (neither the desktop portal nor zenity); type or paste the path instead"}
```

`backend` is `"portal"` or `"zenity"` (on `picked` / `cancelled`).

Typed error documents (exit 1) add a `reason` key — `timeout`
(whole-operation deadline exceeded), `backend-failed` (the dialog
crashed, ended without answering, returned nothing, or its binary is
gone) or `not-local` (non-`file://` or remote selection):

```json
{"schema_version": 1, "result": "error", "reason": "timeout", "error": "the file dialog did not answer in time"}
```

Plain text (no `--json`): `picked` prints the path, `cancelled` /
`unavailable` print their message, errors go to stderr.

### `--exec-with-scale <image> [args...]` — the launch contract

Every launch the plugin performs ends at this verb (tickets #32–#35).
One module, `appetizer/launch.py`, is the **single launch-command
builder**: the desktop-entry writer (`provider_install`), the
clobbered-desktop repair (`provider_listing._repair_clobbered_desktop`)
and the listing's panel keys (`launch_argv`, `launch_scale_argv` in
`commands/envelope.py`) all serialize through it, and nothing passes
through a shell anywhere on the path — commands are argv lists end to
end. Mechanism in `appetizer/exec_scale.py`, the verb wrapper in
`appetizer/commands/exec_scale.py`.

**The scale rule.** Launches the AppImage at `<image>` with `GDK_SCALE`
set to the **focused monitor's** scale factor, so an XWayland client
started into a scale-1 focused monitor renders at 1x even when the
session exports `GDK_SCALE=2` (ticket #33).

- **Compositor query** — one bounded `hyprctl -j monitors` (constant
  argv, no shell, through `utils.run_command`: 10 MiB/stream output cap,
  own process group, killpg reap) with a **5 s timeout**
  (`QUERY_TIMEOUT_SECONDS`). The focused monitor's `scale` is read from
  the JSON array; a non-focused monitor is never used.
- **Rounding** — `GDK_SCALE` takes whole factors: the scale rounds to
  the nearest whole number (1.0→1, 2.0→2, 1.49→1, 1.5→2;
  `floor(x+0.5)`, not banker's rounding). A scale outside (0, 8] is
  compositor noise and treated as "could not determine".
- **Never-fail rule** — a launch never fails because the scale could
  not be determined. Every unusable answer (binary missing, non-zero
  exit, timeout, malformed JSON, no focused monitor, non-numeric or
  out-of-range scale) execs the image with the **caller's environment
  unchanged**. When the caller's own `GDK_SCALE` already rounds to the
  focused factor, the environment is also handed over byte-identical.
- **Handover** — `os.execve(image, [image, *args], env)`: the process
  image is REPLACED, so nothing outlives the app. The image's arguments
  — including `%f`/`%F`/`%u`/`%U` expansions the caller already
  resolved and option-shaped tokens — are forwarded verbatim as argv
  and never pass through a shell. The caller's environment map comes
  from `constants.process_environment()` (the module that owns every
  env read).
- **Output** — none on success (the process becomes the app); a missing
  image or a failed exec raises into the normal error path (stderr +
  JSON error document with `--json`, exit 1). A missing image argument,
  or an option where the image path belongs, is exit 2. The verb takes
  no options of its own: only the first token is ours, everything after
  the path belongs to the app, so `_reject_unknown_options` does not
  apply — and the CLI's global `--help` / `--json` intercepts do not
  fire either (they only inspect tokens before the image path, so an
  app argument shaped like an option is never eaten by the plugin).

**Entry surfaces.** Two surfaces reach the verb; both carry the
managed-launch marker `DESKTOPINTEGRATION=1` (how the running-app guard
recognises its own launches):

- **Launcher click (desktop entry, ticket #34)** — a freshly integrated
  (or updated) app's `Exec=` invokes this verb instead of the raw image:
  `Exec=env DESKTOPINTEGRATION=1 <python> <backend>/main.py
  --exec-with-scale <image> [args]`, built by
  `launch.entry_point_exec_text` / `entry_point_argv`. The env prefix
  carries `DESKTOPINTEGRATION=1` plus the app's own env variables, and
  `exec_scale` forwards the wrapper's environment to the image.
  `TryExec` stays the raw image (see *Desktop entry details* below for
  the recorded `launch_backend_dir`, the listing's re-point repair and
  what Remove deletes).
- **Panel Launch button (ticket #35)** — Quickshell's detached spawn
  cannot carry env variables, so the listing reports the argv tail as
  the additive `launch_scale_argv` key (`launch.panel_exec_scale_argv`:
  image first, then the app's own arguments, desktop field codes
  `%f %F %u %U %i %c %d %k` dropped), and `Panel.qml` spawns
  `[backendCommand..., "--exec-with-scale", *launchScaleArgv]` —
  `backendCommand` is the plugin's own `main.py`. Because the spawn
  cannot carry the marker, **the verb stamps it itself**:
  `exec_scale.PLUGIN_LAUNCH_ENV` (split from launch.py's
  `DESKTOPINTEGRATION_ENV` constant) is merged into the handover
  environment by `exec_scale.exec_env` with **append-if-absent
  semantics — a caller value always wins**. The pre-#35 additive
  `launch_argv` key (`env DESKTOPINTEGRATION=1 <image> [args]`, built by
  `launch.panel_launch_argv`) stays for an older shell pairing and as
  the non-scale fallback; both keys come from the same shared token
  set, so the two surfaces cannot drift.

**Plugin removal** (accepted behaviour, documented): the launcher Exec
bakes `<python> <backend>/main.py --exec-with-scale <image>`, so after
the plugin is removed every launcher click fails with python's
file-not-found error instead of launching — accepted, because the plugin
is gone and nothing can re-point the entry; the icons keep rendering
(`TryExec` still names the image), reinstalling the plugin at the same
path heals every entry with no per-app action (the listing's re-point
repair fixes moved directories the same way), and the plugin offers no
raw-image fallback by design. Known accepted tradeoff of the Exec
format (review round, GDK wave): the arguments after the image are
joined once at build time and re-parsed verbatim, so a whitespace-only
token in an app's arguments does not survive parse round-trips; and an
app's own env variables ride along into the wrapper's interpreter —
the same trust level as running the app, whose plugin imports are
shielded by the explicit `sys.path` insert of the backend directory.

### `--settings [--json]`

Current settings (defaults merged with `settings.json`).

Real example output:

```json
{"schema_version": 1, "settings": {"appimages_default_folder": "~/Applications", "include_version_in_menu": false, "update_check_enabled": false, "update_check_interval_minutes": 1500, "update_check_delay_minutes": 5}}
```

Plain text: one `key: value` line per setting.

### `--set-setting <key>=<value> [--json]`

Changes exactly one setting. Unknown key or invalid value → exit 2.
Validation: booleans accept `1/true/yes/on` and `0/false/no/off`
(`update_check_enabled`, `include_version_in_menu`);
`update_check_interval_minutes` is an integer ≥ **15**
(`MIN_UPDATE_CHECK_INTERVAL`); `update_check_delay_minutes` is an integer
≥ 0; `appimages_default_folder` must be non-empty and start with `/` or `~`
(`~` is expanded at use time).

Real example output:

```json
{"schema_version": 1, "result": "set", "settings": {"appimages_default_folder": "~/Applications", "include_version_in_menu": false, "update_check_enabled": false, "update_check_interval_minutes": 120, "update_check_delay_minutes": 5}}
```

### `--remove-duplicate <target> --yes --json` (success)

```json
{"schema_version": 1, "result": "removed", "message": "<path> was removed successfully", "entry": {"path": "<abs .desktop path>", "name": "<display name>", "kind": "plugin" | "user"}, "removed": ["<abs>", ...], "icon_deleted": bool, "record_deleted": bool}
```

`removed` lists the files that were actually trashed (or deleted with
`--delete`); the AppImage itself is never in that list — it is never
touched. `icon_deleted` and `record_deleted` report the plugin-owned-entry
extras and are `true` only when the action actually happened: an icon that
could not be removed (or that is missing) leaves `icon_deleted` false,
and a record that could not be deleted leaves `record_deleted` false.
Both are `false` for an entry whose ownership cannot be proven.

### `--clean-menu --yes --json` (success)

```json
{"schema_version": 1, "result": "cleaned", "message": "Removed 1 menu entry. Restored 1 icon from its AppImage. Re-pointed 1 menu entry at the current plugin backend.", "removed": [{"path": "<abs .desktop path>", "name": "<display name>", "kind": "user", "reason": "stale", "icon_deleted": false, "record_deleted": false}], "kept": [], "skipped": [], "failed": [], "icons": [{"desktop_file_path": "<abs .desktop path>", "name": "<display name>", "stem": "<desktop id>", "verdict": "restored", "icon_file": "<abs .icons/<stem>.png path>", "error": ""}], "entries": [{"desktop_file_path": "<abs .desktop path>", "name": "<display name>", "stem": "<desktop id>", "backend_dir": "<current backend dir>", "verdict": "repaired", "error": ""}], "duplicates": {"result": "clean", "checked": 1, "skipped": [], "duplicates": [], "outside_managed_folder": []}}
```

`reason` on a removed entry is `stale` (its resolved target is gone) or
`duplicate` (it is not the group's keeper); `kept` lists the keeper the
group keeps with `reason: "duplicate-keeper"`, plus any grouped,
out-of-folder member, which is kept with `reason: "not-managed"` — the
plugin never removes an entry whose target lives outside the managed
folder. `duplicates` is
the fresh scan the mutation rides (never raises); a failed run additionally
carries `failed` with the same per-entry shape and an `error` message.
`icons` and `entries` carry one record per scanned entry — see the
`--clean-menu` section above.

### `--sync [--json]`

The startup sync: on every start the shell runs one `--sync`. The managed
folder (`appimages_default_folder`, the default `~/Applications`) is scanned
and every AppImage found there is integrated in place — a file keeps its own
path and bytes, and only its `.desktop` entry, icon and `apps.ini` record
are written (never copied, moved or renamed). Already-integrated files
(backed by a `.desktop` entry whose `TryExec` names them) are skipped;
per-file failures are reported in the document and never raised — a broken
file does not abort the sync.

The sync is **per start, never a one-shot** — there is no sentinel and no
skipped state: every run is a real run of every step below, even when the
folder changed nothing. A run that finds no files is a clean empty scan
(`summary.total` is 0, no work), which keeps late-arriving files
integrating on the next start.

- **`--json` is the only accepted option** (the shell spawns this in
  `--json` mode); any other `--`-prefixed argument is a usage error
  (exit 2).
- **Missing folder is a clean empty scan** — nothing is integrated,
  `summary.total` is 0. A folder that exists but is empty is the same
  clean empty scan. A folder that exists but cannot be read is a typed
  operation error (exit 1) — that is not an empty result.
- **Collision-free in-place ids.** Each file's desktop id is derived from
  its embedded Name through the same sanitizer the normal naming rule
  uses (with the source basename's stem as fallback), never from a copy
  filename. A stem already claimed by an existing `.desktop` or `.icons`
  file (and anything reserved earlier in the same batch) gets a plain
  `_2`, `_3`, ... suffix in order — the source file's name is never
  mutated, so no version-shaped candidate exists.
- **Per-file failures** ride the document as `failed` records
  (`{"file_path": ..., "error": ...}`): a file that fails the AppImage
  magic-byte check is reported as `not an AppImage (magic bytes missing)`;
  anything that fails the write is reported with its message. A sync
  never aborts on one file.
- **Result shape.** The document reports `result: "done"` (always — it is
  the one shape of a completed run), the scanned `folder`, a `summary`
  (`total` / `integrated` / `skipped` / `failed` counts), and three lists:
  `integrated` (`file_path`, `name`, `desktop_file_path`),
  `already_integrated` (`file_path`, `name`) and `failed` (`file_path`,
  `error`). Every list is always present (empty when none).
- **Automatic icons.** After the scan, the plugin runs the icon pass
  `--clean-menu` runs, over every plugin-owned entry, with no user action
  and no prompts — including entries the scan skipped as already-integrated
  (the icon pass, not the scan, restores a hand-placed entry's icon). The
  `icons` key rides the document with the per-entry verdicts; a check that
  fails is reported as an `error` record and never changes the `result`
  or the exit code.
- **Automatic name refresh.** After the icon pass, every installed menu
  entry's `Name` is rewritten to match the `include_version_in_menu`
  setting — the menu must show the version suffix (or none) the saved
  setting asks for, for every AppImage the menu carries, not just the
  freshly integrated ones. The `names` key rides the document
  (`{"refreshed": <int>, "unchanged": <int>}`); a refresh that failed is
  logged, never raised — the sync never aborts on it.
- **The retired sentinel.** The old one-shot sentinel
  (`first-run-integrated.json`) is removed best-effort at the start of the
  sync and is never written any more. Its removal is logged, never
  raised.

Plain text (no `--json`): the folder, the counts, then one `+` line per
integrated app, one `!` line per failed app, then a `names:` line (the
rewrite count, or that the entries already match) and one `icons:` line
summarising the icon pass plus one `!` line per icon check failure (same
shape as `--clean-menu`).

**Progress stream (`--sync --json`).** The command emits one JSON object
per line on stdout **ahead of** the single result document, which is
unchanged and still last. The stream is additive and exists only under
`--json`:

    {"schema_version": 1, "event": "progress", "phase": "integrating",
     "name": <app name>}   before each AppImage's desktop entry is written
    {"event": "progress", "phase": "verifying-icons",
     "name": <app name>}   before each entry is verified
    {"event": "progress", "phase": "refreshing-names",
     "name": <app name>}   before each menu entry is rewritten
    <the existing result document>   unchanged, last

Every per-app line names the AppImage or menu entry being worked on (the
embedded Name, else the basename); the phase names which operation is in
flight. Plain runs emit nothing. The lines are flushed when written, so a
caller that reads only the last line keeps working. Unknown `event`
values must be ignored, and a plain (non-`--json`) sync emits no progress
lines.

## Other options

| Option | Meaning |
|---|---|
| `--json` | Machine-readable JSON on stdout (see schemas below) |
| `--yes` / `-y` | Skip interactive confirmation (required with `--json` for `--integrate` / `--remove` / `--update` / `--remove-duplicate` / `--clean-menu`) |
| `--replace` | Replace the conflicting app instead of keeping both (integrate) |
| `--keep-both` | Keep the old version when updating |
| `--force` | Replace the AppImage even while the app is running, without closing it |
| `--kill-running` | On `--update` / `--update --async`: close the running app instead of skipping it — the flag is the consent, no question is asked (see `--update`). Ignored by `--keep-both`, which installs beside the running file and closes nothing |
| `--async` | With `--update`: run the whole update as a detached background job and report `job-started` immediately (see the `--update --async` section) |
| `--delete` | Bypass the trash (irreversible) — `--remove` / `--remove-duplicate` / `--clean-menu` |
| `--help` / `-h` | Usage text, exit 0 |

Every verb validates its own option set. An option it does not document is a
usage error — `Error: unknown option: '--bogus'`, the usage text on stderr,
exit 2 (plus the JSON error document with `--json`) — never a silently
ignored token.

## Security model (marketplace security-review hardening)

- **https-only egress** — every request URL must be `https://`; plain
  `http://` update-source configs are rejected by validation, and the
  transport refuses anything else (`file`, `ftp`, ...).
- **SSRF guard** — each hostname is resolved locally and *every* returned
  address must be a global (public) IP; loopback, private, link-local,
  CGNAT and reserved targets are unreachable. The socket is pinned to a
  validated address (TLS still verifies the hostname), which removes the
  DNS-rebinding resolve/connect window. Redirects are followed manually
  (max 5 hops) and re-validated per hop.
- **Optional GitHub authentication** — `api.github.com` requests carry a
  bearer token **only when one is available**: the user's own
  `GITHUB_TOKEN` / `GH_TOKEN` environment variables, then the `gh` CLI's
  stored token (`gh auth token`, capped at 15 s). When no token is
  available, requests stay anonymous (the public 60 requests/hour per
  IP budget). The token is never logged, written to disk, or sent
  anywhere else: not to download hosts, not to redirect targets, not to
  any non-GitHub source. A token is sent only to `api.github.com` —
  the one host it is authorized for — and a redirect to another host
  strips it before the hop.
- **Byte caps** — metadata responses are capped at 4 MiB, downloads at
  4 GiB; caps are enforced against Content-Length *and* the running body
  size mid-stream. A failed download never leaves a partial file behind.
- **Absolute deadlines** — request timeouts are whole-operation
  wall-clock budgets, not just per-socket-operation stall guards:
  metadata requests get one absolute budget (20 s), downloads get a
  per-read stall guard (30 s) plus an absolute deadline of 1 h, so a
  slow-drip server cannot keep a request or a multi-GiB transfer alive
  indefinitely. Known residual: the response-header phase is bounded
  only by the per-operation socket timeout (an http.client structural
  limit); the absolute budget covers the body phase.
- **Mandatory digest verification (fail closed)** — an artifact is only
  installed after verifying it against a publisher-attested
  *cryptographic* digest; advertised-size equality alone never
  authorizes an install:
  - *GitHub* — the release asset's `sha256:<64 hex>` digest is
    **required**; a missing or malformed digest refuses before any byte
    is downloaded. When the embedded `gh-releases-zsync` flow selected a
    `.zsync` twin, the control file's `SHA-1:` line is additionally
    cross-checked. A fetch that never determined the release (the
    source could not be consulted, or the release holds no matching
    asset) is refused with a distinct `could not determine the
    release` error — never the unverifiable-digest message, which
    would mislead the user into looking at digests of a release they
    never reached.
  - *zsync static sources* — installable only through a `.zsync` control
    file with a `SHA-1:` line (the AppImageSpec's publisher-attested
    binding for the target artifact). SHA-1 rationale: the control file
    is published by the same party as the artifact, so a collision
    attack requires publisher cooperation — which would equally defeat
    any digest scheme, sha256 included (the publisher also controls the
    release metadata). The binding's security rests on second-preimage
    resistance, against which SHA-1 remains unbroken; no such claim is
    made for sizes.
  - *Plain static URLs, GitLab, Codeberg, Forgejo* — these sources
    expose no digest metadata, so installation **refuses outright**
    (no download is attempted). The tri-state availability checks stay
    fully informative; only installation fails closed.
  A verification failure raises an error and the partial artifact is
  removed.
- **Atomic install** — the AppImage and its icon are written through an
  exclusive mkstemp descriptor next to their destination, fchmod'd,
  fsync'd, then `os.replace()`d into place; a planted symlink or FIFO at
  the destination is replaced, never written through. The source is
  realpath-resolved and opened no-follow (a symlinked AppImage still
  integrates; non-regular sources are refused).
- **Containment-bound uninstall** — paths from the (mutable) desktop
  entry are only removed when bound to the app: equal to the path
  recorded at install time in `apps.ini`, or inside the managed-folder
  layout (icon additionally must match the desktop id's stem). Directories
  and FIFOs are never removed.
- **Extraction quotas** — external extractors list the image first and
  refuse to extract past 20 000 entries / 512 MiB (fail closed); the
  extracted tree is sanitized afterwards (symlinks escaping the temp root
  are unlinked, quotas re-checked).
- **Process identity** — a process belongs to an AppImage only when its
  `/proc/<pid>/exe` proves it: the AppImage path itself (the type-2 runtime
  parent) or a path under a `fuse.*` mount that `/proc/mounts` attributes
  to this AppImage (`procs.pids_for`). `/proc/mounts` only ever holds the
  AppImage's **basename** as the mount source, never the absolute path, so
  `mount_points_for` matches on basenames; a stale entry whose mount is
  gone attributes nothing. Process names, desktop `Exec` lines and
  `/proc/<pid>/environ` are never used (the runtime parent exports no
  `APPIMAGE`/`APPDIR` to itself and a mount child's environ reads as
  zeroed) — a wrong kill is worse than a missed one, so nothing else is
  ever signalled. Quitting (`procs.quit_app`) sends one SIGTERM round to
  the parent and its mount children, then SIGKILLs only the survivors
  after the grace; a process it may not signal is reported and left alone.
  The identity is **re-proved before every signal round**: one `ps` scan
  collects the set, and each pid's `/proc/<pid>/exe` is read again
  immediately before it is signalled (both rounds), because a pid can be
  recycled in between. A pid that no longer proves membership — the exact
  AppImage path for a parent, a path under the resolved mount for a
  child, both realpath-normalised — is reported as `identity-changed`,
  never signalled, and does not count as a survivor. The scan itself is
  one bounded `ps -eo pid=,exe=` (10 s), never an unbounded one.
  A grant to quit is CLI-level and explicit — `--kill-running`, or a yes
  to the one interactive question — and it is the only thing that makes
  the update signal anything: without it the command reports
  `skipped-running` and sends no signal at all, and `--force` replaces
  under the running app without touching it.
- **Bounded subprocess output** — helper commands' stdout/stderr are
  capped at 10 MiB per stream; past the cap the reader stops and the
  timeout reaps a still-writing child.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success (including `--help`, "already integrated", `up-to-date`, `skipped-running`, any `--fetch-updates` outcome, any `--sync` outcome (done), and `--pick-file` `cancelled` / `unavailable` results) |
| 1 | Operation error (invalid file, not installed, extraction failed, download failed, file-dialog timeout/crash, ...) |
| 2 | Usage error (unknown option, missing argument, `--json` without `--yes`, invalid setting/manager config) |

No arguments prints usage and exits **2**.

## JSON schemas (schema_version 1)

### `<app>` object (all keys always present)

| Key | Type | Notes |
|---|---|---|
| `name` | string | Display name from the desktop entry (keep-both entries carry a ` (<version>)` suffix, added only when the image really reports a version and `include_version_in_menu` is on) |
| `path` | string | Absolute path of the managed AppImage |
| `desktop_id` | string or null | Basename of the `.desktop` file |
| `current_version` | string or null | `X-AppImage-Version` from the desktop entry — **the only version source**: an image that ships none reports `null`. GearLever's md5-prefix fallback is gone, so a hash is never presented as a version (v0.9.3; it used to reach the desktop `Name` as `Terax (77efdf)`) |
| `available_version` | string or null | Release tag of the available update (`null` unless filled by a check; static-file sources have no version) |
| `download_size` | int or null | Byte size of the available update (`null` unless filled by a check) |
| `manager` | string or null | Update manager name (`StaticFileUpdater`, `LatestStaticUpdater`, `GithubUpdater`, `GitlabUpdater`, `CodebergUpdater`, `ForgejoUpdater`) or `null` when no source exists |
| `verification` | string | How this app's source would prove an artifact: `sha256` (a published digest), `zsync-sha1` (the zsync control file's `SHA-1:` line), `size` (a byte count only) or `none` (no source, or a source that publishes nothing). Only the two digest methods are accepted by a fetch, so `size`/`none` describe an update that can be **reported** but not installed. A zsync control file the last check read without a `SHA-1:` line reports `size`: that source cannot install, so the report must not promise a digest |
| `installable` | boolean or null | `true` when a fetch under the strict verification policy would be attempted, `false` when the source must refuse it, `null` when nothing has decided yet (no check has run, or the app has no source). Derived from `verification` plus the check's verdict, so the two keys can never disagree. Reporting only: the verification policy is not relaxed, and a source that cannot prove its artifact still refuses the install |
| `pending_update` | boolean | True when the plugin's durable check record holds an entry for this app — the last successful check found a newer release. Read from that record (never recomputed by a listing), so it survives the 10 s listing poll and a shell restart; `false` when there is no entry (no check has run, or the last check found the app up to date) |
| `pending_version` | string or null | The release version that check found; `null` when there is no record, or when the source named no version (a plain-URL/zsync source). A pending release can therefore be reported without a version |
| `pending_installable` | boolean or null | Whether that pending release could be installed (`true` / `false`); `null` when there is no record — including a legacy plain-signature entry written before this version. A verdict here never promises the fetch will succeed: the strict policy still decides at install time |
| `icon_safe` | object \| null | The display gate (tickets #62/#63): `{"png": bool, "svg": bool}`, one key per existing `.icons/<stem>.<ext>` candidate (`<stem>` = the `.desktop` entry's basename, the desktop id — not the AppImage file name) — true only when the current sanitiser proved that exact file; `null` when no icon file exists (see `--list-installed`). The panel loads only the candidates whose own verdict is true and shows its built-in glyph otherwise — the shell never opens an unproved icon file |
| `embedded_source` | boolean | True when the source comes from the AppImage's embedded `.upd_info` string (false for custom configs and for no source) |
| `running` | boolean | True when the AppImage is currently running. Computed by **one rule shared with `running_pids`** (`utils._running_by_ps` → `procs.pids_for`'s `parent` list, plus the `fuse.*` mount signal for the runtime that has no attributable exe): a process whose `/proc/<pid>/exe` is the AppImage path (compared through `os.path.realpath`, so a symlinked install directory matches either way round), or a `fuse.*` mount in `/proc/mounts` attributed to it (matched on the mount source's basename — see Process identity under Security model). Because the mount signal can outlive the processes, `running: true` with `running_pids: 0` is possible: the mount is still there, no process of ours is |
| `running_pids` | int | How many processes belong to this AppImage: the runtime parent (its `exe` is the AppImage path) **plus** the helpers running out of the `fuse.*` mount attributed to it — the set `--kill-running` would close (`procs.pids_for`). `0` when the app is not running (a non-running row is never scanned) and `0` when the count cannot be determined (a failed scan is a warning, never an error, and never flips `running`). **Display-only**: the panel's prompt names it; no command reads it back. A listing builds one process table (and one `/proc/mounts` read) and reuses it for every running row, because the panel polls the listing every 10 s |
| `exec_arguments` | string | The desktop entry's `Exec=` arguments, e.g. `"--no-sandbox %U"` or `"%U"`; `""` when the app has none. The desktop field codes (`%f %F %u %U %i %c %k`) stay **verbatim** — stripping them is the UI's job. The current desktop entry wins; when it carries no arguments, the install-time `default_exec_arguments` from `apps.ini` is used instead |
| `launch_argv` | string array | The launch command as argv tokens (`env DESKTOPINTEGRATION=1 <image> [args]`), built by the ONE launch builder (`launch.panel_launch_argv`) — the panel spawns this instead of assembling it in QML. Additive since ticket #32; kept as the non-scale fallback and for an older shell pairing |
| `launch_scale_argv` | string array | The argv **tail** for the `--exec-with-scale` entry point (`launch.panel_exec_scale_argv`: `<image> [args]`, no env part — the detached spawn cannot carry env variables). The panel spawns `[backendCommand..., "--exec-with-scale", *launch_scale_argv]` so the panel launch shares the launcher's scale mechanism; the verb stamps `DESKTOPINTEGRATION=1` itself (see the launch contract under `--exec-with-scale`). Additive since ticket #35 |

> `verification`, `installable`, `pending_update`, `pending_version`,
> `pending_installable`, `icon_safe`, `exec_arguments`, `launch_argv`,
> `launch_scale_argv` and `running_pids` are
> **additive** keys: every other key keeps its meaning, and a reader that
> ignores unknown keys (the QML layer does) is unaffected — the same way
> `manager` / `embedded_source` / `download_size` were added.
> `schema_version` therefore stays **1**.

### `--list-installed --json`

```json
{"schema_version": 1, "installed": [<app>, ...], "runtime": {"fuse2": "present" | "missing" | "unknown"}}
```

> `runtime` is an **additive** envelope key (see the `runtime` block
> section under `--list-installed` above): every other key keeps its
> meaning and a reader that ignores unknown keys is unaffected —
> `schema_version` therefore stays **1**.

Real example output (app with an embedded `gh-releases-zsync` string; the
custom-config case looks the same with `embedded_source: false`):

```json
{"schema_version": 1, "installed": [{"name": "Neovim", "path": "/home/user/Applications/neovim.appimage", "desktop_id": "neovim.desktop", "current_version": "v0.11.3", "available_version": null, "download_size": null, "manager": "GithubUpdater", "embedded_source": true, "running": false, "running_pids": 0, "exec_arguments": "%F", "launch_argv": ["env", "DESKTOPINTEGRATION=1", "/home/user/Applications/neovim.appimage"], "launch_scale_argv": ["/home/user/Applications/neovim.appimage"]}], "runtime": {"fuse2": "present"}}
```

Empty list:

```json
{"schema_version": 1, "installed": [], "runtime": {"fuse2": "missing"}}
```

### `--integrate <path> --yes --json` (success)

```json
{"schema_version": 1, "result": "integrated", "message": "<path> was integrated successfully", "app": <app>, "duplicates": <duplicates-document>, "icons": <icons-list>}
```

Other `result` values: `already-integrated` (exit 0, app unchanged —
without the icons key, nothing was integrated and nothing was verified).

Both additive keys — `duplicates` (see *Duplicate menu-entry scan*) and
`icons` (see the `--clean-menu` *icons* list) — ride next to
`app`/`result` and never change either.

**Automatic icon verification.** After a successful integration — the same
pass `--clean-menu` runs, on every non-`already-integrated` outcome and
with no user action and no prompts — every plugin-owned entry is verified
against its AppImage: a missing or refused icon is restored byte-for-byte
(`extractor.read_icon_in_place`, same sanitizer and extension rule as the
install path), a retained icon is re-pointed, `.desktop` `Icon=` is
rewritten to match and `apps.ini`'s `icon_path` is kept truthful. Hand-set
icons that exist are never managed; entries owned by a live update job are
skipped; entries whose ownership cannot be proven are skipped as
user entries. The AppImage file itself is never modified. The `icons` key
carries one record per scanned entry (shape identical to the `--clean-menu`
`icons` list); a check that fails is reported as an `error` record and never
changes the integrate verdict or the exit code.

### `--preview-integrate <path-or-url> --json`

```json
{"schema_version": 1, "result": "preview", "source": {"kind": "local", "input": "<path-or-url as given>"}, "verification": {"method": "sha256|zsync-sha1|none", "policy": "strict" | "reduced" | null, "reduced_assurance": true|false, "note": "<human-readable sentence for the panel>"}, "destination": {"folder": "<managed folder, absolute>", "filename": "<file name integrate would pick>" | null, "path": "<folder>/<filename>" | null}, "app": {"name": "...", "version": "..."} | null, "already_integrated": false, "name_conflict": false, "advisory": true}
```

| Key | Meaning |
|---|---|
| `source.kind` | `local`, `github`, `zsync`, `gitlab`, `codeberg`, `forgejo` or `static` — the same classification `--integrate <url>` uses |
| `verification` | The matrix above; `note` is the exact sentence the panel may render verbatim |
| `destination` | For a local file: folder + exact file name + full path, derived with the install-time naming helper (conflict suffixing included; `path` is the installed file itself when `already_integrated`). For a URL: only `folder` is known — `filename`/`path` are `null`, the final name comes from the artifact's embedded desktop entry at integrate time |
| `app` | Local files only: `name`/`version` read in place from the embedded desktop entry; `null` when the entry cannot be read in place (the preview stays valid) or for URLs (nothing was downloaded) |
| `already_integrated` | Content already matches an app a desktop entry backs (a bare managed-folder leftover does not count); only files named `*.desktop` are entries, so backups and disabled copies never list |
| `name_conflict` | Another version of the same app is installed |
| `advisory` | Always `true`; the integrate command re-classifies/re-verifies at its own runtime |

Real example output (local file):

```json
{"schema_version": 1, "result": "preview", "source": {"kind": "local", "input": "/home/user/Downloads/nvim.appimage"}, "verification": {"method": "none", "reduced_assurance": false, "note": "no download: the local file itself is integrated (AppImage magic-byte check only)"}, "destination": {"folder": "/home/user/Applications", "filename": "neovim.appimage", "path": "/home/user/Applications/neovim.appimage"}, "app": {"name": "Neovim", "version": "v0.11.3"}, "already_integrated": false, "name_conflict": false, "advisory": true}
```

### `--remove <target> --yes --json` (success)

```json
{"schema_version": 1, "result": "removed", "message": "<path> was removed successfully", "app": <app>, "duplicates": <duplicates-document>}
```

The `duplicates` key (see *Duplicate menu-entry scan*) is **additive**.

### `--sync [--json]`

```json
{"schema_version": 1, "result": "done", "folder": "<managed folder>", "summary": {"total": <int>, "integrated": <int>, "skipped": <int>, "failed": <int>}, "integrated": [{"file_path": "<abs>", "name": "<desktop Name>", "desktop_file_path": "<abs .desktop path>"}], "already_integrated": [{"file_path": "<abs>", "name": "<desktop Name>"}], "failed": [{"file_path": "<abs>", "error": "<message>"}], "names": {"refreshed": <int>, "unchanged": <int>}, "duplicates": <duplicates-document>, "icons": <icons-list>}
```

The `duplicates` key (see *Duplicate menu-entry scan*) is **additive** and
present on every run (the sync runs its scan after the icon and name
passes, never gating them). The additive `icons` key (see the
`--clean-menu` *icons* list) carries one record per scanned entry — same
shape and same verdicts — and is present on every run, the whole point of
the sync: a hand-placed AppImage the scan skipped as already-integrated
still gets its icon verified. The `names` key carries the rewrite counts
of the automatic name refresh; a failed refresh is logged, never raised.

**Automatic icon verification.** After the scan the plugin runs the same
icon pass `--clean-menu` runs — every plugin-owned entry verified against
its AppImage, with no user action and no prompts — and the sync's `icons`
document rides next to `summary`/`failed`. It covers entries the scan just
integrated, entries it skipped as already-integrated (the scan's normal
flow — the icon pass, not the scan, restores a hand-placed entry's icon),
and any plugin-owned entry elsewhere in the menu. Hand-set icons that exist
are never managed; entries owned by a live update job are skipped; entries
whose ownership cannot be proven are skipped as user entries; the AppImage
file itself is never modified.

Real example output (scan with one integration and one skip):

```json
{"schema_version": 1, "result": "done", "folder": "/home/user/Applications", "summary": {"total": 2, "integrated": 1, "skipped": 1, "failed": 0}, "integrated": [{"file_path": "/home/user/Applications/nvim.appimage", "name": "Neovim", "desktop_file_path": "/home/user/.local/share/applications/neovim.desktop"}], "already_integrated": [{"file_path": "/home/user/Applications/fakeapp.appimage", "name": "Fake App"}], "failed": [], "names": {"refreshed": 0, "unchanged": 2}, "icons": [{"desktop_file_path": "/home/user/.local/share/applications/neovim.desktop", "name": "Neovim", "stem": "neovim", "verdict": "present", "icon_file": "/home/user/Applications/.icons/neovim.png", "error": ""}, {"desktop_file_path": "/home/user/.local/share/applications/fakeapp.desktop", "name": "Fake App", "stem": "fakeapp", "verdict": "restored", "icon_file": "/home/user/Applications/.icons/fakeapp.png", "error": ""}]}
```

Clean empty scan (no files in the folder):

```json
{"schema_version": 1, "result": "done", "folder": "/home/user/Applications", "summary": {"total": 0, "integrated": 0, "skipped": 0, "failed": 0}, "integrated": [], "already_integrated": [], "failed": [], "names": {"refreshed": 0, "unchanged": 0}, "icons": []}
```

### Duplicate menu-entry scan document (additive `duplicates` key)

The scan document (see *Duplicate menu-entry scan* above) — the exact shape
of the additive `duplicates` key on every mutation document, and the full
output of `--verify-menu-entries --json`:

```json
{"schema_version": 1, "result": "clean" | "duplicates", "checked": <int>, "skipped": [{"path": "<abs>", "error": "<message>"}], "duplicates": [{"reason": "same-name" | "same-target" | "same-name+same-target" | "mixed", "name": "<display name>" | "", "execTarget": "<resolved .appimage path>" | "", "entries": [{"path": "<abs>", "name": "<display name>", "execTarget": "<resolved .appimage path>", "kind": "plugin" | "user"}]}], "outside_managed_folder": [{"path": "<abs>", "name": "<display name>", "execTarget": "<resolved .appimage path>", "kind": "plugin" | "user"}]}
```

- `checked` — readable AppImage-derived entries considered.
- `skipped` — AppImage-derived entries that could not be read (kept with their error; never fatal).
- `duplicates` — an empty list on a clean scan. Each group carries `reason`
  (`same-name` / `same-target` / `same-name+same-target` / `mixed`),
  `name` (the shared display name, or `""` for a target-only match),
  `execTarget` (the shared resolved `.appimage` path, or `""`), and
  `entries` (sorted by path). Every entry carries its `path`, `name`,
  `execTarget` and `kind` (`plugin` = carried an `X-AppImage-Name` marker or
  the plugin's `main.py` path; otherwise `user`).
- `outside_managed_folder` — an empty list on a clean scan. Each entry is an
  AppImage-derived entry whose resolved `.appimage` target lives outside the
  managed folder (`appimages_default_folder`); the entry shape is identical
  to a group entry's, and the entry may also appear in a duplicate group.
  An entry whose target cannot be resolved is never listed here —
  containment must be proven, never guessed. The verdict is `duplicates`
  whenever either list is non-empty.

### Error documents (any command with `--json`, exit code != 0)

```json
{"schema_version": 1, "result": "error", "error": "<human-readable message>"}
```

Real example output:

```json
{"schema_version": 1, "result": "error", "error": "AppImage not integrated: 'ghost' (see --list-installed for valid names/ids)"}
```

`--pick-file` error documents additionally carry a typed `reason` key
(`timeout` / `backend-failed` / `not-local`); every other key keeps its
meaning, so readers that ignore unknown keys are unaffected
(`schema_version` stays 1).

## Filesystem layout

| Path (resolved via) | Content |
|---|---|
| `$XDG_DATA_HOME/applications` (default `~/.local/share/applications`) | Generated `.desktop` entries |
| `$XDG_DATA_HOME/Trash/{files,info}` | FreeDesktop trash used by `--remove` |
| `~/Applications` (managed folder) | Integrated AppImages |
| `~/Applications/.icons` | Extracted icons (`<desktop-id-stem>.<ext>`, referenced by absolute path in the desktop entry — the stem is the `.desktop` entry's basename, not the AppImage file's name) |
| `$XDG_CONFIG_HOME/io.github.jeffsauer.appetizer/settings.json` | User settings |
| `$XDG_CONFIG_HOME/io.github.jeffsauer.appetizer/apps.ini` | Per-app metadata (`[app.<md5>]`) and update sources (`[app.<md5>.update_manager]`, `manager` + config keys, booleans stored as `true`/`false`), INI format compatible with GearLever |
| `$XDG_CONFIG_HOME/io.github.jeffsauer.appetizer/updates-state.json` | Per-app pending-update record (desktop id falls back to the AppImage basename), one entry per app: `{"signature": "<available_version>|<download_size>", "installable": true \| false \| null, "path": "<absolute AppImage path>", "version": "<release version the source named, "" when it names none>"}`. An entry present means a pending release is known for that app; a legacy plain-signature entry is still read as pending, with no version and no verdict. Written by `--list-updates` and `--fetch-updates` (merged per app, never rebuilt wholesale) and retired by a successful `--update` |
| `$XDG_STATE_HOME/io.github.jeffsauer.appetizer/jobs/` | Background job documents (`<desktop id stem>.json`) and their size-capped logs (`<stem>.log`) written by `--update --async` |
| `$XDG_STATE_HOME/io.github.jeffsauer.appetizer/sanitized-icons.json` | Per-icon verdict registry of the display gate (ticket #62): `{ "<absolute icon path>": {"v": <SANITIZER_VERSION>, "s": <size>, "m": <mtime_ns>} }`. An entry means the sanitiser version `v` proved that exact file (size + mtime_ns matched); the listing re-proves anything else and rewrites refused-but-sanitisable icons in place. Best-effort bookkeeping — missing/corrupt file costs a re-verification, never an error |
| `$XDG_STATE_HOME/io.github.jeffsauer.appetizer/last-sweep` | The janitor throttle marker, JSON `{"v": <SANITIZER_VERSION>, "at": <epoch>}`, stamped **after** a completed sweep — an interrupted sweep leaves the old marker so the next poll re-sweeps. The throttle holds only when `v` names the current sanitiser and `at` is inside the 300 s window; a legacy bare-float marker reads as version 0 (one forced re-sweep), and a missing/corrupt/future marker still sweeps |

### XDG override behaviour (required for tests/sandboxes)

`XDG_DATA_HOME` and `XDG_CONFIG_HOME` are always honoured. The managed
folder is `$HOME/Applications` (a deliberate deviation from GearLever, which
defaults to `~/AppImages`) and follows `$HOME`;
it can be overridden with `appimages_default_folder` in `settings.json`
(`~` is expanded). Tests isolate everything by setting `XDG_DATA_HOME`,
`XDG_CONFIG_HOME` and `HOME` to sandbox directories.

### settings.json keys (all optional, all writable via `--set-setting`)

| Key | Default | Meaning |
|---|---|---|
| `appimages_default_folder` | `"~/Applications"` | Managed folder |
| `include_version_in_menu` | `false` | Show the app version in the desktop menu entry's `Name` (`--refresh-menu-names` rewrites installed entries when this changes) |
| `update_check_enabled` | `false` | Master switch for the background update check (the service should not call `--fetch-updates` when false) |
| `update_check_interval_minutes` | `1500` | How often the service checks (minimum 15) |
| `update_check_delay_minutes` | `5` | Delay before the first check after startup |

## Fetch policies (issue #45)

Every publisher is reached through one module with two halves:

- **describe** — offline: the candidate release, its advertised version and
  size, and the verification method it would use. Never touches the
  network; this is what `--list-installed` reports.
- **fetch(destination, policy)** — online: the artifact, under a named
  verification policy.

| policy | used by | rule |
|---|---|---|
| `strict` | every `--update`, the background job, a GitHub URL pasted into `--integrate` | A digest must exist. A source that cannot prove its artifact is refused **before any byte is downloaded** |
| `reduced` | a non-GitHub URL pasted into `--integrate` (a release the user already vouched for) | The artifact may arrive without a publisher digest; the AppImage magic bytes and, when advertised, the exact byte size are checked instead |

An unknown policy is an error, never a silent fallback to a permissive one.
Reduced exists only for the pasted-URL path: nothing in `--update`,
`--async` or the periodic sweep ever fetches unverified bytes, and GitHub
assets demand their `sha256` digest under **both** policies. The preview's
destination block (name, version, icon, install path) comes from the
install plan, so a preview cannot promise a different file than the install
would write.

## Update-source selection (GearLever semantics)

1. A custom source set with `--set-update-source` **wins**.
2. Otherwise the AppImage's embedded `.upd_info` ELF section routes:
   `gh-releases-zsync|user|repo|channel|filename-glob` → `GithubUpdater`,
   `zsync|<http url>` → `StaticFileUpdater`. Anything else → no source.
3. The embedded `.upd_info` is read with a pure-Python ELF section parser
   (`readelf` is not used). The FTP updater is **not ported** (P2).

## Desktop entry details (GearLever-compatible)

Generated entries look like (real output for the neovim AppImage):

```ini
[Desktop Entry]
Name=Neovim
...
TryExec=/home/user/Applications/neovim.appimage
Exec=env DESKTOPINTEGRATION=1 /usr/bin/python3 /path/to/plugin/backend/main.py --exec-with-scale /home/user/Applications/neovim.appimage %F
Icon=/home/user/Applications/.icons/neovim.png
X-AppImage-Version=v0.11.3
X-AppImage-Name=Neovim
```

- The `Name` suffix exists so the *launcher* shows the version next to the
  app. It is written only when `include_version_in_menu` is enabled **and**
  `X-AppImage-Version` is present; off by default, the entry's `Name` is the
  plain app name. The suffix is added by the install plan, and
  `--refresh-menu-names` rewrites every installed entry's `Name` whenever
  the setting is toggled (by the settings card), so the menu always follows
  the current setting. **No md5 hash is ever substituted for a missing
  version** (v0.9.3): the panel strips a trailing ` (<version>)` from a row's
  title because the row's identity line already prints the version.

- `Exec` launches through the **scale-aware entry point** (ticket #34):
  `<python> <backend>/main.py --exec-with-scale <image>`, so a launcher
  click gets the focused monitor's scale exactly like the terminal verb.
  The builder is `launch.entry_point_exec_text` / `entry_point_argv`;
  nothing passes through a shell. It keeps the original
  arguments/field codes (`%F` etc.) verbatim, and the
  `DESKTOPINTEGRATION=1` env var (plus any app env vars) rides in the
  `env` prefix — `exec_scale` forwards the wrapper's environment to the
  image. `TryExec` stays the raw image: the listing uses it to locate
  the installed file.
- **The plugin directory is recorded once** at integrate time
  (`launch_backend_dir` in the app's `apps.ini` record). Every install
  rebuilds Exec from the CURRENT directory (`constants.backend_dir()`),
  and the listing re-points an entry whose recorded directory stopped
  matching (a plugin update that moved the install) — once, persisting
  the new directory in the record. Entries recorded before ticket #34
  carry no key: the listing leaves them alone, and they adopt the entry
  point on their next update or re-integrate. A clobbered entry repaired
  from its apps.ini record is rebuilt with the current directory too
  (`_repair_clobbered_desktop`). The entry point adds **no new file**:
  Remove's existing three-artifact removal (AppImage + .desktop + icon)
  covers everything the integrate created.
- `[Desktop Action ...]` groups are preserved and rewritten to the
  managed path through the same entry point (no env prefix — actions
  never carried one).
- Locale keys (`Name[xx]`, `Comment[xx]`, ...) are preserved verbatim.
- Writes are atomic (`tempfile` + `os.replace`), mode 0644.
- A REPLACE update rewrites the same files in place (same AppImage filename
  and desktop id), so the app-menu entry stays valid — verified by
  `UpdateFlowTests` in `backend/tests/test_cli_flows.py`.
