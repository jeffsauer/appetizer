# Appetizer

Little portable bites of software — an AppImage manager for the Omarchy bar.

forked from [AppImage for Omarchy](https://github.com/glasschan/appimage-for-omarchy/)

Manage AppImages from the Omarchy bar: integrate new ones into your app
menu — from a local file (through a Browse dialog, a pasted path, or a
drag-and-drop) or straight from a release URL — see what is
installed (and running), launch, update, and remove them — all in a
native Quickshell panel. No daemon, no extra runtime: the
panel is plain QML and the backend is a Python-stdlib CLI that runs only
when an action needs it.

Backend logic is derived from
[GearLever](https://github.com/mijorus/gearlever) (GPL-3.0, mijorus), so
this plugin is licensed under **GPL-3.0** as well — see [LICENSE](LICENSE).
UI icons are from [tabler-icons](https://github.com/tabler/tabler-icons)
(MIT, Paweł Kuna) — see [icons/LICENSE-TABLER.md](icons/LICENSE-TABLER.md).

The panel opens with the Appetizer logo band (the bitten-tile mark in
its fixed brand colors, plus the wordmark and tagline in the theme's
colors and font), then the header row of
icon-only buttons with tooltips —
Integrate, Refresh, Check updates, Update all, Pin, Clean up, Settings, Logs. Pin toggles the panel
between the full-screen overlay and a compact floating window
(session-only, never persisted). While pinned, the floating window can be
repositioned on screen by dragging it with the mouse by its logo band —
the band is the drag handle (it is pure decoration, so it is a safe grab
surface); the window always stays fully on screen, re-centers itself the
first time it floats, and the position — like the pinned state itself —
is session-only and never persisted. The unpinned overlay keeps its
full-screen anchors and is deliberately not draggable: it owns the whole
screen, so there is nothing to reposition. When updates are pending, the
bar badge turns urgent and counts them.

Errors are never silent: a hung backend or invalid JSON surfaces as a
banner in the panel, and a missing `python3` swaps the panel
body for an authorized-install card (see *Install → Python dependency*).
A launch that never comes up — checked against the process list
shortly after the click, since a spawn either starts or dies within
moments — raises its own banner; when the backend's best-effort probe
reports the fuse2 runtime library (`libfuse.so.2`) missing, that banner adds
one text-only line naming it as the most common cause. No command, no
button: the hint names the library and nothing more, and a `present` or
`unknown` probe never adds it. An unpinned launch closes the panel, so
nothing can observe the launch afterwards and no failure is claimed.
Errors persist until they are replaced or the panel closes — nothing
auto-clears them any more, and there is no Dismiss button. Status messages
do not persist in a banner — they are the status log panel's job (see the
status-log note below): the refresh, check-for-updates, update-all and
clean-up flows name the AppImage being worked on while it runs, each line
landing in that log. The update batch is the one flow whose current line
is dismissed at the end: each app's done line names the AppImage ("Name
updated to version"), and once the batch has settled the current line is
cleared — never a line owned by a concurrent flow. A backend call that
overruns its watchdog reports a timeout — never a misleading "python3
missing" hint.

**Status log.** Every status message is also appended to a session
scrollback: a log panel at the bottom of the column, below the AppImage
list, holding up to 500 lines of the latest status messages. It auto-sticks
to the tail while the user has not scrolled up, and is toggled by the
logs icon in the toolbar — its accent tint shows whether the panel is
open, and the tooltip flips between "Show status log" and "Hide status log".
The log is never cleared by a notice (clearing the current status leaves
the history alone); only closing the shell session discards it. Errors
are the exception to the scrollback: they stay in the in-line error
banner at the top, urgent-colored, exactly as before — status messages
live in the log, errors live in the banner.

## Requirements

- `python3` (the backend is standard-library only) — present on a normal
  Omarchy install. If it is missing, the panel offers a one-click,
  terminal-authorized install (see below); nothing is ever installed
  without that explicit okay.
- `notify-send` (libnotify) for the background-check desktop notification —
  present on Omarchy; a missing binary just means no notification, never
  a failure.
- `fuse2` (the `libfuse.so.2` shared library) to *launch* type-2
  AppImages — some systems ship without it. Managing AppImages never
  needs it: the backend reads metadata without executing anything. The
  installed listing carries a best-effort probe (`present` / `missing` /
  `unknown`); a launch failure while the probe says `missing` names the
  library in the banner as the most common cause — a text-only hint,
  never an install action.
- Nothing else is required: `unsquashfs`/`bsdtar` (optional fallbacks for
  exotic squashfs compressions), `zstd` (zstd AppImages on Python < 3.14),
  `ps` and `update-desktop-database` are best-effort and their absence is
  never an error (see [backend/CONTRACT.md](backend/CONTRACT.md)). The
  AppImage is never executed to read its metadata.
- AppImage detection accepts the type-1/type-2 magic bytes; magicless
  type-2 builds (modern images that omit the optional `AI\x02` magic) are
  still detected via the ELF header plus a squashfs magic at the
  section-header-table offset.

Security posture (v0.4.2, from a marketplace security review): all
backend egress is https-only with an SSRF guard (public addresses only,
DNS-rebinding-safe dialing, validated redirects), hard byte caps and
absolute whole-operation deadlines on responses. `api.github.com`
requests carry a bearer token **only when one is available** (your own
`GITHUB_TOKEN` / `GH_TOKEN`, or the token your `gh` CLI is already
authenticated with) — the token is never logged or sent to any other
host, and anonymous requests still work (60 requests/hour per IP).
Downloaded updates are installed only after verification against a
mandatory cryptographic digest (GitHub sha256 asset digest, zsync
SHA-1 control-file line) —
sources that expose no digest refuse to *update*, and the panel says so
before you press the button (`verification` / `installable` per app, a
`cannot verify` row state, no update badge or action); an AppImage
integrated directly from a URL is the one exception (reduced assurance:
AppImage magic bytes + advertised size); the trust boundaries
cannot be disabled from the environment; installs are atomic (a planted
symlink at a destination is replaced, not written through), uninstalls
only remove paths provably bound to the app, extraction is quota-limited
and symlink-contained, and subprocess output is size-capped on the
producer side. Details in
[backend/CONTRACT.md](backend/CONTRACT.md) ("Security model").

## Install

Everything happens through Omarchy itself — the plugin ships no install
scripts and has no manual setup steps:

```sh
omarchy plugin add https://github.com/jeffsauer/appetizer --enable
```

Update and removal go through the shell too:

```sh
omarchy plugin update io.github.jeffsauer.appetizer   # then: omarchy restart shell
omarchy plugin remove io.github.jeffsauer.appetizer
```

### Python dependency (authorized in the panel)

The backend needs `python3` — standard library only, no pip packages. On
the rare Omarchy install without it, the panel detects that, and its body
is replaced by an explanation plus an **Install Python** button. Pressing
the button is the authorization: it opens a visible floating Omarchy
terminal that shows the Omarchy logo and then runs the exact command
(`/usr/bin/omarchy pkg add python`) — the command line itself is not
echoed, but the install (and any `sudo` prompt) is on screen, and you
can cancel it like any terminal install.
The command is a fixed string (your `XDG_RUNTIME_DIR` is never spliced
into it), and the install is refused up front unless that directory is an
absolute, owner-only (0700) directory owned by you. The panel polls the
outcome and picks up automatically: success loads your AppImages, a
cancel or failure says so.

For development, validate and load straight from a checkout:

```sh
omarchy plugin validate "$PWD"
omarchy plugin enable io.github.jeffsauer.appetizer
omarchy restart shell
```

Then click the bar button, or:

```sh
omarchy-shell shell summon io.github.jeffsauer.appetizer '{}'
```

### Development checks

```sh
bash scripts/ci/security-gates.sh      # backend invariant greps (CI + release)
bash scripts/ci/qml-property-gate.sh    # local QML components expose every property we assign
bash scripts/ci/qml-compile-check.sh    # compile every QML entry point (needs quickshell)
```

The last two guard a silent failure mode: assigning a QML property a type
does not declare is a **compile error**, so the whole panel fails to load —
and the shell swallows the load error, leaving a bar button that does
nothing when pressed. `qml-compile-check.sh` needs Quickshell (it skips
without it); `qml-property-gate.sh` is dependency-free and runs in CI.

## Backend CLI

The QML layer talks to `backend/main.py` over a stable JSON contract
(see [backend/CONTRACT.md](backend/CONTRACT.md)):

```sh
python3 backend/main.py --list-installed --json
python3 backend/main.py --integrate /path/to/App.AppImage --yes --json
python3 backend/main.py --integrate https://github.com/<owner>/<repo>/releases/download/<tag>/<file> --yes --json
python3 backend/main.py --preview-integrate /path/to/App.AppImage --json
python3 backend/main.py --pick-file --json
python3 backend/main.py --remove <desktop-id> --yes --json
python3 backend/main.py --verify-menu-entries --json
python3 backend/main.py --remove-duplicate <target> --yes --json
python3 backend/main.py --clean-menu --yes --json
python3 backend/main.py --refresh-menu-names --json
python3 backend/main.py --list-updates --json
python3 backend/main.py --update <desktop-id> --yes --json
python3 backend/main.py --update <desktop-id> --yes --json --async
python3 backend/main.py --set-update-source <desktop-id> --manager StaticFileUpdater url=https://example.com/app.AppImage --json
python3 backend/main.py --get-update-source <desktop-id> --json
python3 backend/main.py --list-update-managers --json
python3 backend/main.py --fetch-updates --json
python3 backend/main.py --settings --json
python3 backend/main.py --set-setting update_check_interval_minutes=120 --json
python3 backend/main.py --sync --json
```

### Startup sync

On every start, the service runs one `--sync`: every `*.appimage` file
found directly in the managed folder (`appimages_default_folder`, default
`~/Applications`) is integrated **in place** — the file keeps its own path
and bytes, only its `.desktop` entry, icon and `apps.ini` record are
written, and the file is never copied, moved or renamed. Already-integrated
files (backed by a `.desktop` entry) are skipped, and per-file failures
are reported in the JSON document and never raised — a broken file cannot
make the shell re-scan on every start. The sync is per start, never a
one-shot: there is no sentinel, so a scan that found no files (a missing
or empty folder) is still a clean run and the next start re-runs it,
integrating anything dropped in since. When the sync lands at least one
app, the bar refreshes and one desktop notification says how many landed;
when any file fails, the failures are logged to the shell journal and the
notification says how many failed.

**Automatic name refresh.** After the scan (and the icon pass), every
installed menu entry's `Name` is rewritten to match the
`include_version_in_menu` setting — the menu must show the version suffix
(or none) the saved setting asks for, for every AppImage the menu carries,
not just the freshly integrated ones. The rewrite count rides the JSON
document in the `names` list; the bar refreshes and the desktop
notification mentions the rewritten entries when the pass changed
anything.

**Automatic icon verification.** On every completed sync — including the
one where every file is skipped — the plugin runs the same icon pass
`--clean-menu` runs, with no user action and no prompts: every
plugin-owned entry (an `apps.ini` record, or an AppImage in the managed
folder — however it was installed) is verified against its AppImage, a
missing or refused icon is restored byte-for-byte, a retained icon is
re-pointed, and `apps.ini`'s `icon_path` is kept truthful. Hand-set icons
that exist are never managed; entries owned by a live update job are
skipped; entries whose ownership cannot be proven are skipped as user
entries; the AppImage file itself is never modified. The per-entry
verdicts ride the JSON document in the additive `icons` list; the bar
refreshes and the desktop notification mentions the restored icons when
the pass changed something.

A folder change runs the same sync immediately for the new folder —
clean-menu drops the entries the new folder no longer owns, then `--sync`
integrates and restores the new folder — before the panel re-reads
settings and re-lists.

The panel header's **Refresh** button does that same launch sequence on
demand: it drives the service's startup sync (integrate every missing
AppImage in the managed folder, verify every plugin-owned icon, rewrite
the installed menu names to match the saved version setting) and then
re-lists — the same bare `--list-installed` the bar widget runs once at
startup — so the panel and the bar converge on the folder the settings
point at. A launch that finds nothing new to integrate is still a clean
run: the sync reports zero changes and leaves the installed list as it
was, and the re-list simply confirms it.

With `--json`, stdout is exactly one JSON document (logging goes to
stderr); `--json` requires `--yes` for integrate/remove/update.
`--get-update-source` reads a configured source back — the configured
manager + config, or `no-source` — which is what the panel's source
editor pre-fills from when it opens.

### Duplicate menu-entry scan

Every time an AppImage is added — `--integrate` and the `--sync` sweep — the backend also runs the icon pass below, and every time an
AppImage is added, updated or removed the backend ends its document with
an additive `duplicates` scan of the user's desktop-entry pool: AppImage-derived entries (an
`.appimage` path in `TryExec`/`Exec`, or an `X-AppImage-Name` marker)
whose display `Name` or whose resolved AppImage target collide are
grouped, with version-suffixed names (`Foo (v1.0)` vs `Foo (v2.0)`)
deliberately distinct. The scan never deletes anything; it reports.

