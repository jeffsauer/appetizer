# verify_menu.py — the duplicate menu-entry scan and the single-entry removal.
# Released under the GNU GPL-3.0 — see the repo's LICENSE for terms.
#
# Why this exists: every integrate copies a .desktop entry into the user's
# applications directory, and a user-managed entry may be written by hand
# or by another tool for the same app. Two entries for one app is what the
# desktop menu shows twice, so the plugin verifies after every mutation
# (integrate / update / remove / the sync) and reports the
# duplicates it finds. The scan is pure: it reads only the applications
# directory and json-parses the entries, never writes anything, never
# deletes anything, and never fails a mutation — it is additive to the
# mutation's own document (`duplicates`), or a quiet result of the
# --verify-menu-entries verb.
#
# Scope: AppImage-derived entries only — a desktop entry whose TryExec or
# Exec carries a .appimage path, or which carries the plugin's
# X-AppImage-Name key. A hand-copied non-AppImage entry is never touched
# by the scan. Duplicate criteria: same display Name OR same Exec/TryExec
# AppImage target (a group reports how it matches: same-name, same-target
# or same-name+same-target). A version-suffixed Name ("TextureCraft" vs
# "TextureCraft (0.6.1)") is a DIFFERENT name and is never flagged.
#
# Removal is a separate, explicit verb: --remove-duplicate trashes exactly
# one entry the scan reported. It never touches the AppImage file itself,
# never touches the other entries in its group (the user picks which to
# drop), and refuses to remove an entry a live update job owns.

import json
import logging
import os
import re
import shlex
import stat
import sys
import types

from .. import constants, jobs, settings, trash, extractor, janitor, icon, launch
from ..desktop_entry import DesktopEntry
from ..ini_config import Config
from ..install_writes import _atomic_write_bytes
from .envelope import (EXIT_OK, EXIT_USAGE, OperationError, UsageError,
                       _ask, _emit_progress, _print_json, _reject_unknown_options,
                       _remove_flag_value, appimage_provider)

# An entry that cannot be classified (unreadable, not a regular file, a
# botched parse) is counted as skipped, never raised: the scan must answer
# for the files it can read even when one is broken.


def _normalize_name(name):
    """Display-name comparison key: case-insensitive, whitespace-collapsed."""
    return re.sub(r'\s+', ' ', (name or '').strip().lower())


def _normalize_target(raw):
    """A target comparable across spellings: tilde-expanded and absolute,
    never cwd-dependent. A relative target stays untouched — two entries
    pointing at the same relative file are still compared as strings."""
    raw = (raw or '').strip()
    if not raw:
        return ''
    if raw.startswith('~'):
        raw = os.path.expanduser(raw)
    if os.path.isabs(raw):
        return os.path.normpath(raw)
    return raw


def _appimage_token_path(token):
    """The path inside an Exec token, or '' when the token does not carry
    a .appimage path.

    Handles the raw-path token (`/path/app.AppImage`), an env-assignment
    carrying the image as its value (`FORMVIS_PROGRAM=/path/app.AppImage`),
    and the env/launcher prefix shape (`env NAME=value /launcher --flag`
    is an env token, not a launcher). Only the path part is returned — a
    `NAME=` prefix never leaks into the target.
    """
    token = (token or '').strip()
    if not token:
        return ''
    # env assignment: NAME=path.AppImage — only the value part can be a
    # path. A bare path can carry '=' (e.g. an odd directory name), so only
    # treat the token as an assignment when the left side is a valid name.
    assign = re.match(r'^[A-Za-z_][A-Za-z0-9_]*=(.*)$', token)
    if assign and assign.group(1).lower().endswith('.appimage'):
        return assign.group(1)
    if token.lower().endswith('.appimage'):
        return token
    return ''


def _image_target(entry):
    """The .appimage file an entry points at, or ''.

    TryExec first (the raw path, no argv to parse), then the Exec line —
    an env-prefixed Exec is split with shlex so a quoted path survives.
    """
    try:
        tryexec = entry.getTryExec() or ''
    except Exception:
        tryexec = ''
    if tryexec.strip():
        cand = tryexec.strip()
        if cand.lower().endswith('.appimage'):
            return cand
    try:
        exec_text = entry.getExec() or ''
    except Exception:
        exec_text = ''
    if not exec_text:
        return ''
    try:
        tokens = shlex.split(exec_text, posix=True)
    except ValueError:
        tokens = exec_text.split()
    for token in tokens:
        path = _appimage_token_path(token)
        if path:
            return path
    # Fallback for a botched quoting in Exec: the last .appimage-suffixed
    # run of non-space characters, with any NAME= prefix stripped.
    matches = re.findall(r"[^\s'\";&|]+\.appimage", exec_text, re.IGNORECASE)
    if matches:
        for match in reversed(matches):
            path = _appimage_token_path(match)
            if path:
                return path
        return matches[-1]
    return ''


def _entry_kind(entry, exec_text, in_managed=None):
    """'plugin' when the entry is (at least partly) the plugin's own: it
    carries the plugin's X-AppImage-Name marker, its Exec routes through
    the plugin backend, or its resolved .appimage target lives inside the
    managed folder — the policy: any AppImage in the managed folder is
    plugin-owned, however it was installed. Everything else is a user entry."""
    if (entry.get('X-AppImage-Name') or '').strip():
        return 'plugin'
    if exec_text and '/backend/main.py' in exec_text.lower():
        return 'plugin'
    if in_managed is True:
        return 'plugin'
    return 'user'


def _is_inside_managed(target):
    """True/False/None: whether the entry's resolved .appimage target
    lives inside the managed folder.

    None when the target cannot be judged — no target, or a relative one
    whose meaning would depend on the caller's cwd. An entry whose
    containment cannot be proven is never treated as out-of-folder, the
    same rule the stale check applies: prove it, never guess it."""
    if not target:
        return None
    resolved = _normalize_target(target)
    if not resolved or not os.path.isabs(resolved):
        return None
    return settings.is_in_managed_folder(resolved)


def _collect_entries(applications_dir):
    """Read every top-level *.desktop in `applications_dir`.

    Returns (entries, skipped): entries are AppImage-derived, normalized
    {path, name, execTarget, kind, in_managed} dicts — `in_managed` is
    True/False/None (None = the target cannot be judged); skipped is
    [{path, error}].

    Never raises for a broken entry; only a directory that cannot be
    listed or walked is a typed failure (the caller decides whether that
    is fatal — the scan itself is best-effort, the mutation never dies on it).
    """
    entries = []
    skipped = []
    try:
        names = sorted(os.listdir(applications_dir))
    except OSError as e:
        raise OperationError(f'cannot read the user applications folder '
                             f'{applications_dir}: {e}') from e

    for name in names:
        if not name.lower().endswith('.desktop'):
            continue
        path = os.path.join(applications_dir, name)
        try:
            st = os.lstat(path)
        except OSError as e:
            skipped.append({'path': path, 'error': str(e)})
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            skipped.append({'path': path, 'error': 'not a regular file'})
            continue
        try:
            entry = DesktopEntry(path)
        except Exception as e:
            skipped.append({'path': path, 'error': str(e)})
            continue
        try:
            exec_text = entry.getExec() or ''
        except Exception:
            exec_text = ''
        target = _image_target(entry)
        if not target and not (entry.get('X-AppImage-Name') or '').strip():
            # Outside the AppImage-derived scope: never a duplicate candidate.
            continue
        in_managed = _is_inside_managed(target)
        entries.append({
            'path': path,
            'name': (entry.getName() or '').strip(),
            'execTarget': _normalize_target(target) if target else '',
            'kind': _entry_kind(entry, exec_text, in_managed),
            'in_managed': in_managed,
        })

    entries.sort(key=lambda e: e['path'])
    return entries, skipped


