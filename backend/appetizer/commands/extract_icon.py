# extract_icon.py — the --extract-icon verb: re-extract one AppImage's icon.
# Released under the GNU GPL-3.0 — see the repo's LICENSE for terms.
#
# The panel's image-error fallback: when a row can no longer decode its
# icon, the backend re-reads the icon out of the AppImage itself (the same
# discovery and sanitisation the install path uses) and writes it to the
# managed folder's .icons/<stem>.<ext>. The QML shell then reloads the
# file — the listing's per-candidate verdict gate is re-recorded the same
# way the listing uses it, so the shell only opens a proved file.

import logging
import os
import re

from .. import constants, extractor, icon, janitor, settings
from .envelope import (EXIT_OK, OperationError, _reject_unknown_options,
                       UsageError, _print_json)

_STEM_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]*$')


def cmd_extract_icon(args: list) -> int:
    _reject_unknown_options(args, {'--json'})
    json_output = '--json' in args

    positional = [a for a in args if not a.startswith('-')]
    if len(positional) != 2:
        raise UsageError('usage: --extract-icon <appimage-path> <stem>')
    appimage_path, stem = positional[0], positional[1]

    if not _STEM_RE.match(stem) or stem in ('.', '..'):
        raise UsageError(f'unsafe icon stem: {stem!r}')
    if not os.path.isfile(appimage_path):
        raise OperationError(f'AppImage not found: {appimage_path}')

    data = extractor.read_icon_in_place(appimage_path)
    if data is None:
        raise OperationError(
            f'No usable icon inside AppImage: {appimage_path}')

    ext = '.svg' if extractor.image_format(data) == 'image/svg+xml' else '.png'
    icons_dir = os.path.join(settings.appimages_folder(), '.icons')
    dest = os.path.join(icons_dir, stem + ext)
    # Same containment the install path applies: the destination must stay
    # inside the managed folder's .icons directory.
    icons_real = os.path.realpath(icons_dir)
    if os.path.dirname(os.path.realpath(dest)) != icons_real:
        raise OperationError(f'icon destination escapes the icons folder: {dest}')

    from ..utils import atomic_write
    atomic_write(dest, data)

    # Re-prove the fresh file against the CURRENT sanitiser and record the
    # verdict in the shared registry, so the listing's display gate admits
    # it on the very next poll.
    reg = icon.load_sanitized_registry()
    dirty = []
    janitor.verify_retained_icon(dest, reg, dirty)
    if dirty:
        icon.save_sanitized_registry(reg)

    if json_output:
        _print_json({
            'schema_version': constants.JSON_SCHEMA_VERSION,
            'result': 'ok',
            'icon_file': dest,
            'stem': stem,
        })
    else:
        print(dest)
    return EXIT_OK