The same scan stands alone as `--verify-menu-entries` — pure, side-effect
free, and safe to run from anywhere. The journal logs one warning per
group, and the terminal `done` document of an async update carries the
same key so the journal and the notification agree. Per-entry removal
goes through `--remove-duplicate <target>` (`--yes` required with
`--json`), which trashes exactly the one named entry — a plugin-owned
entry (an `apps.ini` record, or an AppImage in the managed folder) also
loses its plugin-owned icon, and its `apps.ini` record when one exists,
with the AppImage itself never touched. The full shape is in
[backend/CONTRACT.md](backend/CONTRACT.md).

For a bulk action there is `--clean-menu` (`--yes` required with
`--json`): it deletes every stale AppImage menu entry (its resolved
`.appimage` target is gone — entries with an unresolvable target are
never treated as stale) and every duplicate-group entry that is not the
kept one (a live entry carrying an `apps.ini` record beats a live
unrecorded entry; a fully stale group is deleted whole). One entry per duplicate group is kept —
duplicates never delete the AppImage itself, and entries a live update
job owns are skipped, never removed.

The same icon pass also runs automatically — no user action, no prompts —
after `--integrate` and on every completed startup sync (see the Startup
sync section above), so a hand-placed AppImage's icon is restored without
anyone having to open the panel. `--clean-menu` adds the removal phase
on top of it. It verifies every plugin-owned entry's icon and repairs
it when missing or refused: a usable retained icon whose `.desktop`
points elsewhere is re-pointed at it; a missing or refused icon is
restored byte-for-byte from the AppImage (written atomically to
`.icons/<stem>.<ext>`, the `.desktop` `Icon=` re-written, `apps.ini`'s
`icon_path` updated); an AppImage that carries no icon is reported honestly
(`applications-other`, the record cleared). Hand-set `Icon=` values are
left alone — a hand-set path whose file still exists is the user's own
icon — unless the named file is gone, which is treated as a broken choice
and repaired like a missing plugin-owned icon. The plugin manages any
AppImage in the managed folder, however it was installed (integrated by
the plugin or hand-placed) — an entry whose ownership cannot be proven is
left entirely alone, and the AppImage file itself is never modified. Per-entry verdicts (`present` / `linked` / `restored` /
`no-icon-in-appimage` / `skipped-update` / `skipped-user` /
`skipped-removed` / `error`) ride the JSON document in the additive
`icons` list.