def _group_entries(entries):
    """Union-find over the entries: two entries are in the same group when
    they share a display Name OR a target. A group with < 2 entries is not
    a duplicate. The reason reflects the strongest uniform keys the group
    shares; a chain that yields no uniform key reports 'mixed'."""
    n = len(entries)
    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_name = {}
    for i, e in enumerate(entries):
        key = _normalize_name(e['name'])
        if key:
            by_name.setdefault(key, []).append(i)
    for idxs in by_name.values():
        for i in idxs[1:]:
            union(idxs[0], i)

    by_target = {}
    for i, e in enumerate(entries):
        if e['execTarget']:
            by_target.setdefault(e['execTarget'], []).append(i)
    for idxs in by_target.values():
        for i in idxs[1:]:
            union(idxs[0], i)

    groups_by_root = {}
    for i in range(n):
        groups_by_root.setdefault(find(i), []).append(i)

    groups = []
    for idxs in groups_by_root.values():
        if len(idxs) < 2:
            continue
        group = [entries[i] for i in idxs]
        group.sort(key=lambda e: e['path'])
        names = set(_normalize_name(e['name']) for e in group) - {''}
        targets = set(e['execTarget'] for e in group) - {''}
        if len(names) == 1 and len(targets) == 1:
            reason = 'same-name+same-target'
        elif len(names) == 1:
            reason = 'same-name'
        elif len(targets) == 1:
            reason = 'same-target'
        else:
            reason = 'mixed'
        group_name = next(iter(names)) if len(names) == 1 else ''
        group_target = next(iter(targets)) if len(targets) == 1 else ''
        # The display name of the first agreeing entry, never the key.
        display_name = ''
        if len(names) == 1:
            for e in group:
                if _normalize_name(e['name']) == group_name:
                    display_name = e['name']
                    break
        groups.append({
            'reason': reason,
            'name': display_name,
            'execTarget': group_target,
            'entries': group,
        })

    groups.sort(key=lambda g: (g['execTarget'] or g['name'],
                               g['entries'][0]['path']))
    return groups


def scan_duplicates():
    """The pure duplicate scan: reads the user applications directory and
    reports every AppImage-derived entry group that duplicates another.

    Never raises for a broken entry; raises OperationError ONLY when the
    directory cannot be listed (a missing directory is a clean empty scan).
    Never deletes anything. Returns the JSON-shaped dict."""
    applications_dir = constants.user_applications_dir()
    if not os.path.isdir(applications_dir):
        return {
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'clean',
            'checked': 0,
            'skipped': [],
            'duplicates': [],
            'outside_managed_folder': [],
        }

    entries, skipped = _collect_entries(applications_dir)
    groups = _group_entries(entries)
    outside = [{
        'path': e['path'],
        'name': e['name'],
        'execTarget': e['execTarget'],
        'kind': e['kind'],
    } for e in entries if e['in_managed'] is False]
    return {
        'schema_version': constants.JSON_SCHEMA_VERSION,
        'result': 'duplicates' if (groups or outside) else 'clean',
        'checked': len(entries),
        'skipped': skipped,
        'duplicates': groups,
        'outside_managed_folder': outside,
    }


def duplicates_for_mutation():
    """Best-effort scan for a mutation verb's JSON document.

    Returns the scan document, or None when the scan itself could not run
    (the applications directory is unreadable): callers merge it under the
    additive `duplicates` key and nothing more. Never raises, never fails
    the mutation it rides."""
    try:
        return scan_duplicates()
    except Exception as e:
        logging.warning('duplicate menu-entry scan failed: %s', e)
        return None


def _record_for_entry(entry_path):
    """The apps.ini record whose desktop_file_path is `entry_path`
    (realpath-compared), or None. A record means the entry was installed
    through the plugin; hand-placed entries carry none."""
    try:
        want = os.path.realpath(entry_path)
    except OSError:
        return None
    for _section_key, rec in Config.iter_app_records():
        dp = rec.get('desktop_file_path', '')
        if not dp:
            continue
        try:
            if os.path.realpath(dp) == want:
                return rec
        except OSError:
            continue
    return None


def _is_plugin_owned(entry, record):
    """True when this entry is the plugin's own — it carries an apps.ini
    record, OR its .appimage target lives inside the managed folder.

    The folder rule is the policy: any AppImage in the managed folder is
    considered plugin-owned, however it was installed (integrated by the
    plugin, or hand-placed). Entries whose target cannot be proven to be
    inside the folder are never treated as plugin-owned."""
    if record is not None:
        return True
    return entry.get('in_managed') is True


def _resolve_duplicate_entry(target):
    """Resolve a --remove-duplicate target to an entry the scan would
    report (AppImage-derived), or raise UsageError.

    Precedent of envelope._resolve_target, but scoped to the scan:
    1. exact path (or anything the applications-dir scan sees as the path)
    2. desktop id — the basename with or without the .desktop suffix
    3. case-insensitive display name
    """
    applications_dir = constants.user_applications_dir()
    entries, _skipped = _collect_entries(applications_dir)
    target = (target or '').strip()
    if not target:
        raise UsageError('missing argument: --remove-duplicate <target>')

    wanted_id = target[:-8] if target.lower().endswith('.desktop') else target

    for e in entries:
        if e['path'] == target:
            return e
    for e in entries:
        if os.path.basename(e['path']) == wanted_id + '.desktop':
            return e
    for e in entries:
        if _normalize_name(e['name']) == _normalize_name(target):
            return e
    raise OperationError(
        f'no AppImage-derived menu entry {target!r} found '
        f'(see --verify-menu-entries for the current duplicates)')


def _entry_job_refusal(entry):
    """A refusal message when a live update job owns this entry, else None.

    Plugin-owned entries only: that is the only kind a job can claim. A
    hand-written entry whose AppImage target cannot be proven to be inside
    the managed folder is never refused.
    """
    record = _record_for_entry(entry['path'])
    if not _is_plugin_owned(entry, record):
        return None
    desktop_id = os.path.basename(entry['path'])
    try:
        active = jobs.active_job(desktop_id)
    except Exception as e:
        logging.warning('could not read the active job: %s', e)
        active = None
    if active is not None:
        return (f'{entry["path"]} is being updated by a running job '
                f'(pid {active.get("pid")}); refusing to remove it')
    try:
        held = jobs.claim_held(desktop_id)
    except Exception:
        held = False
    if held:
        return (f'{entry["path"]} is being updated right now; refusing to '
                f'remove it')
    return None


def _remove_entry_surgically(entry, force_delete):
    """The surgical removal of exactly one entry the scan reported.

    Exactly: the .desktop file (always), plus — for a plugin-owned entry
    (one with an apps.ini record, or one whose AppImage lives inside the
    managed folder) — the plugin-owned icon it points at and, when a
    record exists, its apps.ini record. Never touches the AppImage file,
    other entries, or any record not owned by this entry.

    Returns (removed_files, icon, icon_deleted, record_deleted). Raises
    OperationError when the .desktop file itself cannot be removed.
    """
    entry_path = entry['path']
    record = _record_for_entry(entry_path)
    plugin_owned = _is_plugin_owned(entry, record)

    removed_files = []

    def _trash(path):
        ok = _trash_file(path, force_delete)
        if ok:
            removed_files.append(path)
        return ok

    # 1) the .desktop file itself — always.
    if not _trash(entry_path):
        raise OperationError(f'could not remove {entry_path}')

    # 2) icon + record, plugin-owned entries only: the icon is either the
    #    path recorded at install time or an entry inside the managed
    #    folder's .icons tree with a matching stem; the record goes with
    #    the entry (no orphan records).
    icon = None
    icon_deleted = False
    if plugin_owned:
        candidate = _plugin_icon_candidates(entry_path, record)
        if candidate and _trash(candidate):
            icon = candidate
            icon_deleted = True

    record_deleted = False
    if plugin_owned and record:
        try:
            # The record lives under the md5 of the recorded AppImage path;
            # a pseudo-element with that path is what delete_app_config
            # wants. The AppImage itself stays untouched.
            appimage_path = record.get('appimage_path') or record.get(
                'file_path') or ''
            if appimage_path:
                pseudo = types.SimpleNamespace(file_path=appimage_path)
                Config.delete_app_config(pseudo)
                record_deleted = True
        except Exception as e:
            logging.warning('could not delete the apps.ini record for %s: %s',
                            entry_path, e)

    return removed_files, icon, icon_deleted, record_deleted


