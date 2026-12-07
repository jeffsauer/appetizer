# first_run.py — the --first-run-integrate verb.
# Released under the GNU GPL-3.0 — see the repo's LICENSE for terms.
#
# First-run auto-integration: a machine never touched by this plugin has
# neither a sentinel nor an apps.ini record, so the first --first-run-
# integrate call scans the configured default folder and integrates every
# AppImage found there, in place — a file keeps its own path and bytes,
# only its .desktop entry, icon and apps.ini record are written. Already
# integrated files are skipped, per-file failures are reported in the
# summary and never raised: the shell's startup path must stay alive no
# matter how many images are in the folder.
#
# The sentinel (state dir, first-run-integrated.json) is written once the
# scan completes over a non-empty folder — even when individual files
# failed — so a permanently broken image does not make the plugin re-scan
# on every startup. A scan that found no files (a missing or empty
# folder) stamps no sentinel: the next start re-runs the sweep, which is
# cheap and lets files dropped into the folder later integrate. The
# sentinel is never written before the scan completes. Deleting it is
# the explicit way to re-run the sweep.

import json
import logging
import os
import time

from .. import constants, settings, utils
from ..provider import AppImageListElement, AppImageUpdateLogic
from .envelope import (EXIT_OK, OperationError, _print_json,
                       _reject_unknown_options, appimage_provider)  # noqa: F401
from .verify_menu import duplicates_for_mutation

# The sentinel's own shape: a tiny JSON document, like last-sweep.
SENTINEL_VERSION = 1


def first_run_sentinel_path() -> str:
    """The first-run marker, in the plugin state dir (never /tmp)."""
    return os.path.join(constants.plugin_state_dir(),
                        'first-run-integrated.json')


def _read_sentinel():
    """(version, epoch) out of the stamp, or None when it cannot say.

    A missing, unreadable or loosely shaped sentinel reads as absent:
    the safe direction is always one extra (idempotent) scan."""
    try:
        with open(first_run_sentinel_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get('v'), int) \
                and not isinstance(data.get('v'), bool):
            return data.get('v'), data.get('at')
    except Exception:
        pass
    return None


def _write_sentinel():
    """Stamp the marker. Advisory: a write failure never aborts the scan —
    the next call would simply re-scan and skip the landed files."""
    try:
        utils.atomic_write(
            first_run_sentinel_path(),
            json.dumps({'v': SENTINEL_VERSION,
                        'at': float(time.time())}).encode('utf-8'))
    except OSError as e:
        logging.debug('first-run scan: could not stamp the sentinel: %s', e)


def _folder_appimages() -> tuple:
    """(folder, sorted list of candidate files).

    A missing or non-directory folder is a clean empty scan — there is
    nothing to integrate. A folder that exists but cannot be read (a
    permission problem) is a typed refusal, not an empty result."""
    folder = settings.appimages_folder()
    if not os.path.isdir(folder):
        return folder, []
    try:
        entries = os.listdir(folder)
    except OSError as e:
        raise OperationError(f'cannot read the managed AppImages folder '
                             f'{folder}: {e}') from e
    candidates = []
    for name in entries:
        if not name.lower().endswith('.appimage'):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            candidates.append(path)
    # Deterministic order so the summary reads the same on every run.
    candidates.sort(key=lambda p: os.path.basename(p).lower())
    return folder, candidates


def _scanned_element(path: str) -> AppImageListElement:
    """The fresh, in-place element for one candidate file.

    `return_new_el` is deliberate: the element handed to the in-place
    install path is a NOT_INSTALLED record, never the possibly-installed
    element a content match would return."""
    return appimage_provider.create_list_element_from_file(
        path, return_new_el=True)