The panel wires it to a broom button in the toolbar: click opens a
consent card, `Yes` runs the cleanup, and the message and the refreshed
verdict are shown on the panel.

### Integrate picker

The Integrate card takes a pasted path or release URL, quick-picks from
`~/Downloads`, or a **Browse…** button. Browse runs `--pick-file`: the
backend opens a native single-file, AppImage-filtered dialog — the
desktop portal first, `zenity` as the fallback — orchestrating it as an
isolated child process under one absolute 600 s whole-operation
deadline, so a crashed or hung dialog can never take the panel down.
A picked file fills the panel's path field ready to integrate; the fill
itself integrates nothing (and dismisses any preview of a different
path) — the next Enter or **Integrate** press runs the preview flow
below. A cancel is a quiet notice; a missing file chooser reports itself
and the paste-a-path flow keeps working exactly as before. Timeout and
dialog failures surface as banners. The result documents
(`picked` / `cancelled` / `unavailable`, typed `timeout` /
`backend-failed` / `not-local` errors) are mapped defensively and
pinned by `tests-js/parse-harness.mjs`.

### Drop to integrate

Dragging an AppImage file from a file manager onto the bar icon or onto
the panel window opens the Integrate picker with that file already
filled in and its preview card showing — the same confirm-before-install
flow as every other route, so a drop never installs anything by itself.
Only local AppImage files are accepted (a dragged web address is not a
drop here); a selection without an AppImage reports itself as a status,
and a multi-file drop uses the first AppImage and says how many others
were ignored. Hovering a drag over either surface highlights it — the
panel shows a veil with a "Drop to integrate" chip, the bar icon tints
with the theme accent.