def _trash_file(path, force_delete):
    """Trash one file (delete when --delete). Mirrors provider_uninstall."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
        logging.warning('refusing to remove non-regular path: %s', path)
        return False
    if force_delete:
        os.remove(path)
        return True
    try:
        trash.send_to_trash(path)
        return True
    except Exception as e:
        logging.warning('Trashing %s failed (%s); removing it instead...',
                        path, e)
        try:
            os.remove(path)
            return True
        except OSError:
            return False


def _plugin_icon_candidates(entry_path, record):
    """The icon file a plugin-owned entry may have: the path recorded at
    install time, or anything inside the managed-folder .icons tree whose
    stem matches this desktop's id. Anything else is the user's business."""
    default_folder = os.path.realpath(
        appimage_provider._get_appimages_default_destination_path())
    recorded = (record or {}).get('icon_path') or ''
    candidates = []
    if recorded:
        candidates.append(recorded)
    stem = os.path.splitext(os.path.basename(entry_path))[0]
    icons_dir = os.path.join(default_folder, '.icons')
    if os.path.isdir(icons_dir):
        try:
            for name in os.listdir(icons_dir):
                if os.path.splitext(name)[0] == stem:
                    candidates.append(os.path.join(icons_dir, name))
        except OSError:
            pass
    for candidate in candidates:
        try:
            st = os.lstat(candidate)
            if stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
                return candidate
        except OSError:
            continue
    return None


# ---- icon verification ----------------------------------------------------
#
# An installed app whose icon file is missing (a deleted .icons folder, a
# hand-removed icon) shows no panel icon and a system-menu entry pointing
# at a file that does not exist. This phase re-verifies every plugin-owned
# entry against its AppImage: a retained icon that passes the display gate
# is left alone (or its .desktop entry is re-pointed at it), and a missing
# or refused one is restored byte-for-byte from the AppImage — written
# back atomically, the .desktop Icon rewritten to point at it, apps.ini's
# icon_path updated to match.
#
# The AppImage file itself is never touched. Hand-set .desktop Icons are
# left entirely alone — and the plugin manages any AppImage found in the
# managed folder (however it was installed): entries whose ownership cannot
# be proven are left entirely alone. Entries a live update job owns, and
# entries being removed this run, are skipped and reported. Verification
# never raises: a broken AppImage, a missing record or an unwritable tree
# is a reported verdict, not a crash.

_ICON_PROBE_EXTENSIONS = ('.png', '.svg')


def _owned_icon_paths(record, icons_dir, stem):
    """The .icons file paths this plugin owns for one entry: the recorded
    icon path (realpath-compared) and any matching-stem file inside the
    managed .icons folder. Anything else is the user's hand-set business."""
    recorded = (record or {}).get('icon_path') or ''
    paths = set()
    if recorded:
        try:
            paths.add(os.path.realpath(recorded))
        except OSError:
            pass
    try:
        icons_real = os.path.realpath(icons_dir)
    except OSError:
        icons_real = icons_dir
    try:
        for ext in _ICON_PROBE_EXTENSIONS + ('.xpm',):
            candidate = os.path.join(icons_dir, stem + ext)
            paths.add(os.path.realpath(candidate))
    except OSError:
        pass
    return paths


def _missing_hand_set_icon(current):
    """True when a hand-set Icon names a file that no longer exists.

    A theme-name Icon (no path separator, e.g. `nvim`, `applications-other`)
    is the user's theme lookup — never a file reference — so it is never
    reported here. A path-like value (absolute, or relative with a
    separator) whose file is gone is a broken choice, not a deliberate
    one: the cleanup repairs the entry rather than claiming the icon is
    present."""
    if not current or '/' not in current:
        return False
    try:
        return not os.path.exists(os.path.expanduser(current))
    except OSError:
        return False


def _is_plugin_owned_icon(current, owned_paths, icons_real, stem):
    """True when `current` resolves to a path the plugin owns."""
    if not current:
        return False
    try:
        current_real = os.path.realpath(current)
    except OSError:
        return False
    if current_real in owned_paths:
        return True
    # the .desktop may point at a file inside .icons whose stem matches
    # even if it is not one of the two probe extensions (e.g. .xpm)
    try:
        if (os.path.dirname(current_real) == icons_real
                and os.path.splitext(os.path.basename(current_real))[0] == stem):
            return True
    except Exception:
        pass
    return False