def _installed_map() -> dict:
    """A realpath-keyed map of the already-integrated elements.

    A file the desktop entries back is skipped by the scan — it was
    integrated before this call, whatever its ELF header does now (the
    file is never opened beyond the read the scan needs). The listing is
    read ONCE per scan, not per candidate."""
    found = {}
    try:
        for inst in appimage_provider.list_installed():
            path = getattr(inst, 'file_path', None)
            if not path:
                continue
            try:
                found[os.path.realpath(path)] = inst
            except OSError:
                continue
    except Exception as e:
        logging.warning('first-run scan: could not read the installed '
                        'listing: %s', e)
    return found


def _summary_of(candidates, integrated, skipped, failed):
    return {
        'total': len(candidates),
        'integrated': len(integrated),
        'skipped': len(skipped),
        'failed': len(failed),
    }


def cmd_first_run_integrate(args: list) -> int:
    _reject_unknown_options(args, {'--json'})
    json_output = '--json' in args

    if _read_sentinel() is not None:
        doc = {
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'skipped',
            'first_run': False,
            'folder': settings.appimages_folder(),
            'summary': {'total': 0, 'integrated': 0, 'skipped': 0,
                        'failed': 0},
            'integrated': [],
            'already_integrated': [],
            'failed': [],
        }
        _print_result(doc, json_output, skipped_only=True)
        return EXIT_OK

    folder, candidates = _folder_appimages()
    integrated = []
    already_integrated = []
    failed = []
    reserved = set()
    installed = _installed_map()

    for path in candidates:
        try:
            if not appimage_provider.can_install_file(path):
                failed.append({
                    'file_path': path,
                    'error': 'not an AppImage (magic bytes missing)',
                })
                continue
            try:
                existing = installed.get(os.path.realpath(path))
            except OSError:
                existing = None
            if existing is not None:
                already_integrated.append({
                    'file_path': path,
                    'name': existing.name,
                })
                continue
            el = _scanned_element(path)
            el.update_logic = AppImageUpdateLogic.KEEP
            appimage_provider.refresh_data(el)
            appimage_provider.install_file(el, in_place=True,
                                           reserved=reserved)
            integrated.append({
                'file_path': path,
                'name': el.name,
                'desktop_file_path': el.desktop_file_path or '',
            })
        except Exception as e:  # per-file failure, never aborts the sweep
            logging.warning('first-run scan: could not integrate %s: %s',
                            path, e)
            failed.append({'file_path': path, 'error': str(e)})

    # Only a non-empty scan stamps the sentinel: a scan that found no
    # files (missing or empty folder) leaves no trace, so the next start
    # re-runs the sweep and integrates anything the user has dropped in
    # since. Per-file failures still land the sentinel — the failures are
    # reported in the document (and surfaced by the service), not re-tried.
    if candidates:
        _write_sentinel()

    doc = {
        'schema_version': constants.JSON_SCHEMA_VERSION,
        'result': 'done',
        'first_run': True,
        'folder': folder,
        'summary': _summary_of(candidates, integrated, already_integrated,
                               failed),
        'integrated': integrated,
        'already_integrated': already_integrated,
        'failed': failed,
    }
    # Additive, best-effort: the duplicate menu-entry scan rides the done
    # document. It never gates the sentinel and never fails the sweep.
    dups = duplicates_for_mutation()
    if dups is not None:
        doc['duplicates'] = dups
    _print_result(doc, json_output)
    return EXIT_OK


def _print_result(doc, json_output, skipped_only=False):
    if json_output:
        _print_json(doc)
        return

    folder = doc.get('folder') or ''
    if skipped_only:
        print(f'First-run integration: already ran ({folder}); skipped')
        return

    summary = doc.get('summary', {})
    print(f'First-run integration: {folder}')
    print(f'  integrated: {summary.get("integrated", 0)}')
    print(f'  already integrated (skipped): {summary.get("skipped", 0)}')
    print(f'  failed: {summary.get("failed", 0)}')
    for record in doc.get('integrated', []):
        print(f'    + {record.get("name") or "?"} '
              f'(kept in place: {record.get("file_path")})')
    for record in doc.get('failed', []):
        print(f'    ! {record.get("file_path")}: {record.get("error")}')