### Integrate: preview before install

The panel's Integrate picker is not a one-press commit. Every route into
it — a typed or pasted path/URL (Enter), the picker's **Integrate**
button, a Downloads quick-pick, or a dropped file — first shows a
**preview card** built
by the offline `--preview-integrate` verb: the app name and version read
from the file itself (URL sources show "unknown until download" — the
preview fetches nothing), the destination path, and how the artifact
will be verified at integrate time. A source that publishes no digest
says so up front with a prominent **will install with reduced
assurance** line — before anything is downloaded; an already-integrated
file shows a notice that confirming changes nothing, and a same-app
version conflict says integrate keeps both.

**Confirm** (Enter or the button) then runs the real integrate command —
which re-classifies and re-verifies from scratch, so a file that changed
between preview and confirm is still caught. **Esc** (or Cancel) goes
back to the picker with zero side effects. When the preview itself
fails (bad path, non-AppImage file), the panel shows the error banner
and the picker stays usable.

The preview is advisory: it makes no network requests, never executes
the AppImage, and installs nothing on its own.

### Install from a URL

`--integrate` also takes an https URL — the panel's Integrate field takes
the same value, so you can paste a link instead of a path. The URL is
classified (first match wins) and routed to a download/verify path:

- **GitHub release download URL** → the asset's `sha256` digest from the
  GitHub API is required and verified before install;