def _plan_one_icon(entry, removed_paths, reg, dirty, icons_dir):
    """The verdict and planned action for one entry — never writes.

    Never raises for an entry: the caller wraps the call so a corrupt
    entry becomes a reported verdict, not a crash. Entries the caller is
    removing are skipped-removed; entries a live update job owns are
    skipped-update; entries whose ownership cannot be proven are
    skipped-user."""
    path = entry['path']
    name = entry['name'] or os.path.basename(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    record = _record_for_entry(path)

    verdict = {'desktop_file_path': path, 'name': name, 'stem': stem,
               'icon_file': '', 'error': ''}

    if not stem:
        verdict['verdict'] = 'skipped-user'
        verdict['error'] = 'no desktop id'
        return verdict, None

    if path in removed_paths:
        verdict['verdict'] = 'skipped-removed'
        return verdict, None

    refusal = _entry_job_refusal(entry)
    if refusal:
        verdict['verdict'] = 'skipped-update'
        verdict['error'] = refusal
        return verdict, None

    if not _is_plugin_owned(entry, record):
        verdict['verdict'] = 'skipped-user'
        return verdict, None

    # Recorded installs carry the authoritative AppImage path; a
    # hand-placed entry is read from its own .desktop target.
    if record:
        appimage_path = record.get('appimage_path') or record.get('file_path') or ''
    else:
        appimage_path = entry.get('execTarget') or ''
    if not appimage_path:
        verdict['verdict'] = 'error'
        verdict['error'] = 'apps.ini record carries no AppImage path'
        return verdict, None
    if not os.path.isfile(appimage_path):
        verdict['verdict'] = 'error'
        verdict['error'] = f'AppImage is missing on disk: {appimage_path}'
        return verdict, None

    try:
        current = DesktopEntry(path=path).Icon or ''
    except Exception:
        current = ''

    try:
        icons_real = os.path.realpath(icons_dir)
    except OSError:
        icons_real = icons_dir
    owned_paths = _owned_icon_paths(record, icons_dir, stem)

    current_owned = (_is_plugin_owned_icon(current, owned_paths,
                                           icons_real, stem)
                     if current else False)

    # 1) A hand-set icon is the user's business: never managed, never
    #    rewritten. The generic "applications-other" fallback is not a
    #    file — it rides the "no icon" arm below. A hand-set path whose
    #    file is gone is a broken choice, not a deliberate one: it
    #    falls through to the same restore/re-point treatment the
    #    plugin already gives a missing plugin-owned icon (the
    #    .desktop is the plugin's own file — the install path wrote it
    #    and the cleanup already rewrites its Icon=).
    if (current and not current_owned and current != 'applications-other'
            and not _missing_hand_set_icon(current)):
        verdict['verdict'] = 'present'
        verdict['icon_file'] = current
        return verdict, None

    # 2) A usable retained icon: the panel gate proves it. Prefer the
    #    file the .desktop already points at.
    usable = None
    for ext in _ICON_PROBE_EXTENSIONS:
        candidate = os.path.join(icons_dir, stem + ext)
        if not os.path.exists(candidate):
            continue
        if janitor.verify_retained_icon(candidate, reg, dirty):
            usable = candidate
            break
    if usable and current == usable:
        verdict['verdict'] = 'present'
        verdict['icon_file'] = usable
        return verdict, {'kind': 'record',
                         'dest': usable,
                         'record_icon_path': usable}
    if usable:
        verdict['verdict'] = 'linked'
        verdict['icon_file'] = usable
        return verdict, {'kind': 'repoint',
                         'dest': usable,
                         'record_icon_path': usable}

    # 3) Nothing usable — restore from the AppImage itself.
    data = extractor.read_icon_in_place(appimage_path)
    if data is None:
        verdict['verdict'] = 'no-icon-in-appimage'
        verdict['icon_file'] = ''
        if (current_owned
                or (current and _missing_hand_set_icon(current))) \
                and current != 'applications-other':
            # the entry still points at a missing/refused plugin-owned
            # file: re-point it at the generic fallback and clear the
            # record, so the menu shows an honest entry
            return verdict, {'kind': 'repoint',
                             'dest': 'applications-other',
                             'record_icon_path': ''}
        return verdict, None

    ext = ('.svg' if extractor.image_format(data) == 'image/svg+xml'
           else '.png')
    dest = os.path.join(icons_dir, stem + ext)
    verdict['verdict'] = 'restored'
    verdict['icon_file'] = dest
    return verdict, {'kind': 'restore',
                     'dest': dest,
                     'data': data,
                     'ext': ext,
                     'stem': stem,
                     'record_icon_path': dest}


def _plan_icons(entries, removed_paths, reg, dirty):
    """Decide what every entry needs icon-wise — writes nothing itself.

    Returns (verdicts, actions): one entry per input entry. `verdicts[i]`
    is the JSON-serialisable record; `actions[i]` is the planned change
    (or None) for the apply stage. Entries the caller is removing are
    skipped-removed; entries a live update job owns are skipped-update;
    entries whose ownership cannot be proven are skipped-user. Never raises.
    """
    verdicts = []
    actions = []
    default_folder = os.path.realpath(
        appimage_provider._get_appimages_default_destination_path())
    icons_dir = os.path.join(default_folder, '.icons')

    for entry in entries:
        try:
            verdict, action = _plan_one_icon(entry, removed_paths, reg,
                                             dirty, icons_dir)
        except Exception as e:
            # A single entry that cannot be planned is a reported verdict,
            # never a crash: the rest must still be verified.
            path = ''
            name = ''
            stem = ''
            if isinstance(entry, dict):
                path = entry.get('path') or ''
                name = entry.get('name') or ''
                stem = os.path.splitext(os.path.basename(path))[0] if path else ''
            verdict = {'desktop_file_path': path,
                       'name': name or os.path.basename(path),
                       'stem': stem, 'icon_file': '',
                       'verdict': 'error', 'error': str(e)}
            action = None
        verdicts.append(verdict)
        actions.append(action)

    return verdicts, actions


def _apply_icon_action(path, record, action):
    """Execute one planned icon action. Returns an error string or ''.

    Restores the .icons file (descriptor-safe, 0o644), removes sibling
    files of the same stem the install path removes, rewrites the
    .desktop Icon only when it points somewhere else, and updates the
    apps.ini record's icon_path. Best-effort; never raises.
    """
    try:
        if action['kind'] == 'restore':
            default_folder = os.path.realpath(
                appimage_provider._get_appimages_default_destination_path())
            icons_dir = os.path.join(default_folder, '.icons')
            os.makedirs(icons_dir, exist_ok=True)
            _atomic_write_bytes(action['data'], action['dest'], 0o644)
            keep_ext = action['ext']
            for other in ('.png', '.svg', '.xpm'):
                if other == keep_ext:
                    continue
                try:
                    os.remove(os.path.join(icons_dir, action['stem'] + other))
                except OSError:
                    pass

        # .desktop Icon rewrite: only when the entry points somewhere else
        if action['kind'] != 'record':
            try:
                entry = DesktopEntry(path=path)
            except Exception:
                return 'could not read the .desktop entry'
            wanted = action['dest']
            if (entry.Icon or '') != wanted:
                entry.Icon = wanted
                entry.write_file(path)

        # the record's icon_path: keep it truthful
        if action.get('record_icon_path', None) is not None:
            _set_record_icon_path(record, action['record_icon_path'])
        return ''
    except Exception as e:
        logging.warning('icon verification failed for %s: %s', path, e)
        return str(e)


def _set_record_icon_path(record, icon_path):
    """Repoint apps.ini's icon_path — best-effort, never raises."""
    if not record:
        return
    try:
        if (record.get('icon_path') or '') == (icon_path or ''):
            return
        data = dict(record)
        data['icon_path'] = icon_path or ''
        appimage_path = record.get('appimage_path') or record.get('file_path') or ''
        pseudo = types.SimpleNamespace(file_path=appimage_path,
                                       name=record.get('name') or '')
        Config.set_app_config(pseudo, data)
    except Exception as e:
        logging.warning('could not update the apps.ini record for %s: %s',
                        record.get('desktop_file_path') or '', e)


def icons_for_menu(progress=None):
    """Best-effort verification of every plugin-owned entry's icon.

    The icon half of --clean-menu, with no removal phase and no prompts:
    every AppImage-derived entry is planned against the display gate and
    the AppImage bytes, and the planned changes are applied — a missing
    or refused icon is restored byte-for-byte from the AppImage, a
    retained icon is re-pointed, the .desktop Icon is rewritten to match,
    apps.ini's icon_path is kept truthful.

    Never raises: a directory that cannot be listed yields an empty
    result, a broken AppImage or an unwritable tree is a reported verdict.
    The AppImage file itself is never touched and hand-set icons that
    exist are never managed.

    `progress`, when given, is called once per scanned entry — right
    before that entry's work — as `progress('verifying-icons', name=<name>)`.
    The sync flow hands the caller the per-app progress line; the other
    callers pass nothing and the pass is silent.

    Returns the verdict list — one record per scanned entry (the same
    shape the additive `icons` key of --clean-menu carries)."""
    applications_dir = constants.user_applications_dir()
    try:
        if os.path.isdir(applications_dir):
            entries, _skipped = _collect_entries(applications_dir)
        else:
            entries = []
    except Exception as e:
        logging.warning('icon verification: could not collect the menu '
                        'entries: %s', e)
        return []

    try:
        reg = icon.load_sanitized_registry()
        dirty = []
        verdicts, actions = _plan_icons(entries, set(), reg, dirty)
        if dirty:
            icon.save_sanitized_registry(reg)

        for i, action in enumerate(actions):
            verdict = verdicts[i]
            if progress:
                progress('verifying-icons', name=verdict.get('name') or '')
            if action is None:
                continue
            record = _record_for_entry(verdict['desktop_file_path'])
            err = _apply_icon_action(verdict['desktop_file_path'], record,
                                     action)
            if err:
                verdict['verdict'] = 'error'
                verdict['error'] = err
        return verdicts
    except Exception as e:
        # The documented contract is never-raises: an unexpected failure
        # anywhere in the plan or the apply stage is logged and reported
        # as an empty result, never an exception out of the automatic
        # flows that call this (sync, integrate).
        logging.warning('icon verification failed: %s', e)
        return []


def icons_message(verdicts):
    """A short human line for the icon pass, or '' when nothing changed.

    Mirrors _cleanup_message's icon half but drops the skipped-update
    clause (the auto flows have no removal phase) and never claims a
    clean slate when an icon check failed."""
    parts = []
    restored = sum(1 for v in verdicts if v.get('verdict') == 'restored')
    if restored:
        parts.append(f'Restored {restored} icon{"s" if restored != 1 else ""} '
                     f'from {"its" if restored == 1 else "their"} AppImage'
                     f'{"s" if restored != 1 else ""}.')
    linked = sum(1 for v in verdicts if v.get('verdict') == 'linked')
    if linked:
        parts.append(f'Re-pointed {linked} menu entr{"y" if linked == 1 else "ies"} '
                     f'at {"its" if linked == 1 else "their"} icon.')
    no_icon = sum(1 for v in verdicts
                  if v.get('verdict') == 'no-icon-in-appimage')
    if no_icon:
        parts.append(f'{no_icon} app{"s" if no_icon != 1 else ""} ship'
                     f'{"s" if no_icon == 1 else ""} no icon.')
    errors = sum(1 for v in verdicts if v.get('verdict') == 'error')
    if errors:
        parts.append(f'{errors} icon check{"s" if errors != 1 else ""} failed.')
    return ' '.join(parts)


def icon_errors(verdicts):
    """The error verdicts — worth a line each in plain output."""
    return [v for v in verdicts if v.get('verdict') == 'error'
            and v.get('error')]


# ---- entry-point repair ──────────────────────────────────────────────
#
# The cleanup's third verification phase: every AppImage-derived entry
# whose Exec points at a stale plugin backend — renamed to
# io.github.jeffsauer.appetizer, or moved by a plugin update after the
# entries were written — is re-pointed at the CURRENT backend, through
# the ONE launch builder, with the entry's own env variables, arguments
# and image path kept verbatim. [Desktop Action] Execs that parse are
# re-pointed the same way, no env prefix, exactly as the install path
# writes actions.
#
# The same discipline as the icon phase: AppImage-derived entries only,
# entries being removed this run are skipped-removed, entries a live
# update job owns are skipped-update, entries whose ownership cannot be
# proven are skipped-user. Only the Exec lines (main and actions) are
# rewritten — the entry's other keys (Name, Icon, MimeType, TryExec,
# X-AppImage-Name, ...) and the AppImage itself are never touched.
#
# Entries recorded in apps.ini get their launch_backend_dir kept
# truthful — the same key the listing reads — so the next listing does
# not rewrite a healthy entry. A recordless entry has nothing to
# persist.


def _plan_one_entry(entry, removed_paths, current_dir):
    """The verdict and the planned re-point for one entry — never writes.

    Entries the caller is removing are skipped-removed; entries a live
    update job owns are skipped-update; entries whose ownership cannot
    be proven are skipped-user. A non-entry-point Exec (a legacy
    raw-image Exec) is never re-pointed — it names no backend at all —
    and is reported present. Never raises for an entry; the caller
    wraps the call so a corrupt entry becomes a reported verdict."""
    path = entry['path']
    name = entry['name'] or os.path.basename(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    record = _record_for_entry(path)

    verdict = {'desktop_file_path': path, 'name': name, 'stem': stem,
               'backend_dir': '', 'verdict': 'present', 'error': ''}

    if not stem:
        verdict['verdict'] = 'skipped-user'
        verdict['error'] = 'no desktop id'
        return verdict, None

    if path in removed_paths:
        verdict['verdict'] = 'skipped-removed'
        return verdict, None

    refusal = _entry_job_refusal(entry)
    if refusal:
        verdict['verdict'] = 'skipped-update'
        verdict['error'] = refusal
        return verdict, None

    if not _is_plugin_owned(entry, record):
        verdict['verdict'] = 'skipped-user'
        return verdict, None

    try:
        entry_lines = DesktopEntry(path=path)
    except Exception as e:
        verdict['verdict'] = 'error'
        verdict['error'] = f'could not read the .desktop entry: {e}'
        return verdict, None

    current_exec = entry_lines.Exec or ''
    parsed = launch.parse_entry_point_exec(current_exec)
    if parsed is None:
        # A legacy raw-image Exec (or a hand-written Exec) names no
        # backend script: there is nothing to re-point. The listing
        # leaves these alone for the same reason.
        return verdict, None

    script_dir = launch.entry_point_script_dir(current_exec)
    if script_dir == current_dir and os.path.isfile(
            launch.entry_point_script(current_dir)):
        verdict['backend_dir'] = script_dir
        return verdict, None

    image_path = parsed['image_path']
    arguments = parsed['arguments']
    env_variables = parsed['env_variables']
    new_exec = launch.entry_point_exec_text(
        current_dir, image_path, arguments, env_variables=list(env_variables))

    action_execs = {}
    for action_id, action in entry_lines.Actions.items():
        a_exec = action.Exec or ''
        if not a_exec:
            continue
        a_parsed = launch.parse_entry_point_exec(a_exec)
        if a_parsed is None:
            # Raw or hand-written action Exec: never the entry point.
            continue
        if launch.entry_point_script_dir(a_exec) == current_dir:
            continue
        action_execs[action_id] = launch.entry_point_exec_text(
            current_dir, a_parsed['image_path'], a_parsed['arguments'],
            env_variables=[])

    if current_exec == new_exec and not action_execs:
        verdict['backend_dir'] = script_dir
        return verdict, None

    verdict['verdict'] = 'repaired'
    verdict['backend_dir'] = current_dir
    return verdict, {'kind': 'repoint',
                     'new_exec': new_exec,
                     'action_execs': action_execs,
                     'from_backend_dir': script_dir,
                     'record_backend_dir': current_dir}


def _plan_entry_repairs(entries, removed_paths, current_dir=None):
    """Decide what every entry needs entry-point-wise — writes nothing
    itself.

    Returns (verdicts, actions): one verdict and one planned change per
    input entry. Entries the caller is removing are skipped-removed;
    entries a live update job owns are skipped-update; entries whose
    ownership cannot be proven are skipped-user. Never raises."""
    current_dir = current_dir or constants.backend_dir()
    verdicts = []
    actions = []
    for entry in entries:
        try:
            verdict, action = _plan_one_entry(entry, removed_paths,
                                              current_dir)
        except Exception as e:
            # A single entry that cannot be planned is a reported
            # verdict, never a crash: the rest must still be verified.
            path = ''
            name = ''
            stem = ''
            if isinstance(entry, dict):
                path = entry.get('path') or ''
                name = entry.get('name') or ''
                stem = os.path.splitext(os.path.basename(path))[0] if path else ''
            verdict = {'desktop_file_path': path,
                       'name': name or os.path.basename(path),
                       'stem': stem, 'backend_dir': '',
                       'verdict': 'error', 'error': str(e)}
            action = None
        verdicts.append(verdict)
        actions.append(action)
    return verdicts, actions


def _apply_entry_repair(path, record, action):
    """Execute one planned re-point. Returns an error string or ''.

    The main Exec is rewritten when it differs from the wanted text,
    and each [Desktop Action] whose Exec parses as a stale entry point
    is rewritten the same way (no env prefix) — every other key is
    preserved via a DesktopEntry round-trip. The record's
    launch_backend_dir is kept truthful (the same key and semantics as
    _repair_entry_point_dir), only when a record exists. Best-effort;
    never raises."""
    try:
        entry = DesktopEntry(path=path)
        changed = False
        if (entry.Exec or '') != action['new_exec']:
            entry.Exec = action['new_exec']
            changed = True
        actions = entry.Actions
        for action_id, new_exec in action['action_execs'].items():
            action_obj = actions.get(action_id)
            if action_obj is not None and (action_obj.Exec or '') != new_exec:
                action_obj.Exec = new_exec
                changed = True
        if changed:
            entry.write_file(path)

        if record:
            current_dir = action['record_backend_dir']
            if (record.get('launch_backend_dir') or '') != current_dir:
                updated = dict(record)
                updated['launch_backend_dir'] = current_dir
                appimage_path = (record.get('appimage_path')
                                 or record.get('file_path') or '')
                pseudo = types.SimpleNamespace(
                    file_path=appimage_path,
                    name=record.get('name') or '')
                Config.set_app_config(pseudo, updated)
        return ''
    except Exception as e:
        logging.warning('entry-point repair failed for %s: %s', path, e)
        return str(e)


def cmd_verify_menu_entries(args):
    """--verify-menu-entries [--json] — the pure scan verb.

    Never raises for broken entries (they are reported in `skipped`); the
    only typed failure is an unreadable applications directory (exit 1).
    Always exits 0 on a completed scan, whatever the result."""
    _reject_unknown_options(args, {'--json'})
    json_output = '--json' in args
    doc = scan_duplicates()
    if json_output:
        _print_json(doc)
        return EXIT_OK

    print(f'Checked {doc["checked"]} AppImage-derived menu entry/entries; '
          f'{len(doc["duplicates"])} duplicate group(s); '
          f'{len(doc["outside_managed_folder"])} outside the managed folder')
    for group in doc['duplicates']:
        print()
        if group['name']:
            print(f'  {group["name"]} ({group["reason"]}):')
        else:
            print(f'  {group["reason"]}:')
        for entry in group['entries']:
            print(f'    - {entry["path"]} ({entry["kind"]})')
    if doc['outside_managed_folder']:
        print()
        print('  outside the managed folder:')
        for entry in doc['outside_managed_folder']:
            print(f'    - {entry["path"]} ({entry["kind"]})')
    if doc['skipped']:
        print()
        for record in doc['skipped']:
            print(f'  skipped {record["path"]}: {record["error"]}')
    return EXIT_OK


def cmd_remove_duplicate(args):
    """--remove-duplicate <target> [--yes|--json] [--delete]

    Trashes exactly one entry the scan reported. Never touches the AppImage
    file, other entries, or any record not owned by this entry; a plugin-
    owned entry (an apps.ini record, or an AppImage in the managed folder)
    loses its .icons/ icon, and its apps.ini record when one exists.

    Only a managed-folder entry is removable: an entry whose AppImage
    lives outside the managed folder is left alone (the scan still
    reports it).

    --json requires --yes (no interactive prompts). Any other ---prefixed
    argument is a usage error."""
    _reject_unknown_options(args, {'--json', '--yes', '-y', '--delete'})
    json_output = '--json' in args
    assume_yes = ('-y' in args) or ('--yes' in args)
    force_delete = '--delete' in args

    if json_output and not assume_yes:
        _print_json({
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'error',
            'error': '--json mode requires --yes (no interactive prompts)',
        })
        return EXIT_USAGE

    positional = _remove_flag_value(args, ['--json', '--yes', '-y',
                                           '--delete'])
    if not positional:
        raise UsageError('missing argument: --remove-duplicate <target>')
    target = positional[0]

    entry = _resolve_duplicate_entry(target)
    entry_path = entry['path']

    # Only a managed-folder entry is removable: an out-of-folder entry is
    # not Appetizer's to remove. The scan still reports it.
    if entry.get('in_managed') is not True:
        raise OperationError(
            f'{entry_path} is not in the managed folder; '
            'Appetizer does not manage it and will not remove it')

    # An entry a live update job owns must never be removed underneath it
    # (the same refusal --remove makes): refuse early, nothing is deleted.
    refusal = _entry_job_refusal(entry)
    if refusal:
        raise OperationError(refusal)

    if not assume_yes:
        print(f'The following menu entry would be removed:')
        print(f'  {entry_path}')
        print(f'  {entry["name"] or "(no display name)"}'
              f' ({entry["kind"]})')
        q = 'Remove this menu entry?'
        if force_delete:
            q += ' This action is irreversible'
        ans = _ask(f'{q} (y/N)', ['y', 'Y', 'n', 'N'])
        if ans.lower() != 'y':
            return EXIT_OK

    removed_files, icon, icon_deleted, record_deleted = \
        _remove_entry_surgically(entry, force_delete)

    message = f'{entry_path} was removed successfully'
    if json_output:
        doc = {
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'removed',
            'message': message,
            'entry': {
                'path': entry_path,
                'name': entry['name'],
                'kind': entry['kind'],
            },
            'removed': removed_files,
            'icon_deleted': icon_deleted,
            'record_deleted': record_deleted,
        }
        if force_delete:
            doc['deleted_permanently'] = True
        _print_json(doc)
    else:
        print(message)
        if icon_deleted:
            print(f'  icon removed: {icon}')
        if record_deleted:
            print('  its integration record was removed (the AppImage itself was left untouched)')
    return EXIT_OK


def _is_stale(entry):
    """True when the entry's resolved .appimage target is missing on disk.

    An entry whose target cannot be resolved (empty execTarget) is never
    treated as stale: staleness must be proven, not guessed."""
    target = entry.get('execTarget') or ''
    if not target:
        return False
    return not os.path.exists(target)


def _keeper_for_group(group):
    """The one entry a duplicate group keeps, or None when no managed
    entry lives in the group (then nothing in the group is a candidate).

    Rule, in order: a live entry inside the managed folder that carries an
    apps.ini record (the canonical integration entry), else a live entry
    inside the managed folder (a hand-placed AppImage is plugin-owned too),
    else nothing. Stale or out-of-folder entries are never keepers."""
    for e in group['entries']:
        if e['in_managed'] and _record_for_entry(e['path']) is not None \
                and not _is_stale(e):
            return e
    for e in group['entries']:
        if e['in_managed'] and not _is_stale(e):
            return e
    return None


def _cleanup_reason(entry):
    """The removal reason for an ungrouped entry the scan flagged as a
    cleanup candidate, or None when the entry must stay.

    Only an entry whose target is proven inside the managed folder is a
    candidate; every other entry is left alone. A live managed entry is
    never a candidate."""
    if entry.get('in_managed') is not True:
        return None
    if _is_stale(entry):
        return 'stale'
    return None


def _group_member_reason(entry):
    """The removal reason for a group member that is not the keeper.

    Only a managed entry is a candidate; an out-of-folder or unjudgeable
    entry is left alone whatever the group knows."""
    if entry.get('in_managed') is not True:
        return None
    if _is_stale(entry):
        return 'stale'
    return 'duplicate'


def _update_owned_paths(skipped, icon_verdicts):
    """The entry paths skipped because a live update job owns them: the
    removal phase's `skipped` list and the icon phase's skipped-update
    verdicts, deduped by path."""
    paths = set()
    for item in skipped:
        paths.add(item['path'])
    for v in icon_verdicts:
        if v['verdict'] == 'skipped-update':
            paths.add(v['desktop_file_path'])
    return paths


def _cleanup_message(removed_count, skipped, icon_verdicts,
                     entry_verdicts=None):
    """The one-line outcome: what changed, and what the scan skipped."""
    parts = []
    if removed_count:
        parts.append(f'Removed {removed_count} menu entr{"y" if removed_count == 1 else "ies"}.')
    restored = sum(1 for v in icon_verdicts if v['verdict'] == 'restored')
    if restored:
        parts.append(f'Restored {restored} icon{"s" if restored != 1 else ""} '
                     f'from {"its" if restored == 1 else "their"} AppImage'
                     f'{"s" if restored != 1 else ""}.')
    linked = sum(1 for v in icon_verdicts if v['verdict'] == 'linked')
    if linked:
        parts.append(f'Re-pointed {linked} menu entr{"y" if linked == 1 else "ies"} '
                     f'at {"its" if linked == 1 else "their"} icon'
                     f'{"s" if linked != 1 else ""}.')
    no_icon = sum(1 for v in icon_verdicts
                  if v['verdict'] == 'no-icon-in-appimage')
    if no_icon:
        parts.append(f'{no_icon} app{"s" if no_icon != 1 else ""} ship'
                     f'{"s" if no_icon == 1 else ""} no icon.')
    if entry_verdicts:
        re_pointed = sum(1 for v in entry_verdicts
                         if v.get('verdict') == 'repaired')
        if re_pointed:
            parts.append(f'Re-pointed {re_pointed} menu entr'
                         f'{"y" if re_pointed == 1 else "ies"} at the current '
                         'plugin backend.')
    update_paths = _update_owned_paths(skipped, icon_verdicts)
    if update_paths:
        n = len(update_paths)
        parts.append(f'Skipped {n} menu entr{"y" if n == 1 else "ies"} — '
                     'owned by a running update.')
    entry_errors = sum(1 for v in (entry_verdicts or [])
                       if v.get('verdict') == 'error')
    if entry_errors:
        parts.append(f'{entry_errors} menu entr'
                     f'{"y" if entry_errors == 1 else "ies"} could not be re-pointed.')
    if parts:
        return ' '.join(parts)
    return 'Nothing to clean.'


def cmd_clean_menu(args):
    """--clean-menu [--yes|--json] [--delete]

    Deletes stale and duplicate AppImage menu entries (managed-folder
    entries only),
    verifies every plugin-owned entry still has its icon, and re-points
    every plugin-owned entry whose Exec points at a stale plugin backend
    at the current one. An icon the display gate proves is kept (or its
    .desktop entry is re-pointed at it); a missing or refused icon is
    restored byte-for-byte from the AppImage — written back atomically,
    the .desktop Icon rewritten to point at it, apps.ini's icon_path
    updated. An entry whose Exec names a stale backend directory (the
    plugin was renamed or moved after the entry was written) is rebuilt
    from the current backend through the ONE launch builder, keeping the
    entry's own env variables, arguments and image path, and any [Desktop
    Action] Exec that parses is re-pointed the same way (no env prefix).
    apps.ini's launch_backend_dir is kept truthful for recorded entries.
    Anything whose AppImage lives inside the managed folder is plugin-owned, whether it was
    integrated by the plugin or hand-placed; hand-set Icons are left
    entirely alone; entries a live update job owns are skipped, reported,
    never fatal.

    Stale: the entry's resolved .appimage target is missing on disk (an
    entry whose target cannot be resolved is never treated as stale).
    Duplicate: the entry is in a same-name/same-target group and is not
    the kept one — a live entry carrying an apps.ini record beats a
    live unrecorded entry.
    Out-of-folder: an entry whose resolved .appimage target lives outside
    the managed folder is NEVER a candidate — the plugin manages only
    that folder, so a user's hand-placed or tool-installed entry (and
    one installed by another tool into its own directory tree) is left
    entirely alone: it is reported by the scan, never removed.

    Never touches the AppImage file itself, out-of-scope entries, or an
    entry the scan would not see. Deletion uses the same surgical rules as
    --remove-duplicate: the .desktop file always; a plugin-owned entry
    (an apps.ini record, or an AppImage in the managed folder) also loses
    its .icons/ icon, and its apps.ini record when one exists; --delete
    removes permanently instead of trashes.

    The additive `entries` key carries one re-point verdict per scanned
    entry (the same discipline as the `icons` list: AppImage-derived
    entries only, skipped-removed / skipped-update / skipped-user for
    the exclusions, repaired / present for the two outcomes, error on a
    failed re-point).

    --json requires --yes (no interactive prompts). No positional
    arguments are accepted."""
    _reject_unknown_options(args, {'--json', '--yes', '-y', '--delete'})
    json_output = '--json' in args
    assume_yes = ('-y' in args) or ('--yes' in args)
    force_delete = '--delete' in args

    # Per-app progress documents: the clean-up panel shows which entry is
    # in progress. Plain runs emit nothing; the final document is unchanged.
    def _progress(phase, **fields):
        if not json_output:
            return
        _emit_progress(phase, **fields)

    if json_output and not assume_yes:
        _print_json({
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'error',
            'error': '--json mode requires --yes (no interactive prompts)',
        })
        return EXIT_USAGE

    positional = _remove_flag_value(args, ['--json', '--yes', '-y',
                                           '--delete'])
    if positional:
        raise UsageError('--clean-menu takes no arguments; '
                         'the scan decides what to clean')

    applications_dir = constants.user_applications_dir()
    if not os.path.isdir(applications_dir):
        entries, skipped_scan = [], []
    else:
        entries, skipped_scan = _collect_entries(applications_dir)

    # ---- build the removal plan -------------------------------------------
    groups = _group_entries(entries)
    in_group = {e['path'] for group in groups for e in group['entries']}

    plan = []  # (entry, reason) pairs, sorted by path
    kept = []
    for group in groups:
        keeper = _keeper_for_group(group)
        for e in group['entries']:
            if keeper is not None and e['path'] == keeper['path']:
                kept.append({'path': e['path'], 'name': e['name'],
                             'kind': e['kind'], 'reason': 'duplicate-keeper'})
                continue
            reason = _group_member_reason(e)
            if reason:
                plan.append((e, reason))
            else:
                # An out-of-folder or unjudgeable member is not a
                # cleanup candidate: it is left alone entirely.
                kept.append({'path': e['path'], 'name': e['name'],
                             'kind': e['kind'], 'reason': 'not-managed'})
    for e in entries:
        if e['path'] in in_group:
            continue
        reason = _cleanup_reason(e)
        if reason:
            plan.append((e, reason))

    plan.sort(key=lambda item: item[0]['path'])
    kept.sort(key=lambda item: item['path'])

    # ---- filter out entries a live update job owns ------------------------
    to_remove = []
    skipped = []
    for e, reason in plan:
        refusal = _entry_job_refusal(e)
        if refusal:
            skipped.append({'path': e['path'], 'name': e['name'],
                            'kind': e['kind'], 'error': refusal})
            continue
        to_remove.append((e, reason))

    # ---- plan icon verification (writes nothing itself) -------------------
    reg = icon.load_sanitized_registry()
    dirty = []
    removed_paths = {e['path'] for e, _reason in to_remove}
    icon_verdicts, icon_actions = _plan_icons(entries, removed_paths,
                                              reg, dirty)
    if dirty:
        icon.save_sanitized_registry(reg)

    planned_icon_changes = [(v, a) for v, a in zip(icon_verdicts, icon_actions)
                            if a and a['kind'] != 'record']

    # ---- plan entry-point repair (writes nothing itself) ------------------
    entry_verdicts, entry_actions = _plan_entry_repairs(entries, removed_paths)
    planned_entry_changes = [(v, a) for v, a in zip(entry_verdicts, entry_actions)
                             if a]

    # ---- nothing to clean --------------------------------------------------
    if not to_remove and not planned_icon_changes and not planned_entry_changes:
        # Only record-bookkeeping actions remain: apply them silently —
        # apps.ini is kept truthful even though nothing user-facing
        # changes. Silent: no message, no JSON noise.
        for idx, action in enumerate(icon_actions):
            if not action:
                continue
            verdict = icon_verdicts[idx]
            record = _record_for_entry(verdict['desktop_file_path'])
            _apply_icon_action(verdict['desktop_file_path'], record, action)
        update_paths = _update_owned_paths(skipped, icon_verdicts)
        result = 'skipped' if update_paths else 'nothing'
        message = _cleanup_message(0, skipped, icon_verdicts, entry_verdicts)
        doc = {
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': result,
            'message': message,
            'removed': [],
            'kept': kept,
            'skipped': skipped,
            'failed': [],
            'icons': icon_verdicts,
            'entries': entry_verdicts,
        }
        _add_fresh_scan(doc)
        if json_output:
            _print_json(doc)
        else:
            print(message)
            _print_icon_errors(icon_verdicts)
            _print_icon_skips(icon_verdicts)
            _print_entry_errors(entry_verdicts)
            _print_skipped(skipped)
        return EXIT_OK

    # ---- interactive confirm ----------------------------------------------
    if not assume_yes:
        if to_remove:
            print('The following AppImage menu entries would be removed:')
            for e, reason in to_remove:
                print(f'  {e["path"]}  ({reason})')
        if planned_icon_changes:
            print('Icons to restore or re-point:')
            for v, action in planned_icon_changes:
                verb = 'Restore' if action['kind'] == 'restore' else 'Re-point'
                print(f'  {v["name"]}  ({verb})')
        if planned_entry_changes:
            print('Menu entries to re-point at the current plugin backend:')
            for v, _action in planned_entry_changes:
                print(f'  {v["name"]}')
        if kept:
            keepers = sum(1 for k in kept if k['reason'] == 'duplicate-keeper')
            not_managed = sum(1 for k in kept if k['reason'] == 'not-managed')
            parts = []
            if keepers:
                parts.append(f'{keepers} duplicate group keeper'
                             f'{"s" if keepers != 1 else ""}')
            if not_managed:
                parts.append(f'{not_managed} not managed')
            if parts:
                print(f'Kept: {" and ".join(parts)} '
                      '(live entries in the managed folder are kept)')
        if skipped:
            print(f'Skipped: {len(skipped)} — owned by a running update')
        questions = []
        if to_remove:
            questions.append(f'Remove {len(to_remove)} menu entr'
                             f'{"y" if len(to_remove) == 1 else "ies"}')
        if planned_icon_changes:
            questions.append(f'fix {len(planned_icon_changes)} icon'
                             f'{"s" if len(planned_icon_changes) != 1 else ""}')
        if planned_entry_changes:
            questions.append(f're-point {len(planned_entry_changes)} menu entr'
                             f'{"y" if len(planned_entry_changes) == 1 else "ies"} '
                             'at the current plugin backend')
        q = ' and '.join(questions) + '?'
        if force_delete and to_remove:
            q += ' This action is irreversible'
        ans = _ask(f'{q} (y/N)', ['y', 'Y', 'n', 'N'])
        if ans.lower() != 'y':
            print('Cancelled.')
            return EXIT_OK

    # ---- remove ------------------------------------------------------------
    removed = []
    failed = []
    for e, reason in to_remove:
        _progress('cleaning', name=e['name'] or os.path.basename(e['path']))
        try:
            _removed_files, _icon, icon_deleted, record_deleted = \
                _remove_entry_surgically(e, force_delete)
        except OperationError as err:
            failed.append({'path': e['path'], 'name': e['name'],
                           'kind': e['kind'], 'error': str(err)})
            continue
        removed.append({'path': e['path'], 'name': e['name'],
                        'kind': e['kind'], 'reason': reason,
                        'icon_deleted': icon_deleted,
                        'record_deleted': record_deleted})

    if not removed and failed:
        paths = ', '.join(item['path'] for item in failed)
        raise OperationError(
            f'could not remove any of the {len(failed)} selected AppImage '
            f'menu entries: {paths}')

    # ---- apply icon verification -------------------------------------------
    for i, action in enumerate(icon_actions):
        if not action:
            continue
        verdict = icon_verdicts[i]
        _progress('cleaning', name=verdict['name'])
        record = _record_for_entry(verdict['desktop_file_path'])
        err = _apply_icon_action(verdict['desktop_file_path'], record, action)
        if err:
            verdict['verdict'] = 'error'
            verdict['error'] = err

    # ---- apply entry-point repair ──────────────────────────────────────────
    for i, action in enumerate(entry_actions):
        if not action:
            continue
        verdict = entry_verdicts[i]
        _progress('cleaning', name=verdict['name'])
        record = _record_for_entry(verdict['desktop_file_path'])
        err = _apply_entry_repair(verdict['desktop_file_path'], record, action)
        if err:
            verdict['verdict'] = 'error'
            verdict['error'] = err

    n = len(removed)
    message = _cleanup_message(n, skipped, icon_verdicts, entry_verdicts)
    icons_applied = sum(1 for v, a in zip(icon_verdicts, icon_actions)
                        if a and a['kind'] != 'record'
                        and v['verdict'] != 'error')
    entries_applied = sum(1 for v, a in zip(entry_verdicts, entry_actions)
                          if a and v['verdict'] != 'error')
    update_paths = _update_owned_paths(skipped, icon_verdicts)
    if removed or icons_applied or entries_applied:
        result = 'cleaned'
    elif update_paths:
        result = 'skipped'
    else:
        result = 'nothing'

    doc = {
        'schema_version': constants.JSON_SCHEMA_VERSION,
        'result': result,
        'message': message,
        'removed': removed,
        'kept': kept,
        'skipped': skipped,
        'failed': failed,
        'icons': icon_verdicts,
        'entries': entry_verdicts,
    }
    _add_fresh_scan(doc)
    if force_delete:
        doc['deleted_permanently'] = True
    if json_output:
        _print_json(doc)
    else:
        print(message)
        for item in removed:
            print(f'  removed {item["path"]}  ({item["reason"]})')
        _print_icon_errors(icon_verdicts)
        _print_icon_skips(icon_verdicts)
        _print_entry_errors(entry_verdicts)
        _print_skipped(skipped)
        _print_failed(failed)
    return EXIT_OK


def _print_icon_skips(verdicts):
    """Skipped-update verdicts are worth a line of their own in plain
    mode: the update owns the entry, so no cleanup happens."""
    for v in verdicts or []:
        if v['verdict'] == 'skipped-update' and v.get('error'):
            print(f'  skipped {v["name"]}  — {v["error"]}')


def _print_icon_errors(verdicts):
    """The error verdicts are worth a line of their own in plain mode."""
    for v in verdicts or []:
        if v['verdict'] == 'error' and v.get('error'):
            print(f'  ! {v["name"]}  — {v["error"]}')


def _print_entry_errors(verdicts):
    """The re-point error verdicts are worth a line of their own in
    plain mode (a check failure is new information, unlike the skipped
    verdicts, which the icon phase already reports)."""
    for v in verdicts or []:
        if v['verdict'] == 'error' and v.get('error'):
            print(f'  ! {v["name"]}  — {v["error"]}')


def _add_fresh_scan(doc):
    """The additive fresh duplicate-scan verdict (never raises)."""
    dups = duplicates_for_mutation()
    if dups is not None:
        doc['duplicates'] = dups


def _print_skipped(skipped):
    if not skipped:
        return
    print('Skipped (owned by a running update):')
    for item in skipped:
        print(f'  {item["path"]}  — {item["error"]}')


def _print_failed(failed):
    if not failed:
        return
    print('Failed (not removed):')
    for item in failed:
        print(f'  {item["path"]}  — {item["error"]}')


# ---- menu-entry name refresh --------------------------------------------------
#
# The desktop menu shows the entry's Name as-is, so the include_version_in_menu
# setting — which decides whether the Name carries a " (<version>)" suffix —
# is otherwise only as new as the install that wrote the file. Toggling the
# setting has to re-write every installed entry so its Name matches right now.
#
# Only the Name is touched: every other field is preserved, and an entry
# whose Name already matches is left byte-identical. The AppImage file,
# apps.ini records and entries outside the managed folder are never touched
# (the listing only sees the managed folder).

_NAME_SUFFIX_RE = re.compile(r'^([\s\S]*) \(([^()]*)\)$')
_HASH_SHAPE_RE = re.compile(r'^[0-9a-f]{6}$')


def _plain_entry_name(name, version):
    """The Name with any removable suffix stripped: the exact " (<version>)"
    suffix the plugin appends at install time (comparing against the
    entry's own X-AppImage-Version), or a stale md5-hash artifact
    ("Terax (77efdf)"). Anything else the name carries is part of the
    name. Mirrors the strip rule in lib/Model.js `displayName()`."""
    stripped = (name or '').strip()
    match = _NAME_SUFFIX_RE.match(stripped)
    if not match:
        return stripped
    inner = match.group(2)
    if inner == '':
        return stripped
    if (version and inner == version) or _HASH_SHAPE_RE.match(inner):
        return match.group(1).rstrip()
    return stripped


def refresh_menu_names(progress=None):
    """Rewrite every installed menu entry's Name to match the
    include_version_in_menu setting.

    On: an entry that states a version (X-AppImage-Version, the only
    version source) carries the same " (<version>)" suffix plan_install
    writes. Off: the suffix and a stale md5-hash artifact are stripped,
    leaving the plain name. An entry that states no version never gains a
    suffix — there is no version to show.

    Best-effort: a listing or an entry that cannot be read is logged and
    skipped, never raised — the sync verb's whole purpose is to stay up
    whatever the menu holds. `progress`, when given, is called once per
    readable entry, right before that entry is rewritten — as
    `progress('refreshing-names', name=<name>)`. Returns
    {'include_version_in_menu': bool,
    'refreshed': [{'path': <abs>, 'name': <new Name>}, ...], 'unchanged':
    <int>}; never raises."""
    include_version = settings.load_settings()['include_version_in_menu']

    refreshed = []
    unchanged = 0
    try:
        installed = appimage_provider.list_installed()
    except Exception as e:
        logging.warning('refresh-menu-names: could not read the listing: %s', e)
        return {'include_version_in_menu': include_version,
                'refreshed': refreshed, 'unchanged': unchanged}
    for el in installed:
        desktop_path = el.desktop_file_path
        if not desktop_path or not os.path.isfile(desktop_path):
            continue
        if progress:
            progress('refreshing-names', name=el.name or '')
        try:
            entry = DesktopEntry(path=desktop_path)
        except Exception as e:
            logging.warning('refresh-menu-names: could not read %s: %s',
                            desktop_path, e)
            continue
        current = (entry.getName() or '').strip()
        if not current:
            continue
        version = (entry.get('X-AppImage-Version') or '').strip()
        plain = _plain_entry_name(current, version)
        if not plain:
            continue
        new_name = (f'{plain} ({version})'
                    if (include_version and version) else plain)
        if new_name == current:
            unchanged += 1
            continue
        entry.Name.default_text = new_name
        entry.write_file(desktop_path)
        refreshed.append({'path': desktop_path, 'name': new_name})

    return {'include_version_in_menu': include_version,
            'refreshed': refreshed,
            'unchanged': unchanged}


def cmd_refresh_menu_names(args):
    """--refresh-menu-names [--json]

    Rewrites the Name of every installed menu entry to match the
    include_version_in_menu setting: on, an entry that states a version
    (X-AppImage-Version, the only version source) carries the same
    " (<version>)" suffix plan_install writes; off, the suffix and a stale
    md5-hash artifact are stripped, leaving the plain name. An entry that
    states no version never gains a suffix — there is no version to show.

    Never fails a caller: an unreadable entry is logged and skipped, like
    the listing. Exits 0."""
    _reject_unknown_options(args, {'--json'})
    json_output = '--json' in args

    result = refresh_menu_names()
    refreshed = result['refreshed']
    unchanged = result['unchanged']
    if json_output:
        _print_json({
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'refreshed' if refreshed else 'unchanged',
            'include_version_in_menu': result['include_version_in_menu'],
            'refreshed': refreshed,
            'unchanged': unchanged,
        })
    else:
        n = len(refreshed)
        if n:
            print(f'Refreshed {n} menu entr{"y" if n == 1 else "ies"} to match '
                  'the version setting.')
        else:
            print('Menu entries already match the version setting.')
    return EXIT_OK
