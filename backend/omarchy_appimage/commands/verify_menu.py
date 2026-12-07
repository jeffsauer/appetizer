# verify_menu.py — the duplicate menu-entry scan and the single-entry removal.
# Released under the GNU GPL-3.0 — see the repo's LICENSE for terms.
#
# Why this exists: every integrate copies a .desktop entry into the user's
# applications directory, and a user-managed entry may be written by hand
# or by another tool for the same app. Two entries for one app is what the
# desktop menu shows twice, so the plugin verifies after every mutation
# (integrate / update / remove / the first-run sweep) and reports the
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

from .. import constants, jobs, settings, trash
from ..desktop_entry import DesktopEntry
from ..ini_config import Config
from .envelope import (EXIT_OK, EXIT_USAGE, OperationError, UsageError,
                       _ask, _print_json, _reject_unknown_options,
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
        if token.lower().endswith('.appimage'):
            return token
    # Fallback for a botched quoting in Exec: the last .appimage-suffixed
    # run of non-space characters.
    matches = re.findall(r"[^\s'\";&|]+\.appimage", exec_text, re.IGNORECASE)
    if matches:
        return matches[-1]
    return ''


def _entry_kind(entry, exec_text):
    """'plugin' when the entry is (at least partly) the plugin's own: it
    carries the plugin's X-AppImage-Name marker, or its Exec routes through
    the plugin backend. Everything else is a user entry."""
    if (entry.get('X-AppImage-Name') or '').strip():
        return 'plugin'
    if exec_text and '/backend/main.py' in exec_text.lower():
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
        entries.append({
            'path': path,
            'name': (entry.getName() or '').strip(),
            'execTarget': _normalize_target(target) if target else '',
            'kind': _entry_kind(entry, exec_text),
            'in_managed': _is_inside_managed(target),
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
    (realpath-compared), or None. Plugin-owned entries are the ones with a
    record — a hand-written user entry never has one."""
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

    Plugin-owned entries only: that is the only kind a job can claim (its
    desktop id comes from the plugin's integrated apps). A hand-written
    user entry is never refused.
    """
    if _record_for_entry(entry['path']) is None:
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
    (one with an apps.ini record whose desktop_file_path resolves to
    it) — the plugin-owned icon it points at and its apps.ini record.
    Never touches the AppImage file, other entries, or any record not
    owned by this entry.

    Returns (removed_files, icon, icon_deleted, record_deleted). Raises
    OperationError when the .desktop file itself cannot be removed.
    """
    entry_path = entry['path']
    record = _record_for_entry(entry_path)
    plugin_owned = record is not None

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
    if plugin_owned:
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
    owned entry also loses its .icons/ icon and its apps.ini record.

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
    """The one entry a duplicate group keeps, or None when the whole
    group is stale or outside the managed folder (then every entry goes).

    Rule, in order: a live plugin-owned entry inside the managed folder,
    else a live entry inside the managed folder, else nothing. Stale or
    out-of-managed-folder entries are never keepers."""
    for e in group['entries']:
        if e['in_managed'] and e['kind'] == 'plugin' and not _is_stale(e):
            return e
    for e in group['entries']:
        if e['in_managed'] and not _is_stale(e):
            return e
    return None


def _cleanup_reason(entry):
    """The removal reason for an ungrouped entry the scan flagged as a
    cleanup candidate, or None when the entry must stay.

    The managed-folder rule is the policy: an entry pointing at an
    AppImage outside the folder is removed whatever else the scan knows
    about it. A live managed entry is never a candidate."""
    if entry['in_managed'] is False:
        return 'outside-managed-folder'
    if _is_stale(entry):
        return 'stale'
    return None


def _group_member_reason(entry):
    """The removal reason for a group member that is not the keeper."""
    if entry['in_managed'] is False:
        return 'outside-managed-folder'
    if _is_stale(entry):
        return 'stale'
    return 'duplicate'


def cmd_clean_menu(args):
    """--clean-menu [--yes|--json] [--delete]

    Deletes stale, duplicate and out-of-folder AppImage menu entries.
    Stale: the entry's resolved .appimage target is missing on disk (an
    entry whose target cannot be resolved is never treated as stale).
    Duplicate: the entry is in a same-name/same-target group and is not
    the kept one — a live plugin-owned entry beats a live user entry, and
    a group with no live, in-folder entry is deleted whole. Out-of-folder:
    the entry's resolved .appimage target lives outside the managed folder
    — the plugin manages only that folder, so the entry is removed
    whatever else the scan knows (the folder rule is the policy). Entries
    a live update job owns are skipped, reported, never fatal.

    Never touches the AppImage file itself, out-of-scope entries, or an
    entry the scan would not see. Deletion uses the same surgical rules as
    --remove-duplicate: the .desktop file always; plugin-owned icon and
    apps.ini record for plugin-owned entries; --delete removes permanently
    instead of trashes.

    --json requires --yes (no interactive prompts). No positional
    arguments are accepted."""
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
    if positional:
        raise UsageError('--clean-menu takes no arguments; '
                         'the scan decides what to clean')

    applications_dir = constants.user_applications_dir()
    if not os.path.isdir(applications_dir):
        entries, skipped_scan = [], []
    else:
        entries, skipped_scan = _collect_entries(applications_dir)

    # ---- build the plan ---------------------------------------------------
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
            plan.append((e, _group_member_reason(e)))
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

    # ---- nothing to clean --------------------------------------------------
    if not to_remove:
        result = 'skipped' if skipped else 'nothing'
        if skipped:
            n = len(skipped)
            message = (f'Nothing removed — {n} menu entr{"y" if n == 1 else "ies"} '
                       'owned by a running update.')
        else:
            message = 'Nothing to clean.'
        doc = {
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': result,
            'message': message,
            'removed': [],
            'kept': kept,
            'skipped': skipped,
            'failed': [],
        }
        _add_fresh_scan(doc)
        if json_output:
            _print_json(doc)
        else:
            print(message)
            _print_skipped(skipped)
        return EXIT_OK

    # ---- interactive confirm ----------------------------------------------
    if not assume_yes:
        print('The following AppImage menu entries would be removed:')
        for e, reason in to_remove:
            print(f'  {e["path"]}  ({reason})')
        if kept:
            print(f'Kept: {len(kept)} duplicate group keeper'
                  f'{"s" if len(kept) != 1 else ""} '
                  f'(live entries in the managed folder are kept)')
        if skipped:
            print(f'Skipped: {len(skipped)} — owned by a running update')
        q = (f'Remove {len(to_remove)} menu entries?')
        if force_delete:
            q += ' This action is irreversible'
        ans = _ask(f'{q} (y/N)', ['y', 'Y', 'n', 'N'])
        if ans.lower() != 'y':
            print('Cancelled.')
            return EXIT_OK

    # ---- remove ------------------------------------------------------------
    removed = []
    failed = []
    for e, reason in to_remove:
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

    n = len(removed)
    message = (f'Removed 1 menu entry.' if n == 1
               else f'Removed {n} menu entries.')
    result = 'cleaned'

    doc = {
        'schema_version': constants.JSON_SCHEMA_VERSION,
        'result': result,
        'message': message,
        'removed': removed,
        'kept': kept,
        'skipped': skipped,
        'failed': failed,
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
        _print_skipped(skipped)
        _print_failed(failed)
    return EXIT_OK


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

    include_version = settings.load_settings()['include_version_in_menu']

    refreshed = []
    unchanged = 0
    for el in appimage_provider.list_installed():
        desktop_path = el.desktop_file_path
        if not desktop_path or not os.path.isfile(desktop_path):
            continue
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

    if json_output:
        _print_json({
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'refreshed' if refreshed else 'unchanged',
            'include_version_in_menu': include_version,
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