- any URL ending in **`.zsync`** → the control file's `SHA-1` line is
  verified when present;
- **GitLab / Codeberg / Forgejo release URL** → the release is looked up
  through the host's API (falling back to a plain static install if that
  lookup fails);
- anything else → the URL is downloaded and installed as a static source.

When the source publishes no digest, the artifact is accepted with reduced
assurance — it must pass the AppImage magic-byte check and match the
advertised size (release-API size or Content-Length) — and a warning is
logged. `--update` never relaxes in this way.

After a successful install the matching update source is auto-configured
from the URL (GitHub / static / GitLab / Codeberg / Forgejo), unless you
already chose one — a manual `--set-update-source` always wins.

### Update sources

Every app's update source is resolved locally, before any network access:
a custom source from `apps.ini` wins, otherwise the AppImage's embedded
`.upd_info` ELF section is routed (`gh-releases-zsync|…` → GitHub,
`zsync|<url>` → static file; anything else → no source). The six managers
below follow the [GearLever update management
docs](https://gearlever.mijorus.it/docs/overview/); the docs' seventh
manager (FTP) is not shipped by this plugin.

| Manager | Source | Config keys |
|---|---|---|
| `StaticFileUpdater` | Static URL | `url` |
| `LatestStaticUpdater` | A landing page's newest-build link | `homepage`, `pattern` |
| `GithubUpdater` | GitHub releases | `repo`, `repo_filename`, `allow_prereleases` |
| `GitlabUpdater` | GitLab releases (custom instances) | `repo_url`, `repo_filename` |
| `CodebergUpdater` | Codeberg releases | `repo`, `repo_filename`, `allow_prereleases` |
| `ForgejoUpdater` | Forgejo releases | `repo_url`, `repo_filename`, `allow_prereleases` |

#### Static URL (`StaticFileUpdater`) — `url`

An https URL to a static AppImage file — e.g.
`https://example.com/downloads/latest.appimage`. The availability check
is informative and digest-free: the URL is HEAD-checked (with an
un-read GET fallback when the server rejects HEAD), the size the server
advertises (`Content-Length`) is compared against the installed file's
size, and a difference means a newer build — GearLever's own requirements
for a static link: the server must support HEAD, return a `Size` header,
and the new file's size must differ from the installed one (its
`Content-Type` must also be one of `application/x-iso9660-appimage`,
`application/vnd.appimage`, `application/x-appimage`,
`binary/octet-stream` or `application/octet-stream` — this plugin does
not inspect it). Like every digest-free source, the check only says
"maybe newer"; installation never installs a plain static URL.

