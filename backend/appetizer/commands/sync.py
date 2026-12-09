# sync.py — the --sync verb: the startup sync the shell runs on every start.
# Released under the GNU GPL-3.0 — see the repo's LICENSE for terms.
#
# On every start the shell runs one --sync: the managed folder is scanned
# and every AppImage found there is integrated in place (missing files only),
# then every plugin-owned entry's icon is verified against its AppImage —
# the same pass --clean-menu runs, no user action and no prompts — and every
# installed menu entry's Name is rewritten to match the
# include_version_in_menu setting. The panel then re-reads --settings and
# re-lists. A folder change runs the same sync immediately for the new
# folder, before the menu is re-read.
#
# Every file the scan integrates keeps its own path and bytes — only its
# .desktop entry, icon and apps.ini record are written. Already-integrated
# files are skipped; per-file failures are reported in the document and
# never raised: the shell's startup path must stay alive no matter how
# many images are in the folder.

import logging
import os

from .. import constants, settings
from ..provider import AppImageListElement, AppImageUpdateLogic
from .envelope import (EXIT_OK, OperationError, _emit_progress, _print_json,
                       _reject_unknown_options, appimage_provider)
from .verify_menu import (duplicates_for_mutation, icons_for_menu,
                         icons_message, icon_errors, refresh_menu_names)


def _stale_sentinel_path() -> str:
    """The retired first-run sentinel's path — removed best-effort below."""
    return os.path.join(constants.plugin_state_dir(),
                        'first-run-integrated.json')


def _remove_stale_sentinel():
    """Best-effort removal of the retired first-run sentinel, if any.

    The sentinel was the one-shot-per-machine gate of the old design; it
    is gone. A leftover file is inert state that must not survive under a
    name nothing reads. A removal failure is logged and never raised — the
    file costs nothing but a byte of stale state."""
    try:
        os.remove(_stale_sentinel_path())
        logging.info('sync: removed the retired first-run sentinel')
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.warning('sync: could not remove the retired sentinel: %s', e)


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
        logging.warning('sync: could not read the installed '
                        'listing: %s', e)
    return found


def _summary_of(candidates, integrated, skipped, failed):
    return {
        'total': len(candidates),
        'integrated': len(integrated),
        'skipped': len(skipped),
        'failed': len(failed),
    }


def cmd_sync(args: list) -> int:
    _reject_unknown_options(args, {'--json'})
    json_output = '--json' in args

    # Per-app progress documents: the refresh flow shows which AppImage is
    # in progress. Plain runs emit nothing; the final document is unchanged
    # and still last.
    def _progress(phase, **fields):
        if not json_output:
            return
        _emit_progress(phase, **fields)

    _remove_stale_sentinel()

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
            _progress('integrating', name=el.name or os.path.basename(path))
            appimage_provider.install_file(el, in_place=True,
                                           reserved=reserved)
            integrated.append({
                'file_path': path,
                'name': el.name,
                'desktop_file_path': el.desktop_file_path or '',
            })
        except Exception as e:  # per-file failure, never aborts the scan
            logging.warning('sync: could not integrate %s: %s', path, e)
            failed.append({'file_path': path, 'error': str(e)})

    # Additive, best-effort: every plugin-owned entry is verified against
    # its AppImage — a missing or refused icon is restored and the .desktop
    # Icon rewritten. Never gates the rest of the pass and never fails the
    # sync. The icon pass streams one line per entry, right before that
    # entry is checked, so the refresh flow's banner walks the apps.
    icons = icons_for_menu(progress=_progress)

    # Every installed menu entry's Name is rewritten to match the
    # include_version_in_menu setting — the menu must show the version
    # suffix (or none) the saved setting asks for, for ALL the AppImages
    # the menu carries, not just the freshly integrated ones. One line per
    # entry, right before it is rewritten.
    names = refresh_menu_names(progress=_progress)

    doc = {
        'schema_version': constants.JSON_SCHEMA_VERSION,
        'result': 'done',
        'folder': folder,
        'summary': _summary_of(candidates, integrated, already_integrated,
                               failed),
        'integrated': integrated,
        'already_integrated': already_integrated,
        'failed': failed,
        'names': {'refreshed': len(names['refreshed']),
                  'unchanged': names['unchanged']},
        'icons': icons,
    }
    # Additive, best-effort: the duplicate menu-entry scan rides the done
    # document. It never gates the sync and never fails it.
    dups = duplicates_for_mutation()
    if dups is not None:
        doc['duplicates'] = dups
    _print_result(doc, json_output)
    return EXIT_OK


def _print_result(doc, json_output):
    if json_output:
        _print_json(doc)
        return

    folder = doc.get('folder') or ''
    summary = doc.get('summary', {})
    print(f'Startup sync: {folder}')
    print(f'  integrated: {summary.get("integrated", 0)}')
    print(f'  already integrated (skipped): {summary.get("skipped", 0)}')
    print(f'  failed: {summary.get("failed", 0)}')
    for record in doc.get('integrated', []):
        print(f'    + {record.get("name") or "?"} '
              f'(kept in place: {record.get("file_path")})')
    for record in doc.get('failed', []):
        print(f'    ! {record.get("file_path")}: {record.get("error")}')
    names = doc.get('names', {})
    refreshed = names.get('refreshed', 0)
    if refreshed:
        print(f'  names: rewrote {refreshed} menu entr{"y" if refreshed == 1 else "ies"} to match the version setting')
    else:
        print('  names: menu entries already match the version setting')
    icon_line = icons_message(doc.get('icons') or [])
    if icon_line:
        print(f'  icons: {icon_line}')
    for verdict in icon_errors(doc.get('icons') or []):
        print(f'  ! {verdict.get("name") or "?"}  — {verdict.get("error")}')