Installation is stricter than the check: a plain static URL publishes no
digest, so the artifact is refused unless the source carries a `.zsync`
control file whose `SHA-1` line is the publisher-attested binding the
plugin will install against (an embedded `zsync|` source installs the
same way). A control file without a SHA-1 line leaves the app's state
indeterminate — never a definite "up to date" — and `--update` still
attempts the download.

#### Latest Static URL (`LatestStaticUpdater`) — `homepage`, `pattern`

Plugin-specific, for plain static hosts that publish only the current
build (e.g. a homepage whose links name the newest AppImage). The https
`homepage` is fetched, every anchor whose FILENAME matches the glob
`pattern` (e.g. `TaskManagerOG-*-x86_64.AppImage`) is resolved relative
to the page, and the match that survives the local-architecture
preference is HEAD-checked and compared to the installed file's size.
Only the latest build is assumed to exist, so a size mismatch means
newer. No version is invented from the filename and no digest is
claimed: like every digest-free source, installation refuses and the
check stays informative.

#### GitHub (`GithubUpdater`) — `repo`, `repo_filename`, `allow_prereleases`

- `repo` — a string of the form `<username>/<repo>`, without additional
  parameters (e.g. `VSCodium/vscodium`).
- `repo_filename` — the name of the release asset, as a glob (`*`) for
  the values that vary per release (e.g. `VSCodium-*-x86_64.AppImage`).
  It is matched against the asset's full name — it must match exactly,
  dots vs spaces included (e.g. `Simplexity.AI-*.AppImage`), not just a
  substring. Many apps publish both x86_64 and arm64 releases; the local
  architecture is preferred when several assets match.
- `allow_prereleases` — a boolean (`0`/`1`/`true`/`false`, plus
  `yes`/`no`/`on`/`off`). When OFF — the default — only the latest
  non-draft release is followed, ignoring new versions flagged as
  drafts (some apps do exactly that); when ON, pre-releases are
  followed.

GitHub is the one release source that verifies a digest before
installing: the release asset's `sha256:<64 hex>` digest (from the
GitHub API) is required — missing or malformed refuses before any byte
is downloaded — and the downloaded file is verified against it. A
`gh-releases-zsync|…` embedded source is routed through the same path,
keyed off the embedded string's five fields instead of the config.
(The other release managers — GitLab/Codeberg/Forgejo — expose no
digest and refuse installation; a static source can only install through
a zsync SHA-1 control file.)

#### GitLab (`GitlabUpdater`) — `repo_url`, `repo_filename`

- `repo_url` — the URL of the repo, without additional parameters (e.g.
  `https://gitlab.com/librewolf-community/browser/appimage`); custom
  GitLab instances are supported.
- `repo_filename` — the release asset name as a glob (e.g.
  `LibreWolf-*.x86_64.AppImage`); many apps publish both x86_64 and
  arm64 releases, and the local architecture is preferred.

The GitLab release API exposes no digest metadata, so this source is
informative only: the check is the size comparison and installation
refuses — nothing could be verified against.

#### Codeberg (`CodebergUpdater`) — `repo`, `repo_filename`, `allow_prereleases`

- `repo` — a string of the form `<username>/<repo>` (e.g.
  `sonusmix/sonusmix`).
- `repo_filename` — the release asset name as a glob (e.g.
  `org.sonusmix.Sonusmix-*.AppImage`); many apps publish both x86_64 and
  arm64 releases, and the local architecture is preferred.
- `allow_prereleases` — same meaning as GitHub's: when OFF, drafts and
  pre-releases are excluded from the release lookup; when ON they are
  followed.

Codeberg exposes the Gitea release API with no digest metadata, so the
source is informative only: the check is the size comparison and
installation refuses.

#### Forgejo (`ForgejoUpdater`) — `repo_url`, `repo_filename`, `allow_prereleases`

- `repo_url` — the URL of the repo, without additional parameters (e.g.
  `https://git.eden-emu.dev/eden-emu/eden`); custom instances are
  supported.
- `repo_filename` — the release asset name as a glob (e.g.
  `Eden-Linux-*-amd64-clang-pgo.AppImage`); many apps publish both
  x86_64 and arm64 releases, and the local architecture is preferred.
- `allow_prereleases` — same meaning as GitHub's: when OFF the source
  follows the latest release; when ON it follows pre-releases as well.

Like GitLab and Codeberg, the Forgejo release API exposes no digest
metadata: the check is the size comparison and installation refuses.

The panel's source editors pre-fill from the stored config when opened
(read back via `--get-update-source`).

Per-app sources live in
`$XDG_CONFIG_HOME/io.github.jeffsauer.appetizer/apps.ini` (GearLever-
compatible INI); global settings in `…/settings.json` —
`appimages_default_folder`, `include_version_in_menu`, `update_check_enabled`,
`update_check_interval_minutes` (minimum 15) and
`update_check_delay_minutes`, all writable via `--set-setting`. Toggling
`include_version_in_menu` rewrites every installed menu entry's `Name`
(the ` (<version>)` suffix follows the setting), through
`--refresh-menu-names`. Changing `appimages_default_folder` does more: the
save chain runs `--clean-menu` (trashing, never deleting, every menu entry
whose target now lives outside the new folder — the plugin manages only the
configured folder), then `--sync` (integrating every AppImage in the new
folder in place, verifying the icons of the entries that remain and
rewriting the menu names to match the version setting), then re-reads the
settings and re-lists, so the panel and the bar converge on the folder the
setting now names.

**Setting the source from the CLI.** Per the [GearLever CLI
docs](https://gearlever.mijorus.it/docs/update-source/), the same update
management is reachable from the command line — this plugin ships
`python3 backend/main.py` instead of the `gearlever` alias:

```sh
# list the managers (and, with --json, the keys each one accepts)
python3 backend/main.py --list-update-managers --json

# set a custom source for an app (<target>: AppImage path, desktop id or app name)
python3 backend/main.py --set-update-source <target> --manager GithubUpdater \
  repo=<username>/<repo> \
  repo_filename=<pattern> \
  allow_prereleases=1       # booleans: 0/1, true/false (also yes/no, on/off)

# read the stored source back; remove it again
python3 backend/main.py --get-update-source <target> --json
python3 backend/main.py --set-update-source <target> --unset
```

Every manager is configured with exactly the set of keys it accepts —
missing or extra keys are a usage error, so `--list-update-managers --json`
is the source of truth for what a given manager takes. `--unset` removes
the stored config again; a manual `--set-update-source` always beats the
embedded `.upd_info` routing.

### Updating

**Check updates** sweeps every configured source and marks each row with
a pending release; the row's Update button starts the update as a
**detached background job** (the `--update --async` form above) — the
panel stays responsive, several apps
can update at once, and a running job never blocks anything else. A row
shows its version (with the running dot) on one line and its update
status on the next: the pending release, `cannot verify` for a source
that cannot prove its artifact, or the live job progress. That pending
state comes from the last real check and is remembered — every listing
re-reads the backend's durable record — so it does not appear and vanish
as the panel refreshes, and it goes away when the update is applied.
While a job runs, its row shows live progress (percent, plus a byte pair
when the source declares a real download size). A job's state lives in a
small document on disk (`$XDG_STATE_HOME/io.github.jeffsauer.appetizer/
jobs/`), so closing the panel — or restarting the shell mid-download —
loses nothing: reopening shows the job still running, and a job whose
updater died (or whose heartbeat went quiet) shows an interrupted notice
with the Update button ready to retry. Outcomes show in the panel as
they finish, and the background checker announces new updates and
outcomes with desktop notifications. A janitor sweep expires settled job
documents (and their logs) after 24 h. While a row's job is still
running its Remove button stays disabled — the job installs over that
AppImage, so removing it mid-flight would leave the new release with no
target (the armed "Remove?" confirm honours the same block).

**Update all** is the header's batch action, enabled while any row has a
pending release the backend would accept. The click opens one consent
card naming every pending app and how many processes the batch would
close, and spawns nothing until you accept (`Enter`; `Esc` cancels).
Accepting starts one background job per app — each with the same per-app
claim as the row's Update button — so a running app is closed only after
that confirmation, and an app whose source cannot prove its artifact is
never offered. Each app's done line names the AppImage; the current line is
cleared the moment the last app settles (a failed or refused app still
counts as settled — an error banner is the one notice the batch leaves up).

A running app is the one exception to that one-click flow: **Update**
asks first, naming the app and how many processes the confirm will
close, and spawns nothing until you confirm (`Enter`; `Esc` cancels).
The panel then starts the job with the `--kill-running` grant: the
backend closes the app when the job starts — but only when the source
really has a newer release, never for an update that turns out to be
`up-to-date` — and again immediately before it replaces the file,
records the close as `force_quit` in the job document, and the done
line says the app was closed. A close that needed `SIGKILL` says
force-quit instead, and an `error` document carries the same record
with a line clause saying the app was closed *before* the update
failed. From a terminal `--update` asks the same question, while a
script gets `skipped-running` (its message names `--kill-running`)
unless it passes the flag itself; `--async` asks too when stdin is a
terminal, so a background job started by hand is no longer implicitly
non-interactive. If a target process cannot be closed (its signal is
refused, or it ignores `SIGTERM` and `SIGKILL`), the job stops with an
error naming the surviving pid(s) instead of replacing the file behind
a live app. `--keep-both` never closes anything: it installs a second
file beside the running one, so `--kill-running` adds nothing there and
the running guard neither asks nor skips.
`--force` is the opposite and unchanged: replace the AppImage under the
running app, closing nothing.

## Plugin layout

```
manifest.json     Omarchy plugin manifest (bar-widget + panel + service)
BarWidget.qml     Bar entry: icon + count badge, summons the panel
Panel.qml         Main panel (list, picker, update rows, settings card, states, Escape via PanelKeyCatcher)
SafeTextField.qml Clipboard-safe text field (permanently readOnly + key-driven editing + bounded fail-closed wl-paste) — every text entry goes through it; mirrors qs.Ui.TextField's `foreground`/`accent` theming
Service.qml       Background update checker (scheduled --fetch-updates sweeps)
                   + startup sync (every start, after a folder change too)
ThemeIcon.qml     Theme-colored tabler icon (runtime currentColor tint)
lib/Model.js      Shared state store (items cache, counts, busy flags, JSON mapping)
lib/Backend.js    Process wrapper for the backend CLI (watchdog, tolerant JSON parse)
lib/JobDocs.js    Update-job document reader (parse, classify, adopt — node-tested decision table)
icons/            Bundled tabler SVGs (cube-unfolded, plus, refresh, trash, player-play, settings, arrow-up, cloud-download, pin; MIT) + LICENSE-TABLER.md
backend/          Python stdlib CLI (derived from GearLever)
```

## Releases / versioning

The version lives in `manifest.json`. To cut a release: bump that
version, commit, then push a tag `v<version>` (bump first, tag second).
Pushing the tag triggers [.github/workflows/release.yml](.github/workflows/release.yml),
which verifies the tag matches the manifest version, runs the same tests
as CI, packages the runtime file set into
`io.github.jeffsauer.appetizer-<version>.zip` (it unpacks into a folder
named after the plugin id), and publishes a GitHub Release with
auto-generated notes. Running the workflow manually (`workflow_dispatch`)
is a dry run: the zip is uploaded as a build artifact and nothing is
published.

